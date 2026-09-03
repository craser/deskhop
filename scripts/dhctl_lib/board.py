"""Serial transport to a single DeskHop board.

Ports are opened directly rather than through pyserial: line settings are
applied with `stty -f`, then the tty is an ordinary file. That is what screen
does, and it keeps dhctl free of any dependency outside the standard library.
"""

import fcntl
import os
import time

from .platform_mac import set_line_settings
from .replies import ReplyCollector


class StreamEnded(Exception):
    """Raised by read_lines() when the underlying stream ends BEFORE the
    requested timeout actually elapses -- e.g. the board reset, was
    unplugged, or otherwise went silent mid-capture.

    _next_line() returns None for two situations that look identical from
    its own return value alone: the deadline was genuinely reached, or the
    read failed (OSError). read_lines() tells them apart (see its
    docstring) and raises this only for the second case, so a caller like
    logcap._pump can never mistake a capture cut short by a vanishing
    board for one that simply finished on schedule.
    """


class BoardBusyError(OSError):
    """Raised by Board.open() when another process already holds this
    tty's advisory lock (see Board.open()). Subclasses OSError so existing
    "board vanished/unreachable" handling (e.g. discover()'s hotplug-race
    catch) still applies if a caller doesn't specifically care about the
    distinction; discover() DOES care -- it catches this first to raise a
    clear DiscoveryError instead of silently treating a busy board as one
    that simply isn't there.
    """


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

        # An OS-level advisory lock, exclusive to this fd: two readers on
        # one tty steal each other's bytes and the corruption looks
        # exactly like a firmware bug (see logcap.py's lesson 3). This is
        # what actually enforces "refuse a second capture against a board
        # already in use" across separate dhctl invocations --
        # _check_no_shared_tty in logcap.py only catches two Board objects
        # sharing a tty WITHIN one process, which discover()'s per-role
        # keying makes unreachable in practice.
        #
        # flock is tied to the open file description, not to a file on
        # disk, so it can never be left stale: the kernel releases it the
        # instant this fd is closed, including on a crash or kill -9, with
        # nothing for a human to clean up.
        try:
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self._fd)
            self._fd = None
            raise BoardBusyError(
                "%s is already open by another process (another dhctl "
                "invocation, most likely). Two readers on one tty steal "
                "each other's bytes; refusing to open a second one."
                % self.tty)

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

    def read_lines(self, timeout, phase="capture"):
        """Yields every line seen within the timeout. Used by log capture.

        _next_line() returns None both when the deadline is genuinely
        reached (a normal, complete end to the read window) and when the
        stream itself died (OSError, e.g. the board reset or was
        unplugged) -- see its docstring. Those must NOT be treated the
        same way here: silently ending the generator either way would let
        a board that vanished two seconds into a 60-second capture report
        as a complete, honest recording of 58 seconds of silence, with no
        indication anything went wrong (Finding F2). So when _next_line
        returns None, the deadline is checked again: if it has genuinely
        passed, this ends cleanly like any other exhausted generator; if
        it has NOT, None can only have come from the OSError branch, and
        StreamEnded is raised instead. `_pump` (in logcap.py) already must
        handle an exception raised out of this generator -- that plumbing
        is what turns this into a properly-reported incomplete capture.

        `phase` names, for the StreamEnded message only, which window this
        call is timing -- the actual recording ("capture", the default) or
        logcap's pre-recording settle/drain ("drain"). This method has no
        opinion on which one it's being used for; it only exists so a
        board that dies during the ~0.3s drain isn't reported as having
        died during "the capture window" when recording never even started
        (Finding N1).
        """
        deadline = time.time() + timeout
        while True:
            line = self._next_line(deadline)
            if line is None:
                if time.time() < deadline:
                    raise StreamEnded(
                        "board stream ended before the %.1fs %s window "
                        "elapsed (board reset or unplugged?)"
                        % (timeout, phase))
                return
            yield line

    def identify(self, timeout=2.0):
        """Populates role/version/build_id/board_id from whoami.

        board_id is the Pico's unique id and equals the USB serial that
        find_boards() reports, so it lets callers cross-check the ioreg
        serial-to-tty mapping against the firmware's own view and catch a
        moved cable. True on success.

        `timeout` is passed straight through to command() -- it's what
        discover()/require() actually plumb their own `timeout` argument
        into (Finding F8: those used to accept a timeout that went
        nowhere, with the real bound silently fixed at command()'s own
        2.0s default).
        """
        reply = self.command("whoami", timeout=timeout)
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
