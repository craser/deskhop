# DeskHop Development Scripts

This directory contains automation scripts for building and flashing debug firmware.

## Scripts Overview

### flash-debug.sh

**Purpose:** Automated end-to-end workflow for building, flashing, and connecting to debug firmware.

**Usage:**
```bash
./scripts/flash-debug.sh
```

**What it does:**
1. Builds debug firmware using Docker (calls `build-debug.sh`)
2. Prompts you to enter config mode (Left Ctrl + Right Shift + C + O)
3. Waits for DESKHOP drive to mount (30 second timeout)
4. Copies firmware to the device
5. Waits for device to reboot
6. Automatically connects to serial console (screen)

**Requirements:**
- Docker and docker-compose installed
- DeskHop device connected via USB
- macOS (uses `/Volumes/DESKHOP` and `/dev/cu.usbmodem*`)

**Exit serial console:**
- Press `Ctrl+A` then `K` to exit screen

**Troubleshooting:**

If the script times out waiting for the drive:
- Verify DeskHop is connected via USB
- Ensure you pressed the config mode hotkey: Left Ctrl + Right Shift + C + O
- Check if drive mounted elsewhere: `ls /Volumes/`

If serial device not found:
- List available serial devices: `ls /dev/cu.usb*`
- You may need to connect manually: `screen /dev/cu.usbmodem* 115200`

### build-debug.sh

**Purpose:** Build DeskHop firmware with debug logging enabled.

**Usage:**
```bash
./scripts/build-debug.sh
```

**What it does:**
1. Cleans the build directory
2. Runs CMake with `-DDH_DEBUG=ON` flag inside Docker container
3. Builds the firmware
4. Shows output file size

**Output:**
- Creates `build_debug/deskhop.uf2` with debug logging enabled

**Requirements:**
- Docker and docker-compose installed
- Uses the build container defined in `misc/docker.yml`

**Build flags:**
- `DH_DEBUG=ON` - Enables debug logging via USB serial

**Manual build alternative:**

If you prefer to build without Docker:
```bash
rm -rf build
mkdir -p build
cmake -S . -B build -DDH_DEBUG=ON
cmake --build build
```

Note: This requires having the ARM toolchain installed locally.

## Debug Logging

When built with `DH_DEBUG=ON`, the firmware outputs detailed logs via USB serial:

### Log Categories

**USB Events:**
```
[1234] USB: Device mounted addr=6 proto=KEYBOARD
[1235] USB: Device unmounted addr=6
```

**HID Reports:**
```
[1236] HID: Report[6] len=8: 00 00 04 00 00 00 00 00
[1237] HID: Device addr=6 assigned device_idx=0 proto=KBD
```

**State Changes:**
```
[2100] STATE: Output switched to B
[2150] STATE: Entering config mode
```

**Mouse Data:**
```
[2200] HID: Mouse: dx=5 dy=-3 buttons=0x00
[2201] MOUSE: Edge detected, switching output
```

### Log Format

All logs follow the format:
```
[timestamp_ms] CATEGORY: Message
```

Where:
- `timestamp_ms` - Milliseconds since boot
- `CATEGORY` - Log category (USB, HID, STATE, MOUSE, etc.)
- `Message` - Descriptive log message

## Platform Compatibility

### macOS
All scripts should work out of the box.

**Device paths:**
- Mount point: `/Volumes/DESKHOP`
- Serial device: `/dev/cu.usbmodem*`

### Linux
Scripts need modification for Linux paths.

**Required changes in flash-debug.sh:**
```bash
MOUNT_PATH="/media/$USER/DESKHOP"  # or /run/media/$USER/DESKHOP
SERIAL_DEVICE="/dev/ttyACM*"
```

**Serial console:**
```bash
screen /dev/ttyACM0 115200
```

### Windows
Not supported directly. Use WSL2 or manual workflow.

**Manual workflow:**
1. Run `build-debug.sh` (in WSL2 or Git Bash with Docker)
2. Press config mode hotkey
3. Copy `build_debug/deskhop.uf2` to the DESKHOP drive in Windows Explorer
4. Use PuTTY or another terminal to connect to the COM port at 115200 baud

## Development Workflow

### Typical Session

1. **Make code changes** in your editor

2. **Build and flash:**
   ```bash
   ./scripts/flash-debug.sh
   ```

3. **Test and observe debug output** in the serial console

4. **Iterate:**
   - Exit serial console (Ctrl+A, K)
   - Make changes
   - Repeat from step 2

### Build Only (No Flash)

If you just want to verify compilation:
```bash
./scripts/build-debug.sh
```

### Flash Existing Build

If you already have a build and just want to flash:
```bash
# Enter config mode manually: Left Ctrl + Right Shift + C + O
cp build_debug/deskhop.uf2 /Volumes/DESKHOP/
screen /dev/cu.usbmodem* 115200
```

## Troubleshooting

### Build Failures

**Problem:** Docker build fails
```
Solution: Ensure Docker daemon is running
$ docker ps
```

**Problem:** Permission denied on scripts
```
Solution: Make scripts executable
$ chmod +x scripts/*.sh
```

### Flashing Issues

**Problem:** DESKHOP drive won't mount
```
Solutions:
1. Verify USB connection
2. Try pressing config hotkey again
3. Try holding physical button while connecting USB
4. Check system mount logs: dmesg | tail (Linux) or Console.app (macOS)
```

**Problem:** Firmware copy fails
```
Solution: Check drive permissions
$ ls -la /Volumes/DESKHOP
```

### Serial Console Issues

**Problem:** Serial device not found
```
Solutions:
1. List all USB devices: ls /dev/cu.usb* (macOS) or ls /dev/ttyACM* (Linux)
2. Wait a few more seconds for device enumeration
3. Try unplugging and replugging USB
```

**Problem:** Screen permission denied (Linux)
```
Solution: Add user to dialout group
$ sudo usermod -a -G dialout $USER
$ newgrp dialout
```

**Problem:** Screen session already exists
```
Solution: Kill existing sessions
$ screen -ls
$ screen -X -S [session-id] quit
```

## Advanced Usage

### Custom Build Flags

Edit `build-debug.sh` to add custom CMake flags:
```bash
cmake -S . -B build -DDH_DEBUG=ON -DCUSTOM_FLAG=value
```

### Capture Debug Logs

Instead of interactive screen session:
```bash
# After flashing, log to file
screen -L -Logfile debug.log /dev/cu.usbmodem* 115200
```

Or use cat to pipe logs:
```bash
cat /dev/cu.usbmodem* > debug.log
```

### Remote Development

When developing remotely, you can:
1. Build locally or in CI
2. SCP the .uf2 file to target machine
3. Flash on target machine where device is connected

```bash
# On build machine
./scripts/build-debug.sh
scp build_debug/deskhop.uf2 target-machine:~/

# On target machine
# Enter config mode, then:
cp ~/deskhop.uf2 /Volumes/DESKHOP/
```

## See Also

- [Debug Quick Reference](../docs/debug-quick-reference.md) - Quick reference card
- [README.md](../README.md) - Main project documentation
- [User Manual](../misc/user-manual.pdf) - End user documentation
