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
_VENDOR_ID = re.compile(r'"idVendor" = (\d+)')
_PRODUCT_ID = re.compile(r'"idProduct" = (\d+)')


def parse_ioreg(text):
    """Pairs each DeskHop USB device with the tty in its subtree.

    The tty name comes from the USB locationID, i.e. the physical port, so it
    cannot be derived from the serial. The only reliable association is
    containment in the ioreg tree, which is what this walks.
    """
    boards = []
    current = None
    valid_ids = set(DESKHOP_IDS.values())

    for line in text.splitlines():
        m = _DEVICE_LINE.match(line)
        if m:
            name = m.group(2)
            if current is not None and current.get("tty"):
                boards.append(current)
            # A non-DeskHop device node ends the current subtree, so its own
            # IOCalloutDevice is never mistaken for a DeskHop's. A device qualifies
            # only if its product name starts with "DeskHop" AND its (idVendor,
            # idProduct) pair is in DESKHOP_IDS.
            if name.startswith("DeskHop"):
                current = {"serial": None, "tty": None, "vid": None, "pid": None}
            else:
                current = None
            continue

        if current is None:
            continue

        m = _SERIAL.search(line)
        if m and current["serial"] is None:
            current["serial"] = m.group(1)
            continue

        m = _VENDOR_ID.search(line)
        if m and current["vid"] is None:
            current["vid"] = int(m.group(1))
            continue

        m = _PRODUCT_ID.search(line)
        if m and current["pid"] is None:
            current["pid"] = int(m.group(1))
            continue

        m = _CALLOUT.search(line)
        if m and current["tty"] is None:
            current["tty"] = m.group(1)

    if current is not None and current.get("tty"):
        boards.append(current)

    return [
        {"serial": b["serial"], "tty": b["tty"]}
        for b in boards
        if b["serial"] and b["tty"] and (b["vid"], b["pid"]) in valid_ids
    ]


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
