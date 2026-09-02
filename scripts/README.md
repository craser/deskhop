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
