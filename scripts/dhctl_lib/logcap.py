"""Captures board log output to files.

Deliberately writes files rather than streaming to a terminal: the whole
point of this loop is that logs can be read after the fact instead of
watched live -- a human plugs a device in while the tool records, then the
log gets analysed afterwards.

Three operational lessons are baked into `capture()`, each learned from a
real capture that produced a misleading result:

  - The firmware's log category mask PERSISTS across connections. A stale
    mask from a previous capture must never bleed into the next one, so
    every category is explicitly turned off before the requested ones are
    turned on (see `set_categories`).
  - The HID report descriptor dump fires at USB *mount* time. All category
    setup, and a drain of anything already buffered, must complete before a
    caller invites a human to touch hardware -- otherwise the single most
    useful diagnostic can be missed with no indication why.
  - Two readers must never share one tty; they steal bytes from each other
    and the corruption looks exactly like a firmware bug.

A fourth lesson -- the firmware's `LOST: <n> bytes` marker means the ring
overflowed and the capture is incomplete -- is handled by counting those
lines rather than letting them hide in a multi-thousand-line file.
"""

import datetime
import os
import re
import threading

from .board import StreamEnded
from .build import REPO_ROOT

# Categories the firmware understands. "all" is itself a firmware keyword
# (`log all on|off`) accepted verbatim by the board -- it is not expanded
# into the other names here.
VALID_CATEGORIES = [
    "usb", "desc", "parse", "hidin", "hidout", "state", "uart", "all",
]

_LOST_RE = re.compile(r"LOST: (\d+) bytes")


def parse_categories(text):
    """Parses a comma-separated category list from CLI input.

    Rejects an unknown category with a ValueError naming the valid ones --
    a typo like "hidn" must fail loudly rather than silently capturing
    nothing.
    """
    if not text.strip():
        return []

    cats = [c.strip() for c in text.split(",") if c.strip()]

    for c in cats:
        if c not in VALID_CATEGORIES:
            raise ValueError(
                "Unknown log category %r. Valid: %s"
                % (c, ", ".join(VALID_CATEGORIES)))

    return cats


def _sanitize_session_name(name):
    """Rejects a session name that could escape logs/ or produce a
    confusing path -- e.g. "../../escaped" or an embedded "/". `name` is
    developer-supplied, not hostile input, but it's one check and there's
    no reason to allow it silently."""
    if not name or os.path.basename(name) != name:
        raise ValueError(
            "Invalid session name %r: must be a plain name with no path "
            "separators (and not empty)." % (name,))
    return name


def session_dir(name):
    """Creates and returns a fresh, uniquely-named directory under logs/.

    Never silently reuses an existing directory. Two sessions started with
    the same `name` in immediate succession -- plausible in a scripted
    bring-up loop, which is exactly how this tool gets used -- get
    genuinely distinct directories rather than sharing one, which would let
    the second run's files silently overwrite or interleave with the
    first's. The timestamp carries microsecond precision as the first line
    of defence; a numeric suffix is added on top of that in the (still
    possible) case two calls land in the same microsecond.
    """
    name = _sanitize_session_name(name)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    base = os.path.join(REPO_ROOT, "logs", "%s-%s" % (stamp, name))

    path = base
    suffix = 1
    while True:
        try:
            os.makedirs(path)
            return path
        except FileExistsError:
            suffix += 1
            path = "%s-%d" % (base, suffix)


def set_categories(board, categories):
    """Resets the board's log mask, then turns on exactly `categories`.

    The mask is never assumed. It is explicitly reset to all-off first --
    regardless of what a previous capture (or a previous run of this very
    function) left enabled -- and only then are the requested categories
    turned on. This is the single most important behaviour in this module:
    skipping the reset is what produced a capture that looked like a
    firmware bug but was really contamination from an earlier run.
    """
    board.command("log all off", timeout=2.0)

    for cat in categories:
        board.command("log %s on" % cat, timeout=2.0)


def _check_no_shared_tty(boards):
    """Raises ValueError if two boards share one tty.

    Two readers on the same tty steal bytes from each other and produce a
    log that looks like a firmware defect. Two boards on different ttys is
    the normal case and is fine.
    """
    seen = {}
    for role, board in boards.items():
        if board.tty in seen:
            raise ValueError(
                "Boards %r and %r both use tty %r. Two readers on the same "
                "tty corrupt each other's output; refusing to capture."
                % (seen[board.tty], role, board.tty))
        seen[board.tty] = role


def _drain(role, board, settle):
    """Reads and discards whatever is already in flight.

    Runs once setup is complete but before recording starts, so replies to
    the "log ... on" commands -- and anything else already buffered from
    before this capture began -- do not leak into the start of the log
    file.

    A board whose stream dies during this brief (~0.3s) window before
    recording has even begun raises StreamEnded same as one that dies
    during the recording proper (see Board.read_lines()) -- but unlike
    that case, nothing here catches it into a CaptureResult, since the
    per-board results dict doesn't exist yet at this point in capture()
    (Finding N1). It propagates out of capture() instead; commands.py's
    cmd_log/cmd_session are what turn it into a clean, non-traceback
    failure. `role` is folded into the re-raised message only so that
    failure can still name which board died, since read_lines() itself
    has no notion of which board it's reading.
    """
    try:
        for _ in board.read_lines(settle, phase="drain"):
            pass
    except StreamEnded as exc:
        raise StreamEnded("board %s: %s" % (role, exc)) from exc


class CaptureResult(object):
    """One board's capture outcome: where it was written, whether the
    firmware's log ring overflowed while writing it, and whether the
    capture itself failed partway through.

    `lost` is the total number of bytes reported dropped via `LOST:`
    markers. Any nonzero value means the capture is incomplete -- a
    descriptor dump or other output may have been truncated -- and callers
    should treat the capture as untrustworthy until it's redone.

    `error` is None on a clean run. If the recording thread raised --
    e.g. the board vanished mid-capture, or the log file couldn't be
    written -- `error` holds that exception and `lost` is set to None
    (unknown, not zero) rather than whatever partial count had
    accumulated before the failure.

    DO NOT check `.lost` alone to decide whether a capture is trustworthy.
    `None` is falsy exactly like `0`, so `if result.lost:` reads a dead
    stream (lost=None) the same as a clean one (lost=0) -- the one
    combination a caller must never confuse. Call `is_complete()` instead;
    it is the one supported way to ask "can I trust this capture", and it
    is False for anything other than error=None and lost==0.
    """

    def __init__(self, path, lost=0, error=None):
        self.path = path
        self.lost = lost
        self.error = error

    def is_complete(self):
        """True only if nothing went wrong and nothing was dropped.

        This is deliberately the one check a caller needs: `error is None`
        (the recording thread ran to completion) AND `lost == 0` (the
        firmware's log ring never overflowed). Anything else -- an
        exception, an unknown lost count, or a nonzero lost count -- is
        untrustworthy and this returns False.
        """
        return self.error is None and self.lost == 0

    def __repr__(self):
        return "CaptureResult(path=%r, lost=%r, error=%r)" % (
            self.path, self.lost, self.error)


def _pump(board, path, duration, echo, result):
    lost = 0
    try:
        with open(path, "w", buffering=1) as fh:
            for line in board.read_lines(duration):
                fh.write(line + "\n")
                if echo:
                    print("[%s] %s" % (board.role, line))
                m = _LOST_RE.search(line)
                if m:
                    lost += int(m.group(1))
    except Exception as exc:
        # Whatever killed this thread must not vanish. Left uncaught, the
        # daemon thread dies, t.join() returns as if nothing happened, and
        # the caller gets a CaptureResult that still reads as a clean,
        # complete capture -- exactly the misleading-result failure class
        # the four lessons in this module exist to prevent, just with zero
        # evidence left behind instead of some.
        result.error = exc
        result.lost = None
        return

    result.lost = lost


def capture(boards, out_dir, categories, duration, echo=False, on_ready=None,
            settle=0.3):
    """Captures from every board concurrently.

    `boards` is a dict of role -> Board. Returns a dict of role ->
    CaptureResult (path plus lost-byte count).

    Setup completes in full, for every board, before any recording starts:

      1. every board's log mask is explicitly reset and then set to exactly
         `categories` (see `set_categories`) -- never inherited from
         whatever a prior connection left enabled.
      2. anything already sitting unread is drained and discarded, so stale
         bytes cannot leak into the new file.

    Only once *every* board has finished both steps does `on_ready` fire
    (if given), and only then does recording begin. This ordering is what
    lets a caller reliably do "set up -> announce ready -> record": the
    HID report descriptor dump fires at USB mount time, so a human must
    never be invited to plug in a device until every category is already
    enabled and the stale buffer is already drained -- otherwise the dump
    can be missed with no indication why.

    Raises ValueError up front, before touching any board, if two boards
    share one tty.
    """
    _check_no_shared_tty(boards)

    for role, board in sorted(boards.items()):
        set_categories(board, categories)

    for role, board in sorted(boards.items()):
        _drain(role, board, settle)

    if on_ready is not None:
        on_ready()

    results = {}
    threads = []

    for role, board in sorted(boards.items()):
        path = os.path.join(out_dir, "board-%s.log" % role.lower())
        result = CaptureResult(path)
        results[role] = result

        t = threading.Thread(
            target=_pump, args=(board, path, duration, echo, result))
        t.daemon = True
        t.start()
        threads.append(t)

    for t in threads:
        t.join()

    return results
