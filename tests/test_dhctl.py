import argparse
import os
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from dhctl_lib.replies import Reply, ReplyCollector


class TestReplyCollector(unittest.TestCase):
    def test_single_ok_line(self):
        c = ReplyCollector()
        r = c.feed("<ok pong>")
        self.assertIsNotNone(r)
        self.assertTrue(r.ok)
        self.assertIsNone(r.error)
        self.assertEqual(r.lines, ["pong"])

    def test_error_line(self):
        c = ReplyCollector()
        r = c.feed("<err unknown command bogus>")
        self.assertIsNotNone(r)
        self.assertFalse(r.ok)
        self.assertEqual(r.error, "unknown command bogus")

    def test_block_reply(self):
        c = ReplyCollector()
        self.assertIsNone(c.feed("<begin whoami>"))
        self.assertIsNone(c.feed("role=A"))
        self.assertIsNone(c.feed("build_id=abc123"))
        r = c.feed("<end whoami>")
        self.assertIsNotNone(r)
        self.assertTrue(r.ok)
        self.assertEqual(r.block, "whoami")
        self.assertEqual(r.lines, ["role=A", "build_id=abc123"])

    def test_log_lines_are_kept_not_swallowed(self):
        c = ReplyCollector()
        self.assertIsNone(c.feed("[1234] USB: Device mounted addr=6"))
        r = c.feed("<ok pong>")
        self.assertIsNotNone(r)
        self.assertEqual(c.logs, ["[1234] USB: Device mounted addr=6"])

    def test_log_lines_interleaved_inside_block(self):
        """Logs keep flowing while a block reply is being assembled."""
        c = ReplyCollector()
        c.feed("<begin whoami>")
        c.feed("role=B")
        c.feed("[9] STATE: Output switched to A")
        r = c.feed("<end whoami>")
        self.assertEqual(r.lines, ["role=B"])
        self.assertEqual(c.logs, ["[9] STATE: Output switched to A"])

    def test_as_dict(self):
        c = ReplyCollector()
        c.feed("<begin whoami>")
        c.feed("role=A")
        c.feed("version=170")
        r = c.feed("<end whoami>")
        self.assertEqual(r.as_dict(), {"role": "A", "version": "170"})

    def test_help_with_angle_brackets_in_body(self):
        """Body lines containing angle brackets must not be mistaken for framing."""
        c = ReplyCollector()
        c.feed("<begin help>")
        c.feed("log      log <cat|all> <on|off> | log status")
        c.feed("parsed   parsed <addr> <instance>: dump parsed descriptor")
        r = c.feed("<end help>")
        self.assertIsNotNone(r)
        self.assertTrue(r.ok)
        self.assertEqual(r.block, "help")
        self.assertEqual(
            r.lines,
            [
                "log      log <cat|all> <on|off> | log status",
                "parsed   parsed <addr> <instance>: dump parsed descriptor",
            ],
        )

    def test_ok_frame_must_end_with_angle_bracket(self):
        """<ok> frame must end exactly at the closing bracket, not continue."""
        c = ReplyCollector()
        # Line starting with <ok but continuing past > should be treated as log, not reply
        r = c.feed("<ok pong> and then some trailing text")
        self.assertIsNone(r)
        self.assertEqual(c.logs, ["<ok pong> and then some trailing text"])

    def test_begin_frame_must_end_with_angle_bracket(self):
        """<begin> frame must end exactly at the closing bracket, not continue."""
        c = ReplyCollector()
        # Line starting with <begin but continuing past > should be treated as log, not frame
        r = c.feed("<begin whoami> extra text")
        self.assertIsNone(r)
        self.assertEqual(c.logs, ["<begin whoami> extra text"])

    def test_reset_clears_block_state(self):
        """reset() should clear block state but preserve logs."""
        c = ReplyCollector()
        c.feed("[1] some log")
        c.feed("<begin whoami>")
        c.feed("role=A")
        c.reset()
        # Logs preserved, block state cleared
        self.assertEqual(c.logs, ["[1] some log"])
        # Feeding a plain line after reset should go to logs, not a dead buffer
        r = c.feed("plain text line")
        self.assertIsNone(r)
        self.assertEqual(c.logs, ["[1] some log", "plain text line"])

    def test_ok_abandons_unterminated_block(self):
        """An <ok> reply while block is open should save orphaned lines and close block."""
        c = ReplyCollector()
        c.feed("<begin whoami>")
        c.feed("role=B")
        c.feed("version=123")
        # Single-line reply while block is still open
        r = c.feed("<ok pong>")
        self.assertIsNotNone(r)
        self.assertTrue(r.ok)
        self.assertEqual(r.lines, ["pong"])
        # Orphaned block lines should be in logs
        self.assertEqual(c.logs, ["role=B", "version=123"])
        # Block state should be cleared
        c.feed("plain text after reply")
        self.assertEqual(c.logs, ["role=B", "version=123", "plain text after reply"])

    def test_err_abandons_unterminated_block(self):
        """An <err> reply while block is open should save orphaned lines and close block."""
        c = ReplyCollector()
        c.feed("<begin whoami>")
        c.feed("role=B")
        c.feed("[12] log line")
        # Single-line error reply while block is still open
        r = c.feed("<err something failed>")
        self.assertIsNotNone(r)
        self.assertFalse(r.ok)
        self.assertEqual(r.error, "something failed")
        # Orphaned block lines and logs should all be in logs (log line added first, then orphaned block content)
        self.assertEqual(c.logs, ["[12] log line", "role=B"])
        # Block state should be cleared
        c.feed("plain text after error")
        self.assertEqual(c.logs, ["[12] log line", "role=B", "plain text after error"])


from dhctl_lib.platform_mac import parse_ioreg

# Trimmed from real `ioreg -l -w 0` output on the development Mac with both
# boards attached. Indentation and the '| ' gutter are reproduced exactly,
# because the parser depends on tree depth.
IOREG_FIXTURE = '''
  | |   | +-o DeskHop Switch@01100000  <class IOUSBHostDevice, id 0x1104e44f7, registered, matched, active, busy 0 (269 ms), retain 40>
  | |   | |   "USB Serial Number" = "E6636825933CA036"
  | |   | |   "idVendor" = 11914
  | |   | |   "idProduct" = 4220
  | |   | |   +-o IOSerialBSDClient  <class IOSerialBSDClient, id 0x1104e4501, registered, matched, active, busy 0, retain 6>
  | |   | |   |   "IOCalloutDevice" = "/dev/cu.usbmodem1104"
  | |   | +-o DeskHop Switch@03100000  <class IOUSBHostDevice, id 0x1104e44b7, registered, matched, active, busy 0 (274 ms), retain 40>
  | |   | |   "USB Serial Number" = "E6636825933D5032"
  | |   | |   "idVendor" = 11914
  | |   | |   "idProduct" = 4220
  | |   | |   +-o IOSerialBSDClient  <class IOSerialBSDClient, id 0x1104e44c1, registered, matched, active, busy 0, retain 6>
  | |   | |   |   "IOCalloutDevice" = "/dev/cu.usbmodem3104"
  | |   +-o USB2 Hub@02100000  <class IOUSBHostDevice, id 0x1104e4400, registered, matched, active, busy 0, retain 40>
  | |   |   "USB Serial Number" = "7423J07"
  | |   |   +-o IOSerialBSDClient  <class IOSerialBSDClient, id 0x1104e4402, registered, matched, active, busy 0, retain 6>
  | |   |   |   "IOCalloutDevice" = "/dev/cu.NOT-A-DESKHOP"
'''


class TestParseIoreg(unittest.TestCase):
    def test_finds_both_boards(self):
        boards = parse_ioreg(IOREG_FIXTURE)
        self.assertEqual(len(boards), 2)

    def test_pairs_serial_with_tty(self):
        boards = {b["serial"]: b["tty"] for b in parse_ioreg(IOREG_FIXTURE)}
        self.assertEqual(boards["E6636825933CA036"], "/dev/cu.usbmodem1104")
        self.assertEqual(boards["E6636825933D5032"], "/dev/cu.usbmodem3104")

    def test_ignores_non_deskhop_serial_devices(self):
        ttys = [b["tty"] for b in parse_ioreg(IOREG_FIXTURE)]
        self.assertNotIn("/dev/cu.NOT-A-DESKHOP", ttys)

    def test_empty_input(self):
        self.assertEqual(parse_ioreg(""), [])

    def test_board_without_tty_is_skipped(self):
        """A board in config mode may enumerate before its CDC appears."""
        text = (
            '  | +-o DeskHop Switch@01100000  <class IOUSBHostDevice, id 0x1, '
            'registered, matched, active, busy 0, retain 40>\n'
            '  | |   "USB Serial Number" = "AAAA"\n'
        )
        self.assertEqual(parse_ioreg(text), [])

    def test_trailing_board_is_captured(self):
        """A DeskHop node as the last device in output must be captured by post-loop flush."""
        # This fixture ends with a DeskHop device, testing the post-loop flush that
        # captures trailing devices. Deletion of that flush would cause this test to fail.
        text = (
            '  | +-o USB2 Hub@02100000  <class IOUSBHostDevice, id 0x1, '
            'registered, matched, active, busy 0, retain 40>\n'
            '  | |   "USB Serial Number" = "HUB001"\n'
            '  | |   "IOCalloutDevice" = "/dev/cu.NOT-BOARD"\n'
            '  | +-o DeskHop Switch@03100000  <class IOUSBHostDevice, id 0x1, '
            'registered, matched, active, busy 0, retain 40>\n'
            '  | |   "USB Serial Number" = "TRAILING123"\n'
            '  | |   "idVendor" = 11914\n'
            '  | |   "idProduct" = 4220\n'
            '  | |   +-o IOSerialBSDClient  <class IOSerialBSDClient, id 0x1, '
            'registered, matched, active, busy 0, retain 6>\n'
            '  | |   |   "IOCalloutDevice" = "/dev/cu.usbmodem9999"\n'
        )
        boards = parse_ioreg(text)
        self.assertEqual(len(boards), 1)
        self.assertEqual(boards[0]["serial"], "TRAILING123")
        self.assertEqual(boards[0]["tty"], "/dev/cu.usbmodem9999")

    def test_rejects_mismatched_vid_pid(self):
        """A device with DeskHop in the name but wrong VID/PID is rejected."""
        text = (
            '  | +-o DeskHop Switch@01100000  <class IOUSBHostDevice, id 0x1, '
            'registered, matched, active, busy 0, retain 40>\n'
            '  | |   "USB Serial Number" = "FAKE001"\n'
            '  | |   "idVendor" = 9999\n'
            '  | |   "idProduct" = 9999\n'
            '  | |   +-o IOSerialBSDClient  <class IOSerialBSDClient, id 0x1, '
            'registered, matched, active, busy 0, retain 6>\n'
            '  | |   |   "IOCalloutDevice" = "/dev/cu.usbmodem5555"\n'
        )
        boards = parse_ioreg(text)
        self.assertEqual(boards, [])

    def test_accepts_config_mode_vid_pid(self):
        """A device with DeskHop name and config mode VID/PID is accepted."""
        text = (
            '  | +-o DeskHop Switch@01100000  <class IOUSBHostDevice, id 0x1, '
            'registered, matched, active, busy 0, retain 40>\n'
            '  | |   "USB Serial Number" = "CONFIG123"\n'
            '  | |   "idVendor" = 4617\n'
            '  | |   "idProduct" = 49152\n'
            '  | |   +-o IOSerialBSDClient  <class IOSerialBSDClient, id 0x1, '
            'registered, matched, active, busy 0, retain 6>\n'
            '  | |   |   "IOCalloutDevice" = "/dev/cu.usbmodem6666"\n'
        )
        boards = parse_ioreg(text)
        self.assertEqual(len(boards), 1)
        self.assertEqual(boards[0]["serial"], "CONFIG123")
        self.assertEqual(boards[0]["tty"], "/dev/cu.usbmodem6666")


from dhctl_lib.board import Board


class FakeBoard(Board):
    """Board with the serial I/O replaced by a scripted line source."""

    def __init__(self, lines):
        super().__init__(tty="/dev/null", serial="FAKE")
        self._scripted = list(lines)
        self.sent = []

    def open(self):
        pass

    def close(self):
        pass

    def send(self, cmd):
        self.sent.append(cmd)

    def _next_line(self, deadline):
        if self._scripted:
            return self._scripted.pop(0)
        return None


class TestBoardCommand(unittest.TestCase):
    def test_command_returns_ok_reply(self):
        b = FakeBoard(["<ok pong>"])
        r = b.command("ping")
        self.assertTrue(r.ok)
        self.assertEqual(b.sent, ["ping"])

    def test_command_parses_block(self):
        b = FakeBoard(["<begin whoami>", "role=B", "build_id=deadbee", "<end whoami>"])
        r = b.command("whoami")
        self.assertEqual(r.as_dict()["role"], "B")
        self.assertEqual(r.as_dict()["build_id"], "deadbee")

    def test_command_skips_interleaved_log_lines(self):
        b = FakeBoard(["[1] USB: something", "<ok pong>"])
        r = b.command("ping")
        self.assertTrue(r.ok)

    def test_command_times_out_to_none(self):
        b = FakeBoard([])
        self.assertIsNone(b.command("ping", timeout=0.01))

    def test_identify_populates_attributes(self):
        b = FakeBoard(["<begin whoami>", "role=A", "version=170",
                       "build_id=abc1234", "<end whoami>"])
        self.assertTrue(b.identify())
        self.assertEqual(b.role, "A")
        self.assertEqual(b.build_id, "abc1234")
        self.assertEqual(b.version, "170")

    def test_identify_populates_board_id(self):
        """Amendment 1 (Ruling D): identify() must also capture board_id."""
        b = FakeBoard(["<begin whoami>", "role=A", "version=170",
                       "build_id=abc1234", "board_id=E6636825933CA036",
                       "<end whoami>"])
        self.assertTrue(b.identify())
        self.assertEqual(b.board_id, "E6636825933CA036")

    def test_command_timeout_preserves_last_logs(self):
        """Finding 2 (review round 1): when command() returns None -- either
        a true timeout or a run of lines that never completed a reply frame
        -- whatever was collected must survive on self.last_logs, so a human
        debugging a hang has evidence instead of nothing."""
        b = FakeBoard(["[1] USB: some log line", "not a recognized frame"])
        r = b.command("ping", timeout=0.01)
        self.assertIsNone(r)
        self.assertEqual(
            b.last_logs,
            ["[1] USB: some log line", "not a recognized frame"])

    def test_role_independent_of_serial_and_tty(self):
        """Finding 4 (review round 1): role must come from the firmware's
        whoami reply, never from the tty path or the serial passed to the
        constructor -- a moved cable must not silently flash the wrong
        board. Mirrors a live hardware check: a Board constructed with a
        deliberately misleading serial/tty still reports the role the
        firmware's whoami says, not the label implied by the path."""
        b = FakeBoard(["<begin whoami>", "role=B", "version=170",
                       "build_id=a666b94", "board_id=E6636825933D5032",
                       "<end whoami>"])
        b.serial = "presumed-A-by-path"
        b.tty = "/dev/cu.usbmodemPRESUMED_A"
        self.assertTrue(b.identify())
        self.assertEqual(b.role, "B")


class TestBoardOpenIdempotent(unittest.TestCase):
    """Fix round 2, Finding 1(a): Board.open() must close any existing fd
    before opening a new one. Without this, a caller that reopens a Board
    without knowing whether it was already open (the exact situation a
    flash_board() retry is in -- see its docstring) leaks the old
    descriptor instead of replacing it. Uses the real Board, not
    FakeBoard, since FakeBoard overrides open()/close() as no-ops and so
    cannot exercise this at all."""

    def test_open_closes_existing_fd_first(self):
        b = Board(tty="/dev/cu.fake", serial="FAKE")
        calls = []

        import dhctl_lib.board as board_mod
        orig_open = board_mod.os.open
        orig_close = board_mod.os.close
        orig_set_line_settings = board_mod.set_line_settings
        orig_flock = board_mod.fcntl.flock

        fd_counter = [100]

        def fake_open(path, flags):
            fd_counter[0] += 1
            calls.append(("open", fd_counter[0]))
            return fd_counter[0]

        def fake_close(fd):
            calls.append(("close", fd))

        board_mod.os.open = fake_open
        board_mod.os.close = fake_close
        board_mod.set_line_settings = lambda tty, baud: None
        # These fd numbers are fabricated (not real descriptors), so a
        # real fcntl.flock() call against them would raise EBADF -- this
        # test is about the open/close ordering, not the tty lock (see
        # TestBoardTtyLock for that), so the lock itself is a no-op here.
        board_mod.fcntl.flock = lambda fd, op: None
        try:
            b.open()
            first_fd = b._fd
            b.open()  # second open while "already open"
            second_fd = b._fd
        finally:
            board_mod.os.open = orig_open
            board_mod.os.close = orig_close
            board_mod.set_line_settings = orig_set_line_settings
            board_mod.fcntl.flock = orig_flock

        self.assertNotEqual(first_fd, second_fd)
        # The first fd must have been closed before the second was opened,
        # not leaked.
        self.assertEqual(
            calls,
            [
                ("open", first_fd),
                ("close", first_fd),
                ("open", second_fd),
            ],
        )

    def test_open_on_never_opened_board_does_not_call_close(self):
        """close() is a no-op when _fd is already None, but confirm open()
        doesn't need a prior close() to have been called for a fresh
        Board -- i.e. this doesn't regress the never-opened case."""
        b = Board(tty="/dev/cu.fake", serial="FAKE")
        self.assertIsNone(b._fd)

        import dhctl_lib.board as board_mod
        orig_open = board_mod.os.open
        orig_set_line_settings = board_mod.set_line_settings
        orig_flock = board_mod.fcntl.flock
        board_mod.os.open = lambda path, flags: 55
        board_mod.set_line_settings = lambda tty, baud: None
        # fd 55 is fabricated, not a real descriptor -- see the comment in
        # test_open_closes_existing_fd_first above.
        board_mod.fcntl.flock = lambda fd, op: None
        try:
            b.open()
        finally:
            board_mod.os.open = orig_open
            board_mod.set_line_settings = orig_set_line_settings
            board_mod.fcntl.flock = orig_flock

        self.assertEqual(b._fd, 55)


class TestBoardTtyLock(unittest.TestCase):
    """Finding F6 (final review): docs/dev-loop.md claims "dhctl refuses
    to start a second capture against a board already in use", but nothing
    actually enforced that across separate processes -- only
    _check_no_shared_tty's within-one-process check, which discover()'s
    per-role keying makes unreachable in practice. Two concurrent `dhctl
    log` invocations against the same board used to both succeed and
    silently steal each other's bytes.

    Board.open() now takes an OS-level advisory lock (flock) on the tty
    fd, tied to the open file description rather than to anything on
    disk -- so it can never be left stale: the kernel releases it the
    instant the fd is closed, including on a crash, with nothing for a
    human to clean up. Uses a plain temp file rather than a real tty,
    since flock works identically on any fd and this avoids needing real
    hardware."""

    def test_second_open_on_same_tty_is_refused_while_first_is_open(self):
        import dhctl_lib.board as board_mod
        with tempfile.NamedTemporaryFile() as tmp:
            orig_set_line_settings = board_mod.set_line_settings
            board_mod.set_line_settings = lambda tty, baud: None
            a = Board(tty=tmp.name, serial="A")
            b = Board(tty=tmp.name, serial="B")
            try:
                a.open()
                with self.assertRaises(board_mod.BoardBusyError):
                    b.open()
                # A refused open must not leave a half-open fd behind.
                self.assertIsNone(b._fd)
            finally:
                a.close()
                b.close()
                board_mod.set_line_settings = orig_set_line_settings

    def test_lock_is_released_as_soon_as_the_holder_closes(self):
        """A lock that outlived its holder would wedge the tool -- the
        whole point of using flock (kernel-released on close, including on
        a crash) rather than e.g. a lockfile is that this cannot happen.
        Confirms a new open() succeeds immediately after close(), with no
        stale state and no manual cleanup."""
        import dhctl_lib.board as board_mod
        with tempfile.NamedTemporaryFile() as tmp:
            orig_set_line_settings = board_mod.set_line_settings
            board_mod.set_line_settings = lambda tty, baud: None
            a = Board(tty=tmp.name, serial="A")
            b = Board(tty=tmp.name, serial="B")
            try:
                a.open()
                a.close()
                b.open()  # must not raise
            finally:
                a.close()
                b.close()
                board_mod.set_line_settings = orig_set_line_settings

    def test_boards_on_different_ttys_are_unaffected(self):
        import dhctl_lib.board as board_mod
        with tempfile.NamedTemporaryFile() as tmp_a, \
             tempfile.NamedTemporaryFile() as tmp_b:
            orig_set_line_settings = board_mod.set_line_settings
            board_mod.set_line_settings = lambda tty, baud: None
            a = Board(tty=tmp_a.name, serial="A")
            b = Board(tty=tmp_b.name, serial="B")
            try:
                a.open()
                b.open()  # must not raise -- distinct ttys, distinct locks
            finally:
                a.close()
                b.close()
                board_mod.set_line_settings = orig_set_line_settings


class TestReadLines(unittest.TestCase):
    """Finding 6 (review round 1): read_lines() had no direct test; its
    behaviour was only inferred from _next_line's tests.

    Uses the real Board (not FakeBoard, whose scripted _next_line ignores
    `deadline` entirely) with os.read monkeypatched, since Finding F2's fix
    makes read_lines()'s behaviour depend on whether the real deadline has
    actually been reached -- something only the real _next_line/read_lines
    plumbing can exercise faithfully."""

    def test_read_lines_yields_all_lines_then_ends_cleanly_at_deadline(self):
        b = Board(tty="/dev/null", serial="FAKE")
        b._fd = 99
        b._buf = b"line1\nline2\nline3\n"

        def fake_read(fd, n):
            # No more data ever arrives; the board is still fine, the
            # window just runs out.
            raise BlockingIOError()

        import dhctl_lib.board as board_mod
        orig_read = board_mod.os.read
        board_mod.os.read = fake_read
        try:
            lines = list(b.read_lines(timeout=0.05))
        finally:
            board_mod.os.read = orig_read

        self.assertEqual(lines, ["line1", "line2", "line3"])

    def test_read_lines_raises_streamended_when_stream_dies_before_deadline(self):
        """Finding F2 (final review): a stream that ends mid-iteration
        (OSError, e.g. a board reset/unplug) well before the requested
        window elapses must NOT end the generator cleanly as if the
        capture simply finished on schedule -- that's exactly what let a
        board that vanished 2s into a 60s capture report as a complete,
        honest 60s recording. It must raise StreamEnded instead, after
        yielding whatever was already buffered."""
        b = Board(tty="/dev/null", serial="FAKE")
        b._fd = 99
        b._buf = b"line1\nline2\n"

        def fake_read(fd, n):
            raise OSError(6, "Device not configured")

        import dhctl_lib.board as board_mod
        orig_read = board_mod.os.read
        board_mod.os.read = fake_read
        try:
            gen = b.read_lines(timeout=60.0)
            lines = [next(gen), next(gen)]
            with self.assertRaises(board_mod.StreamEnded):
                next(gen)
        finally:
            board_mod.os.read = orig_read

        self.assertEqual(lines, ["line1", "line2"])


class TestNextLineOSError(unittest.TestCase):
    """Amendment 2: a reboot mid-read raises OSError (Errno 6, not just
    EAGAIN/EWOULDBLOCK) on the now-invalid fd. That must look like a clean
    end-of-stream (None), not propagate as a traceback, while a plain
    BlockingIOError (no data yet) must keep waiting until the deadline."""

    def test_oserror_is_treated_as_end_of_stream(self):
        b = Board(tty="/dev/null", serial="FAKE")
        b._fd = 99  # never actually used; os.read is monkeypatched below

        def fake_read(fd, n):
            raise OSError(6, "Device not configured")

        import dhctl_lib.board as board_mod
        orig_read = board_mod.os.read
        board_mod.os.read = fake_read
        try:
            line = b._next_line(time.time() + 1.0)
        finally:
            board_mod.os.read = orig_read
        self.assertIsNone(line)

    def test_blocking_io_error_keeps_waiting_until_deadline(self):
        b = Board(tty="/dev/null", serial="FAKE")
        b._fd = 99

        def fake_read(fd, n):
            raise BlockingIOError()

        import dhctl_lib.board as board_mod
        orig_read = board_mod.os.read
        board_mod.os.read = fake_read
        try:
            start = time.time()
            line = b._next_line(start + 0.05)
        finally:
            board_mod.os.read = orig_read
        elapsed = time.time() - start
        self.assertIsNone(line)
        self.assertGreaterEqual(elapsed, 0.04)


import dhctl_lib.discover as discover_mod


class TestDiscoverErrorHandling(unittest.TestCase):
    """Finding 1 and Finding 3 (review round 1): discover()/require() must
    not crash or leak fds on the error paths a hotplug race or a
    misconfigured pair of boards can trigger."""

    def test_open_called_process_error_is_skipped_not_raised(self):
        """A board can vanish between find_boards()'s ioreg enumeration and
        the stty call open() makes -- an ordinary hotplug race, and hotplug
        is constant in this workflow. stty failure raises
        subprocess.CalledProcessError, which is NOT an OSError subclass, so
        discover() must catch it too and skip that candidate rather than
        propagate a traceback."""
        import dhctl_lib.board as board_mod

        orig_find_boards = discover_mod.find_boards
        orig_set_line_settings = board_mod.set_line_settings

        def fake_find_boards():
            return [{"serial": "GONE", "tty": "/dev/cu.usbmodemGONE"}]

        def fake_set_line_settings(tty, baud):
            raise subprocess.CalledProcessError(1, ["stty"])

        discover_mod.find_boards = fake_find_boards
        board_mod.set_line_settings = fake_set_line_settings
        try:
            result = discover_mod.discover()
        finally:
            discover_mod.find_boards = orig_find_boards
            board_mod.set_line_settings = orig_set_line_settings

        self.assertEqual(result, {})

    def test_busy_board_is_recorded_not_raised_and_others_still_discovered(self):
        """Finding N2: a board whose tty is already locked by another
        process is NOT the same situation as an ordinary hotplug race --
        the board really is there, just already open elsewhere. It must
        not be silently folded into "board not found" the way a vanished
        board is (hence its tty lands on the result's `.busy`, not just
        dropped) -- but it also must NOT abort discovery for every OTHER
        board the way it used to (Finding F6's original fix went too far):
        a board busy for reasons that have nothing to do with a caller's
        actual request must never keep that caller from finding a
        perfectly reachable board on a different tty."""
        import dhctl_lib.board as board_mod

        orig_find_boards = discover_mod.find_boards
        orig_set_line_settings = board_mod.set_line_settings
        orig_open = board_mod.os.open
        orig_close = board_mod.os.close
        orig_flock = board_mod.fcntl.flock

        def fake_flock(fd, op):
            if fd == 77:
                raise OSError(11, "Resource temporarily unavailable")

        class FakeOkBoard:
            def __init__(self, tty, serial):
                self.tty = tty
                self.serial = serial
                self.role = "A"

            def open(self):
                pass

            def close(self):
                pass

            def identify(self, timeout=2.0):
                return True

        discover_mod.find_boards = lambda: [
            {"serial": "S1", "tty": "/dev/cu.usbmodemBUSY"},
            {"serial": "S2", "tty": "/dev/cu.usbmodemOK"},
        ]
        board_mod.set_line_settings = lambda tty, baud: None
        board_mod.os.open = lambda path, flags: 77
        board_mod.os.close = lambda fd: None
        board_mod.fcntl.flock = fake_flock

        orig_board_cls = discover_mod.Board

        def fake_board_cls(tty, serial):
            if tty == "/dev/cu.usbmodemOK":
                return FakeOkBoard(tty, serial)
            return orig_board_cls(tty, serial)

        discover_mod.Board = fake_board_cls
        try:
            result = discover_mod.discover()
        finally:
            discover_mod.find_boards = orig_find_boards
            board_mod.set_line_settings = orig_set_line_settings
            board_mod.os.open = orig_open
            board_mod.os.close = orig_close
            board_mod.fcntl.flock = orig_flock
            discover_mod.Board = orig_board_cls

        # The busy tty never aborted discovery: the other, reachable board
        # was still found and identified normally.
        self.assertEqual(set(result.keys()), {"A"})
        self.assertEqual(result["A"].tty, "/dev/cu.usbmodemOK")
        # ...but the busy one wasn't silently dropped either -- it's on
        # .busy, distinctly from a board that simply never answered.
        self.assertEqual(result.busy, ["/dev/cu.usbmodemBUSY"])

    def test_duplicate_role_closes_all_boards_before_raising(self):
        """When two boards both report the same role, every Board already
        opened -- including the duplicate that triggered the error --
        must be closed before DiscoveryError propagates."""
        closed = []

        class FakeDiscoverBoard:
            def __init__(self, tty, serial):
                self.tty = tty
                self.serial = serial
                self.role = None

            def open(self):
                pass

            def close(self):
                closed.append(self.tty)

            def identify(self, timeout=2.0):
                self.role = "A"  # both boards claim role A
                return True

        orig_board_cls = discover_mod.Board
        orig_find_boards = discover_mod.find_boards
        discover_mod.Board = FakeDiscoverBoard
        discover_mod.find_boards = lambda: [
            {"serial": "S1", "tty": "/dev/cu.one"},
            {"serial": "S2", "tty": "/dev/cu.two"},
        ]
        try:
            with self.assertRaises(discover_mod.DiscoveryError):
                discover_mod.discover()
        finally:
            discover_mod.Board = orig_board_cls
            discover_mod.find_boards = orig_find_boards

        self.assertEqual(sorted(closed), ["/dev/cu.one", "/dev/cu.two"])

    def test_require_closes_boards_before_raising_on_missing_role(self):
        """require() raising for a missing role must close every Board
        discover() already opened and identified, not leak their fds --
        important since require() inside a wait-for-boards retry loop is a
        natural pattern for this CLI."""
        closed = []

        class FakeDiscoverBoard:
            def __init__(self, tty, serial):
                self.tty = tty
                self.serial = serial
                self.role = None

            def open(self):
                pass

            def close(self):
                closed.append(self.tty)

            def identify(self, timeout=2.0):
                self.role = "A"
                return True

        orig_board_cls = discover_mod.Board
        orig_find_boards = discover_mod.find_boards
        discover_mod.Board = FakeDiscoverBoard
        discover_mod.find_boards = lambda: [
            {"serial": "S1", "tty": "/dev/cu.one"},
        ]
        try:
            with self.assertRaises(discover_mod.DiscoveryError):
                discover_mod.require(["A", "B"])
        finally:
            discover_mod.Board = orig_board_cls
            discover_mod.find_boards = orig_find_boards

        self.assertEqual(closed, ["/dev/cu.one"])


class TestRequireBusyBoardHandling(unittest.TestCase):
    """Finding N2: require() must distinguish a REQUESTED role being busy
    (its own problem, worth a loud failure correctly naming that role)
    from some OTHER role being busy (none of the caller's business -- must
    never abort the request). It must also never hand back, and so never
    keep locked, a board the caller didn't actually ask for -- that's what
    let a `log --board B` capture make an unrelated `cmd A ...` see board
    A as busy for the capture's entire duration, even though a B-only
    capture has no business touching A at all."""

    def _install_fakes(self, candidates):
        """`candidates` maps tty -> ("ok", role) or "busy". Returns the
        list every fake Board's close() call appends its tty to."""
        import dhctl_lib.board as board_mod

        closed = []

        class FakeDiscoverBoard:
            def __init__(self, tty, serial):
                self.tty = tty
                self.serial = serial
                self.role = None
                self._outcome = candidates[tty]

            def open(self):
                if self._outcome == "busy":
                    raise board_mod.BoardBusyError(
                        "%s is already open by another process" % self.tty)

            def close(self):
                closed.append(self.tty)

            def identify(self, timeout=2.0):
                self.role = self._outcome[1]
                return True

        orig_board_cls = discover_mod.Board
        orig_find_boards = discover_mod.find_boards
        discover_mod.Board = FakeDiscoverBoard
        discover_mod.find_boards = lambda: [
            {"serial": "S-" + tty, "tty": tty} for tty in candidates
        ]

        def restore():
            discover_mod.Board = orig_board_cls
            discover_mod.find_boards = orig_find_boards

        self.addCleanup(restore)
        return closed

    def test_other_boards_busy_state_does_not_fail_an_unrelated_request(self):
        """Board A is fine; board B is busy. Requesting only A must
        succeed -- A's own availability is all that matters, and the old
        abort-on-first-busy-candidate behavior must be gone."""
        closed = self._install_fakes({
            "/dev/cu.A": ("ok", "A"),
            "/dev/cu.B": "busy",
        })
        boards = discover_mod.require(["A"])
        self.assertEqual(list(boards), ["A"])
        self.assertIn("/dev/cu.B", closed)

    def test_requested_role_busy_fails_naming_the_correct_board(self):
        """Board A is fine; board B is busy. Requesting B must fail, and
        the message must talk about B -- not A, which is what the pre-fix
        abort-on-first-busy-candidate bug used to misreport (it died on
        whichever tty it happened to open first, regardless of what was
        actually requested). Finding N2-b: it must hedge, not assert --
        "board B is in use" would be exactly the overclaiming the reviewer
        caught, since B's busy tty was never opened and so was never
        actually confirmed to BE board B."""
        self._install_fakes({
            "/dev/cu.A": ("ok", "A"),
            "/dev/cu.B": "busy",
        })
        with self.assertRaises(discover_mod.DiscoveryError) as ctx:
            discover_mod.require(["B"])
        msg = str(ctx.exception)
        self.assertIn("B did not respond", msg)
        self.assertIn("in use by another dhctl process", msg)
        self.assertIn("may be", msg)
        self.assertNotIn("board A", msg)
        self.assertNotIn("board B is in use", msg)

    def test_require_closes_boards_not_actually_requested(self):
        """require(['B']) must not hand back -- and so must not keep
        locked -- board A just because discover() happened to find it
        too."""
        closed = self._install_fakes({
            "/dev/cu.A": ("ok", "A"),
            "/dev/cu.B": ("ok", "B"),
        })
        boards = discover_mod.require(["B"])
        self.assertEqual(list(boards), ["B"])
        self.assertIn("/dev/cu.A", closed)

    def test_reviewer_dual_fault_repro_does_not_misattribute(self):
        """The reviewer's exact repro: board A is genuinely absent (never
        even enumerated -- find_boards() never reports its tty at all),
        board B's tty is busy. require(['A']) must say A did not respond,
        and must NOT claim A is busy, and must NOT present B's tty as if
        it were confirmed to be A's -- there is no information available
        that could ever confirm that, since a busy tty is never opened."""
        boards = discover_mod.BoardMap({}, busy=["/dev/cu.usbmodemB"])
        with mock.patch.object(discover_mod, "discover", return_value=boards):
            with self.assertRaises(discover_mod.DiscoveryError) as ctx:
                discover_mod.require(["A"])
        msg = str(ctx.exception)
        self.assertIn("A did not respond", msg)
        self.assertNotIn("board A is in use by another dhctl process", msg)
        self.assertIn("cannot be confirmed", msg)
        # The busy tty is still surfaced as a fact -- just never claimed
        # to definitely belong to A.
        self.assertIn("/dev/cu.usbmodemB", msg)


class TestDescribeBusy(unittest.TestCase):
    """Finding N2-b (reviewer catch): the original attribute_busy() paired
    missing roles with busy ttys purely by list position -- no actual
    correlation -- which produced confidently WRONG statements whenever
    more than one thing was wrong at once (a busy tty attributed to a
    role that was actually just unplugged, wearing another board's tty as
    if it were its own). describe_busy() replaces it: it never claims
    which (if any) missing role a busy tty belongs to -- a locked tty was
    never opened, so its role is genuinely unknown -- it only ever states
    the facts it actually has (how many ttys are locked, and which paths)
    plus an honestly hedged "might be one of the boards asked about"."""

    def test_empty_busy_list_returns_empty_string(self):
        self.assertEqual(discover_mod.describe_busy(["B"], []), "")

    def test_names_missing_roles_only_as_a_hedge_not_a_claim(self):
        msg = discover_mod.describe_busy(["B"], ["/dev/cu.B"])
        self.assertIn("/dev/cu.B", msg)
        self.assertIn("may be", msg)
        self.assertIn("cannot be confirmed", msg)
        # Never a bare, unhedged "board B is ..." assertion.
        self.assertNotIn("board B is", msg)

    def test_multiple_busy_ttys_are_all_named_with_a_count(self):
        msg = discover_mod.describe_busy(
            ["A", "B"], ["/dev/cu.B", "/dev/cu.A"])
        self.assertIn("2 tty(s)", msg)
        self.assertIn("/dev/cu.A", msg)
        self.assertIn("/dev/cu.B", msg)

    def test_no_missing_roles_states_the_fact_without_any_role_hedge(self):
        """A busy tty found while nothing this caller asked about is
        actually missing (e.g. some unrelated device) still gets reported
        as busy, but with nothing to hedge about -- there is no missing
        role to speculate it might be."""
        msg = discover_mod.describe_busy([], ["/dev/cu.B"])
        self.assertIn("/dev/cu.B", msg)
        self.assertNotIn("may be", msg)

    def test_reviewer_repro_does_not_misattribute_role_to_wrong_tty(self):
        """The reviewer's exact dual-fault repro: board A is genuinely
        absent (never even on the bus), board B's tty is busy. The old
        positional-pairing bug said "board A is in use ... (tty
        /dev/cu.usbmodemB)" -- wrong twice over. The note must mention
        the busy tty only as a hedged possibility tied to the missing
        role(s), never as a specific, confident claim."""
        msg = discover_mod.describe_busy(["A"], ["/dev/cu.usbmodemB"])
        self.assertIn("/dev/cu.usbmodemB", msg)
        self.assertIn("board(s) A", msg)
        self.assertIn("may be", msg)
        self.assertNotIn("board A is in use", msg)


import dhctl_lib.build as build_mod
from dhctl_lib.build import format_build_id, BuildError


class TestBuildId(unittest.TestCase):
    def test_clean_tree(self):
        self.assertEqual(format_build_id("abc1234", dirty=False), "abc1234")

    def test_dirty_tree_is_marked(self):
        self.assertEqual(format_build_id("abc1234", dirty=True), "abc1234-dirty")


class TestReadBuildId(unittest.TestCase):
    """Finding F4 (final review): `flash --skip-build` used to re-derive
    the build id from git_build_id(), which describes the CURRENT working
    tree rather than whatever tree actually produced the already-built
    .uf2. build() now records the id it used alongside the artifact, and
    read_build_id() is what --skip-build reads back instead."""

    def test_reads_back_what_was_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "build_id")
            with open(path, "w") as fh:
                fh.write("abc1234-dirty\n")

            orig = build_mod.BUILD_ID_PATH
            build_mod.BUILD_ID_PATH = path
            try:
                self.assertEqual(build_mod.read_build_id(), "abc1234-dirty")
            finally:
                build_mod.BUILD_ID_PATH = orig

    def test_missing_file_raises_build_error_not_silent_fallback(self):
        """Finding F4 explicitly: a missing recorded id must fail loudly,
        never silently fall back to git_build_id() -- that fallback is
        exactly the bug being fixed."""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "does-not-exist", "build_id")

            orig = build_mod.BUILD_ID_PATH
            build_mod.BUILD_ID_PATH = path
            try:
                with self.assertRaises(BuildError):
                    build_mod.read_build_id()
            finally:
                build_mod.BUILD_ID_PATH = orig


class TestGitBuildIdErrorHandling(unittest.TestCase):
    """Finding F4 (bundled): cmd_flash --skip-build calls git_build_id()
    outside any try/except (it now calls read_build_id() instead, but
    git_build_id() is still used by `build()` and is reachable from a
    plain `dhctl build`), so a git failure must raise the same BuildError
    every other failure in this module raises -- never a bare
    subprocess.CalledProcessError traceback."""

    def test_git_failure_becomes_build_error(self):
        def fake_run(cmd, **kwargs):
            raise subprocess.CalledProcessError(128, cmd)

        with mock.patch.object(build_mod.subprocess, "run",
                                side_effect=fake_run):
            with self.assertRaises(BuildError):
                build_mod.git_build_id()

    def test_missing_git_binary_becomes_build_error(self):
        """FileNotFoundError (when git binary is not in PATH) must be caught
        and converted to BuildError, not left unwrapped as a traceback."""
        def fake_run(cmd, **kwargs):
            raise FileNotFoundError("git: command not found")

        with mock.patch.object(build_mod.subprocess, "run",
                                side_effect=fake_run):
            with self.assertRaises(BuildError):
                build_mod.git_build_id()

    def test_git_error_messages_are_distinct(self):
        """Error messages should clearly distinguish between 'git not found'
        and 'git command failed' so users can diagnose the problem."""
        def fake_not_found(cmd, **kwargs):
            raise FileNotFoundError("git: command not found")

        def fake_command_failed(cmd, **kwargs):
            raise subprocess.CalledProcessError(128, cmd)

        # Test missing git binary error message
        with mock.patch.object(build_mod.subprocess, "run",
                                side_effect=fake_not_found):
            try:
                build_mod.git_build_id()
                self.fail("Should have raised BuildError")
            except BuildError as exc:
                self.assertIn("not found or not executable", str(exc))
                self.assertNotIn("could not determine", str(exc))

        # Test git command failure error message
        with mock.patch.object(build_mod.subprocess, "run",
                                side_effect=fake_command_failed):
            try:
                build_mod.git_build_id()
                self.fail("Should have raised BuildError")
            except BuildError as exc:
                self.assertIn("could not determine", str(exc))
                self.assertNotIn("not found or not executable", str(exc))


from unittest import mock

import dhctl_lib.flash as flash_mod
from dhctl_lib.flash import wait_for, FlashError


class TestWaitFor(unittest.TestCase):
    def test_returns_true_when_predicate_becomes_true(self):
        state = {"n": 0}

        def pred():
            state["n"] += 1
            return state["n"] >= 3

        self.assertTrue(wait_for(pred, timeout=2.0, interval=0.01))

    def test_returns_false_on_timeout(self):
        self.assertFalse(wait_for(lambda: False, timeout=0.05, interval=0.01))

    def test_returns_immediately_if_already_true(self):
        start = time.time()
        self.assertTrue(wait_for(lambda: True, timeout=5.0, interval=1.0))
        self.assertLess(time.time() - start, 0.5)

    def test_predicate_exception_propagates_immediately_rather_than_hanging(self):
        """Finding 5 (fix round 1): wait_for() itself must not swallow an
        exception from a raising predicate and silently retry until the
        timeout -- that would turn a real bug into a long, silent hang.
        It must fail fast instead. (Production code that wants a flaky
        predicate to be *resilient* -- e.g. flash_board's reappeared() --
        is responsible for catching its own transient errors before
        wait_for ever sees them; see
        test_reappeared_predicate_survives_transient_ioreg_failure in
        TestFlashBoardVerification below.)"""
        def boom():
            raise RuntimeError("boom")

        start = time.time()
        with self.assertRaises(RuntimeError):
            wait_for(boom, timeout=5.0, interval=0.01)
        self.assertLess(time.time() - start, 1.0)


class FakeFlashBoard:
    """Minimal stand-in for Board, used to drive _enter_config_mode without
    hardware. Deliberately does NOT subclass Board -- only the attributes
    _enter_config_mode actually touches are provided."""

    def __init__(self, command_reply):
        self.tty = "/dev/cu.fake"
        self.role = "A"
        self._command_reply = command_reply
        self.commands_sent = []
        self.close_called = False

    def command(self, cmd, timeout=2.0):
        self.commands_sent.append(cmd)
        return self._command_reply

    def close(self):
        self.close_called = True


class TestEnterConfigMode(unittest.TestCase):
    """Correction 2 (task brief) / Finding 2 (fix round 1): the 1200-baud
    fallback only works if the touch's os.close() is the LAST close of the
    tty, because DTR is deasserted on the final close, not every close.
    board's own fd must therefore be closed BEFORE the stty/open/close
    touch runs -- not after, as flash_board's caller-side board.close()
    would do. These tests are deliberately run against a fake, not real
    hardware -- exercising this path for real drops a board into the ROM
    bootloader, which the task brief asks to reserve for a deliberate
    end-to-end run, not an incidental unit test. (Note: a fake cannot
    observe actual DTR behaviour; what it CAN and does pin is the call
    order the fix requires.)"""

    def test_config_command_answers_ok_short_circuits_fallback(self):
        board = FakeFlashBoard(Reply(ok=True, lines=["ok"]))
        calls = []
        orig_set_line_settings = flash_mod.set_line_settings
        flash_mod.set_line_settings = lambda tty, baud: calls.append((tty, baud))
        try:
            method = flash_mod._enter_config_mode(board)
        finally:
            flash_mod.set_line_settings = orig_set_line_settings

        self.assertEqual(method, "config")
        self.assertEqual(board.commands_sent, ["config"])
        self.assertFalse(board.close_called)  # config worked; no fallback needed
        self.assertEqual(calls, [])  # fallback never touched

    def test_no_reply_closes_board_before_1200_baud_open_close(self):
        """The fallback must, in order: close the board's own fd, THEN set
        1200 baud, THEN open the tty, THEN close it. Getting board.close()
        anywhere but first means the touch's close() is not the last close
        of the port, so DTR never actually drops."""
        board = FakeFlashBoard(None)  # board never answers 'config'
        calls = []

        orig_set_line_settings = flash_mod.set_line_settings
        orig_open = flash_mod.os.open
        orig_close = flash_mod.os.close

        # Route board.close() through the same call log by wrapping it.
        orig_board_close = board.close

        def logged_board_close():
            calls.append(("board.close",))
            orig_board_close()

        board.close = logged_board_close

        flash_mod.set_line_settings = (
            lambda tty, baud: calls.append(("set_line_settings", tty, baud)))
        flash_mod.os.open = (
            lambda path, flags: calls.append(("open", path)) or 42)
        flash_mod.os.close = lambda fd: calls.append(("close", fd))
        try:
            method = flash_mod._enter_config_mode(board)
        finally:
            flash_mod.set_line_settings = orig_set_line_settings
            flash_mod.os.open = orig_open
            flash_mod.os.close = orig_close

        self.assertEqual(method, "bootsel")
        self.assertTrue(board.close_called)
        self.assertEqual(
            calls,
            [
                ("board.close",),
                ("set_line_settings", "/dev/cu.fake", 1200),
                ("open", "/dev/cu.fake"),
                ("close", 42),
            ],
        )

    def test_err_reply_also_falls_back(self):
        """An <err> reply to 'config' must be treated the same as no reply
        at all -- the board did not enter config mode either way."""
        board = FakeFlashBoard(Reply(ok=False, error="busy"))
        calls = []
        orig_set_line_settings = flash_mod.set_line_settings
        orig_open = flash_mod.os.open
        orig_close = flash_mod.os.close
        flash_mod.set_line_settings = lambda tty, baud: calls.append("set")
        flash_mod.os.open = lambda path, flags: 1
        flash_mod.os.close = lambda fd: calls.append("close")
        try:
            method = flash_mod._enter_config_mode(board)
        finally:
            flash_mod.set_line_settings = orig_set_line_settings
            flash_mod.os.open = orig_open
            flash_mod.os.close = orig_close

        self.assertEqual(method, "bootsel")
        self.assertTrue(board.close_called)
        self.assertEqual(calls, ["set", "close"])

    def test_fallback_failure_raises_flash_error(self):
        board = FakeFlashBoard(None)

        def raise_it(tty, baud):
            raise subprocess.CalledProcessError(1, ["stty"])

        orig_set_line_settings = flash_mod.set_line_settings
        flash_mod.set_line_settings = raise_it
        try:
            with self.assertRaises(FlashError):
                flash_mod._enter_config_mode(board)
        finally:
            flash_mod.set_line_settings = orig_set_line_settings


class TestChooseVolume(unittest.TestCase):
    """Finding 1(c) (fix round 1) / Finding 2 (fix round 2): if both
    volumes appeared, DESKHOP is preferred, but the ambiguity must be
    returned as data (a (volume, both_appeared) tuple) rather than printed
    -- this module has no output channel of its own; the CLI layer (a
    later task) decides how to surface it. Factored out of flash_board so
    this is directly testable without printing/stderr involved at all."""

    def test_prefers_deskhop_when_both_present_and_reports_ambiguity(self):
        volume, both_appeared = flash_mod._choose_volume(
            {flash_mod.DESKHOP_VOLUME, flash_mod.BOOTLOADER_VOLUME})
        self.assertEqual(volume, flash_mod.DESKHOP_VOLUME)
        self.assertTrue(both_appeared)

    def test_deskhop_alone(self):
        volume, both_appeared = flash_mod._choose_volume({flash_mod.DESKHOP_VOLUME})
        self.assertEqual(volume, flash_mod.DESKHOP_VOLUME)
        self.assertFalse(both_appeared)

    def test_bootloader_alone(self):
        volume, both_appeared = flash_mod._choose_volume({flash_mod.BOOTLOADER_VOLUME})
        self.assertEqual(volume, flash_mod.BOOTLOADER_VOLUME)
        self.assertFalse(both_appeared)

    def test_neither_returns_none(self):
        volume, both_appeared = flash_mod._choose_volume(set())
        self.assertIsNone(volume)
        self.assertFalse(both_appeared)


class TestCopyUf2(unittest.TestCase):
    """Finding 4 (fix round 1): shutil.copy() is copyfile + chmod, and on
    the RPI-RP2 recovery path the bootloader can tear the volume down the
    instant the last block lands -- so the chmod can raise OSError on a
    flash that actually succeeded. _copy_uf2 must use copyfile (no chmod)
    and swallow an OSError from the copy itself, leaving the real
    pass/fail call to the unmount wait and build-id check in flash_board."""

    def test_uses_copyfile_not_copy(self):
        calls = []
        orig_copyfile = flash_mod.shutil.copyfile
        orig_copy = flash_mod.shutil.copy
        flash_mod.shutil.copyfile = lambda src, dst: calls.append((src, dst))
        flash_mod.shutil.copy = lambda src, dst: calls.append(("WRONG-copy", src, dst))
        orig_run = flash_mod.subprocess.run
        flash_mod.subprocess.run = lambda *a, **k: None
        try:
            flash_mod._copy_uf2("/Volumes/DESKHOP", "/fake/deskhop.uf2")
        finally:
            flash_mod.shutil.copyfile = orig_copyfile
            flash_mod.shutil.copy = orig_copy
            flash_mod.subprocess.run = orig_run

        self.assertEqual(calls, [("/fake/deskhop.uf2", "/Volumes/DESKHOP/deskhop.uf2")])

    def test_oserror_from_copy_is_swallowed(self):
        """Simulates the volume vanishing mid-copy (RPI-RP2 tearing down
        the instant the final block lands): must not raise."""
        orig_copyfile = flash_mod.shutil.copyfile
        orig_run = flash_mod.subprocess.run
        flash_mod.shutil.copyfile = mock.Mock(
            side_effect=OSError(2, "No such file or directory"))
        flash_mod.subprocess.run = lambda *a, **k: None
        try:
            flash_mod._copy_uf2("/Volumes/RPI-RP2", "/fake/deskhop.uf2")  # must not raise
        finally:
            flash_mod.shutil.copyfile = orig_copyfile
            flash_mod.subprocess.run = orig_run


class FakeFlashFullBoard:
    """Stand-in Board for driving flash_board() end-to-end without
    hardware. Volume mount state is tracked explicitly in a shared dict
    rather than by counting isdir() calls, so adding an unrelated isdir
    call anywhere in flash_board can't silently reroute the test down a
    different branch (Finding 6, fix round 1)."""

    def __init__(self, build_id_after_flash, mount_state, new_tty):
        self.tty = "/dev/cu.fakeA"
        self.serial = "SERIALX"
        self.role = "A"
        self.build_id = None
        self._build_id_after_flash = build_id_after_flash
        self._mount_state = mount_state
        self._new_tty = new_tty
        self.commands_sent = []
        self.closed = False
        self.opened = False

    def command(self, cmd, timeout=2.0):
        self.commands_sent.append(cmd)
        if cmd == "config":
            self._mount_state["deskhop"] = True
            return Reply(ok=True)
        return None

    def close(self):
        self.closed = True

    def open(self):
        self.opened = True

    def identify(self):
        self.build_id = self._build_id_after_flash
        return self._build_id_after_flash is not None


class TestFlashBoardVerification(unittest.TestCase):
    """The build-id check at the end is mandatory: without it a silently
    failed flash is indistinguishable from a firmware bug. These tests
    drive flash_board() with fakes/mocks for every I/O boundary (serial
    commands, volume presence, file copy, re-enumeration, and the sleeps
    between them) so the verification logic is exercised without hardware
    and without the test suite actually pausing for the real 3s/5s settle
    windows. Per Finding 6 (fix round 1), the patching uses
    unittest.mock.patch.object (auto-restoring) and volume state is an
    explicit dict, not a call counter."""

    def _mount_state(self):
        return {"deskhop": False}  # DESKHOP not mounted until 'config' lands

    def _fake_isdir(self, mount_state):
        def isdir(path):
            if path == flash_mod.DESKHOP_VOLUME:
                return mount_state["deskhop"]
            return False
        return isdir

    def test_matching_build_id_succeeds_and_resolves_new_tty(self):
        """Finding 3 (fix round 1): the tty must be re-resolved from a
        FRESH find_boards() lookup, not assumed to be unchanged --
        macOS commonly assigns a new /dev/cu.usbmodemNNNN after
        re-enumeration. A fake that returned the same tty it started with
        would let `board.tty = entry["tty"]` be deleted without failing;
        this one returns a different tty so that deletion is caught."""
        mount_state = self._mount_state()
        board = FakeFlashFullBoard(
            build_id_after_flash="cafef00d", mount_state=mount_state,
            new_tty="/dev/cu.fakeA2")

        def fake_copy_uf2(volume, uf2):
            mount_state["deskhop"] = False  # reboot unmounts it

        with mock.patch.object(flash_mod.time, "sleep", lambda s: None), \
             mock.patch.object(flash_mod.os.path, "isdir",
                                side_effect=self._fake_isdir(mount_state)), \
             mock.patch.object(flash_mod.os.path, "exists", return_value=True), \
             mock.patch.object(flash_mod, "_copy_uf2", side_effect=fake_copy_uf2), \
             mock.patch.object(flash_mod, "find_boards", return_value=[
                 {"serial": board.serial, "tty": board._new_tty}]):
            flash_mod.flash_board(board, build_id="cafef00d", uf2="/fake/deskhop.uf2")

        self.assertTrue(board.closed)
        self.assertTrue(board.opened)
        self.assertEqual(board.tty, "/dev/cu.fakeA2")

    def test_mismatched_build_id_raises_and_says_flash_did_not_take(self):
        mount_state = self._mount_state()
        board = FakeFlashFullBoard(
            build_id_after_flash="stale-old-id", mount_state=mount_state,
            new_tty="/dev/cu.fakeA")

        def fake_copy_uf2(volume, uf2):
            mount_state["deskhop"] = False

        with mock.patch.object(flash_mod.time, "sleep", lambda s: None), \
             mock.patch.object(flash_mod.os.path, "isdir",
                                side_effect=self._fake_isdir(mount_state)), \
             mock.patch.object(flash_mod.os.path, "exists", return_value=True), \
             mock.patch.object(flash_mod, "_copy_uf2", side_effect=fake_copy_uf2), \
             mock.patch.object(flash_mod, "find_boards", return_value=[
                 {"serial": board.serial, "tty": board.tty}]):
            with self.assertRaises(FlashError) as ctx:
                flash_mod.flash_board(board, build_id="cafef00d", uf2="/fake/deskhop.uf2")

        self.assertIn("did not take effect", str(ctx.exception))

    def test_board_silent_after_reenumeration_raises(self):
        mount_state = self._mount_state()
        board = FakeFlashFullBoard(
            build_id_after_flash=None, mount_state=mount_state,
            new_tty="/dev/cu.fakeA")  # identify() -> False

        def fake_copy_uf2(volume, uf2):
            mount_state["deskhop"] = False

        with mock.patch.object(flash_mod.time, "sleep", lambda s: None), \
             mock.patch.object(flash_mod.os.path, "isdir",
                                side_effect=self._fake_isdir(mount_state)), \
             mock.patch.object(flash_mod.os.path, "exists", return_value=True), \
             mock.patch.object(flash_mod, "_copy_uf2", side_effect=fake_copy_uf2), \
             mock.patch.object(flash_mod, "find_boards", return_value=[
                 {"serial": board.serial, "tty": board.tty}]):
            with self.assertRaises(FlashError) as ctx:
                flash_mod.flash_board(board, build_id="cafef00d", uf2="/fake/deskhop.uf2")

        self.assertIn("whoami", str(ctx.exception))

    def test_missing_uf2_raises_before_touching_the_board(self):
        mount_state = self._mount_state()
        board = FakeFlashFullBoard(
            build_id_after_flash="cafef00d", mount_state=mount_state,
            new_tty="/dev/cu.fakeA")

        with mock.patch.object(flash_mod.os.path, "exists", return_value=False):
            with self.assertRaises(FlashError):
                flash_mod.flash_board(board, build_id="cafef00d", uf2="/nonexistent.uf2")

        self.assertFalse(board.closed)  # never got as far as touching the board
        self.assertEqual(board.commands_sent, [])

    def test_stale_volume_present_before_trigger_refuses_immediately(self):
        """Finding 1(a) (fix round 1, CRITICAL): if either volume is
        already mounted before flash_board sends anything -- e.g. board A
        left /Volumes/DESKHOP mounted from an aborted run -- it must
        refuse outright rather than let any_volume()-style polling see
        that stale mount and copy onto the wrong board."""
        mount_state = {"deskhop": True}  # already mounted, stale
        board = FakeFlashFullBoard(
            build_id_after_flash="cafef00d", mount_state=mount_state,
            new_tty="/dev/cu.fakeA")

        with mock.patch.object(flash_mod.os.path, "exists", return_value=True), \
             mock.patch.object(flash_mod.os.path, "isdir",
                                side_effect=self._fake_isdir(mount_state)):
            with self.assertRaises(FlashError) as ctx:
                flash_mod.flash_board(board, build_id="cafef00d", uf2="/fake/deskhop.uf2")

        self.assertIn(flash_mod.DESKHOP_VOLUME, str(ctx.exception))
        # Nothing was ever sent to the board -- refused before triggering.
        self.assertEqual(board.commands_sent, [])
        self.assertFalse(board.closed)

    def test_reappeared_predicate_survives_transient_ioreg_failure(self):
        """Finding 5 (fix round 1): find_boards() shells out to ioreg with
        check=True; a single transient CalledProcessError while polling
        for re-enumeration must not abort the whole flash. This is
        exercised via flash_board's real reappeared() closure (not a
        hand-rolled copy of its logic), so a call sequence: first call
        raises, second call succeeds."""
        mount_state = self._mount_state()
        board = FakeFlashFullBoard(
            build_id_after_flash="cafef00d", mount_state=mount_state,
            new_tty="/dev/cu.fakeA")

        def fake_copy_uf2(volume, uf2):
            mount_state["deskhop"] = False

        find_boards_calls = {"n": 0}

        def flaky_find_boards():
            find_boards_calls["n"] += 1
            if find_boards_calls["n"] == 1:
                raise subprocess.CalledProcessError(1, ["ioreg"])
            return [{"serial": board.serial, "tty": board.tty}]

        with mock.patch.object(flash_mod.time, "sleep", lambda s: None), \
             mock.patch.object(flash_mod.os.path, "isdir",
                                side_effect=self._fake_isdir(mount_state)), \
             mock.patch.object(flash_mod.os.path, "exists", return_value=True), \
             mock.patch.object(flash_mod, "_copy_uf2", side_effect=fake_copy_uf2), \
             mock.patch.object(flash_mod, "find_boards", side_effect=flaky_find_boards):
            flash_mod.flash_board(board, build_id="cafef00d", uf2="/fake/deskhop.uf2")

        self.assertGreaterEqual(find_boards_calls["n"], 2)

    def test_reopen_called_process_error_raises_flash_error(self):
        """Finding 3 (fix round 1): board.open() runs `stty`, which raises
        subprocess.CalledProcessError -- not an OSError subclass. That
        must become a FlashError, not propagate raw."""
        mount_state = self._mount_state()
        board = FakeFlashFullBoard(
            build_id_after_flash="cafef00d", mount_state=mount_state,
            new_tty="/dev/cu.fakeA")
        board.open = mock.Mock(
            side_effect=subprocess.CalledProcessError(1, ["stty"]))

        def fake_copy_uf2(volume, uf2):
            mount_state["deskhop"] = False

        with mock.patch.object(flash_mod.time, "sleep", lambda s: None), \
             mock.patch.object(flash_mod.os.path, "isdir",
                                side_effect=self._fake_isdir(mount_state)), \
             mock.patch.object(flash_mod.os.path, "exists", return_value=True), \
             mock.patch.object(flash_mod, "_copy_uf2", side_effect=fake_copy_uf2), \
             mock.patch.object(flash_mod, "find_boards", return_value=[
                 {"serial": board.serial, "tty": board.tty}]):
            with self.assertRaises(FlashError):
                flash_mod.flash_board(board, build_id="cafef00d", uf2="/fake/deskhop.uf2")

    def test_reopen_stopiteration_becomes_flash_error(self):
        """Finding 3 (fix round 1): if the board vanishes again in the gap
        between reappeared() polling true and the fresh find_boards() call
        that resolves its tty, that must be a FlashError naming the
        serial, not a bare StopIteration."""
        mount_state = self._mount_state()
        board = FakeFlashFullBoard(
            build_id_after_flash="cafef00d", mount_state=mount_state,
            new_tty="/dev/cu.fakeA")

        def fake_copy_uf2(volume, uf2):
            mount_state["deskhop"] = False

        find_boards_calls = {"n": 0}

        def find_boards_then_vanish():
            find_boards_calls["n"] += 1
            if find_boards_calls["n"] <= 1:
                return [{"serial": board.serial, "tty": board.tty}]
            return []  # gone by the time the tty is re-resolved

        with mock.patch.object(flash_mod.time, "sleep", lambda s: None), \
             mock.patch.object(flash_mod.os.path, "isdir",
                                side_effect=self._fake_isdir(mount_state)), \
             mock.patch.object(flash_mod.os.path, "exists", return_value=True), \
             mock.patch.object(flash_mod, "_copy_uf2", side_effect=fake_copy_uf2), \
             mock.patch.object(flash_mod, "find_boards",
                                side_effect=find_boards_then_vanish):
            with self.assertRaises(FlashError) as ctx:
                flash_mod.flash_board(board, build_id="cafef00d", uf2="/fake/deskhop.uf2")

        self.assertIn(board.serial, str(ctx.exception))


import tempfile

import dhctl_lib.logcap as logcap_mod
from dhctl_lib.logcap import (
    CaptureResult, VALID_CATEGORIES, capture, parse_categories, session_dir,
    set_categories,
)


class TestParseCategories(unittest.TestCase):
    def test_comma_separated(self):
        self.assertEqual(parse_categories("usb,hidin"), ["usb", "hidin"])

    def test_strips_whitespace(self):
        self.assertEqual(parse_categories(" usb , hidin "), ["usb", "hidin"])

    def test_all_expands_to_keyword(self):
        self.assertEqual(parse_categories("all"), ["all"])

    def test_empty_is_empty_list(self):
        self.assertEqual(parse_categories(""), [])

    def test_rejects_unknown_category(self):
        with self.assertRaises(ValueError):
            parse_categories("usb,nonsense")

    def test_rejects_unknown_category_names_the_valid_ones(self):
        """A typo like "hidn" must fail loudly and usefully, not just
        raise -- the message should list what IS valid so a human can spot
        the typo immediately."""
        with self.assertRaises(ValueError) as ctx:
            parse_categories("hidn")
        message = str(ctx.exception)
        self.assertIn("hidn", message)
        for cat in VALID_CATEGORIES:
            self.assertIn(cat, message)


class TestSessionDir(unittest.TestCase):
    def test_creates_directory_under_repo_root_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(logcap_mod, "REPO_ROOT", tmp):
                path = session_dir("myrun")

            self.assertTrue(os.path.isdir(path))
            self.assertEqual(os.path.dirname(path), os.path.join(tmp, "logs"))
            self.assertTrue(os.path.basename(path).endswith("-myrun"))

    def test_name_is_embedded_verbatim(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(logcap_mod, "REPO_ROOT", tmp):
                path = session_dir("board-b-usb-state")

            self.assertTrue(os.path.basename(path).endswith("-board-b-usb-state"))

    def test_same_name_in_immediate_succession_gets_distinct_directories(self):
        """Finding 2 (review round 1): a second-granularity timestamp plus
        exist_ok=True silently returns the SAME path for two same-name
        sessions started within one second, and the second run's files
        overwrite/interleave with the first's -- plausible in a scripted
        bring-up loop, which is exactly how this tool gets used. Force the
        collision directly (rather than relying on both calls landing in
        the same microsecond, which is unlikely but not impossible) by
        pre-creating the directory session_dir() is about to pick."""
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(logcap_mod, "REPO_ROOT", tmp):
                first = session_dir("myrun")
                # Simulate a second call landing on the exact same
                # timestamp+name by pre-creating that path, then confirm
                # session_dir still returns something new and distinct.
                with mock.patch.object(
                        logcap_mod.datetime, "datetime",
                        _StubDatetime(reuse_now=logcap_mod.datetime.datetime.now())):
                    collided_base = session_dir("myrun")
                    second = session_dir("myrun")

            self.assertNotEqual(first, second)
            self.assertNotEqual(collided_base, second)
            self.assertTrue(os.path.isdir(first))
            self.assertTrue(os.path.isdir(collided_base))
            self.assertTrue(os.path.isdir(second))

    def test_rejects_name_containing_a_path_separator(self):
        """Finding 3 (review round 1): session_dir(name) must not let a
        name like "../../escaped" resolve outside REPO_ROOT/logs. Chosen
        fix: reject outright (os.path.basename(name) != name) rather than
        silently stripping -- a caller passing a path-like name almost
        certainly has a bug worth surfacing, not papering over."""
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(logcap_mod, "REPO_ROOT", tmp):
                with self.assertRaises(ValueError):
                    session_dir("../../escaped")
                with self.assertRaises(ValueError):
                    session_dir("sub/dir")
                with self.assertRaises(ValueError):
                    session_dir("")


class _StubDatetime:
    """Stand-in for the datetime.datetime class returning a fixed `now()`,
    used only to force two session_dir() calls onto the identical
    timestamp so the collision-suffix path can be exercised
    deterministically instead of depending on real clock granularity."""

    def __init__(self, reuse_now):
        self._now = reuse_now

    def now(self):
        return self._now


class FakeLogBoard(Board):
    """A Board whose command()/read_lines() are fully scripted and
    instrumented, rather than reusing the shared FakeBoard fixture: this
    module needs to prove an *ordering* (all setup for every board, then a
    drain for every board, then recording), and that requires each
    read_lines() call to return different content depending on how many
    times it has already been called -- something FakeBoard's single
    shared queue cannot express.

    `events` is a list shared across every board in a test, so the whole
    fleet's interleaving can be inspected.
    """

    def __init__(self, tty, role, drain_lines, capture_lines, events,
                 capture_raises=None):
        super().__init__(tty=tty, serial="FAKE-" + role)
        self.role = role
        self.sent = []
        self._drain_lines = list(drain_lines)
        self._capture_lines = list(capture_lines)
        self._events = events
        self._read_lines_calls = 0
        # If set, the SECOND read_lines() call (the recording call, not
        # the drain call) raises this instead of yielding capture_lines --
        # used to prove a dead stream mid-capture is reported, not
        # swallowed. See TestCapture.test_pump_exception_is_recorded_on_result.
        self._capture_raises = capture_raises

    def open(self):
        pass

    def close(self):
        pass

    def command(self, cmd, timeout=2.0):
        self.sent.append(cmd)
        self._events.append(("cmd", self.role, cmd))
        return Reply(ok=True)

    def read_lines(self, timeout, phase="capture"):
        self._read_lines_calls += 1
        call_index = self._read_lines_calls
        self._events.append(("read_lines_start", self.role, call_index))
        if call_index != 1 and self._capture_raises is not None:
            raise self._capture_raises
        lines = self._drain_lines if call_index == 1 else self._capture_lines
        for line in lines:
            self._events.append(("yield", self.role, line))
            yield line


class TestSetCategories(unittest.TestCase):
    def test_resets_mask_before_enabling_requested_categories(self):
        """Lesson 1: the mask must never be assumed. Every call must reset
        to all-off first, then enable only what was requested -- not just
        enable what was asked for on top of whatever was already set."""
        b = FakeLogBoard("/dev/cu.fakeA", "A", [], [], [])
        set_categories(b, ["usb", "state"])
        self.assertEqual(b.sent, ["log all off", "log usb on", "log state on"])

    def test_empty_categories_still_resets_the_mask(self):
        b = FakeLogBoard("/dev/cu.fakeA", "A", [], [], [])
        set_categories(b, [])
        self.assertEqual(b.sent, ["log all off"])


class TestCaptureDuplicateTty(unittest.TestCase):
    def test_raises_before_touching_either_board(self):
        """Lesson 3: two readers on one tty steal each other's bytes and
        produce output that looks like a firmware defect. capture() must
        refuse outright, and must not have sent anything to either board
        first."""
        events = []
        a = FakeLogBoard("/dev/cu.shared", "A", [], [], events)
        b = FakeLogBoard("/dev/cu.shared", "B", [], [], events)

        with self.assertRaises(ValueError) as ctx:
            capture({"A": a, "B": b}, out_dir="/nonexistent",
                    categories=["usb"], duration=0.05)

        self.assertIn("/dev/cu.shared", str(ctx.exception))
        self.assertEqual(a.sent, [])
        self.assertEqual(b.sent, [])

    def test_different_ttys_are_fine(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = []
            a = FakeLogBoard("/dev/cu.fakeA", "A", [], [], events)
            b = FakeLogBoard("/dev/cu.fakeB", "B", [], [], events)
            capture({"A": a, "B": b}, out_dir=tmp, categories=["usb"],
                    duration=0.05)
            # No exception; both boards got their mask reset.
            self.assertIn("log all off", a.sent)
            self.assertIn("log all off", b.sent)


class TestCaptureSetupOrdering(unittest.TestCase):
    def test_all_setup_and_drain_precede_on_ready_and_recording(self):
        """Lesson 2: the HID descriptor dump fires at USB mount time. If
        any board's category setup or stale-buffer drain were still
        pending when a caller invited a human to plug in a device, the
        single most useful diagnostic could be missed silently. capture()
        must finish EVERY board's setup and drain before on_ready fires,
        and on_ready must fire before any board starts the recording
        read_lines() call."""
        events = []
        a = FakeLogBoard("/dev/cu.fakeA", "A",
                          drain_lines=["[1] stale from A"],
                          capture_lines=["[2] USB: real A line"],
                          events=events)
        b = FakeLogBoard("/dev/cu.fakeB", "B",
                          drain_lines=["[1] stale from B"],
                          capture_lines=["[2] USB: real B line"],
                          events=events)

        ready_calls = []

        def on_ready():
            ready_calls.append(len(events))

        with tempfile.TemporaryDirectory() as tmp:
            capture({"A": a, "B": b}, out_dir=tmp, categories=["usb"],
                    duration=0.05, on_ready=on_ready, settle=0.01)

        self.assertEqual(len(ready_calls), 1)
        ready_index = ready_calls[0]

        # Everything before on_ready must be a "cmd" or a first (drain)
        # read_lines/yield -- never a second-call (recording) event.
        before = events[:ready_index]
        after = events[ready_index:]

        # No drain-phase board yielded its *capture* line, and no board's
        # second (recording) read_lines() call started, before on_ready.
        self.assertNotIn(("yield", "A", "[2] USB: real A line"), before)
        self.assertNotIn(("yield", "B", "[2] USB: real B line"), before)
        self.assertNotIn(("read_lines_start", "A", 2), before)
        self.assertNotIn(("read_lines_start", "B", 2), before)

        # And the stale drain content for both boards was already consumed
        # (both boards' first read_lines() call happened) before on_ready.
        self.assertIn(("read_lines_start", "A", 1), before)
        self.assertIn(("read_lines_start", "B", 1), before)

        # Mask setup for both boards also happened before on_ready.
        self.assertIn(("cmd", "A", "log all off"), before)
        self.assertIn(("cmd", "B", "log all off"), before)

        self.assertTrue(after)  # recording did happen after on_ready


class TestCapture(unittest.TestCase):
    def test_writes_one_file_per_role_with_captured_lines(self):
        events = []
        a = FakeLogBoard("/dev/cu.fakeA", "A", drain_lines=[],
                          capture_lines=["[1] USB: hello", "[2] STATE: world"],
                          events=events)

        with tempfile.TemporaryDirectory() as tmp:
            results = capture({"A": a}, out_dir=tmp, categories=["usb"],
                               duration=0.05)

            self.assertEqual(set(results.keys()), {"A"})
            result = results["A"]
            self.assertIsInstance(result, CaptureResult)
            self.assertEqual(result.path, os.path.join(tmp, "board-a.log"))
            self.assertTrue(os.path.isfile(result.path))
            with open(result.path) as fh:
                content = fh.read()
            self.assertEqual(
                content, "[1] USB: hello\n[2] STATE: world\n")
            self.assertEqual(result.lost, 0)

    def test_counts_lost_bytes_without_hiding_the_line(self):
        """Lesson 4: a LOST: line means the ring overflowed and the
        capture is incomplete. It must still appear in the file (nothing
        is hidden from the raw log) but its count must also be surfaced
        on the result so a caller doesn't have to go hunting for it in a
        multi-thousand-line file."""
        events = []
        a = FakeLogBoard(
            "/dev/cu.fakeA", "A", drain_lines=[],
            capture_lines=[
                "[1] USB: hello",
                "[2] LOST: 42 bytes (core0)",
                "[3] LOST: 8 bytes (core1)",
            ],
            events=events)

        with tempfile.TemporaryDirectory() as tmp:
            results = capture({"A": a}, out_dir=tmp, categories=["usb"],
                               duration=0.05)

            self.assertEqual(results["A"].lost, 50)
            with open(results["A"].path) as fh:
                content = fh.read()
            self.assertIn("LOST: 42 bytes", content)
            self.assertIn("LOST: 8 bytes", content)

    def test_role_used_lowercase_in_filename(self):
        events = []
        b = FakeLogBoard("/dev/cu.fakeB", "B", drain_lines=[],
                          capture_lines=[], events=events)
        with tempfile.TemporaryDirectory() as tmp:
            results = capture({"B": b}, out_dir=tmp, categories=[],
                               duration=0.05)
        self.assertEqual(results["B"].path, os.path.join(tmp, "board-b.log"))

    def test_pump_exception_is_recorded_on_result_not_swallowed(self):
        """Finding 1 (review round 1): if board.read_lines() raises during
        the recording phase -- e.g. an OSError from a board resetting
        mid-capture, which board.py's own docstring treats as routine --
        the _pump thread must not just die silently. Left unhandled, the
        daemon thread's exception vanishes, result.lost stays at its
        initial 0, and t.join() returns as if nothing happened: the
        caller would read a truncated capture as a clean, complete one.
        That must be impossible -- .error must be set, and .lost must be
        None (unknown), not 0 (a specific, wrong, falsely-reassuring
        answer)."""
        events = []
        boom = OSError(6, "Device not configured")
        a = FakeLogBoard(
            "/dev/cu.fakeA", "A", drain_lines=[], capture_lines=[],
            events=events, capture_raises=boom)

        with tempfile.TemporaryDirectory() as tmp:
            results = capture({"A": a}, out_dir=tmp, categories=["usb"],
                               duration=0.05)

        result = results["A"]
        self.assertIs(result.error, boom)
        self.assertIsNone(result.lost)
        # And a caller must be able to tell this apart from success using
        # only the fields on the result -- a clean run always has
        # error=None.
        self.assertIsNotNone(result.error)


class TestCaptureDetectsBoardVanishingMidCapture(unittest.TestCase):
    """Finding F2 (final review), end to end: board.py's read_lines() used
    to return cleanly (no exception) both when the requested window
    genuinely elapsed AND when the underlying stream died via OSError --
    e.g. a board watchdog-reset mid-capture. That made a capture cut short
    by a vanishing board indistinguishable from one that simply finished
    on schedule: lost=0, error=None, is_complete()==True, for a log that
    silently stops after a fraction of the requested duration.

    Uses a real Board (read_lines()/_next_line() NOT overridden) with
    os.read monkeypatched against wall-clock phases, rather than
    FakeLogBoard (whose scripted read_lines() bypasses _next_line and so
    the pre-fix generic exception handling in _pump already reported it
    correctly -- see test_pump_exception_is_recorded_on_result_not_swallowed
    above). This test exercises the actual fix in board.py, not just the
    pre-existing safety net in logcap.py.
    """

    def test_board_dying_seconds_into_a_much_longer_capture_is_incomplete(self):
        class _RealReadLinesBoard(Board):
            def open(self):
                pass

            def close(self):
                pass

            def command(self, cmd, timeout=2.0):
                return Reply(ok=True)

        board = _RealReadLinesBoard(tty="/dev/cu.fakeA", serial="FAKE-A")
        board.role = "A"
        board._fd = 99

        # Phase 1 (~0.3s): drain's settle window -- no data, board fine,
        # BlockingIOError every attempt so the deadline is reached
        # cleanly. Phase 2: the stream is dead (OSError) for the rest of
        # the test -- simulating the board vanishing right as the actual
        # (duration=5.0s) recording phase begins, nowhere near its end.
        start = time.monotonic()

        def fake_read(fd, n):
            if time.monotonic() - start < 0.35:
                raise BlockingIOError()
            raise OSError(6, "Device not configured")

        import dhctl_lib.board as board_mod
        orig_read = board_mod.os.read
        board_mod.os.read = fake_read
        try:
            with tempfile.TemporaryDirectory() as tmp:
                results = capture({"A": board}, out_dir=tmp, categories=[],
                                   duration=5.0)
        finally:
            board_mod.os.read = orig_read

        result = results["A"]
        self.assertFalse(result.is_complete())
        self.assertIsNotNone(result.error)
        self.assertIsNone(result.lost)


class TestDrainStreamEndedNamesBoardAndPhase(unittest.TestCase):
    """Finding N1: a board whose stream dies during logcap's brief
    (~0.3s) pre-recording drain -- not the recording proper -- raises
    StreamEnded straight out of capture() itself, since the per-board
    CaptureResult dict doesn't even exist yet at that point (unlike a
    death during recording, which _pump already catches into
    CaptureResult.error; see the test above). That escape is exactly what
    let a traceback reach the terminal (cmd_log/cmd_session did not used
    to catch it -- see TestCaptureExceptionSurfacedByCLI for that half).

    This test covers the other half: the message itself. Board.read_lines()
    is shared by both the drain and the real recording, and used to say
    "capture window" unconditionally -- misleading here, since recording
    never even started. It must say "drain", and it must name which board
    died, which read_lines() alone cannot do (it has no notion of role) --
    that's _drain()'s job.
    """

    def test_stream_dying_during_drain_raises_with_board_and_drain_named(self):
        class _RealReadLinesBoard(Board):
            def open(self):
                pass

            def close(self):
                pass

            def command(self, cmd, timeout=2.0):
                return Reply(ok=True)

        board = _RealReadLinesBoard(tty="/dev/cu.fakeB", serial="FAKE-B")
        board.role = "B"
        board._fd = 99

        def fake_read(fd, n):
            # Dead from the very first read: the board is gone before the
            # drain's settle window even has a chance to elapse normally.
            raise OSError(6, "Device not configured")

        import dhctl_lib.board as board_mod
        orig_read = board_mod.os.read
        board_mod.os.read = fake_read
        try:
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(logcap_mod.StreamEnded) as ctx:
                    capture({"B": board}, out_dir=tmp, categories=[],
                            duration=5.0, settle=0.3)
        finally:
            board_mod.os.read = orig_read

        msg = str(ctx.exception)
        self.assertIn("board B", msg)
        self.assertIn("drain", msg)
        self.assertNotIn("capture window", msg)


class TestCaptureResultIsComplete(unittest.TestCase):
    """Finding (review round 2): `.lost = None` on a dead stream was an
    improvement over the stale-0 bug, but None is falsy in Python exactly
    like 0 -- so `if result.lost:` (the obvious, and previously the ONLY,
    completeness check) reads a dead stream the same as a clean capture.
    `is_complete()` is the one supported way to ask "can I trust this
    capture", and must be False for anything but the single clean
    combination."""

    def test_clean_capture_is_complete(self):
        r = CaptureResult(path="/tmp/x.log", lost=0, error=None)
        self.assertTrue(r.is_complete())

    def test_lost_bytes_is_not_complete(self):
        r = CaptureResult(path="/tmp/x.log", lost=42, error=None)
        self.assertFalse(r.is_complete())

    def test_dead_stream_is_not_complete(self):
        r = CaptureResult(path="/tmp/x.log", lost=None, error=OSError("boom"))
        self.assertFalse(r.is_complete())

    def test_both_error_and_lost_set_is_not_complete(self):
        """Belt-and-braces: even if a future code path somehow leaves a
        nonzero .lost alongside a set .error, that must still read as
        incomplete, not accidentally True via some other combination."""
        r = CaptureResult(path="/tmp/x.log", lost=7, error=OSError("boom"))
        self.assertFalse(r.is_complete())

    def test_bool_of_lost_alone_cannot_distinguish_clean_from_dead(self):
        """Documents the exact trap this predicate exists to close: a
        clean capture and a dead stream are BOTH falsy under `bool(.lost)`
        alone (0 and None are both falsy), so that check can never tell
        them apart -- but is_complete() can. If a future change makes
        is_complete() collapse back to `bool(result.lost)`, this test
        must fail."""
        clean = CaptureResult(path="/tmp/x.log", lost=0, error=None)
        dead = CaptureResult(path="/tmp/x.log", lost=None, error=OSError("boom"))

        # The trap: both are falsy, so this naive check cannot tell them
        # apart.
        self.assertEqual(bool(clean.lost), bool(dead.lost))
        self.assertFalse(bool(clean.lost))
        self.assertFalse(bool(dead.lost))

        # The fix: is_complete() tells them apart correctly.
        self.assertTrue(clean.is_complete())
        self.assertFalse(dead.is_complete())


from dhctl_lib.commands import build_parser


class TestArgParsing(unittest.TestCase):
    def test_flash_defaults_to_both_boards(self):
        args = build_parser().parse_args(["flash"])
        self.assertEqual(args.board, "both")

    def test_flash_accepts_single_board(self):
        args = build_parser().parse_args(["flash", "--board", "A"])
        self.assertEqual(args.board, "A")

    def test_cmd_requires_board_and_command(self):
        args = build_parser().parse_args(["cmd", "A", "whoami"])
        self.assertEqual(args.board, "A")
        self.assertEqual(args.command, "whoami")

    def test_log_has_duration_default(self):
        args = build_parser().parse_args(["log"])
        self.assertGreater(args.duration, 0)


import contextlib
import io

import dhctl_lib.commands as commands_mod


class _FakeCommandsBoard:
    """Stand-in Board for exercising commands.py's subcommand wiring
    without hardware. Every attribute a command function might read
    (tty/serial/role/version/build_id) is present; `close()` records
    itself so tests can assert every board handed back by discover()/
    require() actually gets closed -- on the success path AND on every
    error / early-return path, per Amendment 4."""

    def __init__(self, role, build_id="build123", reply=None):
        self.role = role
        self.tty = "/dev/cu.fake%s" % role
        self.serial = "SER-%s" % role
        self.version = "1.0"
        self.build_id = build_id
        self.closed = False
        self._reply = reply
        self.commands_sent = []

    def close(self):
        self.closed = True

    def command(self, cmd, timeout=2.0):
        self.commands_sent.append(cmd)
        return self._reply


class TestBoardsClosedOnEveryPath(unittest.TestCase):
    """Amendment 4: discover()/require() hand back OPEN boards and the
    CLI owns closing them -- on every path, including error paths and
    early returns. These tests never touch hardware: discover/require are
    replaced with fakes so only commands.py's own close-discipline is
    under test."""

    def test_cmd_boards_closes_boards_on_success(self):
        a = _FakeCommandsBoard("A")
        b = _FakeCommandsBoard("B")
        with mock.patch.object(commands_mod, "discover",
                                return_value={"A": a, "B": b}):
            with contextlib.redirect_stdout(io.StringIO()):
                rc = commands_mod.cmd_boards(argparse.Namespace())
        self.assertEqual(rc, 0)
        self.assertTrue(a.closed)
        self.assertTrue(b.closed)

    def test_cmd_doctor_closes_boards_on_build_mismatch_warning_path(self):
        """This is the exact live scenario on the bench right now: two
        boards on different builds. doctor must warn (not crash) AND must
        still close both boards."""
        a = _FakeCommandsBoard("A", build_id="a666b94")
        b = _FakeCommandsBoard("B", build_id="8e62fec-dirty")
        with mock.patch.object(commands_mod.shutil, "which",
                                return_value="/usr/bin/docker-compose"), \
             mock.patch.object(commands_mod.subprocess, "run",
                                return_value=mock.Mock(returncode=0, stdout="")), \
             mock.patch.object(commands_mod, "discover",
                                return_value={"A": a, "B": b}):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = commands_mod.cmd_doctor(argparse.Namespace())
        self.assertEqual(rc, 1)  # WARN => not ok
        self.assertIn("different builds", out.getvalue())
        self.assertTrue(a.closed)
        self.assertTrue(b.closed)

    def test_cmd_cmd_closes_board_when_reply_times_out(self):
        board = _FakeCommandsBoard("A", reply=None)
        with mock.patch.object(commands_mod, "require",
                                return_value={"A": board}):
            with contextlib.redirect_stdout(io.StringIO()), \
                 contextlib.redirect_stderr(io.StringIO()):
                rc = commands_mod.cmd_cmd(
                    argparse.Namespace(board="A", command="whoami"))
        self.assertEqual(rc, 1)
        self.assertTrue(board.closed)

    def test_cmd_cmd_closes_board_when_reply_is_error(self):
        board = _FakeCommandsBoard("A", reply=Reply(ok=False, error="bad command"))
        with mock.patch.object(commands_mod, "require",
                                return_value={"A": board}):
            with contextlib.redirect_stdout(io.StringIO()), \
                 contextlib.redirect_stderr(io.StringIO()):
                rc = commands_mod.cmd_cmd(
                    argparse.Namespace(board="A", command="bogus"))
        self.assertEqual(rc, 1)
        self.assertTrue(board.closed)

    def test_cmd_flash_closes_boards_when_second_board_fails_to_flash(self):
        a = _FakeCommandsBoard("A")
        b = _FakeCommandsBoard("B")

        def fake_flash_board(board, build_id):
            if board.role == "B":
                raise commands_mod.flashmod.FlashError("board B wedged")

        with mock.patch.object(commands_mod.buildmod, "build",
                                return_value="newbuild"), \
             mock.patch.object(commands_mod, "require",
                                return_value={"A": a, "B": b}), \
             mock.patch.object(commands_mod.flashmod, "flash_board",
                                side_effect=fake_flash_board):
            with contextlib.redirect_stdout(io.StringIO()), \
                 contextlib.redirect_stderr(io.StringIO()):
                rc = commands_mod.cmd_flash(
                    argparse.Namespace(board="both", skip_build=False))
        self.assertEqual(rc, 1)
        self.assertTrue(a.closed)
        self.assertTrue(b.closed)

    def test_cmd_log_closes_boards_after_capture(self):
        a = _FakeCommandsBoard("A")
        result = CaptureResult(path="/tmp/board-a.log", lost=0, error=None)
        with mock.patch.object(commands_mod, "require",
                                return_value={"A": a}), \
             mock.patch.object(commands_mod.logcap, "session_dir",
                                return_value="/tmp/fake-session"), \
             mock.patch.object(commands_mod.logcap, "capture",
                                return_value={"A": result}):
            with contextlib.redirect_stdout(io.StringIO()):
                rc = commands_mod.cmd_log(argparse.Namespace(
                    board="A", cat="", duration=1.0, name="t", echo=False))
        self.assertEqual(rc, 0)
        self.assertTrue(a.closed)

    def test_cmd_selftest_closes_boards_after_failures(self):
        a = _FakeCommandsBoard("A", reply=None)  # every command times out
        b = _FakeCommandsBoard("B", reply=None)
        with mock.patch.object(commands_mod, "require",
                                return_value={"A": a, "B": b}):
            with contextlib.redirect_stdout(io.StringIO()):
                rc = commands_mod.cmd_selftest(argparse.Namespace())
        self.assertEqual(rc, 1)
        self.assertTrue(a.closed)
        self.assertTrue(b.closed)


class TestCmdFlashSkipBuild(unittest.TestCase):
    """Finding F4 (final review): `flash --skip-build` used to call
    git_build_id() fresh, which describes the CURRENT working tree, not
    necessarily the tree that produced the already-built .uf2. Edit one
    file after building (still "clean" relative to nothing, but the image
    on disk now differs from what git reports) and the expected id no
    longer matches what the board correctly reports, so flash_board()
    raises a false "the flash did not take effect" -- aborting before the
    second board. --skip-build now reads back the id build() itself
    recorded (buildmod.read_build_id()) instead."""

    def test_skip_build_uses_read_build_id_not_git_build_id(self):
        a = _FakeCommandsBoard("A", build_id="recorded123")
        b = _FakeCommandsBoard("B", build_id="recorded123")

        with mock.patch.object(commands_mod.buildmod, "read_build_id",
                                return_value="recorded123") as read_mock, \
             mock.patch.object(commands_mod.buildmod, "git_build_id",
                                side_effect=AssertionError(
                                    "skip-build must not re-derive from "
                                    "git")), \
             mock.patch.object(commands_mod, "require",
                                return_value={"A": a, "B": b}), \
             mock.patch.object(commands_mod.flashmod, "flash_board",
                                return_value=None):
            with contextlib.redirect_stdout(io.StringIO()):
                rc = commands_mod.cmd_flash(
                    argparse.Namespace(board="both", skip_build=True))

        self.assertEqual(rc, 0)
        read_mock.assert_called_once()

    def test_skip_build_with_no_recorded_id_fails_cleanly_not_via_git(self):
        """FIX requirement, explicit: if the recorded id is missing,
        --skip-build must fail with a clear message telling the user to
        build first -- never silently fall back to git_build_id()."""
        with mock.patch.object(commands_mod.buildmod, "read_build_id",
                                side_effect=commands_mod.buildmod.BuildError(
                                    "no recorded build id")), \
             mock.patch.object(commands_mod, "require",
                                side_effect=AssertionError(
                                    "must fail before touching hardware")):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = commands_mod.cmd_flash(
                    argparse.Namespace(board="both", skip_build=True))

        self.assertEqual(rc, 1)
        self.assertIn("BUILD FAILED", err.getvalue())
        # git_build_id() wrapping its own CalledProcessError in BuildError
        # (the F4 BUNDLE item) is covered directly by
        # TestGitBuildIdErrorHandling.test_git_failure_becomes_build_error.


class TestCmdSessionUsesFlashedBuildId(unittest.TestCase):
    """Finding F9 (final review): cmd_session used to call git_build_id()
    again for session.json after cmd_flash already determined (and built)
    one. If the tree changes in the gap between the two calls, the
    recorded metadata would describe a DIFFERENT tree than the firmware
    actually flashed. Reading back buildmod.read_build_id() -- the id
    build() recorded for the flash cmd_flash just performed -- instead of
    re-deriving means session.json always describes what's actually
    running."""

    def test_session_json_records_the_flashed_build_id(self):
        a = _FakeCommandsBoard("A", build_id="flashed789")
        b = _FakeCommandsBoard("B", build_id="flashed789")
        written = {}

        class _Ctx:
            def __enter__(self_inner):
                return self_inner
            def __exit__(self_inner, *exc):
                return False
            def write(self_inner, s):
                written["data"] = written.get("data", "") + s

        with mock.patch.object(commands_mod, "cmd_flash", return_value=0), \
             mock.patch.object(commands_mod, "require",
                                return_value={"A": a, "B": b}), \
             mock.patch.object(commands_mod.logcap, "session_dir",
                                return_value="/tmp/fake-session"), \
             mock.patch.object(commands_mod.buildmod, "read_build_id",
                                return_value="flashed789") as read_mock, \
             mock.patch.object(commands_mod.buildmod, "git_build_id",
                                side_effect=AssertionError(
                                    "session must not re-derive from git")), \
             mock.patch.object(commands_mod.logcap, "capture",
                                return_value={
                                    "A": CaptureResult(path="/tmp/a.log"),
                                    "B": CaptureResult(path="/tmp/b.log"),
                                }), \
             mock.patch("builtins.open", lambda *a_, **kw_: _Ctx()):
            with contextlib.redirect_stdout(io.StringIO()):
                rc = commands_mod.cmd_session(argparse.Namespace(
                    name="t", cat="usb,state", duration=5.0))

        self.assertEqual(rc, 0)
        read_mock.assert_called_once()
        self.assertIn('"git_sha": "flashed789"', written.get("data", ""))


class TestCaptureResultSurfacedByCLI(unittest.TestCase):
    """Amendment 1: capture() returns {role: CaptureResult}, not {role:
    path}, and a result that is not is_complete() (lost bytes, or a dead
    stream) must be surfaced as a clear warning, never printed as if it
    were an ordinary path. `.lost` alone must never be the check used --
    only is_complete()."""

    def test_cmd_log_prints_path_for_a_complete_capture(self):
        a = _FakeCommandsBoard("A")
        result = CaptureResult(path="/tmp/board-a.log", lost=0, error=None)
        with mock.patch.object(commands_mod, "require",
                                return_value={"A": a}), \
             mock.patch.object(commands_mod.logcap, "session_dir",
                                return_value="/tmp/fake-session"), \
             mock.patch.object(commands_mod.logcap, "capture",
                                return_value={"A": result}):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = commands_mod.cmd_log(argparse.Namespace(
                    board="A", cat="", duration=1.0, name="t", echo=False))
        self.assertEqual(rc, 0)
        self.assertIn("/tmp/board-a.log", out.getvalue())
        self.assertNotIn("WARNING", out.getvalue())

    def test_cmd_log_warns_and_fails_when_capture_lost_bytes(self):
        a = _FakeCommandsBoard("A")
        result = CaptureResult(path="/tmp/board-a.log", lost=42, error=None)
        with mock.patch.object(commands_mod, "require",
                                return_value={"A": a}), \
             mock.patch.object(commands_mod.logcap, "session_dir",
                                return_value="/tmp/fake-session"), \
             mock.patch.object(commands_mod.logcap, "capture",
                                return_value={"A": result}):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = commands_mod.cmd_log(argparse.Namespace(
                    board="A", cat="", duration=1.0, name="t", echo=False))
        self.assertEqual(rc, 1)
        self.assertIn("WARNING", out.getvalue())
        self.assertIn("/tmp/board-a.log", out.getvalue())

    def test_cmd_log_warns_and_fails_when_stream_died(self):
        """lost=None (a dead stream) must not be mistaken for a clean
        capture the way `if result.lost:` would (None is falsy, same as
        0) -- the CLI must go through is_complete()."""
        a = _FakeCommandsBoard("A")
        result = CaptureResult(path="/tmp/board-a.log", lost=None,
                                error=OSError("board vanished"))
        with mock.patch.object(commands_mod, "require",
                                return_value={"A": a}), \
             mock.patch.object(commands_mod.logcap, "session_dir",
                                return_value="/tmp/fake-session"), \
             mock.patch.object(commands_mod.logcap, "capture",
                                return_value={"A": result}):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = commands_mod.cmd_log(argparse.Namespace(
                    board="A", cat="", duration=1.0, name="t", echo=False))
        self.assertEqual(rc, 1)
        self.assertIn("WARNING", out.getvalue())

    def test_cmd_log_passes_echo_kwarg_not_follow(self):
        """Amendment 2: the capture() kwarg is `echo`, not `follow`."""
        a = _FakeCommandsBoard("A")
        result = CaptureResult(path="/tmp/board-a.log", lost=0, error=None)
        captured_kwargs = {}

        def fake_capture(*args, **kwargs):
            captured_kwargs.update(kwargs)
            return {"A": result}

        with mock.patch.object(commands_mod, "require",
                                return_value={"A": a}), \
             mock.patch.object(commands_mod.logcap, "session_dir",
                                return_value="/tmp/fake-session"), \
             mock.patch.object(commands_mod.logcap, "capture",
                                side_effect=fake_capture):
            with contextlib.redirect_stdout(io.StringIO()):
                commands_mod.cmd_log(argparse.Namespace(
                    board="A", cat="", duration=1.0, name="t", echo=True))
        self.assertIn("echo", captured_kwargs)
        self.assertTrue(captured_kwargs["echo"])
        self.assertNotIn("follow", captured_kwargs)


class TestCaptureExceptionSurfacedByCLI(unittest.TestCase):
    """Finding N1: logcap.capture() can raise StreamEnded (or, defensively,
    OSError) directly -- before any CaptureResult exists to report -- if a
    board's stream dies during category setup or the pre-recording drain
    window (see logcap._drain and TestDrainStreamEndedNamesBoardAndPhase).
    Neither cmd_log nor cmd_session used to catch that, so it reached the
    terminal as a raw traceback despite the nonzero exit code already being
    correct -- this tool's contract is a status code AND a readable
    message on every path, never a stack trace. Board.close() still being
    called (via the outer try/finally) matters just as much here as on any
    other error path.
    """

    def test_cmd_log_reports_streamended_cleanly_instead_of_raising(self):
        a = _FakeCommandsBoard("A")
        with mock.patch.object(commands_mod, "require",
                                return_value={"A": a}), \
             mock.patch.object(commands_mod.logcap, "session_dir",
                                return_value="/tmp/fake-session"), \
             mock.patch.object(commands_mod.logcap, "capture",
                                side_effect=commands_mod.StreamEnded(
                                    "board A: board stream ended before "
                                    "the 0.3s drain window elapsed")):
            out = io.StringIO()
            err = io.StringIO()
            with contextlib.redirect_stdout(out), \
                 contextlib.redirect_stderr(err):
                rc = commands_mod.cmd_log(argparse.Namespace(
                    board="A", cat="", duration=1.0, name="t", echo=False))
        self.assertEqual(rc, 1)
        self.assertIn("board A", err.getvalue())
        self.assertTrue(a.closed)

    def test_cmd_log_reports_oserror_from_capture_cleanly(self):
        """Defensive catch: an OSError escaping capture() (e.g. from
        set_categories()'s board.command() writing to a now-dead fd) must
        be reported the same clean way, not left to propagate."""
        a = _FakeCommandsBoard("A")
        with mock.patch.object(commands_mod, "require",
                                return_value={"A": a}), \
             mock.patch.object(commands_mod.logcap, "session_dir",
                                return_value="/tmp/fake-session"), \
             mock.patch.object(commands_mod.logcap, "capture",
                                side_effect=OSError(6, "Device not configured")):
            out = io.StringIO()
            err = io.StringIO()
            with contextlib.redirect_stdout(out), \
                 contextlib.redirect_stderr(err):
                rc = commands_mod.cmd_log(argparse.Namespace(
                    board="A", cat="", duration=1.0, name="t", echo=False))
        self.assertEqual(rc, 1)
        self.assertTrue(a.closed)

    def test_cmd_session_reports_streamended_cleanly_instead_of_raising(self):
        a = _FakeCommandsBoard("A")
        b = _FakeCommandsBoard("B")
        with mock.patch.object(commands_mod, "cmd_flash", return_value=0), \
             mock.patch.object(commands_mod, "require",
                                return_value={"A": a, "B": b}), \
             mock.patch.object(commands_mod.logcap, "session_dir",
                                return_value="/tmp/fake-session"), \
             mock.patch.object(commands_mod.buildmod, "read_build_id",
                                return_value="build1"), \
             mock.patch.object(commands_mod.logcap, "capture",
                                side_effect=commands_mod.StreamEnded(
                                    "board B: board stream ended before "
                                    "the 0.3s drain window elapsed")), \
             mock.patch("builtins.open", mock.mock_open()):
            out = io.StringIO()
            err = io.StringIO()
            with contextlib.redirect_stdout(out), \
                 contextlib.redirect_stderr(err):
                rc = commands_mod.cmd_session(argparse.Namespace(
                    name="t", cat="usb,state", duration=5.0))
        self.assertEqual(rc, 1)
        self.assertIn("board B", err.getvalue())
        self.assertTrue(a.closed)
        self.assertTrue(b.closed)


class TestSessionReadyOrdering(unittest.TestCase):
    """Amendment 3: capture() does category setup and stale-buffer drain
    internally, then calls on_ready, then starts recording. cmd_session
    must never print "READY" before calling capture() -- it must hand the
    READY print IN as on_ready, so a person is never invited to touch
    hardware while log categories are still off."""

    def test_ready_message_is_wired_as_on_ready_not_printed_early(self):
        boards = {"A": _FakeCommandsBoard("A"), "B": _FakeCommandsBoard("B")}
        results = {
            "A": CaptureResult(path="/tmp/board-a.log", lost=0, error=None),
            "B": CaptureResult(path="/tmp/board-b.log", lost=0, error=None),
        }
        captured = {}

        def fake_capture(boards_arg, out_dir, categories, duration, **kwargs):
            captured["on_ready"] = kwargs.get("on_ready")
            return results

        with mock.patch.object(commands_mod, "cmd_flash", return_value=0), \
             mock.patch.object(commands_mod, "require", return_value=boards), \
             mock.patch.object(commands_mod.logcap, "session_dir",
                                return_value="/tmp/fake-session"), \
             mock.patch.object(commands_mod.buildmod, "read_build_id",
                                return_value="deadbeef"), \
             mock.patch.object(commands_mod.logcap, "capture",
                                side_effect=fake_capture), \
             mock.patch("builtins.open", mock.mock_open()):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = commands_mod.cmd_session(argparse.Namespace(
                    name="t", cat="usb,state", duration=5.0))
                printed_before_on_ready_fires = out.getvalue()

                # capture() was actually called and handed a real on_ready
                # callable.
                on_ready = captured.get("on_ready")
                self.assertIsNotNone(on_ready)
                self.assertTrue(callable(on_ready))
                # Nothing printed by cmd_session itself up to this point
                # (on_ready was never invoked by the fake capture()) mentions
                # READY -- proving the print lives inside on_ready, not ahead
                # of the capture() call.
                self.assertNotIn("READY", printed_before_on_ready_fires)

                # Invoking the callback that was actually wired in does
                # produce the readiness message -- proving it's the real
                # one, not a no-op.
                on_ready()
                self.assertIn("READY", out.getvalue())

        self.assertEqual(rc, 0)
        self.assertTrue(boards["A"].closed)
        self.assertTrue(boards["B"].closed)


class TestUf2PathIsDebugBuildDir(unittest.TestCase):
    """Amendment 5: UF2_PATH must point into build_debug/, never a bare
    build/ -- that directory belongs to the production (DH_DEBUG=OFF)
    build and dhctl must never touch it."""

    def test_uf2_path_uses_build_debug_directory(self):
        self.assertIn(os.sep + "build_debug" + os.sep, commands_mod.buildmod.UF2_PATH)
        self.assertNotIn(os.sep + "build" + os.sep, commands_mod.buildmod.UF2_PATH)


class TestDurationValidation(unittest.TestCase):
    """Fix round 1, Finding 1: capture(..., duration<=0, ...) returns
    almost immediately (just settle + drain) with an empty file and
    is_complete() == True, so a nonsense --duration used to print a
    normal "A -> <path>" line and exit 0. Both cmd_log and cmd_session
    must reject a non-positive --duration up front -- matching the
    existing --cat validation's behaviour of stderr + exit 2 -- and must
    do so before any hardware is touched (require()/discover()/flash()
    must never be reached)."""

    def _must_not_be_called(self, *args, **kwargs):
        raise AssertionError(
            "hardware/board access must not happen once --duration is "
            "rejected")

    def test_cmd_log_rejects_zero_duration(self):
        with mock.patch.object(commands_mod, "require",
                                side_effect=self._must_not_be_called):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = commands_mod.cmd_log(argparse.Namespace(
                    board="A", cat="", duration=0.0, name="t", echo=False))
        self.assertEqual(rc, 2)
        self.assertIn("--duration", err.getvalue())

    def test_cmd_log_rejects_negative_duration(self):
        with mock.patch.object(commands_mod, "require",
                                side_effect=self._must_not_be_called):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = commands_mod.cmd_log(argparse.Namespace(
                    board="B", cat="usb", duration=-5.0, name="t",
                    echo=False))
        self.assertEqual(rc, 2)
        self.assertIn("--duration", err.getvalue())

    def test_cmd_log_rejects_infinite_duration(self):
        """Finding F3 (final review, promoted from deferred): `duration <=
        0` is False for both inf and nan, so `--duration inf` slipped
        through the old check entirely. deadline = time.time() + inf is
        never reached, _pump's thread never returns, and capture()'s
        t.join() (no timeout of its own) hangs forever -- in a tool whose
        headline guarantee is that it never blocks. This must be rejected
        exactly like a non-positive duration, before any hardware is
        touched."""
        with mock.patch.object(commands_mod, "require",
                                side_effect=self._must_not_be_called):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = commands_mod.cmd_log(argparse.Namespace(
                    board="B", cat="usb", duration=float("inf"), name="t",
                    echo=False))
        self.assertEqual(rc, 2)
        self.assertIn("--duration", err.getvalue())

    def test_cmd_log_rejects_nan_duration(self):
        """nan also passes `duration <= 0` (nan compares False against
        everything), so it needs the same explicit rejection as inf."""
        with mock.patch.object(commands_mod, "require",
                                side_effect=self._must_not_be_called):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = commands_mod.cmd_log(argparse.Namespace(
                    board="B", cat="usb", duration=float("nan"), name="t",
                    echo=False))
        self.assertEqual(rc, 2)
        self.assertIn("--duration", err.getvalue())

    def test_cmd_log_accepts_positive_duration(self):
        """Sanity check: the new validation must not reject legitimate
        input."""
        a = _FakeCommandsBoard("A")
        result = CaptureResult(path="/tmp/board-a.log", lost=0, error=None)
        with mock.patch.object(commands_mod, "require",
                                return_value={"A": a}), \
             mock.patch.object(commands_mod.logcap, "session_dir",
                                return_value="/tmp/fake-session"), \
             mock.patch.object(commands_mod.logcap, "capture",
                                return_value={"A": result}):
            with contextlib.redirect_stdout(io.StringIO()):
                rc = commands_mod.cmd_log(argparse.Namespace(
                    board="A", cat="", duration=10.0, name="t", echo=False))
        self.assertEqual(rc, 0)

    def test_cmd_session_rejects_negative_duration_before_flashing(self):
        """The rejection must happen before cmd_flash() -- and therefore
        before flash_board() -- is ever called, so nonsense input never
        costs a person a real flash cycle."""
        with mock.patch.object(commands_mod, "cmd_flash",
                                side_effect=self._must_not_be_called), \
             mock.patch.object(commands_mod, "require",
                                side_effect=self._must_not_be_called):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = commands_mod.cmd_session(argparse.Namespace(
                    name="t", cat="usb,state", duration=-1.0))
        self.assertEqual(rc, 2)
        self.assertIn("--duration", err.getvalue())

    def test_cmd_session_rejects_zero_duration_before_flashing(self):
        with mock.patch.object(commands_mod, "cmd_flash",
                                side_effect=self._must_not_be_called), \
             mock.patch.object(commands_mod, "require",
                                side_effect=self._must_not_be_called):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = commands_mod.cmd_session(argparse.Namespace(
                    name="t", cat="usb,state", duration=0.0))
        self.assertEqual(rc, 2)
        self.assertIn("--duration", err.getvalue())

    def test_cmd_session_rejects_infinite_duration_before_flashing(self):
        """Finding F3: `session --duration inf` must be rejected before
        the flash that follows, exactly like a non-positive duration --
        not left to hang the whole tool at the capture() stage."""
        with mock.patch.object(commands_mod, "cmd_flash",
                                side_effect=self._must_not_be_called), \
             mock.patch.object(commands_mod, "require",
                                side_effect=self._must_not_be_called):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = commands_mod.cmd_session(argparse.Namespace(
                    name="t", cat="usb,state", duration=float("inf")))
        self.assertEqual(rc, 2)
        self.assertIn("--duration", err.getvalue())


class TestDoctorExitContract(unittest.TestCase):
    """Fix round 1, Finding 2 (the coordinator's own defect, inherited
    from the plan's reference code): doctor exits 0 ONLY when the
    environment is fully ready to run the loop. A WARN that does not
    affect the exit code is worse than no check at all -- it would let
    `flash`/`session` be attempted against an environment doctor already
    knew was broken. Covers: all-clear -> 0; a missing board -> nonzero;
    a build mismatch -> nonzero; a held tty (stale screen session) ->
    nonzero."""

    def test_all_clear_exits_zero(self):
        a = _FakeCommandsBoard("A", build_id="same")
        b = _FakeCommandsBoard("B", build_id="same")
        with mock.patch.object(commands_mod.shutil, "which",
                                return_value="/usr/bin/docker-compose"), \
             mock.patch.object(commands_mod.subprocess, "run",
                                return_value=mock.Mock(returncode=0, stdout="")), \
             mock.patch.object(commands_mod, "discover",
                                return_value={"A": a, "B": b}):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = commands_mod.cmd_doctor(argparse.Namespace())
        self.assertEqual(rc, 0)
        self.assertTrue(a.closed)
        self.assertTrue(b.closed)

    def test_missing_board_exits_nonzero(self):
        """Only board A responds; the loop needs both. This must not be
        a silent-exit-0 WARN."""
        a = _FakeCommandsBoard("A", build_id="same")
        with mock.patch.object(commands_mod.shutil, "which",
                                return_value="/usr/bin/docker-compose"), \
             mock.patch.object(commands_mod.subprocess, "run",
                                return_value=mock.Mock(returncode=0, stdout="")), \
             mock.patch.object(commands_mod, "discover",
                                return_value={"A": a}):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = commands_mod.cmd_doctor(argparse.Namespace())
        self.assertNotEqual(rc, 0)
        self.assertIn("only board(s)", out.getvalue())
        self.assertTrue(a.closed)

    def test_build_mismatch_exits_nonzero(self):
        a = _FakeCommandsBoard("A", build_id="aaa111")
        b = _FakeCommandsBoard("B", build_id="bbb222-dirty")
        with mock.patch.object(commands_mod.shutil, "which",
                                return_value="/usr/bin/docker-compose"), \
             mock.patch.object(commands_mod.subprocess, "run",
                                return_value=mock.Mock(returncode=0, stdout="")), \
             mock.patch.object(commands_mod, "discover",
                                return_value={"A": a, "B": b}):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = commands_mod.cmd_doctor(argparse.Namespace())
        self.assertNotEqual(rc, 0)
        self.assertIn("different builds", out.getvalue())

    def test_held_tty_exits_nonzero_even_with_two_matching_boards(self):
        """A stale `screen` session holding a board's tty means the loop
        cannot actually flash, even though both boards otherwise look
        healthy and matched -- this must not be exit-0."""
        a = _FakeCommandsBoard("A", build_id="same")
        b = _FakeCommandsBoard("B", build_id="same")

        def fake_run(cmd, **kwargs):
            if cmd[:1] == ["screen"]:
                return mock.Mock(
                    returncode=0,
                    stdout="There is a screen on:\n\t1234.pts (Attached)\n"
                           "/dev/cu.usbmodem1104\n1 Socket in /var/...\n")
            return mock.Mock(returncode=0, stdout="")

        with mock.patch.object(commands_mod.shutil, "which",
                                return_value="/usr/bin/docker-compose"), \
             mock.patch.object(commands_mod.subprocess, "run",
                                side_effect=fake_run), \
             mock.patch.object(commands_mod, "discover",
                                return_value={"A": a, "B": b}):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = commands_mod.cmd_doctor(argparse.Namespace())
        self.assertNotEqual(rc, 0)
        self.assertIn("screen session", out.getvalue())

    def test_missing_docker_binary_reports_failure_not_traceback(self):
        """Finding F7 (final review): `docker ps` is only guarded by
        shutil.which("docker-compose"), which says nothing about whether
        the separate `docker` CLI binary exists (e.g. Compose v2 packaged
        without it). Unguarded, that raises FileNotFoundError -- doctor's
        contract is an exit code, never a traceback."""
        a = _FakeCommandsBoard("A", build_id="same")
        b = _FakeCommandsBoard("B", build_id="same")

        def fake_run(cmd, **kwargs):
            if cmd[:1] == ["docker"]:
                raise FileNotFoundError(2, "No such file or directory", "docker")
            return mock.Mock(returncode=0, stdout="")

        with mock.patch.object(commands_mod.shutil, "which",
                                return_value="/usr/bin/docker-compose"), \
             mock.patch.object(commands_mod.subprocess, "run",
                                side_effect=fake_run), \
             mock.patch.object(commands_mod, "discover",
                                return_value={"A": a, "B": b}):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = commands_mod.cmd_doctor(argparse.Namespace())
        self.assertNotEqual(rc, 0)
        self.assertIn("docker", out.getvalue().lower())

    def test_missing_screen_binary_does_not_crash(self):
        """Finding F7: a stripped-down image without `screen` installed
        must not crash this check either -- it only narrows a diagnostic,
        so (unlike the docker case) it must not by itself fail the
        otherwise-healthy environment."""
        a = _FakeCommandsBoard("A", build_id="same")
        b = _FakeCommandsBoard("B", build_id="same")

        def fake_run(cmd, **kwargs):
            if cmd[:1] == ["screen"]:
                raise FileNotFoundError(2, "No such file or directory", "screen")
            return mock.Mock(returncode=0, stdout="")

        with mock.patch.object(commands_mod.shutil, "which",
                                return_value="/usr/bin/docker-compose"), \
             mock.patch.object(commands_mod.subprocess, "run",
                                side_effect=fake_run), \
             mock.patch.object(commands_mod, "discover",
                                return_value={"A": a, "B": b}):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = commands_mod.cmd_doctor(argparse.Namespace())
        self.assertEqual(rc, 0)


class TestDoctorAndBoardsReportBusyDistinctly(unittest.TestCase):
    """Finding N2, corrected by N2-b (reviewer catch): a busy tty is a
    fact worth surfacing, but doctor/boards must never claim it belongs
    to a specific missing role -- a locked tty was never opened, so which
    role (if any) it is stays genuinely unknown. Both true facts get
    reported side by side, honestly: "board B did not respond" (role B
    was not identified) AND "some tty is busy, might be one of the
    boards above" (a hedge, not an assertion) -- never a single
    confident "board B is busy" that a locked tty was never actually
    confirmed to support."""

    def test_doctor_reports_a_busy_tty_as_a_hedged_fact_not_a_role_claim(self):
        a = _FakeCommandsBoard("A", build_id="same")
        boards = discover_mod.BoardMap({"A": a}, busy=["/dev/cu.usbmodemB"])
        with mock.patch.object(commands_mod.shutil, "which",
                                return_value="/usr/bin/docker-compose"), \
             mock.patch.object(commands_mod.subprocess, "run",
                                return_value=mock.Mock(returncode=0, stdout="")), \
             mock.patch.object(commands_mod, "discover",
                                return_value=boards):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = commands_mod.cmd_doctor(argparse.Namespace())
        # Still not ready -- something is locked and something didn't
        # respond -- but neither fact is allowed to overclaim the other.
        self.assertNotEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("BUSY", text)
        self.assertIn("/dev/cu.usbmodemB", text)
        self.assertIn("may be", text)
        self.assertNotIn("board B is in use", text)
        # B genuinely was not identified -- that fact must still be
        # reported, not suppressed just because a tty elsewhere is busy.
        self.assertIn("only board(s)", text)
        self.assertTrue(a.closed)

    def test_boards_reports_a_busy_tty_as_a_hedged_fact_not_a_role_claim(self):
        a = _FakeCommandsBoard("A", build_id="same")
        boards = discover_mod.BoardMap({"A": a}, busy=["/dev/cu.usbmodemB"])
        with mock.patch.object(commands_mod, "discover", return_value=boards):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                commands_mod.cmd_boards(argparse.Namespace())
        text = out.getvalue()
        self.assertIn("BUSY", text)
        self.assertIn("/dev/cu.usbmodemB", text)
        self.assertNotIn("board B is in use", text)
        self.assertTrue(a.closed)


class TestDoctorSourceTreeComparison(unittest.TestCase):
    """The gap this covers: doctor previously verified only that the two
    boards agree WITH EACH OTHER, never that they agree with the SOURCE
    TREE -- two boards that are both several commits stale but match each
    other reported ok/ok, which is useless for "am I up to date?". These
    tests cover the three outcomes: mismatch, match, and git being
    unavailable. Per design constraint 1, none of the three may affect
    `ok`/the exit code -- a stale board does not block the loop (`flash`
    fixes it), and the tree is dirty almost all the time during active
    development, so making this fail the build would train a person to
    ignore doctor's output entirely."""

    def test_notes_mismatch_between_boards_and_source_tree(self):
        """Both boards agree with each other (so the pre-existing
        cross-board check stays quiet) but disagree with HEAD -- the
        silent-stale-reads-as-all-clear case the whole feature exists to
        catch. Must still print both values, name the remedy, and must
        NOT affect the exit code."""
        a = _FakeCommandsBoard("A", build_id="stale111")
        b = _FakeCommandsBoard("B", build_id="stale111")
        with mock.patch.object(commands_mod.shutil, "which",
                                return_value="/usr/bin/docker-compose"), \
             mock.patch.object(commands_mod.subprocess, "run",
                                return_value=mock.Mock(returncode=0, stdout="")), \
             mock.patch.object(commands_mod, "discover",
                                return_value={"A": a, "B": b}), \
             mock.patch.object(commands_mod.buildmod, "git_build_id",
                                return_value="fresh999"):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = commands_mod.cmd_doctor(argparse.Namespace())
        text = out.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("note", text)
        self.assertIn("stale111", text)
        self.assertIn("fresh999", text)
        self.assertIn("dhctl flash --board both", text)

    def test_notes_match_between_boards_and_source_tree(self):
        """Boards and source tree all agree -- the positive confirmation
        is the whole point for someone asking "am I up to date?", so it
        must be reported briefly, not just omitted."""
        a = _FakeCommandsBoard("A", build_id="abc1234")
        b = _FakeCommandsBoard("B", build_id="abc1234")
        with mock.patch.object(commands_mod.shutil, "which",
                                return_value="/usr/bin/docker-compose"), \
             mock.patch.object(commands_mod.subprocess, "run",
                                return_value=mock.Mock(returncode=0, stdout="")), \
             mock.patch.object(commands_mod, "discover",
                                return_value={"A": a, "B": b}), \
             mock.patch.object(commands_mod.buildmod, "git_build_id",
                                return_value="abc1234"):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = commands_mod.cmd_doctor(argparse.Namespace())
        text = out.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("note", text)
        self.assertIn("abc1234", text)
        self.assertIn("match", text.lower())

    def test_notes_but_does_not_crash_when_git_is_unavailable(self):
        """git_build_id() raises BuildError when git itself fails (e.g. no
        repo, no git binary). doctor must catch that, report that the
        source build id could not be determined, and carry on -- a broken
        repo must not turn the preflight into a traceback, and must not
        affect the exit code either."""
        a = _FakeCommandsBoard("A", build_id="same")
        b = _FakeCommandsBoard("B", build_id="same")
        with mock.patch.object(commands_mod.shutil, "which",
                                return_value="/usr/bin/docker-compose"), \
             mock.patch.object(commands_mod.subprocess, "run",
                                return_value=mock.Mock(returncode=0, stdout="")), \
             mock.patch.object(commands_mod, "discover",
                                return_value={"A": a, "B": b}), \
             mock.patch.object(
                 commands_mod.buildmod, "git_build_id",
                 side_effect=commands_mod.buildmod.BuildError(
                     "could not determine the git build id: boom")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = commands_mod.cmd_doctor(argparse.Namespace())
        text = out.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("note", text)
        self.assertIn("could not determine", text)


if __name__ == "__main__":
    unittest.main()
