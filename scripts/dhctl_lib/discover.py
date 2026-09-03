"""Finds attached DeskHop boards and asks each one who it is."""

import subprocess

from .board import Board, BoardBusyError
from .platform_mac import find_boards


class DiscoveryError(Exception):
    pass


class BoardMap(dict):
    """discover()'s return value: {'A': Board, 'B': Board} for boards that
    answered whoami, exactly like a plain dict everywhere it's read that
    way (indexing, `in`, `.values()`, `sorted(...)`, ...), plus one extra
    attribute: `.busy`, the tty paths of candidates that were physically
    present but already locked by another process (see BoardBusyError) and
    so could not even be opened to ask who they are.

    That distinction matters: a board behind a lock is not the same as a
    board that never answered, and callers that care (require(), doctor,
    boards) read `.busy` to tell the two apart. Everything else can keep
    treating the result as an ordinary dict, exactly as before this
    attribute existed -- including tests that mock discover() with a plain
    dict, which is why every reader of `.busy` in this codebase goes
    through `getattr(boards, "busy", [])` rather than assuming it exists.
    """

    def __init__(self, *args, busy=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.busy = list(busy or [])


def discover(timeout=2.0):
    """Returns a BoardMap of role -> Board for boards that answered whoami.

    Role always comes from the firmware, never from the path or the serial,
    so that a cable moved to a different port cannot cause dhctl to flash the
    wrong board.

    `timeout` bounds how long each board is given to answer `whoami` during
    identification (plumbed through to Board.identify()/Board.command()) --
    it is not a bound on discovery as a whole, which also includes the
    (fast, local) ioreg enumeration.

    Fd ownership: every Board returned in the result dict is left OPEN. The
    caller owns it and is responsible for calling close() when done. Boards
    that fail to open or fail to identify are always closed here before
    being dropped.

    A board that is already open in another process (BoardBusyError) is
    NOT treated as a discovery-ending failure (Finding N2): that board
    really is there, it's just unreachable right now, and a caller asking
    about some OTHER board must not have its request aborted by a board it
    never cared about. Its tty is recorded on the result's `.busy` list
    instead, and discovery continues with the remaining candidates.
    """
    found = {}
    busy = []

    for entry in find_boards():
        board = Board(entry["tty"], entry["serial"])
        try:
            board.open()
        except BoardBusyError:
            # Unlike the ordinary hotplug race below, this board IS there
            # and IS a DeskHop -- it's just already open elsewhere. Record
            # it and move on to the next candidate; only a caller that
            # actually needed THIS board (require()) gets to decide that's
            # fatal.
            board.close()
            busy.append(board.tty)
            continue
        except (OSError, subprocess.CalledProcessError):
            # A board can vanish between find_boards()'s ioreg enumeration
            # and the stty call that open() makes -- an ordinary hotplug
            # race. open() may fail via OSError (the os.open call) or via
            # subprocess.CalledProcessError (stty, which is NOT an OSError
            # subclass), so both must be caught here. close() is a no-op if
            # no fd was actually opened.
            board.close()
            continue

        if board.identify(timeout=timeout):
            if board.role in found:
                msg = (
                    "Two boards both report role %s: %s and %s. "
                    "Check the UART link between the boards."
                    % (board.role, found[board.role].tty, board.tty))
                board.close()
                for other in found.values():
                    other.close()
                raise DiscoveryError(msg)
            found[board.role] = board
        else:
            board.close()

    return BoardMap(found, busy=busy)


def describe_busy(missing_roles, busy_ttys):
    """Returns a factual, hedged note about busy ttys for a DiscoveryError
    message, or "" if `busy_ttys` is empty.

    Finding N2-b (reviewer catch): a previous version of this tool paired
    each missing role with a busy tty purely by list position -- e.g. the
    first missing role got the first busy tty, whichever those happened to
    be. That produced confidently WRONG statements the instant more than
    one thing was wrong at once: a board that was simply unplugged got
    reported as "busy", wearing some other, unrelated board's tty as if it
    were its own.

    The reason that pairing can never be made correct rather than just
    "less wrong": a busy tty is, by definition, one Board.open() could not
    open -- so it was never asked whoami, so its role is genuinely unknown
    from anything discover() has to work with. There is no version of
    "pair them up more carefully" that fixes this; the honest answer is to
    stop guessing. (An exception: if a caller ever has an independently
    established serial-to-role mapping -- e.g. from a board it identified
    earlier in this same process -- attributing a busy tty by matching
    that Board's known serial would be a real correlation, not a guess.
    Nothing in this codebase has such a mapping today, since a busy tty is
    never opened and so its serial is never confirmed to be the one a
    caller might already know about; this function does not attempt it,
    and if that ever changes, it should happen at the call site, visibly,
    not by silently resuming positional pairing here.)

    So: this only ever states the two things that ARE known -- how many
    ttys are locked and which paths they're at -- plus an honestly hedged
    "might be one of the boards this caller is asking about", never a
    specific claim about which missing role (if any) a given tty belongs
    to.
    """
    if not busy_ttys:
        return ""
    base = ("%d tty(s) are in use by another dhctl process: %s."
             % (len(busy_ttys), ", ".join(sorted(busy_ttys))))
    if not missing_roles:
        # Nothing this caller asked about is actually missing -- a busy
        # tty here is unrelated to any role being reported on, so there is
        # nothing to hedge about; state the fact and stop there.
        return base
    return (
        base +
        " One of them may be board(s) %s -- a locked tty cannot be asked "
        "whoami, so which one (if any) cannot be confirmed without "
        "opening it." % ", ".join(missing_roles))


def require(roles, timeout=2.0):
    """Like discover(), but raises if any REQUESTED role is missing.

    A role that discover() could not identify is reported as simply not
    responding -- never as "busy", even if some tty happens to be locked
    by another process, since which (if any) requested role that locked
    tty belongs to cannot be known (see describe_busy()). When one or more
    ttys ARE locked, that fact is added as a separate, honestly hedged
    note, not folded into a false certainty about any one role.

    Critically, a board busy for some OTHER, unrequested role must never
    fail this call: only roles actually named in `roles` are even
    considered.

    Only the requested roles are returned, and every other board discover()
    happened to identify along the way is closed immediately rather than
    handed back (Finding N2): discover() always looks at every board on the
    bus, but a caller that asked for one role has no business holding a
    lock on another for as long as it takes to finish whatever it's doing
    with the one it actually wants.
    """
    boards = discover(timeout=timeout)
    missing = [r for r in roles if r not in boards]

    if missing:
        parts = [
            "board(s) %s did not respond. Found: %s. "
            "Most likely the board is still enumerating -- wait a moment "
            "and retry. If it persists, check that the running firmware "
            "is a DH_DEBUG build: the control channel this depends on is "
            "compiled out of release builds."
            % (", ".join(missing), sorted(boards) or "none")
        ]

        note = describe_busy(missing, getattr(boards, "busy", []))
        if note:
            parts.append(note)

        for board in boards.values():
            board.close()
        raise DiscoveryError(" ".join(parts))

    result = {r: boards[r] for r in roles}
    for r, b in boards.items():
        if r not in roles:
            b.close()
    return result
