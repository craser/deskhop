"""Serial transport to a single DeskHop board.

Ports are opened directly rather than through pyserial: line settings are
applied with `stty -f`, then the tty is an ordinary file. That is what screen
does, and it keeps dhctl free of any dependency outside the standard library.
"""

import os
import time

from .platform_mac import set_line_settings
from .replies import ReplyCollector


class Board:
    def __init__(self, tty, serial):
        self.tty = tty
        self.serial = serial
        self.role = None
        self.build_id = None
        self.version = None
        self.board_id = None
        self.last_logs = []
        self._fd = None
        self._buf = b""

    def open(self):
        # Idempotent: close any existing fd first. Without this, calling
        # open() on an already-open Board (e.g. a caller retrying after a
        # FlashError without checking whether the board was left open or
        # closed) leaks the old descriptor rather than replacing it.
        self.close()
        set_line_settings(self.tty, 115200)
        # O_NONBLOCK so a board that never speaks cannot hang the tool.
        self._fd = os.open(self.tty, os.O_RDWR | os.O_NONBLOCK | os.O_NOCTTY)

    def close(self):
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def send(self, cmd):
        os.write(self._fd, (cmd + "\n").encode("ascii"))

    def _next_line(self, deadline):
        """Returns the next complete line, or None once the deadline passes
        or the stream has ended.

        A board reboot mid-read is routine here: the `config` command
        deliberately reboots the board and callers read across that
        boundary. When that happens the fd goes invalid and os.read raises
        OSError (e.g. Errno 6 "Device not configured"), not just
        BlockingIOError. BlockingIOError is a subclass of OSError, so it
        must be caught first -- it means "no data right now, keep waiting
        until the deadline". Any other OSError means the stream has ended,
        so it is treated as a clean end-of-stream (None) rather than
        propagating a traceback.
        """
        while True:
            if b"\n" in self._buf:
                line, _, self._buf = self._buf.partition(b"\n")
                return line.decode("utf-8", "replace")

            if time.time() >= deadline:
                return None

            try:
                chunk = os.read(self._fd, 256)
            except BlockingIOError:
                chunk = b""
            except OSError:
                return None

            if chunk:
                self._buf += chunk
            else:
                time.sleep(0.01)

    def command(self, cmd, timeout=2.0):
        """Sends a command and returns its Reply, or None if no complete
        reply arrived within the timeout.

        None covers two distinct situations that look identical to a
        caller: a genuinely silent/wedged board, and a run of lines that
        never completed a reply frame. Either way, whatever was collected
        during the wait (log lines, and any orphaned block content) is
        preserved on self.last_logs so a caller debugging a hang has some
        evidence rather than nothing. Log lines arriving while we wait are
        always collected, never discarded.
        """
        self.send(cmd)
        collector = ReplyCollector()
        deadline = time.time() + timeout

        while True:
            line = self._next_line(deadline)
            if line is None:
                self.last_logs = collector.logs
                return None
            reply = collector.feed(line)
            if reply is not None:
                return reply

    def read_lines(self, timeout):
        """Yields every line seen within the timeout. Used by log capture."""
        deadline = time.time() + timeout
        while True:
            line = self._next_line(deadline)
            if line is None:
                return
            yield line

    def identify(self):
        """Populates role/version/build_id/board_id from whoami.

        board_id is the Pico's unique id and equals the USB serial that
        find_boards() reports, so it lets callers cross-check the ioreg
        serial-to-tty mapping against the firmware's own view and catch a
        moved cable. True on success.
        """
        reply = self.command("whoami")
        if reply is None or not reply.ok:
            return False

        fields = reply.as_dict()
        self.role = fields.get("role")
        self.version = fields.get("version")
        self.build_id = fields.get("build_id")
        self.board_id = fields.get("board_id")
        return self.role in ("A", "B")

    def __repr__(self):
        return "Board(role=%r, tty=%r, serial=%r)" % (self.role, self.tty, self.serial)
