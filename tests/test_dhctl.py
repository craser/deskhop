import os
import sys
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


if __name__ == "__main__":
    unittest.main()
