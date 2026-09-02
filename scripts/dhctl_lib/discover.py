"""Finds attached DeskHop boards and asks each one who it is."""

import subprocess

from .board import Board
from .platform_mac import find_boards


class DiscoveryError(Exception):
    pass


def discover(timeout=2.0):
    """Returns {'A': Board, 'B': Board} for boards that answered whoami.

    Role always comes from the firmware, never from the path or the serial,
    so that a cable moved to a different port cannot cause dhctl to flash the
    wrong board.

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
        except (OSError, subprocess.CalledProcessError):
            # A board can vanish between find_boards()'s ioreg enumeration
            # and the stty call that open() makes -- an ordinary hotplug
            # race. open() may fail via OSError (the os.open call) or via
            # subprocess.CalledProcessError (stty, which is NOT an OSError
            # subclass), so both must be caught here. close() is a no-op if
            # no fd was actually opened.
            board.close()
            continue

        if board.identify():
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
            "Is the firmware a DH_DEBUG build? The control channel is "
            "compiled out of release builds."
            % (", ".join(missing), sorted(boards) or "none"))
        for board in boards.values():
            board.close()
        raise DiscoveryError(msg)

    return boards
