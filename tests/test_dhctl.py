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


class TestReadLines(unittest.TestCase):
    """Finding 6 (review round 1): read_lines() had no direct test; its
    behaviour was only inferred from _next_line's tests."""

    def test_read_lines_yields_all_lines(self):
        b = FakeBoard(["line1", "line2", "line3"])
        self.assertEqual(
            list(b.read_lines(timeout=1.0)), ["line1", "line2", "line3"])

    def test_read_lines_terminates_cleanly_when_stream_dies_mid_iteration(self):
        """A stream that ends mid-iteration (e.g. OSError from a board
        reboot) must end the generator cleanly -- yielding whatever was
        already buffered, then stopping without raising."""
        b = Board(tty="/dev/null", serial="FAKE")
        b._fd = 99
        b._buf = b"line1\nline2\n"

        def fake_read(fd, n):
            raise OSError(6, "Device not configured")

        import dhctl_lib.board as board_mod
        orig_read = board_mod.os.read
        board_mod.os.read = fake_read
        try:
            lines = list(b.read_lines(timeout=1.0))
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

            def identify(self):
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

            def identify(self):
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


from dhctl_lib.build import format_build_id


class TestBuildId(unittest.TestCase):
    def test_clean_tree(self):
        self.assertEqual(format_build_id("abc1234", dirty=False), "abc1234")

    def test_dirty_tree_is_marked(self):
        self.assertEqual(format_build_id("abc1234", dirty=True), "abc1234-dirty")


if __name__ == "__main__":
    unittest.main()
