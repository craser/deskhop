# DeskHop Debug Mode - Quick Reference Card

## Quick Start

```bash
# One command to rule them all
./scripts/flash-debug.sh
```

Then press: **Left Ctrl + Right Shift + C + O**

## Keyboard Hotkeys

### Config Mode
| Hotkey | Function |
|--------|----------|
| Left Ctrl + Right Shift + C + O | Enter config mode (flash firmware) |
| Right Shift + F12 + D | Remove flash config |
| Right Shift + F12 + Y | Save screen switch offset |

### Usage Mode
| Hotkey | Function |
|--------|----------|
| Right Ctrl + Right Alt | Toggle slow mouse mode |
| Right Ctrl + K | Lock/unlock desktop switching |
| Right Ctrl + L | Lock both outputs |
| Left Ctrl + Right Shift + G | Toggle gaming mode |
| Left Ctrl + Right Shift + S | Enable screensaver |
| Left Ctrl + Right Shift + X | Disable screensaver |
| Left Ctrl + Caps Lock | Switch between outputs |

## Serial Console Commands

### Connect to Serial
```bash
# macOS
screen /dev/cu.usbmodem* 115200

# Linux
screen /dev/ttyACM0 115200
```

### Exit Serial Console
```
Ctrl+A then K    # Kill screen session
Ctrl+A then D    # Detach (keep running)
```

### Capture Logs to File
```bash
# macOS
screen -L -Logfile debug.log /dev/cu.usbmodem* 115200

# Linux
screen -L -Logfile debug.log /dev/ttyACM0 115200

# Or pipe directly
cat /dev/cu.usbmodem* > debug.log  # macOS
cat /dev/ttyACM0 > debug.log       # Linux
```

## Debug Log Categories

### USB Events
Events related to USB device connection and enumeration.

**Example output:**
```
[1234] USB: Device mounted addr=6 proto=KEYBOARD
[1235] USB: Device unmounted addr=6
[1240] USB: Enumeration started
[1245] USB: Host initialized
```

**What to watch for:**
- Device not mounting → Check USB cable/connection
- Repeated mount/unmount → USB power or protocol issue
- Wrong protocol detected → HID descriptor issue

### HID Reports
Raw HID report data from keyboards and mice.

**Example output:**
```
[1236] HID: Report[6] len=8: 00 00 04 00 00 00 00 00
[1237] HID: Device addr=6 assigned device_idx=0 proto=KBD
[1238] HID: Mouse: dx=5 dy=-3 buttons=0x00
[1239] HID: Mouse: dx=0 dy=0 buttons=0x01
```

**Report format (Keyboard):**
```
Byte 0: Modifier keys (Ctrl, Shift, Alt, GUI)
Byte 1: Reserved
Byte 2-7: Key codes (up to 6 simultaneous keys)
```

**Report format (Mouse):**
```
dx: X movement delta (-127 to +127)
dy: Y movement delta (-127 to +127)
buttons: Bitmask (0x01=left, 0x02=right, 0x04=middle)
```

**What to watch for:**
- No reports when typing → Device not sending data
- Corrupted reports → Signal integrity issue
- Unexpected values → HID descriptor mismatch

### State Changes
System state transitions and mode changes.

**Example output:**
```
[2100] STATE: Output switched to B
[2101] STATE: Output switched to A
[2150] STATE: Entering config mode
[2151] STATE: Exiting config mode
[2200] STATE: Gaming mode enabled
[2201] STATE: Gaming mode disabled
```

**What to watch for:**
- Unexpected switches → Check hotkey detection
- No switch when expected → Hotkey not recognized
- Rapid switching → Edge detection sensitivity issue

### Mouse Tracking
Mouse movement and edge detection.

**Example output:**
```
[2200] MOUSE: Position: x=1920 y=540 (absolute)
[2201] MOUSE: Edge detected at x=1920, switching output
[2202] MOUSE: New position: x=0 y=540 (absolute)
[2203] MOUSE: Movement: dx=5 dy=-3 (relative)
```

**What to watch for:**
- Position drift → Accumulation error
- Wrong edge detection → Screen bounds misconfigured
- Jittery cursor → Report rate or smoothing issue

## Common Issues & Solutions

### Build Issues

#### Docker not running
```
Error: Cannot connect to Docker daemon
Solution: Start Docker Desktop or systemd docker service
```

#### Permission denied on scripts
```
Error: Permission denied: ./scripts/flash-debug.sh
Solution: chmod +x scripts/*.sh
```

#### Build fails with CMake error
```
Error: CMake Error at CMakeLists.txt...
Solution: Check CMakeLists.txt syntax, verify Docker image is up to date
```

### Flashing Issues

#### DESKHOP drive not mounting
```
Problem: Script times out waiting for drive
Solutions:
1. Verify USB connection is secure
2. Press config hotkey again: Left Ctrl + Right Shift + C + O
3. Try other USB port
4. Try manual bootloader mode: hold button while plugging in
5. Check system logs:
   macOS: Console.app → filter "DESKHOP"
   Linux: dmesg | tail -50
```

#### Firmware copy fails
```
Problem: cp: cannot create regular file
Solutions:
1. Check drive is writable: ls -la /Volumes/DESKHOP
2. Verify not a ROM bootloader mount (should show config.htm)
3. Try unmounting and re-entering config mode
```

#### Device doesn't reboot after flash
```
Problem: Drive stays mounted after copying .uf2
Solutions:
1. Verify .uf2 file is valid (check size > 0)
2. Wait longer (up to 10 seconds)
3. Manually unmount and reconnect USB
4. Check debug logs for firmware panic/error
```

### Serial Console Issues

#### Serial device not found
```
Problem: No /dev/cu.usbmodem* or /dev/ttyACM0
Solutions:
1. Wait 5-10 seconds after device reboot
2. List all USB devices:
   macOS: ls /dev/cu.usb*
   Linux: ls /dev/ttyACM* /dev/ttyUSB*
3. Check device enumeration:
   macOS: system_profiler SPUSBDataType
   Linux: lsusb -v
4. Try different USB port
```

#### Permission denied on serial device (Linux)
```
Problem: screen: Cannot open /dev/ttyACM0: Permission denied
Solution:
sudo usermod -a -G dialout $USER
newgrp dialout
# or use sudo
sudo screen /dev/ttyACM0 115200
```

#### Screen session already active
```
Problem: There is already a screen on /dev/ttyACM0
Solutions:
1. List sessions: screen -ls
2. Reattach: screen -r
3. Kill session: screen -X -S [session-id] quit
4. Kill all: killall screen
```

#### No output in serial console
```
Problem: Connected but no logs appearing
Solutions:
1. Verify firmware was built with DH_DEBUG=ON
2. Try pressing keys/moving mouse to generate events
3. Check baud rate is 115200
4. Try reconnecting: Ctrl+A K, then reconnect
5. Rebuild with build-debug.sh (not regular build)
```

### Runtime Issues

#### Mouse not switching screens
```
Debug logs to check:
1. Look for MOUSE: Position logs
2. Verify edge coordinates match screen resolution
3. Check for "Edge detected" messages

Solutions:
1. Calibrate screen offset: Right Shift + F12 + Y
2. Check screen configuration in config mode
3. Verify absolute mouse mode is active
4. Check if switch lock is enabled (Right Ctrl + K to toggle)
```

#### Keyboard hotkeys not working
```
Debug logs to check:
1. Look for HID: Report logs when pressing hotkey
2. Verify modifier bytes match expected values
3. Check for STATE: messages when hotkey pressed

Solutions:
1. Try different keyboard
2. Verify keyboard sends both modifiers simultaneously
3. Check if gaming mode is active (disables switching)
4. Review HID reports for correct modifier codes:
   Left Ctrl = 0x01
   Right Shift = 0x20
```

#### Keys repeating or stuck
```
Debug logs to check:
1. Look for key-down without key-up in HID reports
2. Check for repeated identical reports

Solutions:
1. Disconnect/reconnect keyboard
2. Check for physical key issues
3. Try different USB port
4. Review HID report timing in logs
```

#### USB device keeps disconnecting
```
Debug logs to check:
1. Look for mount/unmount cycles
2. Check for USB enumeration failures
3. Look for power-related messages

Solutions:
1. Use powered USB hub
2. Try shorter/better USB cable
3. Check USB port power delivery
4. Verify device power consumption is within spec
```

## Debug Workflow Examples

### Example 1: Investigating Mouse Switching Issue

**Problem:** Mouse won't switch to second monitor

**Debug process:**
```bash
# 1. Flash debug firmware
./scripts/flash-debug.sh

# 2. Move mouse toward edge and watch logs
# Look for:
[1000] MOUSE: Position: x=1919 y=500
[1001] MOUSE: Position: x=1920 y=500  # edge reached
# Expected (but missing):
[1002] MOUSE: Edge detected, switching output
```

**Diagnosis:** Edge detection not triggering

**Solutions to try:**
1. Verify screen resolution in config matches actual
2. Check screen offset calibration
3. Review edge detection threshold code

### Example 2: Keyboard Key Not Working

**Problem:** 'A' key doesn't work on one output

**Debug process:**
```bash
# 1. Connect to serial console
screen /dev/cu.usbmodem* 115200

# 2. Press 'A' key and watch logs
# Expected:
[2000] HID: Report[6] len=8: 00 00 04 00 00 00 00 00
# (0x04 is HID code for 'A')

# 3. Check if report is forwarded
[2001] HID: Forwarding to output A
```

**Diagnosis:** Either key not detected OR not forwarded

**Solutions to try:**
1. If no report → keyboard issue
2. If report but not forwarded → check output logic
3. If forwarded but doesn't type → output HID issue

### Example 3: Config Mode Not Entering

**Problem:** Config hotkey doesn't trigger config mode

**Debug process:**
```bash
# 1. Connect to serial (if possible)
# 2. Press: Left Ctrl + Right Shift + C + O
# 3. Watch for HID reports:
[3000] HID: Report[6] len=8: 01 00 06 12 00 00 00 00
# Byte 0 (modifiers): 0x01 = Left Ctrl
# PROBLEM: Right Shift not detected (should be 0x21)
```

**Diagnosis:** Keyboard not sending both modifiers

**Solutions:**
1. Try different keyboard
2. Verify keyboard supports N-key rollover
3. Try alternative config entry method (hold button)

## Performance Monitoring

### USB Report Rate
Watch timestamp deltas between HID reports:
```
[1000] HID: Report[6] len=8: 00 00 04 00 00 00 00 00
[1001] HID: Report[6] len=8: 00 00 00 00 00 00 00 00
# Delta: 1ms = 1000Hz polling rate
```

### Switch Latency
Measure time between edge detection and output switch:
```
[2000] MOUSE: Edge detected, switching output
[2002] STATE: Output switched to B
# Latency: 2ms
```

### Memory Usage
Look for memory allocation logs (if enabled):
```
[5000] MEM: Heap used: 45KB / 256KB
[5001] MEM: Stack used: 2KB / 8KB
```

## Additional Resources

- [Scripts Documentation](../scripts/README.md) - Detailed script usage
- [Main README](../README.md) - Project overview and features
- [User Manual](../misc/user-manual.pdf) - End user guide

## Tips & Tricks

### Filtering Logs
When logs are too verbose, filter in real-time:
```bash
# Only show USB events
screen /dev/cu.usbmodem* 115200 | grep "USB:"

# Only show state changes
screen /dev/cu.usbmodem* 115200 | grep "STATE:"

# Multiple categories
screen /dev/cu.usbmodem* 115200 | grep -E "USB:|STATE:"
```

### Log Analysis
After capturing logs to file:
```bash
# Count events by category
grep -o '\[.*\] [A-Z]*:' debug.log | cut -d: -f1 | sort | uniq -c

# Find errors
grep -i error debug.log

# Extract mouse movements
grep "MOUSE:" debug.log > mouse.log

# Timeline of specific device
grep "addr=6" debug.log
```

### Bisecting Issues
When issue is intermittent:
```bash
# 1. Capture long session
screen -L -Logfile debug-$(date +%s).log /dev/cu.usbmodem* 115200

# 2. Reproduce issue multiple times
# 3. Note timestamps when issue occurred
# 4. Exit and analyze logs around those timestamps
grep -C 50 "STATE: Output switched" debug-*.log
```

### Remote Debugging
When device is on different machine:
```bash
# On target machine (where device connected)
cat /dev/cu.usbmodem* | nc -l 1234

# On development machine
nc target-machine 1234
```

## Cheat Sheet Summary

| Task | Command |
|------|---------|
| Build & Flash | `./scripts/flash-debug.sh` |
| Build only | `./scripts/build-debug.sh` |
| Flash manually | `cp build_debug/deskhop.uf2 /Volumes/DESKHOP/` |
| Connect serial (macOS) | `screen /dev/cu.usbmodem* 115200` |
| Connect serial (Linux) | `screen /dev/ttyACM0 115200` |
| Exit screen | `Ctrl+A` then `K` |
| Capture logs | `screen -L -Logfile debug.log /dev/...` |
| Enter config mode | Left Ctrl + Right Shift + C + O |
| Switch outputs | Left Ctrl + Caps Lock |
| Gaming mode | Left Ctrl + Right Shift + G |
| List serial devices (macOS) | `ls /dev/cu.usb*` |
| List serial devices (Linux) | `ls /dev/ttyACM* /dev/ttyUSB*` |
| Kill screen sessions | `killall screen` |

## Platform-Specific Notes

### macOS
- Mount point: `/Volumes/DESKHOP`
- Serial device: `/dev/cu.usbmodem*`
- No special permissions needed for serial

### Linux
- Mount point: `/media/$USER/DESKHOP` or `/run/media/$USER/DESKHOP`
- Serial device: `/dev/ttyACM0` or `/dev/ttyUSB0`
- Add user to dialout group: `sudo usermod -a -G dialout $USER`

### Windows (WSL2)
- Build in WSL2, flash from Windows
- Use PuTTY for serial console (COM port, 115200 baud)
- Device Manager → Ports to find COM port number

---

**Version:** 1.0
**Last Updated:** January 2026
**Firmware:** DeskHop with DH_DEBUG enabled
