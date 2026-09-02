"""Separates the firmware's command replies from its log stream.

The DeskHop debug firmware writes both log lines and command replies to the
same CDC endpoint. Replies are framed so a line-oriented reader can tell them
apart:

    <ok ...>              single-line success
    <err ...>             single-line failure
    <begin NAME>          start of a multi-line block
    ...
    <end NAME>            end of that block

Anything else is a log line and is preserved rather than discarded.
"""

import re

_OK = re.compile(r"^<ok ?(.*)>$")
_ERR = re.compile(r"^<err ?(.*)>$")
_BEGIN = re.compile(r"^<begin (\S+)>$")
_END = re.compile(r"^<end (\S+)>$")
_LOG_LINE = re.compile(r"^\[.*\]")


class Reply:
    def __init__(self, ok, lines=None, error=None, block=None):
        self.ok = ok
        self.lines = lines or []
        self.error = error
        self.block = block

    def as_dict(self):
        """Parses key=value lines into a dict. Lines without '=' are ignored."""
        out = {}
        for line in self.lines:
            if "=" in line:
                key, _, value = line.partition("=")
                out[key.strip()] = value.strip()
        return out

    def __repr__(self):
        return "Reply(ok=%r, block=%r, lines=%r, error=%r)" % (
            self.ok, self.block, self.lines, self.error)


class ReplyCollector:
    def __init__(self):
        self.logs = []
        self._block = None
        self._lines = []

    def reset(self):
        """Clear block state but preserve logs. Used when reopening port after disconnect."""
        self._block = None
        self._lines = []

    def feed(self, line):
        """Feed one line. Returns a Reply if one just completed, else None."""
        line = line.strip()

        if not line:
            return None

        m = _BEGIN.match(line)
        if m:
            self._block = m.group(1)
            self._lines = []
            return None

        m = _END.match(line)
        if m and self._block == m.group(1):
            reply = Reply(ok=True, lines=self._lines, block=self._block)
            self._block = None
            self._lines = []
            return reply

        m = _OK.match(line)
        if m:
            # If a block was open, save orphaned lines and clear block state
            if self._block is not None:
                self.logs.extend(self._lines)
                self._block = None
                self._lines = []
            return Reply(ok=True, lines=[m.group(1)] if m.group(1) else [])

        m = _ERR.match(line)
        if m:
            # If a block was open, save orphaned lines and clear block state
            if self._block is not None:
                self.logs.extend(self._lines)
                self._block = None
                self._lines = []
            return Reply(ok=False, error=m.group(1))

        # Log lines (anything starting with [) always go to logs, never block content
        if _LOG_LINE.match(line):
            self.logs.append(line)
            return None

        if self._block is not None:
            self._lines.append(line)
            return None

        self.logs.append(line)
        return None
