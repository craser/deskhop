# Zero-Touch Firmware Development Loop

**Date:** 2026-08-30
**Status:** Approved
**Branch:** debugging-loop

## Problem

Changing DeskHop firmware currently requires physical interaction with the
hardware. Entering flash mode means pressing a four-key hotkey
(Left Ctrl + Right Shift + C + O) on a keyboard attached to the device, and
`scripts/flash-debug.sh` ends by dropping into an interactive `screen`
session. Neither step can be driven by a script or an agent.

The goal is a closed edit -> build -> flash -> test -> diagnose loop in which
the only physical action ever required is plugging, unplugging, and moving the
USB devices under test.

## Goals

- Flash both boards with zero physical interaction with the DeskHop itself.
- Capture enough diagnostic detail to either confirm correct operation or
  identify the root cause of a device-compatibility bug.
- Every tool is non-interactive: exits with a status code, leaves a log file.
- Recover automatically from a bad image without a BOOTSEL press.

## Non-Goals

- SWD/debug-probe hardware. Rejected: the existing CRC-staged flash path plus
  the ROM bootloader fallback covers every failure short of a truly wedged
  board, and that residual case is worth one button press.
- Host-side capture of what macOS receives from DeskHop. The firmware-side
  causal chain is sufficient for the bugs in scope.
- A CDC control channel in release builds. Debug-to-debug is the working loop;
  release firmware keeps its current USB footprint.

## Root Cause Finding

While surveying the code for this design, a concrete defect surfaced that the
design also fixes.

TinyUSB's device stack is serviced by `usb_device_task` on **core0**
(`src/main.c:26`). The USB **host** stack is serviced by `usb_host_task` on
**core1** (`src/main.c:53`), and that is where device mount/unmount and HID
report callbacks fire. Nine of the fourteen `DEBUG_*` call sites live in
`src/usb.c` and `src/mouse.c` -- core1 code.

`dh_debug_printf` (`src/utils.c:218`) calls `tud_cdc_n_write()` and
`tud_cdc_write_flush()` directly. Every debug log from the USB host path
therefore invokes TinyUSB device APIs from core1 while core0 is concurrently
inside `tud_task()`, with no synchronization. Two consequences:

1. An unsynchronized cross-core race on TinyUSB device state.
2. A blocking flush on core1 can stall that loop past the 500 ms watchdog
   timeout (`src/include/watchdog.h:15`), which core0 only kicks while core1
   appears alive -- so the board can spontaneously reboot.

This is a plausible cause of the symptom recorded in commit 748a025,
"mostly working... with some keys not?". The non-blocking log transport below
is therefore a correctness fix, not a performance optimization.

## Budget

Measured from `build/deskhop.elf.map` at the current branch head:

- Flash: `__etext` at `0x100100d4` -- 0x100d4 (65,748) bytes used of the 188 KiB
  `FLASH` region.
- RAM: `__bss_end__` at `0x200227b0` -- 0x227b0 (141,232) bytes used of 256 KiB.
  `PICO_COPY_TO_RAM` is enabled, so the image occupies RAM as well. Roughly
  115 KiB free after the 2 KiB stacks.

The 8 KB of ring buffers proposed below fits comfortably.

## Architecture

Two halves. The firmware gains a small, bounded control-and-logging surface.
All orchestration lives in a host CLI. The firmware stays dumb on purpose:
its bugs are timing- and memory-sensitive, and a large diagnostic layer would
become a plausible source of the very defects being hunted.

```
  dhctl (host, Python 3)                DeskHop board (DH_DEBUG build)
  ----------------------                ------------------------------
  build  -> docker
  flash  -> "config\n"  ------------->  control_task (core0)
                                          sets watchdog magic words, reboot()
         <- /Volumes/DESKHOP <--------  MSC ramdisk, CRC-staged flash
         -> cp deskhop.uf2
         <- whoami / build id <-------  verified flash
  log    <- log stream    <-----------  cdc_drain_task (core0)
                                          <- ring core0  <- DEBUG_* (core0)
                                          <- ring core1  <- DEBUG_* (core1)
  cmd    -> "devices" etc ----------->  command table
```

### Component 1: Log transport

Rewrite of `dh_debug_printf` in `src/utils.c`.

Two static ring buffers, one per core, ~4 KB each. Per-core rings give
single-producer/single-consumer semantics by construction: no spinlock, no
cross-core TinyUSB call. `dh_debug_printf` formats into a stack buffer and
copies into its own core's ring, then returns. It never touches TinyUSB and
never blocks.

On a full ring the message is dropped and a per-ring counter incremented. When
space frees, a `LOST: <n> bytes` line is emitted so data is never lost
silently -- an unmarked gap in a log is worse than a marked one.

A new `cdc_drain_task` runs on **core0** in `tasks_core0`. Each pass it writes
at most `tud_cdc_n_write_available(0)` bytes from the two rings and flushes
once. Core0 is the only core that touches TinyUSB.

### Component 2: Runtime category mask

`DEBUG_*` macros in `src/include/main.h` gain a `log_enabled(CAT)` guard
against a `uint32_t` mask. Categories:

| Category | Content |
|---|---|
| `USB` | Mount/unmount, address, VID/PID, hub port, interface protocol |
| `DESC` | Raw HID report descriptor hex dump, emitted at mount |
| `PARSE` | Parser interpretation, including explicit unhandled-usage lines |
| `HIDIN` | Raw incoming HID reports |
| `HIDOUT` | Reports DeskHop emits to the host after translation |
| `STATE` | Output switching, config mode, hotkeys |
| `UART` | Inter-board packets |

Boot default is `USB|STATE`, which is quiet. The mask is settable at runtime
via the control channel, which makes it possible to A/B identical firmware
with logging on and off -- the direct test for the race described above.

### Component 3: Control channel

New `src/control.c` and `src/include/control.h`, compiled only under
`DH_DEBUG`. `control_task` runs on **core0** in `tasks_core0` and reads the
CDC OUT endpoint that already exists in the descriptor
(`src/usb_descriptors.c:216`) but is never read today.

Input is line-buffered to 64 bytes and dispatched off a command table.
Replies are framed distinctly from log lines so the host parser can separate
them from the stream: single-line replies as `<ok ...>` or `<err ...>`, and
multi-line dumps delimited by `<begin name>` / `<end name>`.

| Command | Effect |
|---|---|
| `config` | Set `watchdog_hw->scratch[5]`/`[6]` to the magic words and `reboot()`, identical to `src/handlers.c:141-143`. The flash trigger. |
| `bootsel` | `reset_usb_boot()`. Raw escape hatch. |
| `reboot` | Plain reboot. |
| `whoami` | Board role, firmware version, build ID, unique board ID, active output. |
| `devices` | Connected USB device table: address, VID/PID, protocol, interface flags. |
| `parsed <addr> <instance>` | Parser interpretation of that device's report descriptor. |
| `log <cat> on\|off`, `log status` | Runtime mask control. |
| `ping`, `help` | Liveness and discovery. |

Additionally, `tud_cdc_line_coding_cb` triggers `reset_usb_boot()` when the
host opens the port at 1200 baud. This is the standard RP2040 convention, is
roughly ten lines, and means a wedged command parser still does not cost a
button press.

### Component 4: Diagnostic content

Raw HID report descriptors are dumped to the log at mount time under `DESC`
rather than retained in RAM. Replugging the device is already an accepted part
of the loop, so retention buys nothing and costs standing memory.

`PARSE` emits explicit unhandled-usage lines. Descriptor usages the parser
does not recognize are where new-mouse bugs actually live, and today they fail
silently.

`HIDIN` and `HIDOUT` pair the raw incoming report with the report DeskHop
emits for it. That pairing is what establishes whether a fault is upstream or
downstream of DeskHop.

### Component 5: `scripts/dhctl`

One Python 3 entry point, standard library only. Ports are opened with
`stty -f <port> raw 115200` followed by plain file I/O -- the same mechanism
`screen` uses. No pyserial, no virtualenv: dependency drift is a primary way a
workflow like this decays.

| Subcommand | Behavior |
|---|---|
| `doctor` | Preflight: Docker running, both boards present, versions matching, ports free, no stale `screen` sessions. |
| `build [--release]` | Docker build; surfaces `--print-memory-usage` output; nonzero exit on failure. |
| `boards` | Enumerate via `ioreg` filtered to DeskHop VID/PIDs, then `whoami` each to map port to role. |
| `flash [--board A\|B\|both]` | The flash sequence below. |
| `log [--board] [--cat] [--out] [--follow]` | Capture to file, optionally following. |
| `cmd <board> "<cmd>"` | One-shot command, print reply, exit. |
| `session <name>` | Composite: build, flash both, start capture on both, announce ready. |
| `selftest` | End-to-end: flash, verify build ID, issue every command, check every reply. |

Board identification uses the device VID/PID -- `2e8a:107c` in normal mode and
`1209:c000` in config mode, where the MSC drive appears -- combined with the
Pico unique board ID reported as the USB serial
(`src/usb_descriptors.c:125-128`).

Note that the tty path is **not** derived from the serial. Measured on the
development Mac with both boards attached, the two boards report distinct
serials (`E6636825933CA036`, `E6636825933D5032`) but appear as
`/dev/cu.usbmodem1104` and `/dev/cu.usbmodem3104` -- names derived from the
USB `locationID`, which describes the physical port. Moving a cable to a
different port changes the path. `dhctl` therefore resolves paths by walking
the `ioreg` tree, pairing each DeskHop node's `USB Serial Number` with the
`IOCalloutDevice` of the `IOSerialBSDClient` in its subtree, and never by
pattern-matching a serial into a filename.

Board role is then confirmed by `whoami` rather than inferred from either the
path or the serial, so that a swapped cable cannot silently flash the wrong
board.

Logs are written to `logs/<timestamp>-<name>/board-a.log`, `board-b.log`, and
a `session.json` recording git SHA, build ID, active categories, and commands
issued. `logs` is already gitignored.

## Flash Sequence

Per board:

1. Resolve the port for the requested board role.
2. Send `config`; expect `<ok config>`, then the port to disappear.
3. Wait for `/Volumes/DESKHOP`, 30 s timeout.
4. Copy `build/deskhop.uf2` to the volume; `sync`.
5. Wait for the volume to unmount, indicating reboot.
6. Wait for the CDC port to reappear, 30 s timeout.
7. Send `whoami` and assert the reported build ID matches the image just built.

Step 7 is not optional. Without it a silently failed flash is
indistinguishable from a firmware bug, and debugging effort goes into code
that is not running.

The build ID is the short git SHA plus a `-dirty` suffix when the working tree
has uncommitted changes. It is computed **on the host by `dhctl build`**, not
inside the build container, which has no git binary and no `.git` directory
mounted in a usable state. `dhctl` passes it through as
`-DDH_BUILD_ID="<value>"`, the firmware stores it as a string constant, and
`whoami` reports it verbatim.

With `--board both`, boards are flashed sequentially and both versions are
verified at the end. An A/B version mismatch produces a loud warning; running
mismatched boards is a well-known source of confusing behavior.

## Recovery

Three layers precede any physical action:

1. `config` draws no reply -> fall back to the 1200-baud BOOTSEL trigger.
2. `/Volumes/RPI-RP2` appears instead of `/Volumes/DESKHOP` -> the board took
   the CRC-failure path at `src/ramdisk.c:90-93` and dropped to the ROM
   bootloader. `dhctl` flashes the UF2 directly there. A corrupt image
   self-heals with no button press.
3. The port never returns -> hard stop with a message naming the single
   physical action required.

## Loop Contract

Written to `docs/dev-loop.md`, with `CLAUDE.md` pointed at it.

1. Edit source.
2. `dhctl flash --board both` -- zero interaction, verified by build ID.
3. `dhctl log --board both --cat <categories>` in the background.
4. Request exactly one bundled physical action from the operator, for example:
   "unplug the mouse, wait three seconds, plug it back in, move it in a circle,
   click each button."
5. Read the log files; report either confirmed-working or a root cause citing
   specific log lines.
6. Repeat.

The governing rule: `dhctl` is never interactive. Nothing drops into `screen`;
every invocation exits with a status code and leaves a file behind. That is
what makes the loop drivable by an agent rather than only by a human.

## Testing

- **Firmware pure logic.** The ring buffer and the command parser operate on
  byte buffers with no hardware dependency. Both compile natively and are
  tested under `tests/` with a small C harness, no Pico SDK required.
- **Host tooling.** `dhctl`'s log parser, reply framing, board resolution, and
  flash state machine are tested with `unittest` against fakes.
- **Integration.** `dhctl selftest` exercises the real loop against real
  hardware: flash, verify build ID, issue every command, validate every reply.

## Migration

`scripts/build-debug.sh` and `scripts/flash-debug.sh` are deleted rather than
kept as shims; two paths to the same operation is how this decays.
`scripts/README.md`, `docs/debug-quick-reference.md`, and the README's
"Development Workflow (Debug Mode)" section are rewritten against `dhctl`.

## Implementation Order

Three phases, each independently useful and independently verifiable.

1. **Firmware.** Log transport, category mask, control channel, diagnostic
   content. Verifiable before any tooling exists: flash by hotkey once, then
   drive the new commands by hand over `screen`. This phase alone tests the
   cross-core race hypothesis.
2. **Tooling.** `dhctl` with `doctor`, `build`, `boards`, `flash`, `log`,
   `cmd`, then `session` and `selftest`. Closes the loop.
3. **Migration.** Delete the old scripts, rewrite the docs, add the loop
   contract.

## Risks

- **The loop is debug-build-only.** CDC is compiled out of release firmware,
  so flashing a release build costs one hotkey press to re-enter the loop.
  Accepted deliberately.
- **A wedged board still needs a button.** If firmware faults before USB
  enumerates, no software channel exists. The CRC-staged flash path makes this
  unlikely, and the ROM bootloader fallback catches most of the remainder.
- **macOS-specific.** `ioreg`, `/Volumes`, and `/dev/cu.*` are assumed. Linux
  support is a later change, isolated to a platform layer in `dhctl`.
- **Ring buffer sizing and drain throughput.** *Deferred, known open question.*
  4 KiB per core is a guess, and it is the least-supported number in this
  design. A high-report-rate gaming mouse producing `HIDIN` hex dumps can
  plausibly generate data faster than a 64-byte CDC endpoint drained once per
  core0 task-loop pass can carry it. If that happens, a larger buffer only
  delays the overflow rather than preventing it, and the fix is a change in
  approach rather than a constant: draining more than once per pass, raising
  `CFG_TUD_CDC_TX_BUFSIZE` from its current 64 bytes
  (`src/include/tusb_config.h:102`), emitting reports in a compact binary
  framing instead of hex text, or rate-limiting `HIDIN` at the source.

  Accepted for now rather than designed around, because the `LOST:` counters
  make the failure loud and measurable instead of silent, and because the
  actual throughput is cheap to measure once Phase 1 exists. Revisit if
  `LOST:` lines appear during ordinary capture.
