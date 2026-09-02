"""Finds attached DeskHop boards and asks each one who it is."""

import subprocess

from .board import Board, BoardBusyError
from .platform_mac import find_boards


class DiscoveryError(Exception):
    pass


def discover(timeout=2.0):
    """Returns {'A': Board, 'B': Board} for boards that answered whoami.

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
    """
    found = {}

    for entry in find_boards():
        board = Board(entry["tty"], entry["serial"])
        try:
            board.open()
        except BoardBusyError as exc:
            # Unlike the ordinary hotplug race below, this board IS there
            # and IS a DeskHop -- it's just already open elsewhere. That's
            # worth its own clear error rather than being silently folded
            # into "board not found".
            board.close()
            for other in found.values():
                other.close()
            raise DiscoveryError(str(exc))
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

    return found


def require(roles, timeout=2.0):
    """Like discover(), but raises if any requested role is missing."""
    boards = discover(timeout=timeout)
    missing = [r for r in roles if r not in boards]

    if missing:
        msg = (
            "Board(s) %s did not respond. Found: %s. "
            "Most likely the board is still enumerating -- wait a moment "
            "and retry. If it persists, check that the running firmware "
            "is a DH_DEBUG build: the control channel this depends on is "
            "compiled out of release builds."
            % (", ".join(missing), sorted(boards) or "none"))
        for board in boards.values():
            board.close()
        raise DiscoveryError(msg)

    return boards
