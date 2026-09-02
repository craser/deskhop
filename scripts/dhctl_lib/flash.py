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
# port lingers briefly after the command is acknowledged. Measured against
# real hardware: the volume takes 3-4s to appear after `config` is sent, so
# this must be at least that long or the wait_for() below starts polling
# for a volume that hasn't had time to exist yet.
REBOOT_LATENCY = 3.0

# After the board re-enumerates post-flash, the CDC interface is not
# reliably answering commands immediately -- measured at roughly 5s before
# `whoami` gets a response. Too short a settle here makes the very first
# identify() attempt fail even though the flash succeeded.
REENUM_SETTLE = 5.0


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
    # of opening the port at 1200 baud -- the standard Arduino "1200 bps
    # touch". The firmware was deliberately hardened to require BOTH baud
    # == 1200 AND DTR deasserted before it treats this as a bootloader
    # request (this is a KVM that owns the user's keyboard, so an
    # incidental port probe firing the bootloader would strand them with
    # no input device). Setting the baud alone does not deassert DTR: DTR
    # only drops when the fd is actually closed. So the close() below is
    # not cleanup, it is THE step that fires the trigger -- do not
    # "simplify" this by dropping it.
    try:
        set_line_settings(board.tty, 1200)
        fd = os.open(board.tty, os.O_RDWR | os.O_NOCTTY)
        os.close(fd)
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

    time.sleep(REENUM_SETTLE)  # allow the CDC interface to settle after enumeration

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
