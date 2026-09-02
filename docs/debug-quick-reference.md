# DeskHop Debug Quick Reference

A one-page card. For the full development loop and how to diagnose a device
compatibility bug, see [dev-loop.md](dev-loop.md).

## Five commands you'll use most

    ./scripts/dhctl doctor                              environment check
    ./scripts/dhctl flash --board both                  build and flash both boards
    ./scripts/dhctl session <name> --cat usb,desc,parse capture a test session
    ./scripts/dhctl cmd A whoami                        one-shot command
    ./scripts/dhctl log --cat hidin --duration 20        capture without flashing

## Log categories (the diagnostic chain)

| Stage | Category | Question it answers |
|---|---|---|
| Enumeration | `usb` | Did DeskHop see the device at all? |
| Descriptor | `desc` | What did the device claim it can do? |
| Parsing | `parse` | Did DeskHop understand the claim? Look for `unhandled usage`. |
| Input | `hidin` | Are reports arriving? |
| Output | `hidout` | Did DeskHop emit anything in response? |

Also available: `state`, `uart`, and `all`. Default mask is `usb`+`state`.
Enable categories *before* plugging in the device under test — the HID
descriptor dump fires at USB mount time. `dhctl session` handles this
ordering for you.

## Control channel commands

Sent via `./scripts/dhctl cmd <A|B> <command>`:

    ping      liveness check
    help      list commands
    whoami    board role, version, build id
    config    reboot into config mode (mounts DESKHOP drive)
    bootsel   reboot into ROM bootloader (mounts RPI-RP2)
    reboot    plain reboot
    log       log <cat|all> <on|off> | log status
    devices   list connected HID interfaces
    parsed    parsed <addr> <instance>: dump parsed descriptor

Only available on `DH_DEBUG` builds; compiled out of release firmware.

## Recovery ladder

`dhctl` tries these automatically, in order, before asking a human to do
anything:

1. The `config` control-channel command.
2. A 1200-baud/DTR bootloader trigger.
3. Flashing to whichever volume appears (`DESKHOP` or `RPI-RP2` — the
   latter is recoverable, not a dead end).

Only if all three fail: hold BOOTSEL while reconnecting the board's USB
cable, then `./scripts/dhctl flash --board <role>`.

## Common gotchas

- **Keyboard for the hotkey must be plugged into the DeskHop, not the Mac.**
- `LOST: n bytes` in a log means the capture is incomplete — don't trust it.
- Never run two captures against the same board at once.
- Debug builds live in `build_debug/`, not `build/` — CMake cache
  variables are sticky, so sharing one directory lets a later build
  silently inherit a stale `DH_DEBUG`/`DH_BUILD_ID` and produce a
  binary that lies about its own version.
- Linker "FLASH 100%" is not a headroom signal — `.pad` fills it by design.
  Check `.pad`'s size in `build_debug/deskhop.elf.map` instead.
