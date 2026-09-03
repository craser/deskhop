"""Subcommand implementations. Every one of these returns an exit code and
never blocks waiting for a human.

Two ordering rules run through this module, both learned the hard way while
building the modules this CLI assembles:

  - Every board handed back by discover()/require() is OPEN, and this
    module owns closing it. Every subcommand that obtains a boards dict
    closes every board in it before returning, on every path -- success,
    a mid-command failure, an early return. Board.close() is a no-op on an
    already-closed board and Board.open() is idempotent, so there is no
    reason ever to leak one.
  - logcap.capture() does its own category setup and stale-buffer drain
    internally, and only calls its on_ready callback once every board has
    finished both. A caller that prints "go plug something in" before
    calling capture() (instead of handing that print in as on_ready) can
    invite a human to act while log categories are still off -- silently
    losing the firmware's USB-mount-time HID descriptor dump. cmd_session
    passes on_ready=... into capture() for exactly this reason; it never
    prints readiness beforehand.
"""

import argparse
import json
import math
import os
import shutil
import subprocess
import sys

from . import build as buildmod
from . import flash as flashmod
from . import logcap
from .board import StreamEnded
from .discover import DiscoveryError, describe_busy, discover, require


def build_parser():
    p = argparse.ArgumentParser(prog="dhctl", description="DeskHop development loop")
    sub = p.add_subparsers(dest="subcommand", required=True)

    sub.add_parser("doctor", help="check the development environment "
                   "(exits 0 only when the loop can actually run)")

    b = sub.add_parser("build", help="build firmware")
    b.add_argument("--release", action="store_true",
                   help="build without DH_DEBUG (removes the control channel)")

    sub.add_parser("boards", help="list attached boards")

    f = sub.add_parser("flash", help="build and flash")
    f.add_argument("--board", choices=["A", "B", "both"], default="both")
    f.add_argument("--skip-build", action="store_true")

    l = sub.add_parser("log", help="capture logs to a file")
    l.add_argument("--board", choices=["A", "B", "both"], default="both")
    l.add_argument("--cat", default="usb,state",
                   help="comma-separated categories to enable")
    l.add_argument("--duration", type=float, default=30.0)
    l.add_argument("--name", default="capture")
    l.add_argument("--echo", action="store_true", help="also print to stdout")

    c = sub.add_parser("cmd", help="send one command to a board")
    c.add_argument("board", choices=["A", "B"])
    c.add_argument("command")

    s = sub.add_parser("session", help="build, flash both, then capture")
    s.add_argument("name")
    s.add_argument("--cat", default="usb,state")
    s.add_argument("--duration", type=float, default=60.0)

    sub.add_parser("selftest", help="end-to-end check of the whole loop")

    return p


def _roles(selection):
    return ["A", "B"] if selection == "both" else [selection]


def _close_all(boards):
    for b in boards.values():
        b.close()


def _validate_duration(duration):
    """Rejects a non-positive or non-finite --duration before any hardware
    is touched.

    Fix round 1, Finding 1: capture(..., duration<=0, ...) returns almost
    immediately after settle/drain with an empty log file and
    is_complete() == True -- a scripted caller sees a normal "A -> <path>"
    line and exit 0 for what is actually nonsense input. Returns an error
    string (None if `duration` is fine) so callers can report it exactly
    like the existing --cat validation: print to stderr and exit 2.

    Finding F3 (final review): `duration <= 0` alone is False for both
    `inf` and `nan` (neither compares as <= 0), so `--duration inf` slipped
    through this check entirely. deadline = time.time() + inf is then
    never reached, _pump's thread never returns, and capture()'s
    t.join() -- which has no timeout of its own -- blocks forever: this
    tool's headline guarantee is that it never hangs, and this was a hole
    straight through it. math.isfinite() rejects both inf and nan in one
    check, on top of the existing <= 0 rejection.
    """
    if duration <= 0:
        return ("Invalid --duration %r: must be greater than 0." % (duration,))
    if not math.isfinite(duration):
        return ("Invalid --duration %r: must be finite." % (duration,))
    return None


def _report_capture_results(results):
    """Prints one line per board and returns True only if every capture is
    complete. A capture with lost bytes or a dead stream (see
    CaptureResult.is_complete()) is not trustworthy, so its line must warn
    loudly rather than print a path as if nothing were wrong."""
    ok = True
    for role in sorted(results):
        result = results[role]
        if result.is_complete():
            print("%s -> %s" % (role, result.path))
        else:
            print("%s -> %s  WARNING: capture INCOMPLETE (lost=%r error=%r)"
                  % (role, result.path, result.lost, result.error))
            ok = False
    return ok


def cmd_doctor(args):
    """Checks whether the development loop can actually run right now.

    Exit contract (Fix round 1, Finding 2): `doctor` exits 0 ONLY when the
    environment is fully ready to run the loop -- Docker available,
    discovery succeeding, both boards present, boards on matching builds,
    and no other process (e.g. a stale `screen` session) holding a board's
    tty. Every one of those is something a person must act on before the
    loop will work, so every one of them sets `ok = False` and therefore a
    nonzero exit code; a WARN that did not affect the exit code would be
    worse than no preflight check at all, since it would let `flash`/
    `session` be run against an environment doctor already knew was
    broken. Only genuinely informational lines (e.g. per-board detail once
    everything else already checked out) are exempt.
    """
    ok = True

    if shutil.which("docker-compose") is None:
        print("FAIL  docker-compose not found on PATH")
        ok = False
    else:
        # Finding F7 (final review): `docker` can be absent even when
        # `docker-compose` is on PATH (e.g. Compose v2 packaged without
        # the classic `docker` CLI binary). Unguarded, that raises
        # FileNotFoundError here -- doctor's whole contract is an exit
        # code, never a traceback, so this must be reported like any
        # other precondition failure, not crash past it.
        try:
            docker_running = subprocess.run(
                ["docker", "ps"], capture_output=True).returncode == 0
        except FileNotFoundError:
            print("FAIL  docker-compose is on PATH but the `docker` CLI "
                  "binary is not; cannot confirm the daemon is running")
            ok = False
        else:
            if docker_running:
                print("ok    Docker is available")
            else:
                print("FAIL  Docker daemon is not running")
                ok = False

    # Finding F7: same FileNotFoundError concern as `docker` above -- a
    # stripped-down image without `screen` installed must not crash this
    # check. Unlike the docker case, this only narrows a diagnostic (it
    # cannot itself confirm the loop is broken), so it does not affect ok.
    try:
        stale = subprocess.run(
            ["screen", "-ls"], capture_output=True, text=True).stdout
    except FileNotFoundError:
        stale = ""
        print("WARN  `screen` not found on PATH; cannot check for a stale "
              "session holding a board's tty")

    if "usbmodem" in stale:
        print("WARN  a screen session appears to hold a board's tty:")
        print(stale.strip())
        print("      release it with: screen -X -S <id> quit")
        ok = False

    try:
        boards = discover()
    except DiscoveryError as exc:
        print("FAIL  %s" % exc)
        return 1

    try:
        # Finding N2-b (reviewer catch): a role discover() couldn't
        # identify must be reported as simply not found -- never as
        # "busy" -- since a locked tty was never opened, so which (if
        # any) missing role it belongs to is genuinely unknown (see
        # describe_busy()). A busy tty is still worth surfacing, just as
        # its own factual, hedged fact, not attributed to a specific role.
        busy = getattr(boards, "busy", [])
        missing = [r for r in ("A", "B") if r not in boards]

        if not boards and not busy:
            print("FAIL  no boards answered whoami")
            print("      Most likely they're still enumerating -- wait a")
            print("      moment and retry. If it persists, check that the")
            print("      firmware is a DH_DEBUG build: the control channel")
            print("      is compiled out of release builds.")
            return 1

        for role in sorted(boards):
            b = boards[role]
            print("ok    board %s  tty=%s  serial=%s  build=%s"
                  % (role, b.tty, b.serial, b.build_id))

        if busy:
            print("BUSY  %s" % describe_busy(missing, busy))
            ok = False

        if boards:
            ids = {b.build_id for b in boards.values()}
            if len(ids) > 1:
                print("WARN  boards are running different builds: %s" % ", ".join(sorted(ids)))
                print("      mismatched boards produce confusing behavior; flash both")
                ok = False

            # Informational only (design constraint 1): this answers "are
            # the boards up to date with the source tree", which is a
            # DIFFERENT question from "do the two boards agree with each
            # other" above, and doctor previously answered only the latter
            # -- two boards that agree with each other but are both several
            # commits stale still reported ok/ok. During active development
            # the tree is dirty almost all the time (hence the "-dirty"
            # suffix in format_build_id()), so a mismatch here would fire
            # on nearly every run; making it affect `ok`/the exit code would
            # train a person to ignore doctor's output, which is strictly
            # worse than not checking at all. Stale firmware also does not
            # actually block the loop (flash fixes it), unlike every other
            # condition that sets ok=False in this function. Uses the
            # `note` prefix -- distinct from ok/WARN/FAIL/BUSY -- so a
            # reader can tell at a glance this line is not part of the
            # pass/fail verdict.
            try:
                source_id = buildmod.git_build_id()
            except buildmod.BuildError as exc:
                # git_build_id() raises BuildError if git itself fails
                # (Finding, build.py). A broken repo must not turn this
                # preflight check into a traceback -- doctor is often the
                # command someone runs when things are already broken.
                print("note  could not determine the source tree's build id: %s" % exc)
            else:
                if ids == {source_id}:
                    print("note  board build matches source tree (%s)" % source_id)
                else:
                    print("note  board build(s) [%s] do not match source tree build %s"
                          % (", ".join(sorted(ids)), source_id))
                    print("      flash to update: dhctl flash --board both")

        if missing:
            print("WARN  only board(s) %s found; the loop needs both A and B"
                  % (", ".join(sorted(boards)) or "none"))
            ok = False

        return 0 if ok else 1
    finally:
        _close_all(boards)


def cmd_build(args):
    try:
        build_id = buildmod.build(debug=not args.release)
    except buildmod.BuildError as exc:
        print("BUILD FAILED: %s" % exc, file=sys.stderr)
        return 1

    print("Built %s (build id %s)" % (buildmod.UF2_PATH, build_id))

    if args.release:
        print("NOTE: release build has no control channel. Flashing this")
        print("      means the next flash needs the config-mode hotkey once.")

    return 0


def cmd_boards(args):
    try:
        boards = discover()
    except DiscoveryError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    try:
        # See cmd_doctor's matching comment: a role discover() couldn't
        # identify must be reported as simply not found, never "busy" --
        # which (if any) missing role a locked tty belongs to is genuinely
        # unknown (Finding N2-b; see discover.describe_busy()). A busy
        # tty is still surfaced, just as its own fact, not tied to a role.
        busy = getattr(boards, "busy", [])
        missing = [r for r in ("A", "B") if r not in boards]

        if not boards and not busy:
            print("No boards found.")
            return 1

        for role in sorted(boards):
            b = boards[role]
            print("%s  tty=%s  serial=%s  version=%s  build=%s"
                  % (role, b.tty, b.serial, b.version, b.build_id))

        if busy:
            print("BUSY  %s" % describe_busy(missing, busy))

        return 0 if boards else 1
    finally:
        _close_all(boards)


def cmd_flash(args):
    # Finding F4 (final review): --skip-build used to call git_build_id()
    # fresh, which describes the CURRENT working tree, not necessarily the
    # tree that produced the already-built image on disk. Edit one file
    # after building and this diverges -- the board correctly comes back
    # reporting the OLD (matching) id, and flash_board() raises a false
    # "the flash did not take effect" against a flash that actually
    # worked, aborting before the second board. read_build_id() reads back
    # the id build() itself recorded next to the artifact, so this always
    # describes the image that was actually built, regardless of what the
    # tree looks like now.
    try:
        if args.skip_build:
            build_id = buildmod.read_build_id()
        else:
            build_id = buildmod.build(debug=True)
    except buildmod.BuildError as exc:
        print("BUILD FAILED: %s" % exc, file=sys.stderr)
        return 1

    try:
        boards = require(_roles(args.board))
    except DiscoveryError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    try:
        for role in _roles(args.board):
            print("Flashing board %s ..." % role)
            try:
                flashmod.flash_board(boards[role], build_id)
            except flashmod.FlashError as exc:
                print("FLASH FAILED: %s" % exc, file=sys.stderr)
                return 1
            print("Board %s now running build %s" % (role, boards[role].build_id))

        return 0
    finally:
        _close_all(boards)


def cmd_log(args):
    try:
        categories = logcap.parse_categories(args.cat)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    duration_error = _validate_duration(args.duration)
    if duration_error is not None:
        print(duration_error, file=sys.stderr)
        return 2

    try:
        boards = require(_roles(args.board))
    except DiscoveryError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    try:
        out = logcap.session_dir(args.name)
        selected = {r: boards[r] for r in _roles(args.board)}
        try:
            results = logcap.capture(selected, out, categories, args.duration,
                                      echo=args.echo)
        except (StreamEnded, OSError) as exc:
            # Finding N1: capture() can raise directly -- before any
            # CaptureResult even exists to report -- if a board's stream
            # dies during category setup or the brief pre-recording drain
            # window, not just during recording itself (which is already
            # caught inside logcap._pump and reported as a CaptureResult
            # with .error set). Left uncaught, that's a bare traceback to
            # the terminal; this tool's whole contract is a status code
            # and a readable message on every path, never a stack trace.
            print("LOG CAPTURE FAILED: %s" % exc, file=sys.stderr)
            return 1

        return 0 if _report_capture_results(results) else 1
    finally:
        _close_all(boards)


def cmd_cmd(args):
    try:
        boards = require([args.board])
    except DiscoveryError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    try:
        reply = boards[args.board].command(args.command, timeout=3.0)

        if reply is None:
            print("No reply within timeout", file=sys.stderr)
            return 1

        if not reply.ok:
            print("error: %s" % reply.error, file=sys.stderr)
            return 1

        for line in reply.lines:
            print(line)

        return 0
    finally:
        _close_all(boards)


def cmd_session(args):
    # Validate all CLI input -- categories AND duration -- before touching
    # any hardware, including before the flash that follows. Nonsense
    # input should never cost a person a flash cycle and a wait just to
    # fail afterward on something argument parsing already knew was wrong.
    try:
        categories = logcap.parse_categories(args.cat)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    duration_error = _validate_duration(args.duration)
    if duration_error is not None:
        print(duration_error, file=sys.stderr)
        return 2

    rc = cmd_flash(argparse.Namespace(board="both", skip_build=False))
    if rc != 0:
        return rc

    try:
        boards = require(["A", "B"])
    except DiscoveryError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    try:
        out = logcap.session_dir(args.name)

        # Finding F9 (final review): re-deriving the build id from git here
        # (as this used to) can silently disagree with what cmd_flash just
        # flashed, if the tree changed in the gap between the two calls --
        # read_build_id() reads back the id build() itself recorded for
        # THIS flash, so session.json always describes the firmware that
        # is actually running, not whatever the tree happens to look like
        # now.
        try:
            flashed_build_id = buildmod.read_build_id()
        except buildmod.BuildError as exc:
            print("BUILD FAILED: %s" % exc, file=sys.stderr)
            return 1

        meta = {
            "name": args.name,
            "git_sha": flashed_build_id,
            "categories": categories,
            "duration": args.duration,
            "boards": {r: {"serial": b.serial, "build_id": b.build_id}
                       for r, b in boards.items()},
        }
        with open(os.path.join(out, "session.json"), "w") as fh:
            json.dump(meta, fh, indent=2)

        # CRITICAL ORDERING: capture() does category setup and stale-buffer
        # drain internally, then calls on_ready, then starts recording. The
        # firmware's HID descriptor dump fires at USB mount time -- if
        # "READY" were printed before capture() is even called, a person
        # could plug in a device while log categories are still off and
        # lose that dump with no indication why. So the READY print is
        # handed to capture() as on_ready, never printed ahead of it.
        def on_ready():
            print("READY: perform the physical action now. Capturing for "
                  "%.0fs." % args.duration)

        try:
            results = logcap.capture(boards, out, categories, args.duration,
                                      on_ready=on_ready)
        except (StreamEnded, OSError) as exc:
            # Finding N1: see the matching catch in cmd_log -- capture()
            # can raise before recording even starts, and that must be
            # reported the same clean way an incomplete capture is,
            # never as a bare traceback.
            print("LOG CAPTURE FAILED: %s" % exc, file=sys.stderr)
            return 1

        return 0 if _report_capture_results(results) else 1
    finally:
        _close_all(boards)


def cmd_selftest(args):
    try:
        boards = require(["A", "B"])
    except DiscoveryError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    try:
        failures = 0

        for role in sorted(boards):
            board = boards[role]
            for command, expect_ok in [
                ("ping", True),
                ("whoami", True),
                ("devices", True),
                ("log status", True),
                ("definitely-not-a-command", False),
            ]:
                reply = board.command(command, timeout=3.0)
                if reply is None:
                    print("FAIL  %s: %r timed out" % (role, command))
                    failures += 1
                elif reply.ok != expect_ok:
                    print("FAIL  %s: %r returned ok=%s, expected ok=%s"
                          % (role, command, reply.ok, expect_ok))
                    failures += 1
                else:
                    print("ok    %s: %r" % (role, command))

        return 1 if failures else 0
    finally:
        _close_all(boards)


DISPATCH = {
    "doctor": cmd_doctor,
    "build": cmd_build,
    "boards": cmd_boards,
    "flash": cmd_flash,
    "log": cmd_log,
    "cmd": cmd_cmd,
    "session": cmd_session,
    "selftest": cmd_selftest,
}


def main(argv):
    args = build_parser().parse_args(argv)
    return DISPATCH[args.subcommand](args)
