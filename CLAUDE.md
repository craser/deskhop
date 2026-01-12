# Rules for Working on the DeskHop Project

## Development Workflow

**IMPORTANT:** For the complete development workflow including building, flashing, and debugging, refer to the [README.md](README.md) file.

### Quick Reference

**For standard builds:**
- Use: `docker-compose -f misc/docker.yml run --rm build_container`

**For debug builds with automated flashing:**
- Use: `./scripts/flash-debug.sh`
- Follow the README.md "Development Workflow (Debug Mode)" section
- This provides automated building, flashing, and real-time debug logging

### Additional Documentation

- **Complete development workflow:** See [README.md](README.md) - "Development Workflow (Debug Mode)" section
- **Script details:** See [scripts/README.md](scripts/README.md)
- **Debug troubleshooting:** See [docs/debug-quick-reference.md](docs/debug-quick-reference.md)

## Building

**Standard builds:**
  - ALWAYS use the `docker-compose -f misc/docker.yml run --rm build_container` command for production builds.

**Debug builds:**
  - Use `./scripts/build-debug.sh` for debug builds with logging enabled.
  - Or use `./scripts/flash-debug.sh` for complete build + flash + serial console automation.
