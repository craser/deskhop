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


def _mounted_volumes():
    """Returns the subset of {DESKHOP_VOLUME, BOOTLOADER_VOLUME} currently
    mounted on this machine. Both paths are machine-global -- they say
    nothing about which board (if any) they belong to -- which is exactly
    why every caller here treats "already mounted" as a reason to stop, not
    a reason to guess."""
    return {v for v in (DESKHOP_VOLUME, BOOTLOADER_VOLUME) if os.path.isdir(v)}


def _choose_volume(new_volumes):
    """Picks which of the volumes that newly appeared during this call to
    flash. Only ever called with volumes confirmed to have appeared during
    THIS flash_board() invocation (see the pre-trigger snapshot in
    flash_board) -- never with a volume that happened to already be
    mounted from something else.

    Both appearing at once is unusual (it would mean the board raced
    between config mode and the ROM bootloader) but not a reason to abort
    a flash that is otherwise proceeding normally; DESKHOP -- the intended
    config-mode path -- is preferred. Returns (volume, both_appeared) --
    the ambiguity is returned as data, not printed, so that a caller (the
    CLI layer, in a later task) can decide how or whether to surface it.
    This module has no business deciding that; everywhere else it reports
    through FlashError text, not side-channel output.

    Returns (None, False) if neither volume is in new_volumes.
    """
    both = DESKHOP_VOLUME in new_volumes and BOOTLOADER_VOLUME in new_volumes
    if DESKHOP_VOLUME in new_volumes:
        return DESKHOP_VOLUME, both
    if BOOTLOADER_VOLUME in new_volumes:
        return BOOTLOADER_VOLUME, both
    return None, False


def _copy_uf2(volume, uf2):
    """Copies the .uf2 onto the mass-storage volume.

    Uses copyfile, not copy: copy() also chmods the destination afterward,
    and on the RPI-RP2 (ROM bootloader) recovery path the bootloader tears
    the volume down the instant the final UF2 block lands -- so that chmod
    can run against a filesystem that has already vanished, raising an
    OSError that looks like a failed flash even though the flash actually
    succeeded. An OSError from the copy itself is given the same benefit
    of the doubt: it is swallowed here as provisional success, and it is
    the unmount wait and the build-id check downstream in flash_board that
    actually adjudicate whether the flash worked, not this function.
    """
    dest = os.path.join(volume, os.path.basename(uf2))
    try:
        shutil.copyfile(uf2, dest)
    except OSError:
        pass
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
    # no input device).
    #
    # On BSD/macOS, DTR is deasserted only on the FINAL close of a tty, not
    # on every close -- so the os.close() below only fires the trigger if
    # it is truly the last fd on this port. board's own fd is still open
    # at this point, so it must be closed FIRST. Get this order wrong (or
    # have anything else, e.g. a `screen` session, holding the port) and
    # the touch's close() is not the last close, DTR never actually drops,
    # and the trigger silently does not fire.
    board.close()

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
    """Flashes one board and verifies the running build id afterwards.

    fd contract: `board` must be OPEN when this is called. On success it
    is left open, re-resolved to its post-reboot tty. On failure it may be
    left either open or closed, depending on exactly how far the sequence
    got before raising -- so a caller that retries should simply call
    board.open() again rather than assume a particular state. That is
    safe regardless: Board.open() closes any existing fd first, so
    reopening an already-open board cannot leak a descriptor.
    """
    if not os.path.exists(uf2):
        raise FlashError("Firmware image %s does not exist. Build first." % uf2)

    serial = board.serial
    role = board.role or board.tty

    # Both DESKHOP_VOLUME and BOOTLOADER_VOLUME are machine-global paths,
    # but this is a per-board operation. If either is already mounted --
    # another board mid-flash, or a previous run that aborted without
    # unmounting -- any_volume()-style polling below would see it
    # immediately and this call would copy the new image onto whichever
    # board that stale mount actually belongs to, not this one. Refuse
    # instead of guessing.
    pre_existing = _mounted_volumes()
    if pre_existing:
        raise FlashError(
            "Board %s: %s already mounted before this flash began. This "
            "usually means another board is mid-flash, or a previous run "
            "aborted without the volume unmounting. Resolve that (eject "
            "the stale volume, or wait for the other flash to finish) "
            "before retrying -- otherwise the .uf2 could land on the "
            "wrong board." % (role, ", ".join(sorted(pre_existing))))

    method = _enter_config_mode(board)
    board.close()  # no-op if _enter_config_mode already closed it
    time.sleep(REBOOT_LATENCY)

    # Layer 3: whichever volume shows up, flash to it. A CRC failure in the
    # firmware's staging path erases the first sector and drops to the ROM
    # bootloader, so RPI-RP2 appearing is a recoverable state, not a dead
    # end. The volume selected must be one that appeared DURING this call,
    # never one already present in pre_existing (there shouldn't be any,
    # since the precondition above refuses otherwise -- this is the second
    # half of that same guarantee).
    def any_new_volume():
        return bool(_mounted_volumes() - pre_existing)

    if not wait_for(any_new_volume, timeout):
        raise FlashError(
            "Board %s: neither %s nor %s appeared within %.0fs after the %s "
            "trigger. The board may be wedged; press its BOOTSEL button while "
            "reconnecting USB to recover."
            % (role, DESKHOP_VOLUME, BOOTLOADER_VOLUME, timeout, method))

    new_volumes = _mounted_volumes() - pre_existing
    # both_appeared is carried, not acted on, here -- flash_board itself
    # has no output channel for "unusual but not a failure" information;
    # a later (CLI) task decides how to surface it to the user.
    volume, both_appeared = _choose_volume(new_volumes)
    if volume is None:
        raise FlashError(
            "Board %s: a volume appeared and then disappeared before it "
            "could be selected; retry." % role)

    time.sleep(0.5)  # let the mount settle before writing
    _copy_uf2(volume, uf2)

    if not wait_for(lambda: not os.path.isdir(volume), timeout):
        raise FlashError("Board %s: %s never unmounted after copy" % (role, volume))

    # Wait for the board to come back and confirm it is running our image.
    def reappeared():
        # find_boards() shells out to ioreg; a single transient failure
        # here must not abort the whole flash -- treat it as "not seen
        # yet" and keep polling until the timeout.
        try:
            boards = find_boards()
        except subprocess.CalledProcessError:
            return False
        return any(b["serial"] == serial for b in boards)

    if not wait_for(reappeared, timeout):
        raise FlashError(
            "Board %s (serial %s) did not re-enumerate within %.0fs after "
            "flashing." % (role, serial, timeout))

    time.sleep(REENUM_SETTLE)  # allow the CDC interface to settle after enumeration

    entry = next((b for b in find_boards() if b["serial"] == serial), None)
    if entry is None:
        raise FlashError(
            "Board %s (serial %s) re-enumerated but then vanished again "
            "before its tty could be resolved." % (role, serial))

    board.tty = entry["tty"]

    try:
        board.open()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise FlashError(
            "Board %s: could not reopen %s after flashing: %s"
            % (role, board.tty, exc))

    try:
        identified = board.identify()
    except OSError as exc:
        raise FlashError(
            "Board %s: whoami failed on a stale fd after flashing: %s"
            % (role, exc))

    if not identified:
        raise FlashError(
            "Board %s came back but did not answer whoami. If you flashed a "
            "release build, the control channel is compiled out." % role)

    if board.build_id != build_id:
        raise FlashError(
            "Board %s reports build id %r but %r was just built. The flash "
            "did not take effect; do not debug this firmware as if it were "
            "your new code." % (role, board.build_id, build_id))
