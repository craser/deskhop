# dhctl Tooling Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A non-interactive `dhctl` CLI that builds, flashes, interrogates, and captures logs from both DeskHop boards with no physical interaction and no human at a `screen` prompt.

**Architecture:** A small Python 3 package under `scripts/dhctl_lib/`, split by responsibility, driven by a thin `scripts/dhctl` entry point. Standard library only. Board paths are resolved by walking the `ioreg` tree; board identity is confirmed by the firmware's own `whoami` command. Every subcommand exits with a status code and leaves a file behind.

**Tech Stack:** Python 3 (system `python3` on macOS, no venv, no pip), `ioreg`, `stty`, Docker.

**Spec:** `docs/superpowers/specs/2026-08-30-zero-touch-firmware-loop-design.md`

**Depends on:** `docs/superpowers/plans/2026-08-30-firmware-control-and-diagnostics.md` must be complete. The firmware must answer `whoami`, `config`, `ping`, and `log` on its CDC endpoint before any of this works.

## Global Constraints

- **Standard library only.** No pyserial, no pip, no virtualenv. Dependency drift is a primary way a workflow like this decays.
- **Never interactive.** No subcommand may block waiting for a human. Nothing invokes `screen`. Every path exits with a status code.
- **macOS only** for now. All platform-specific logic (`ioreg`, `/Volumes`, `/dev/cu.*`, `stty -f`) is confined to `scripts/dhctl_lib/platform_mac.py` so a Linux port is a single new file.
- USB identifiers: normal mode `2e8a:107c` (decimal `11914`/`4220` in `ioreg` output), config mode `1209:c000`.
- Reply framing produced by the firmware: `<ok ...>`, `<err ...>`, `<begin NAME>` ... `<end NAME>`. Log lines are `[timestamp] CATEGORY: message`.
- Reboot latency is ~500 ms: the firmware sets `reboot_requested` and lets the watchdog fire (`src/tasks.c:34-36`). Never assume an immediate disconnect.
- Serial line settings: 115200 baud, raw mode, via `stty -f <port> raw 115200`.

## File Structure

| File | Responsibility |
|---|---|
| `scripts/dhctl` | Executable entry point; argument parsing only |
| `scripts/dhctl_lib/__init__.py` | Package marker |
| `scripts/dhctl_lib/platform_mac.py` | `ioreg`/`/Volumes`/`stty` specifics; the only file a Linux port replaces |
| `scripts/dhctl_lib/replies.py` | Parsing the firmware's reply framing out of a line stream |
| `scripts/dhctl_lib/board.py` | `Board` object: open port, send command, collect reply |
| `scripts/dhctl_lib/discover.py` | Resolve serial to tty, confirm role via `whoami` |
| `scripts/dhctl_lib/build.py` | Docker build and build-id computation |
| `scripts/dhctl_lib/flash.py` | The flash state machine and recovery ladder |
| `scripts/dhctl_lib/logcap.py` | Log capture to files |
| `scripts/dhctl_lib/commands.py` | Subcommand implementations wiring the above together |
| `tests/test_dhctl.py` | Host tests for all pure logic |

---

### Task 1: Reply framing parser

Pure logic, no I/O. The firmware interleaves command replies with log lines on one stream; this separates them.

**Files:**
- Create: `scripts/dhctl_lib/__init__.py`
- Create: `scripts/dhctl_lib/replies.py`
- Create: `tests/test_dhctl.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `class Reply` with fields `ok: bool`, `error: str | None`, `block: str | None`, `lines: list[str]`; `class ReplyCollector` with `feed(line: str) -> Reply | None` and `logs: list[str]`.

**Design notes:** `feed` is given one line at a time. It returns a `Reply` the moment one completes, otherwise `None`. Any line that is not part of reply framing is appended to `logs`, so log output is never swallowed by the command path.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_dhctl.py`:

```python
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


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd tests && python3 -m unittest test_dhctl -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'dhctl_lib'`.

- [ ] **Step 3: Write the implementation**

Create `scripts/dhctl_lib/__init__.py` (empty file).

Create `scripts/dhctl_lib/replies.py`:

```python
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
            return Reply(ok=True, lines=[m.group(1)] if m.group(1) else [])

        m = _ERR.match(line)
        if m:
            return Reply(ok=False, error=m.group(1))

        if self._block is not None:
            self._lines.append(line)
            return None

        self.logs.append(line)
        return None
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd tests && python3 -m unittest test_dhctl -v`
Expected: PASS — six tests.

- [ ] **Step 5: Commit**

```bash
git add scripts/dhctl_lib/__init__.py scripts/dhctl_lib/replies.py tests/test_dhctl.py
git commit -m "feat: add dhctl reply framing parser"
```

---

### Task 2: ioreg tree walker

Resolves DeskHop USB serials to tty paths. This is the piece that must not guess.

**Files:**
- Create: `scripts/dhctl_lib/platform_mac.py`
- Modify: `tests/test_dhctl.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `DESKHOP_IDS`, a dict with keys `"normal"` and `"config"` mapping to `(vid, pid)` decimal tuples; `parse_ioreg(text) -> list[dict]` returning `[{"serial": str, "tty": str}]`; `find_boards() -> list[dict]` which shells out to `ioreg` and calls `parse_ioreg`; `volume_path(name) -> str`; `set_line_settings(tty, baud)`.

**Design note:** the tty name is derived from the USB `locationID`, i.e. the physical port, **not** from the serial. `E6636825933CA036` appears as `/dev/cu.usbmodem1104`. Never construct a path from a serial; always pair them by walking the tree.

- [ ] **Step 1: Write the failing test with real fixture data**

Append to `tests/test_dhctl.py`, before the `if __name__` block:

```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd tests && python3 -m unittest test_dhctl -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'dhctl_lib.platform_mac'`.

- [ ] **Step 3: Write the implementation**

Create `scripts/dhctl_lib/platform_mac.py`:

```python
"""macOS-specific device discovery and serial port setup.

This is the only module that knows about ioreg, /Volumes, /dev/cu.* and stty.
A Linux port replaces this file and nothing else.
"""

import os
import re
import subprocess

# Decimal, because that is how ioreg prints them.
DESKHOP_IDS = {
    "normal": (11914, 4220),   # 0x2e8a:0x107c
    "config": (4617, 49152),   # 0x1209:0xc000
}

# The ioreg gutter is irregular ("  | |   | +-o ..."), so it is matched
# non-greedily rather than as a repeating "| " unit. Verified against live
# `ioreg -l -w 0` output with both boards attached.
_DEVICE_LINE = re.compile(r"^(.*?)\+-o (.+?)@[0-9a-fA-F]+\s+<class IOUSBHostDevice")
_SERIAL = re.compile(r'"USB Serial Number" = "([^"]+)"')
_CALLOUT = re.compile(r'"IOCalloutDevice" = "([^"]+)"')


def parse_ioreg(text):
    """Pairs each DeskHop USB device with the tty in its subtree.

    The tty name comes from the USB locationID, i.e. the physical port, so it
    cannot be derived from the serial. The only reliable association is
    containment in the ioreg tree, which is what this walks.
    """
    boards = []
    current = None

    for line in text.splitlines():
        m = _DEVICE_LINE.match(line)
        if m:
            name = m.group(2)
            if current is not None and current.get("tty"):
                boards.append(current)
            # A non-DeskHop device node ends the current subtree, so its own
            # IOCalloutDevice is never mistaken for a DeskHop's.
            current = {"serial": None, "tty": None} if name.startswith("DeskHop") else None
            continue

        if current is None:
            continue

        m = _SERIAL.search(line)
        if m and current["serial"] is None:
            current["serial"] = m.group(1)
            continue

        m = _CALLOUT.search(line)
        if m and current["tty"] is None:
            current["tty"] = m.group(1)

    if current is not None and current.get("tty"):
        boards.append(current)

    return [b for b in boards if b["serial"] and b["tty"]]


def find_boards():
    """Runs ioreg and returns [{'serial':..., 'tty':...}] for DeskHop devices."""
    out = subprocess.run(
        ["ioreg", "-l", "-w", "0"],
        capture_output=True, text=True, check=True,
    ).stdout
    return parse_ioreg(out)


def volume_path(name):
    return os.path.join("/Volumes", name)


def set_line_settings(tty, baud=115200):
    """Puts the tty into raw mode at the given baud.

    Opening at 1200 baud is the RP2040 convention for requesting the ROM
    bootloader, so this doubles as the bootsel fallback trigger.
    """
    subprocess.run(
        ["stty", "-f", tty, "raw", str(baud)],
        check=True, capture_output=True,
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd tests && python3 -m unittest test_dhctl -v`
Expected: PASS — eleven tests.

- [ ] **Step 5: Verify against real hardware**

Run:

```bash
python3 -c "import sys; sys.path.insert(0,'scripts'); from dhctl_lib.platform_mac import find_boards; print(find_boards())"
```

Expected: two entries with the serials and ttys actually present. Compare against `ls /dev/cu.usbmodem*`.

- [ ] **Step 6: Commit**

```bash
git add scripts/dhctl_lib/platform_mac.py tests/test_dhctl.py
git commit -m "feat: resolve DeskHop tty paths by walking the ioreg tree

The tty name derives from USB locationID, not the serial, so a board's
path changes if the cable moves ports. Pairing serial to tty by subtree
containment is the only reliable association."
```

---

### Task 3: Board transport and role discovery

**Files:**
- Create: `scripts/dhctl_lib/board.py`
- Create: `scripts/dhctl_lib/discover.py`
- Modify: `tests/test_dhctl.py`

**Interfaces:**
- Consumes: `ReplyCollector` (Task 1); `find_boards`, `set_line_settings` (Task 2).
- Produces: `class Board(tty, serial)` with `open()`, `close()`, `send(cmd)`, `command(cmd, timeout=2.0) -> Reply`, `read_lines(timeout)`, and attributes `role`, `build_id`, `version`; `discover(timeout=2.0) -> dict` mapping `"A"`/`"B"` to `Board`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_dhctl.py`:

```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd tests && python3 -m unittest test_dhctl -v`
Expected: FAIL — `No module named 'dhctl_lib.board'`.

- [ ] **Step 3: Write `scripts/dhctl_lib/board.py`**

```python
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
        self._fd = None
        self._buf = b""

    def open(self):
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
        """Returns the next complete line, or None once the deadline passes."""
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

            if chunk:
                self._buf += chunk
            else:
                time.sleep(0.01)

    def command(self, cmd, timeout=2.0):
        """Sends a command and returns its Reply, or None on timeout.

        Log lines arriving while we wait are collected, not discarded.
        """
        self.send(cmd)
        collector = ReplyCollector()
        deadline = time.time() + timeout

        while True:
            line = self._next_line(deadline)
            if line is None:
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
        """Populates role/version/build_id from whoami. True on success."""
        reply = self.command("whoami")
        if reply is None or not reply.ok:
            return False

        fields = reply.as_dict()
        self.role = fields.get("role")
        self.version = fields.get("version")
        self.build_id = fields.get("build_id")
        return self.role in ("A", "B")

    def __repr__(self):
        return "Board(role=%r, tty=%r, serial=%r)" % (self.role, self.tty, self.serial)
```

- [ ] **Step 4: Write `scripts/dhctl_lib/discover.py`**

```python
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
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd tests && python3 -m unittest test_dhctl -v`
Expected: PASS — sixteen tests.

- [ ] **Step 6: Commit**

```bash
git add scripts/dhctl_lib/board.py scripts/dhctl_lib/discover.py tests/test_dhctl.py
git commit -m "feat: add dhctl board transport and role discovery"
```

---

### Task 4: Build wrapper with build-id

**Files:**
- Create: `scripts/dhctl_lib/build.py`
- Modify: `tests/test_dhctl.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `git_build_id() -> str`; `build(debug=True) -> str` returning the build id used; `UF2_PATH` constant; `class BuildError(Exception)`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_dhctl.py`:

```python
from dhctl_lib.build import format_build_id


class TestBuildId(unittest.TestCase):
    def test_clean_tree(self):
        self.assertEqual(format_build_id("abc1234", dirty=False), "abc1234")

    def test_dirty_tree_is_marked(self):
        self.assertEqual(format_build_id("abc1234", dirty=True), "abc1234-dirty")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd tests && python3 -m unittest test_dhctl -v`
Expected: FAIL — `No module named 'dhctl_lib.build'`.

- [ ] **Step 3: Write `scripts/dhctl_lib/build.py`**

```python
"""Builds the firmware in the Docker container.

The build id is computed here on the host, because the build container has no
git binary. It is passed through as a CMake cache variable and reported back
by the firmware's whoami command, which is what lets the flash sequence prove
that the firmware now running is the firmware just built.
"""

import os
import subprocess

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
UF2_PATH = os.path.join(REPO_ROOT, "build", "deskhop.uf2")


class BuildError(Exception):
    pass


def format_build_id(sha, dirty):
    return sha + "-dirty" if dirty else sha


def git_build_id():
    sha = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=REPO_ROOT, capture_output=True, text=True, check=True,
    ).stdout.strip()

    dirty = subprocess.run(
        ["git", "diff-index", "--quiet", "HEAD", "--"],
        cwd=REPO_ROOT, capture_output=True,
    ).returncode != 0

    return format_build_id(sha, dirty)


def build(debug=True):
    """Runs the Docker build. Returns the build id. Raises BuildError."""
    build_id = git_build_id()
    flags = "-DDH_DEBUG=ON -DDH_BUILD_ID=%s" % build_id if debug else ""

    cmd = [
        "docker-compose", "-f", "misc/docker.yml", "run", "--rm",
        "build_container", "sh", "-c",
        "cmake -S . -B build %s && cmake --build build" % flags,
    ]

    result = subprocess.run(cmd, cwd=REPO_ROOT)

    if result.returncode != 0:
        raise BuildError("Docker build failed. Is the Docker daemon running?")

    if not os.path.exists(UF2_PATH):
        raise BuildError("Build reported success but %s is missing" % UF2_PATH)

    return build_id
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd tests && python3 -m unittest test_dhctl -v`
Expected: PASS — eighteen tests.

- [ ] **Step 5: Commit**

```bash
git add scripts/dhctl_lib/build.py tests/test_dhctl.py
git commit -m "feat: add dhctl build wrapper with host-computed build id"
```

---

### Task 5: Flash state machine and recovery ladder

The core of the plan. Three recovery layers precede any request for physical action.

**Files:**
- Create: `scripts/dhctl_lib/flash.py`
- Modify: `tests/test_dhctl.py`

**Interfaces:**
- Consumes: `Board` (Task 3), `UF2_PATH` (Task 4), `volume_path`, `set_line_settings` (Task 2).
- Produces: `flash_board(board, build_id, uf2=UF2_PATH, timeout=30.0) -> None`, raising `FlashError` on failure; `class FlashError(Exception)`; `wait_for(predicate, timeout, interval=0.25) -> bool`.

**Design notes:** the firmware reboots via the watchdog roughly 500 ms after the `config` command returns, so the port does not disappear immediately. Verification against the build id is mandatory — without it a silently failed flash is indistinguishable from a firmware bug.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_dhctl.py`:

```python
import time
from dhctl_lib.flash import wait_for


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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd tests && python3 -m unittest test_dhctl -v`
Expected: FAIL — `No module named 'dhctl_lib.flash'`.

- [ ] **Step 3: Write `scripts/dhctl_lib/flash.py`**

```python
"""The zero-touch flash sequence and its recovery ladder."""

import os
import shutil
import subprocess
import time

from .build import UF2_PATH
from .platform_mac import find_boards, set_line_settings, volume_path

DESKHOP_VOLUME = volume_path("DESKHOP")
BOOTLOADER_VOLUME = volume_path("RPI-RP2")

# The firmware sets reboot_requested and lets the 500ms watchdog fire, so the
# port lingers briefly after the command is acknowledged.
REBOOT_LATENCY = 1.5


class FlashError(Exception):
    pass


def wait_for(predicate, timeout, interval=0.25):
    deadline = time.time() + timeout
    while True:
        if predicate():
            return True
        if time.time() >= deadline:
            return False
        time.sleep(interval)


def _copy_uf2(volume, uf2):
    shutil.copy(uf2, volume)
    subprocess.run(["sync"], check=False)


def _enter_config_mode(board):
    """Layer 1: the control channel. Layer 2: the 1200-baud trigger."""
    reply = board.command("config", timeout=3.0)

    if reply is not None and reply.ok:
        return "config"

    # The command channel did not answer. Fall back to the RP2040 convention
    # of opening the port at 1200 baud, which the firmware turns into a
    # reset_usb_boot() regardless of the state of the command parser.
    try:
        set_line_settings(board.tty, 1200)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise FlashError(
            "Board %s did not answer 'config' and the 1200-baud fallback "
            "failed: %s" % (board.role or board.tty, exc))

    return "bootsel"


def flash_board(board, build_id, uf2=UF2_PATH, timeout=30.0):
    """Flashes one board and verifies the running build id afterwards."""
    if not os.path.exists(uf2):
        raise FlashError("Firmware image %s does not exist. Build first." % uf2)

    serial = board.serial
    role = board.role or board.tty

    method = _enter_config_mode(board)
    board.close()
    time.sleep(REBOOT_LATENCY)

    # Layer 3: whichever volume shows up, flash to it. A CRC failure in the
    # firmware's staging path erases the first sector and drops to the ROM
    # bootloader, so RPI-RP2 appearing is a recoverable state, not a dead end.
    def any_volume():
        return os.path.isdir(DESKHOP_VOLUME) or os.path.isdir(BOOTLOADER_VOLUME)

    if not wait_for(any_volume, timeout):
        raise FlashError(
            "Board %s: neither %s nor %s appeared within %.0fs after the %s "
            "trigger. The board may be wedged; press its BOOTSEL button while "
            "reconnecting USB to recover."
            % (role, DESKHOP_VOLUME, BOOTLOADER_VOLUME, timeout, method))

    volume = DESKHOP_VOLUME if os.path.isdir(DESKHOP_VOLUME) else BOOTLOADER_VOLUME
    time.sleep(0.5)  # let the mount settle before writing
    _copy_uf2(volume, uf2)

    if not wait_for(lambda: not os.path.isdir(volume), timeout):
        raise FlashError("Board %s: %s never unmounted after copy" % (role, volume))

    # Wait for the board to come back and confirm it is running our image.
    def reappeared():
        return any(b["serial"] == serial for b in find_boards())

    if not wait_for(reappeared, timeout):
        raise FlashError(
            "Board %s (serial %s) did not re-enumerate within %.0fs after "
            "flashing." % (role, serial, timeout))

    time.sleep(1.0)  # allow the CDC interface to settle after enumeration

    entry = next(b for b in find_boards() if b["serial"] == serial)
    board.tty = entry["tty"]
    board.open()

    if not board.identify():
        raise FlashError(
            "Board %s came back but did not answer whoami. If you flashed a "
            "release build, the control channel is compiled out." % role)

    if board.build_id != build_id:
        raise FlashError(
            "Board %s reports build id %r but %r was just built. The flash "
            "did not take effect; do not debug this firmware as if it were "
            "your new code." % (role, board.build_id, build_id))
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd tests && python3 -m unittest test_dhctl -v`
Expected: PASS — twenty-one tests.

- [ ] **Step 5: Commit**

```bash
git add scripts/dhctl_lib/flash.py tests/test_dhctl.py
git commit -m "feat: add flash state machine with three-layer recovery

Falls back from the control channel to the 1200-baud trigger, and flashes
to RPI-RP2 if the firmware's CRC check dropped the board to the ROM
bootloader. Verifies the running build id afterwards so a silently failed
flash cannot masquerade as a firmware bug."
```

---

### Task 6: Log capture

**Files:**
- Create: `scripts/dhctl_lib/logcap.py`
- Modify: `tests/test_dhctl.py`

**Interfaces:**
- Consumes: `Board` (Task 3).
- Produces: `session_dir(name) -> str`; `capture(boards, out_dir, categories, duration, follow=False) -> dict` mapping role to log file path; `set_categories(board, categories)`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_dhctl.py`:

```python
from dhctl_lib.logcap import parse_categories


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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd tests && python3 -m unittest test_dhctl -v`
Expected: FAIL — `No module named 'dhctl_lib.logcap'`.

- [ ] **Step 3: Write `scripts/dhctl_lib/logcap.py`**

```python
"""Captures board log output to files.

Deliberately writes files rather than streaming to a terminal: the whole point
of the loop is that logs can be read after the fact instead of watched live.
"""

import datetime
import os
import threading

from .build import REPO_ROOT

VALID_CATEGORIES = [
    "usb", "desc", "parse", "hidin", "hidout", "state", "uart", "all",
]


def parse_categories(text):
    if not text.strip():
        return []

    cats = [c.strip() for c in text.split(",") if c.strip()]

    for c in cats:
        if c not in VALID_CATEGORIES:
            raise ValueError(
                "Unknown log category %r. Valid: %s"
                % (c, ", ".join(VALID_CATEGORIES)))

    return cats


def session_dir(name):
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    path = os.path.join(REPO_ROOT, "logs", "%s-%s" % (stamp, name))
    os.makedirs(path, exist_ok=True)
    return path


def set_categories(board, categories):
    """Turns the requested categories on. Others are left as the board has them."""
    for cat in categories:
        board.command("log %s on" % cat, timeout=2.0)


def _pump(board, path, duration, echo):
    with open(path, "w", buffering=1) as fh:
        for line in board.read_lines(duration):
            fh.write(line + "\n")
            if echo:
                print("[%s] %s" % (board.role, line))


def capture(boards, out_dir, categories, duration, echo=False):
    """Captures from every board concurrently. Returns {role: path}."""
    paths = {}
    threads = []

    for role, board in sorted(boards.items()):
        if categories:
            set_categories(board, categories)

        path = os.path.join(out_dir, "board-%s.log" % role.lower())
        paths[role] = path

        t = threading.Thread(target=_pump, args=(board, path, duration, echo))
        t.daemon = True
        t.start()
        threads.append(t)

    for t in threads:
        t.join()

    return paths
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd tests && python3 -m unittest test_dhctl -v`
Expected: PASS — twenty-six tests.

- [ ] **Step 5: Commit**

```bash
git add scripts/dhctl_lib/logcap.py tests/test_dhctl.py
git commit -m "feat: add dhctl log capture to timestamped session directories"
```

---

### Task 7: CLI entry point and subcommands

**Files:**
- Create: `scripts/dhctl_lib/commands.py`
- Create: `scripts/dhctl`
- Modify: `tests/test_dhctl.py`

**Interfaces:**
- Consumes: everything from Tasks 1-6.
- Produces: `main(argv) -> int`; subcommand functions `cmd_doctor`, `cmd_build`, `cmd_boards`, `cmd_flash`, `cmd_log`, `cmd_cmd`, `cmd_session`, `cmd_selftest`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_dhctl.py`:

```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd tests && python3 -m unittest test_dhctl -v`
Expected: FAIL — `No module named 'dhctl_lib.commands'`.

- [ ] **Step 3: Write `scripts/dhctl_lib/commands.py`**

```python
"""Subcommand implementations. Every one of these returns an exit code and
never blocks waiting for a human."""

import argparse
import json
import os
import shutil
import subprocess
import sys

from . import build as buildmod
from . import flash as flashmod
from . import logcap
from .discover import DiscoveryError, discover, require


def build_parser():
    p = argparse.ArgumentParser(prog="dhctl", description="DeskHop development loop")
    sub = p.add_subparsers(dest="subcommand", required=True)

    sub.add_parser("doctor", help="check the development environment")

    b = sub.add_parser("build", help="build firmware")
    b.add_argument("--release", action="store_true",
                   help="build without DH_DEBUG (removes the control channel)")

    sub.add_parser("boards", help="list attached boards")

    f = sub.add_parser("flash", help="build and flash")
    f.add_argument("--board", choices=["A", "B", "both"], default="both")
    f.add_argument("--skip-build", action="store_true")

    l = sub.add_parser("log", help="capture logs to a file")
    l.add_argument("--board", choices=["A", "B", "both"], default="both")
    l.add_argument("--cat", default="", help="comma-separated categories to enable")
    l.add_argument("--duration", type=float, default=30.0)
    l.add_argument("--name", default="capture")
    l.add_argument("--echo", action="store_true", help="also print to stdout")

    c = sub.add_parser("cmd", help="send one command to a board")
    c.add_argument("board", choices=["A", "B"])
    c.add_argument("command")

    s = sub.add_parser("session", help="build, flash both, then capture")
    s.add_argument("name")
    s.add_argument("--cat", default="usb,state")
    s.add_argument("--duration", type=float, default=60.0)

    sub.add_parser("selftest", help="end-to-end check of the whole loop")

    return p


def _roles(selection):
    return ["A", "B"] if selection == "both" else [selection]


def cmd_doctor(args):
    ok = True

    if shutil.which("docker-compose") is None:
        print("FAIL  docker-compose not found on PATH")
        ok = False
    elif subprocess.run(["docker", "ps"], capture_output=True).returncode != 0:
        print("FAIL  Docker daemon is not running")
        ok = False
    else:
        print("ok    Docker is available")

    stale = subprocess.run(["screen", "-ls"], capture_output=True, text=True).stdout
    if "usbmodem" in stale:
        print("WARN  a screen session appears to hold a board's tty:")
        print(stale.strip())
        print("      release it with: screen -X -S <id> quit")

    try:
        boards = discover()
    except DiscoveryError as exc:
        print("FAIL  %s" % exc)
        return 1

    if not boards:
        print("FAIL  no boards answered whoami")
        print("      Is the running firmware a DH_DEBUG build? The control")
        print("      channel is compiled out of release builds.")
        return 1

    for role in sorted(boards):
        b = boards[role]
        print("ok    board %s  tty=%s  serial=%s  build=%s"
              % (role, b.tty, b.serial, b.build_id))

    ids = {b.build_id for b in boards.values()}
    if len(ids) > 1:
        print("WARN  boards are running different builds: %s" % ", ".join(sorted(ids)))
        print("      mismatched boards produce confusing behavior; flash both")
        ok = False

    if len(boards) < 2:
        print("WARN  only board(s) %s found" % ", ".join(sorted(boards)))

    return 0 if ok else 1


def cmd_build(args):
    try:
        build_id = buildmod.build(debug=not args.release)
    except buildmod.BuildError as exc:
        print("BUILD FAILED: %s" % exc, file=sys.stderr)
        return 1

    print("Built %s (build id %s)" % (buildmod.UF2_PATH, build_id))

    if args.release:
        print("NOTE: release build has no control channel. Flashing this")
        print("      means the next flash needs the config-mode hotkey once.")

    return 0


def cmd_boards(args):
    try:
        boards = discover()
    except DiscoveryError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if not boards:
        print("No boards found.")
        return 1

    for role in sorted(boards):
        b = boards[role]
        print("%s  tty=%s  serial=%s  version=%s  build=%s"
              % (role, b.tty, b.serial, b.version, b.build_id))

    return 0


def cmd_flash(args):
    if args.skip_build:
        build_id = buildmod.git_build_id()
    else:
        try:
            build_id = buildmod.build(debug=True)
        except buildmod.BuildError as exc:
            print("BUILD FAILED: %s" % exc, file=sys.stderr)
            return 1

    try:
        boards = require(_roles(args.board))
    except DiscoveryError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    for role in _roles(args.board):
        print("Flashing board %s ..." % role)
        try:
            flashmod.flash_board(boards[role], build_id)
        except flashmod.FlashError as exc:
            print("FLASH FAILED: %s" % exc, file=sys.stderr)
            return 1
        print("Board %s now running build %s" % (role, boards[role].build_id))

    return 0


def cmd_log(args):
    try:
        categories = logcap.parse_categories(args.cat)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    try:
        boards = require(_roles(args.board))
    except DiscoveryError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    out = logcap.session_dir(args.name)
    selected = {r: boards[r] for r in _roles(args.board)}
    paths = logcap.capture(selected, out, categories, args.duration, echo=args.echo)

    for role in sorted(paths):
        print("%s -> %s" % (role, paths[role]))

    return 0


def cmd_cmd(args):
    try:
        boards = require([args.board])
    except DiscoveryError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    reply = boards[args.board].command(args.command, timeout=3.0)

    if reply is None:
        print("No reply within timeout", file=sys.stderr)
        return 1

    if not reply.ok:
        print("error: %s" % reply.error, file=sys.stderr)
        return 1

    for line in reply.lines:
        print(line)

    return 0


def cmd_session(args):
    rc = cmd_flash(argparse.Namespace(board="both", skip_build=False))
    if rc != 0:
        return rc

    try:
        categories = logcap.parse_categories(args.cat)
        boards = require(["A", "B"])
    except (ValueError, DiscoveryError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    out = logcap.session_dir(args.name)

    meta = {
        "name": args.name,
        "git_sha": buildmod.git_build_id(),
        "categories": categories,
        "duration": args.duration,
        "boards": {r: {"serial": b.serial, "build_id": b.build_id}
                   for r, b in boards.items()},
    }
    with open(os.path.join(out, "session.json"), "w") as fh:
        json.dump(meta, fh, indent=2)

    print("READY: perform the physical action now. Capturing for %.0fs."
          % args.duration)

    paths = logcap.capture(boards, out, categories, args.duration)

    for role in sorted(paths):
        print("%s -> %s" % (role, paths[role]))

    return 0


def cmd_selftest(args):
    try:
        boards = require(["A", "B"])
    except DiscoveryError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    failures = 0

    for role in sorted(boards):
        board = boards[role]
        for command, expect_ok in [
            ("ping", True),
            ("whoami", True),
            ("devices", True),
            ("log status", True),
            ("definitely-not-a-command", False),
        ]:
            reply = board.command(command, timeout=3.0)
            if reply is None:
                print("FAIL  %s: %r timed out" % (role, command))
                failures += 1
            elif reply.ok != expect_ok:
                print("FAIL  %s: %r returned ok=%s, expected ok=%s"
                      % (role, command, reply.ok, expect_ok))
                failures += 1
            else:
                print("ok    %s: %r" % (role, command))

    return 1 if failures else 0


DISPATCH = {
    "doctor": cmd_doctor,
    "build": cmd_build,
    "boards": cmd_boards,
    "flash": cmd_flash,
    "log": cmd_log,
    "cmd": cmd_cmd,
    "session": cmd_session,
    "selftest": cmd_selftest,
}


def main(argv):
    args = build_parser().parse_args(argv)
    return DISPATCH[args.subcommand](args)
```

- [ ] **Step 4: Write the entry point**

Create `scripts/dhctl`:

```python
#!/usr/bin/env python3
"""DeskHop development loop driver. See docs/dev-loop.md."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dhctl_lib.commands import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
```

Then: `chmod +x scripts/dhctl`

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd tests && python3 -m unittest test_dhctl -v`
Expected: PASS — thirty tests.

- [ ] **Step 6: Verify against real hardware**

```bash
./scripts/dhctl doctor
./scripts/dhctl boards
./scripts/dhctl cmd A whoami
./scripts/dhctl flash --board both
./scripts/dhctl selftest
```

Expected: `doctor` reports both boards; `flash` completes with no physical interaction and reports the new build id for each board; `selftest` passes every command on both boards.

- [ ] **Step 7: Commit**

```bash
git add scripts/dhctl scripts/dhctl_lib/commands.py tests/test_dhctl.py
git commit -m "feat: add dhctl CLI

Non-interactive throughout: every subcommand exits with a status code and
leaves a file behind, so the loop can be driven by an agent rather than
only by a human at a screen prompt."
```

---

### Task 8: Migration and documentation

**Files:**
- Delete: `scripts/build-debug.sh`
- Delete: `scripts/flash-debug.sh`
- Create: `docs/dev-loop.md`
- Rewrite: `scripts/README.md`
- Rewrite: `docs/debug-quick-reference.md`
- Modify: `README.md` ("Development Workflow (Debug Mode)" section)
- Modify: `CLAUDE.md`

- [ ] **Step 1: Write the loop contract**

Create `docs/dev-loop.md`:

```markdown
# DeskHop Development Loop

The edit / build / flash / test / diagnose cycle. The only physical action
required is plugging, unplugging, and moving the USB devices under test.
Nothing here requires touching the DeskHop itself.

## Prerequisites

Both boards connected to the development Mac by USB, running a `DH_DEBUG`
build. Check with:

    ./scripts/dhctl doctor

The control channel is compiled out of release builds. If `doctor` reports
that no board answered, the running firmware is a release build; flash a debug
build once using the config-mode hotkey (Left Ctrl + Right Shift + C + O),
after which the loop is self-sustaining.

## The Loop

1. Edit source.
2. `./scripts/dhctl flash --board both`
   Builds, flashes both boards with no interaction, and verifies that each
   board reports the build id that was just built.
3. `./scripts/dhctl session <name> --cat usb,desc,parse,hidin,hidout`
   Flashes, starts capture on both boards, and prints `READY:`.
4. Perform the one physical action requested.
5. Read the logs under `logs/<timestamp>-<name>/`.

## Diagnosing a Device Compatibility Bug

The causal chain, in order. Read it top to bottom; the first stage that looks
wrong is the root cause.

| Stage | Category | Question it answers |
|---|---|---|
| Enumeration | `usb` | Did DeskHop see the device at all? |
| Descriptor | `desc` | What did the device claim it can do? |
| Parsing | `parse` | Did DeskHop understand the claim? Look for `unhandled usage`. |
| Input | `hidin` | Are reports arriving? |
| Output | `hidout` | Did DeskHop emit anything in response? |

`unhandled usage` lines in the `parse` category are the most common root cause
for a mouse that does not work: the device uses a usage the parser drops.

## Commands

    ./scripts/dhctl doctor                    environment check
    ./scripts/dhctl boards                    list boards, roles, build ids
    ./scripts/dhctl build                     build only
    ./scripts/dhctl flash --board both        build and flash
    ./scripts/dhctl cmd A whoami              one-shot command
    ./scripts/dhctl cmd A devices             list connected HID interfaces
    ./scripts/dhctl cmd A "parsed 2 0"        dump a parsed descriptor
    ./scripts/dhctl log --cat hidin --duration 20
    ./scripts/dhctl selftest                  end-to-end loop check

## If Something Goes Wrong

`dhctl` recovers on its own from most failures, in this order: the control
channel, then the 1200-baud bootloader trigger, then flashing to `RPI-RP2` if
the firmware's CRC check dropped the board to the ROM bootloader.

Only if all three fail does a physical action become necessary, and `dhctl`
will say so explicitly. In that case: hold the board's BOOTSEL button while
reconnecting its USB cable, then run `./scripts/dhctl flash --board <role>`.

If logs contain `LOST: n bytes`, the firmware dropped log data because the
ring buffer filled faster than it could drain. Reduce the enabled categories
(`hidin` is the firehose) or see the throughput note in
`docs/superpowers/specs/2026-08-30-zero-touch-firmware-loop-design.md`.
```

- [ ] **Step 2: Delete the superseded scripts**

```bash
git rm scripts/build-debug.sh scripts/flash-debug.sh
```

- [ ] **Step 3: Rewrite `scripts/README.md`**

Replace the entire file with a short pointer, since the detail now lives in one place:

```markdown
# DeskHop Development Scripts

## dhctl

`./scripts/dhctl` is the single entry point for building, flashing, and
debugging DeskHop firmware. It requires no dependencies beyond Docker and the
system Python 3, and it is never interactive: every subcommand exits with a
status code and leaves a log file behind.

Run `./scripts/dhctl --help` for the full command list.

**See [../docs/dev-loop.md](../docs/dev-loop.md) for the development loop,
including how to diagnose a device compatibility bug.**

## dhctl_lib/

The implementation, split by responsibility. All macOS-specific behavior
(`ioreg`, `/Volumes`, `/dev/cu.*`, `stty`) is confined to `platform_mac.py`,
so a Linux port replaces that one file.

## Tests

    cd tests && python3 -m unittest test_dhctl -v   # host tooling
    cd tests && make test                           # firmware pure logic
```

- [ ] **Step 4: Rewrite `docs/debug-quick-reference.md`**

Replace its contents with a one-page card covering: the five `dhctl` commands
used most, the log category table from `docs/dev-loop.md`, the control channel
command list (`ping`, `whoami`, `config`, `bootsel`, `reboot`, `log`,
`devices`, `parsed`), and the recovery ladder. Do not duplicate the loop
contract itself — link to `docs/dev-loop.md`.

- [ ] **Step 5: Update `README.md` and `CLAUDE.md`**

In `README.md`, replace the body of the "Development Workflow (Debug Mode)"
section with a pointer to `docs/dev-loop.md` and the three-line quick start:

```markdown
    ./scripts/dhctl doctor
    ./scripts/dhctl flash --board both
    ./scripts/dhctl session my-test --cat usb,desc,parse
```

In `CLAUDE.md`, replace the "Quick Reference" and "Building" sections with:

```markdown
### Quick Reference

**All development goes through `./scripts/dhctl`.** See
[docs/dev-loop.md](docs/dev-loop.md) for the full loop.

- Environment check: `./scripts/dhctl doctor`
- Build and flash both boards: `./scripts/dhctl flash --board both`
- Capture a test session: `./scripts/dhctl session <name> --cat usb,desc,parse`
- One-shot query: `./scripts/dhctl cmd A devices`

`dhctl` is never interactive. Never invoke `screen`; it holds the tty and
blocks `dhctl` from opening the port.

**Production builds:** `docker-compose -f misc/docker.yml run --rm build_container`
```

- [ ] **Step 6: Verify the docs are accurate**

Run every command listed in `docs/dev-loop.md` and confirm each behaves as
documented. A development loop document that has drifted from the tool is
worse than none, because it costs trust at the exact moment something is
already going wrong.

- [ ] **Step 7: Commit**

```bash
git add -A docs/dev-loop.md scripts/README.md docs/debug-quick-reference.md README.md CLAUDE.md
git commit -m "docs: replace debug scripts with dhctl and the loop contract

Deletes build-debug.sh and flash-debug.sh rather than leaving shims; two
paths to the same operation is how a workflow decays."
```

---

## Done

At the end of this plan the full cycle runs without touching the DeskHop:
`dhctl flash --board both` builds, flashes, and verifies both boards, and
`dhctl session` captures the diagnostic chain while the only physical action
is plugging in and moving the device under test.
