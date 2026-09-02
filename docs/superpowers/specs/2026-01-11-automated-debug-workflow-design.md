# Automated Debug Workflow Design

**Date:** 2026-01-11
**Status:** Approved
**Goal:** Enable fast edit-compile-test cycles with automatic firmware flashing and real-time debug logging

## Problem Statement

Current development workflow is slow (1-2 minutes per iteration):
- Must physically unplug DeskHop and hold BOOTSEL button
- Manually copy .uf2 file to mounted drive
- Wait for reboot
- No visibility into internal state - must test changes blindly

## Solution Overview

Two-part solution:
1. **Debug firmware build** with USB CDC serial logging
2. **Automated flash script** that handles the entire flash process

## Part 1: Debug Firmware Build

### Build System Changes

Add easy-to-invoke debug build:
```bash
./scripts/build-debug.sh
# Internally: docker-compose -f misc/docker.yml run --rm build_container cmake -DDH_DEBUG=ON
```

### Debug Logging Strategy

Leverage existing `DH_DEBUG` flag which enables CDC serial (tusb_config.h:94).

**What gets logged:**

1. **USB Host Events**
   - Device mount/unmount with device address
   - Hub detection and port enumeration
   - HID interface detection (keyboard/mouse/other)

2. **HID Report Processing**
   - Raw report bytes (hex dump)
   - Parsed values (keys pressed, mouse deltas)
   - Device index assignment

3. **State Changes**
   - Output switching (A↔B)
   - Config mode entry/exit
   - Error conditions and bounds check failures

**Log Format:**
```
[timestamp] CATEGORY: message
[12.345] USB: Device mounted addr=6 proto=KEYBOARD
[12.346] HID: Report[6] 00 00 04 00 00 00 00 00 (key 'a')
[12.350] STATE: Switched to output B
```

### Implementation Points

Add logging calls at key locations:
- `src/usb.c` - tuh_hid_mount_cb, tuh_hid_umount_cb, tuh_hid_report_received_cb
- `src/keyboard.c` - process_keyboard_report
- `src/mouse.c` - process_mouse_report, update_mouse_position
- `src/handlers.c` - All hotkey handlers
- `src/setup.c` - config_mode detection

## Part 2: Automated Flash Script

### Script: `scripts/flash-debug.sh`

**Flow:**

1. **Build firmware**
   ```bash
   docker-compose -f misc/docker.yml run --rm build_container \
     cmake -DDH_DEBUG=ON -S . -B build && cmake --build build
   ```

2. **Trigger config mode**
   - Manual trigger: Prompt user "Press config mode hotkey (Ctrl+Shift+C+O) now..."
   - Wait for drive to mount
   - Future enhancement: Auto-trigger via USB HID injection

3. **Wait for DESKHOP drive**
   ```bash
   # macOS
   while [ ! -d "/Volumes/DESKHOP" ]; do sleep 0.5; done

   # Linux alternative
   while [ ! -d "/media/$USER/DESKHOP" ]; do sleep 0.5; done
   ```
   - Timeout after 30 seconds if drive doesn't appear

4. **Flash firmware**
   ```bash
   cp build/deskhop.uf2 /Volumes/DESKHOP/
   sync
   echo "Firmware copied, waiting for reboot..."
   ```

5. **Wait for reboot and reconnect serial**
   ```bash
   # Wait for CDC device to appear
   while [ ! -e /dev/cu.usbmodem* ]; do sleep 0.5; done
   sleep 1  # Stabilization delay

   # Connect to serial console
   screen /dev/cu.usbmodem* 115200
   ```

### Error Handling

- Timeout if drive doesn't mount (30s)
- Detect if .uf2 copy fails
- Warn if serial device doesn't appear after reboot
- Display clear error messages at each step

### Platform Support

- Primary: macOS (user's current platform)
- Future: Linux support via conditional paths

## Expected Workflow

```
1. Edit code in src/
2. Run: ./scripts/flash-debug.sh
   → Builds debug firmware
   → Prompts for config mode hotkey
   → Automatically flashes
   → Opens serial console
3. See real-time logs while testing
4. Exit serial (Ctrl+A, K)
5. Repeat from step 1
```

**Time:** ~20-30 seconds vs 1-2 minutes currently

## Implementation Order

1. Add logging infrastructure and calls throughout codebase
2. Create build-debug.sh script
3. Create flash-debug.sh script
4. Test complete workflow
5. Document usage in README

## Future Enhancements

- Auto-trigger config mode via USB HID injection (eliminate manual hotkey press)
- Log filtering/verbosity levels
- Log to file for later analysis
- Integration with test automation

## Success Criteria

- Single command builds, flashes, and opens debug console
- Comprehensive logs visible during testing
- Total cycle time < 30 seconds
- Works reliably on macOS
- No manual file copying or device unplugging required
