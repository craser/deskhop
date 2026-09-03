# DeskHop Development Loop

The edit / build / flash / test / diagnose cycle. The only physical action
required is plugging, unplugging, and moving the USB devices under test.
Nothing here requires touching the DeskHop itself.

## Prerequisites

Both boards connected to the development Mac by USB, running a `DH_DEBUG`
build. Check with:

    ./scripts/dhctl doctor

`doctor` exits 0 only when the environment can actually run the loop. It also
prints a `note` line comparing the boards' running build against what the
working tree would build right now — informational only, since a stale board
doesn't block the loop (`flash --board both` fixes it) and never affects the
exit code.

The control channel that this whole workflow depends on is compiled out of
release builds. If `doctor` reports that no board answered, the running
firmware is either a release build or predates this tooling, and there is no
software way in. Press the config-mode hotkey once (Left Ctrl + Right Shift +
C + O), or hold BOOTSEL while reconnecting the board's USB cable, then flash
a debug build. After that one-time bootstrap the loop is self-sustaining —
every subsequent flash keeps the control channel alive.

**The keyboard used for the hotkey must be plugged into the DeskHop, not
into the Mac.** If it enumerates in the Mac's own USB stack, DeskHop never
sees it and the hotkey does nothing. This is easy to get wrong and easy to
mistake for a firmware bug.

## The Loop

1. Edit source.
2. `./scripts/dhctl flash --board both`
   Builds, flashes both boards with no interaction, and verifies that each
   board reports the build id that was just built. Measured on hardware:
   roughly 60 s including a clean Docker build, roughly 40 s with
   `--skip-build`. The build dominates the difference, so `--skip-build` is
   the fast path when the firmware hasn't changed since the last build.
3. `./scripts/dhctl session <name> --cat usb,desc,parse,hidin,hidout`
   Flashes, starts capture on both boards, and prints `READY:` once — and
   only once — log categories are enabled and any stale buffered output has
   been drained. Do not enable categories after plugging in the device under
   test: the HID report descriptor dump fires at USB *mount* time, and a
   category enabled after that moment captures nothing, with no indication
   why. `dhctl session` gets this ordering right by construction; anyone
   improvising a capture by hand (`cat` on the serial device, a raw `screen`
   session) has to get it right themselves.
4. Perform the one physical action requested.
5. Read the logs under `logs/<timestamp>-<name>/`.

Never run two captures against the same board at once. They steal each
other's bytes off the same serial device, and the result looks exactly like
a firmware defect. `dhctl` refuses to start a second capture against a board
already in use; a person driving `cat` or `screen` by hand is not protected
and will get corrupted output with no error.

This is enforced per board, not tool-wide: a command aimed at a board
whose tty is already locked by another `dhctl` invocation is refused, but
every other command against the *other* board keeps working normally.
Running `dhctl session` in one shell and `dhctl cmd <the other board> ...`
in another at the same time is an intended, supported workflow, not a
race.

The refusal message is honest about what it can and can't confirm: it
reports the requested board as not found, and separately notes that some
tty is locked by another process and might be the board in question — but
never asserts that it IS, because a locked tty can't be opened to ask it
`whoami`, so its identity genuinely can't be confirmed from here. Don't
read "not found" as necessarily "unplugged" while another `dhctl`
invocation is running; check what else is active before assuming the
board itself is the problem.

If a capture's log contains `LOST: <n> bytes`, the firmware's ring buffer
overflowed and the capture is incomplete — most likely during a large
descriptor dump. Treat any such capture as untrustworthy rather than reading
meaning into what did arrive. Reducing the enabled categories (`hidin` is the
highest-volume one) or shortening the capture window makes this less likely.
Even so, sustained `hidin` capture can outrun the USB link: a 64-byte bulk
endpoint per 1&nbsp;ms frame is a hard throughput ceiling, not a tuning knob.

## Diagnosing a Device Compatibility Bug

The causal chain, in order. Read it top to bottom; the first stage that
looks wrong is the root cause.

| Stage | Category | Question it answers |
|---|---|---|
| Enumeration | `usb` | Did DeskHop see the device at all? |
| Descriptor | `desc` | What did the device claim it can do? (raw HID report descriptor) |
| Parsing | `parse` | Did DeskHop understand the claim? Look for `unhandled usage`. |
| Input | `hidin` | Are reports arriving? |
| Output | `hidout` | Did DeskHop emit anything in response? |

`unhandled usage` lines in the `parse` category are the most common root
cause for an unsupported device: the device claims a usage the parser drops
on the floor. A real example found during this project, from an actual hardware
capture (not a hypothetical): a keyboard exposing usage page `0xff60` (the
QMK/VIA vendor raw-HID interface) sent 32-byte reports DeskHop silently
discarded — previously invisible, now a `parse`-level `unhandled usage`
line.

## Commands

    ./scripts/dhctl doctor                    environment check
    ./scripts/dhctl boards                    list boards, roles, build ids
    ./scripts/dhctl build                     build only
    ./scripts/dhctl flash --board both        build and flash
    ./scripts/dhctl cmd A whoami               one-shot command
    ./scripts/dhctl cmd A devices               list connected HID interfaces
    ./scripts/dhctl cmd A "parsed 2 0"          dump a parsed descriptor
    ./scripts/dhctl log --cat hidin --duration 20
    ./scripts/dhctl selftest                  end-to-end loop check

`board` selection where offered accepts `A`, `B`, or `both` (the default for
`flash` and `log`). Log categories: `usb`, `desc`, `parse`, `hidin`,
`hidout`, `state`, `uart` — comma-separated, or `all`. The default mask if
none are requested is `usb`+`state`.

The control channel itself understands: `ping`, `help`, `whoami`, `config`,
`bootsel`, `reboot`, `log`, `devices`, `parsed`. `./scripts/dhctl cmd <A|B>
help` lists them from the live board.

## If Something Goes Wrong

`dhctl` recovers on its own from most failures, trying each of these in
order: the `config` control-channel command, then a 1200-baud/DTR bootloader
trigger, then flashing to whichever volume actually appears — `DESKHOP` or
`RPI-RP2`. `RPI-RP2` means the firmware's CRC check dropped the board to the
ROM bootloader; it is recoverable, not a dead end.

Only if all three steps fail does a physical action become necessary, and
`dhctl` says so explicitly rather than hanging. In that case: hold the
board's BOOTSEL button while reconnecting its USB cable, then run
`./scripts/dhctl flash --board <role>`.

## Why `build_debug/` Is Separate From `build/`

Debug builds live in `build_debug/`; production builds live in `build/`.
This is not cosmetic: CMake cache variables are sticky. If a debug build and
a production build shared one build directory, a later production build
would inherit `DH_DEBUG=ON` and a stale `DH_BUILD_ID` left over in the cache
from whichever debug build ran last — silently producing a "release" binary
that is actually a debug build reporting someone else's build id. That is
exactly the failure `dhctl flash`'s build-id verification exists to catch,
so reusing one directory by hand defeats that safety check without any
warning that it happened.

## Why the Loop Is Built This Way

If something here looks more convoluted than it needs to be — the log
ring's alternation, the discard-don't-truncate rule on over-long control
lines, the tty lock, the volume-mounted refusal in `flash` — see
[docs/design-decisions.md](design-decisions.md) before simplifying it. It
records, for each of those, what breaks if the simpler version ships.

## A Note on Flash Headroom

Do not use the linker's "FLASH 100%" figure as a headroom signal — a `.pad`
section fills the remaining region by design in every build, including the
original firmware, so that figure is always at or near 100% regardless of
actual free space. The real number is the size of the `.pad` section in
`build_debug/deskhop.elf.map`. This distinction caused a false low-headroom
alarm during this project's own development.
