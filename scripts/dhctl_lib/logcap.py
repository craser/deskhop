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


def session_dir(name):
    """Creates and returns a fresh timestamped directory under logs/."""
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    path = os.path.join(REPO_ROOT, "logs", "%s-%s" % (stamp, name))
    os.makedirs(path, exist_ok=True)
    return path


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


def _drain(board, settle):
    """Reads and discards whatever is already in flight.

    Runs once setup is complete but before recording starts, so replies to
    the "log ... on" commands -- and anything else already buffered from
    before this capture began -- do not leak into the start of the log
    file.
    """
    for _ in board.read_lines(settle):
        pass


class CaptureResult(object):
    """One board's capture outcome: where it was written, and whether the
    firmware's log ring overflowed while writing it.

    `lost` is the total number of bytes reported dropped via `LOST:`
    markers. Any nonzero value means the capture is incomplete -- a
    descriptor dump or other output may have been truncated -- and callers
    should treat the capture as untrustworthy until it's redone.
    """

    def __init__(self, path, lost=0):
        self.path = path
        self.lost = lost

    def __repr__(self):
        return "CaptureResult(path=%r, lost=%d)" % (self.path, self.lost)


def _pump(board, path, duration, echo, result):
    lost = 0
    with open(path, "w", buffering=1) as fh:
        for line in board.read_lines(duration):
            fh.write(line + "\n")
            if echo:
                print("[%s] %s" % (board.role, line))
            m = _LOST_RE.search(line)
            if m:
                lost += int(m.group(1))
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
        _drain(board, settle)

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
