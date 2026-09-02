"""Finds attached DeskHop boards and asks each one who it is."""

from .board import Board
from .platform_mac import find_boards


class DiscoveryError(Exception):
    pass


def discover(timeout=2.0):
    """Returns {'A': Board, 'B': Board} for boards that answered whoami.

    Role always comes from the firmware, never from the path or the serial,
    so that a cable moved to a different port cannot cause dhctl to flash the
    wrong board.
    """
    found = {}

    for entry in find_boards():
        board = Board(entry["tty"], entry["serial"])
        try:
            board.open()
        except OSError:
            continue

        if board.identify():
            if board.role in found:
                raise DiscoveryError(
                    "Two boards both report role %s: %s and %s. "
                    "Check the UART link between the boards."
                    % (board.role, found[board.role].tty, board.tty))
            found[board.role] = board
        else:
            board.close()

    return found


def require(roles, timeout=2.0):
    """Like discover(), but raises if any requested role is missing."""
    boards = discover(timeout=timeout)
    missing = [r for r in roles if r not in boards]

    if missing:
        raise DiscoveryError(
            "Board(s) %s did not respond. Found: %s. "
            "Is the firmware a DH_DEBUG build? The control channel is "
            "compiled out of release builds."
            % (", ".join(missing), sorted(boards) or "none"))

    return boards
