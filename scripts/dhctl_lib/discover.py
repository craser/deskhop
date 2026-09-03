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


def attribute_busy(missing_roles, busy_ttys):
    """Pairs each role in `missing_roles` with a busy tty if one is left to
    attribute it to, consuming `busy_ttys` in order.

    A busy tty cannot be asked whoami (that's the whole problem), so its
    role can never be known for certain. In this tool's fixed two-board
    topology, though, that certainty isn't needed: `missing_roles` is
    already exactly "the roles discover() did NOT identify", so any busy
    tty on the bus can only belong to one of them. Pairing them off in a
    stable order is enough to turn "board B didn't respond" into "board B
    is busy" whenever there's a busy candidate to justify saying so, without
    ever claiming more certainty than that.

    Returns a list of (role, tty_or_None) for every role in
    `missing_roles`, in the same order; `tty_or_None` is None once
    `busy_ttys` runs out, meaning that role is genuinely unaccounted for
    (absent, still enumerating, etc.) rather than known to be busy.
    """
    busy = list(busy_ttys)
    out = []
    for role in missing_roles:
        out.append((role, busy.pop(0) if busy else None))
    return out


def require(roles, timeout=2.0):
    """Like discover(), but raises if any REQUESTED role is missing.

    A role missing because its board is busy (locked by another dhctl
    process) is reported as such, distinctly from one that never answered
    at all -- see attribute_busy(). Critically, a board busy for some
    OTHER, unrequested role must never fail this call: only roles actually
    named in `roles` are even considered.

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
        busy = getattr(boards, "busy", [])
        attributed = attribute_busy(missing, busy)

        parts = []
        still_absent = []
        for role, tty in attributed:
            if tty is not None:
                parts.append(
                    "board %s is in use by another dhctl process (tty %s)"
                    % (role, tty))
            else:
                still_absent.append(role)

        if still_absent:
            parts.append(
                "board(s) %s did not respond. Found: %s. "
                "Most likely the board is still enumerating -- wait a "
                "moment and retry. If it persists, check that the running "
                "firmware is a DH_DEBUG build: the control channel this "
                "depends on is compiled out of release builds."
                % (", ".join(still_absent), sorted(boards) or "none"))

        for board in boards.values():
            board.close()
        raise DiscoveryError("; ".join(parts))

    result = {r: boards[r] for r in roles}
    for r, b in boards.items():
        if r not in roles:
            b.close()
    return result
