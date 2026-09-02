# Rules for Working on the DeskHop Project

## Development Workflow

**IMPORTANT:** For the complete development workflow including building, flashing, and debugging, refer to the [README.md](README.md) file.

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

### Additional Documentation

- **Development loop:** See [docs/dev-loop.md](docs/dev-loop.md)
- **Script details:** See [scripts/README.md](scripts/README.md)
- **Debug quick reference:** See [docs/debug-quick-reference.md](docs/debug-quick-reference.md)

## Building

**Standard builds:**
  - ALWAYS use the `docker-compose -f misc/docker.yml run --rm build_container` command for production builds.

**Debug builds:**
  - Use `./scripts/dhctl flash --board both` (or `dhctl session` to also capture logs). See [docs/dev-loop.md](docs/dev-loop.md).
