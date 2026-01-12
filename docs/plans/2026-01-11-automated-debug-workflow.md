# Automated Debug Workflow Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Enable fast edit-compile-test cycles with automatic firmware flashing and real-time debug logging.

**Architecture:** Two-part solution: (1) Debug firmware build with CDC USB serial logging throughout the codebase, (2) Automated bash scripts that build, flash, and connect to serial console automatically.

**Tech Stack:** C, CMake, TinyUSB CDC, Bash, Docker

---

## Task 1: Add Debug Logging Infrastructure

**Files:**
- Modify: `src/include/main.h` (add debug logging macros)
- Modify: `src/utils.c` (add logging implementation)

**Step 1: Add debug logging macros to main.h**

Add after the existing includes, around line 50:

```c
/* Debug logging macros - only active when DH_DEBUG is defined */
#ifdef DH_DEBUG
    #include <stdio.h>
    #define DEBUG_LOG(fmt, ...) printf("[%lu] " fmt "\n", time_us_64() / 1000, ##__VA_ARGS__)
    #define DEBUG_USB(fmt, ...) printf("[%lu] USB: " fmt "\n", time_us_64() / 1000, ##__VA_ARGS__)
    #define DEBUG_HID(fmt, ...) printf("[%lu] HID: " fmt "\n", time_us_64() / 1000, ##__VA_ARGS__)
    #define DEBUG_STATE(fmt, ...) printf("[%lu] STATE: " fmt "\n", time_us_64() / 1000, ##__VA_ARGS__)
#else
    #define DEBUG_LOG(fmt, ...)
    #define DEBUG_USB(fmt, ...)
    #define DEBUG_HID(fmt, ...)
    #define DEBUG_STATE(fmt, ...)
#endif
```

**Step 2: Verify it compiles**

Run: `docker-compose -f misc/docker.yml run --rm build_container`
Expected: Builds successfully

**Step 3: Commit**

```bash
git add src/include/main.h
git commit -m "feat: add debug logging macros"
```

---

## Task 2: Add USB Device Event Logging

**Files:**
- Modify: `src/usb.c:100-120` (tuh_hid_umount_cb)
- Modify: `src/usb.c:122-176` (tuh_hid_mount_cb)

**Step 1: Add logging to tuh_hid_umount_cb**

In `src/usb.c`, add logging at the start of `tuh_hid_umount_cb` (after line 102):

```c
void tuh_hid_umount_cb(uint8_t dev_addr, uint8_t instance) {
    uint8_t itf_protocol = tuh_hid_interface_protocol(dev_addr, instance);

    DEBUG_USB("Device unmounted addr=%d instance=%d proto=%s",
              dev_addr, instance,
              itf_protocol == HID_ITF_PROTOCOL_KEYBOARD ? "KEYBOARD" :
              itf_protocol == HID_ITF_PROTOCOL_MOUSE ? "MOUSE" : "OTHER");

    if (dev_addr > MAX_DEVICES || instance >= MAX_INTERFACES)
        return;
```

**Step 2: Add logging to tuh_hid_mount_cb**

In `src/usb.c`, add logging after line 124:

```c
void tuh_hid_mount_cb(uint8_t dev_addr, uint8_t instance, uint8_t const *desc_report, uint16_t desc_len) {
    uint8_t itf_protocol = tuh_hid_interface_protocol(dev_addr, instance);

    DEBUG_USB("Device mounted addr=%d instance=%d proto=%s desc_len=%d",
              dev_addr, instance,
              itf_protocol == HID_ITF_PROTOCOL_KEYBOARD ? "KEYBOARD" :
              itf_protocol == HID_ITF_PROTOCOL_MOUSE ? "MOUSE" : "OTHER",
              desc_len);

    if (dev_addr > MAX_DEVICES || instance >= MAX_INTERFACES)
        return;
```

**Step 3: Verify it compiles**

Run: `docker-compose -f misc/docker.yml run --rm build_container`
Expected: Builds successfully

**Step 4: Commit**

```bash
git add src/usb.c
git commit -m "feat: add USB device mount/unmount logging"
```

---

## Task 3: Add HID Report Logging

**Files:**
- Modify: `src/usb.c:179-241` (tuh_hid_report_received_cb)

**Step 1: Add hex dump helper function**

Add before `tuh_hid_report_received_cb` in `src/usb.c`:

```c
#ifdef DH_DEBUG
static void debug_print_report(uint8_t dev_addr, const uint8_t *report, uint16_t len) {
    DEBUG_HID("Report[%d] len=%d: ", dev_addr, len);
    for (int i = 0; i < len && i < 16; i++) {
        printf("%02x ", report[i]);
    }
    if (len > 16) printf("...");
    printf("\n");
}
#endif
```

**Step 2: Add logging to report callback**

In `src/usb.c`, add after line 182:

```c
void tuh_hid_report_received_cb(uint8_t dev_addr, uint8_t instance, uint8_t const *report, uint16_t len) {
    uint8_t const itf_protocol = tuh_hid_interface_protocol(dev_addr, instance);

#ifdef DH_DEBUG
    debug_print_report(dev_addr, report, len);
#endif

    if (dev_addr > MAX_DEVICES || instance >= MAX_INTERFACES)
        return;
```

**Step 3: Verify it compiles**

Run: `docker-compose -f misc/docker.yml run --rm build_container`
Expected: Builds successfully

**Step 4: Commit**

```bash
git add src/usb.c
git commit -m "feat: add HID report hex dump logging"
```

---

## Task 4: Add Device Index Assignment Logging

**Files:**
- Modify: `src/usb.c:201-220` (device index calculation)

**Step 1: Add logging after device_idx assignment**

In `src/usb.c`, add logging after the device_idx calculation (around line 217):

```c
    } else {
        /* Other devices */
        device_idx = (dev_addr - 1) % (MAX_DEVICES - 1);
    }

    DEBUG_HID("Device addr=%d assigned device_idx=%d proto=%s",
              dev_addr, device_idx,
              itf_protocol == HID_ITF_PROTOCOL_KEYBOARD ? "KBD" :
              itf_protocol == HID_ITF_PROTOCOL_MOUSE ? "MOUSE" : "OTHER");

    /* Safeguard against memory corruption */
```

**Step 2: Verify it compiles**

Run: `docker-compose -f misc/docker.yml run --rm build_container`
Expected: Builds successfully

**Step 3: Commit**

```bash
git add src/usb.c
git commit -m "feat: add device index assignment logging"
```

---

## Task 5: Add State Change Logging

**Files:**
- Modify: `src/handlers.c` (hotkey handlers)

**Step 1: Add logging to output_toggle_hotkey_handler**

In `src/handlers.c`, add after line 24:

```c
void output_toggle_hotkey_handler(device_t *state, hid_keyboard_report_t *report) {
    /* If switching explicitly disabled, return immediately */
    if (state->switch_lock)
        return;

    state->active_output ^= 1;
    DEBUG_STATE("Output switched to %c", state->active_output ? 'B' : 'A');
    set_active_output(state, state->active_output);
};
```

**Step 2: Add logging to fw_upgrade_hotkey_handler**

In `src/handlers.c`, add in both handlers (lines 55-62):

```c
void fw_upgrade_hotkey_handler_A(device_t *state, hid_keyboard_report_t *report) {
    DEBUG_STATE("Firmware upgrade mode activated for board A");
    reset_usb_boot(1 << PICO_DEFAULT_LED_PIN, 0);
};

void fw_upgrade_hotkey_handler_B(device_t *state, hid_keyboard_report_t *report) {
    DEBUG_STATE("Firmware upgrade mode activated for board B");
    send_value(ENABLE, FIRMWARE_UPGRADE_MSG);
};
```

**Step 3: Add logging to config mode handler**

Find the config mode handler in `src/handlers.c` and add logging:

```c
void config_mode_hotkey_handler(device_t *state, hid_keyboard_report_t *report) {
    DEBUG_STATE("Config mode hotkey detected");
    // ... existing code ...
```

**Step 4: Verify it compiles**

Run: `docker-compose -f misc/docker.yml run --rm build_container`
Expected: Builds successfully

**Step 5: Commit**

```bash
git add src/handlers.c
git commit -m "feat: add state change logging to hotkey handlers"
```

---

## Task 6: Add Mouse Position Logging

**Files:**
- Modify: `src/mouse.c` (update_mouse_position, process_mouse_report)

**Step 1: Add logging to screen edge detection**

In `src/mouse.c`, in the `update_mouse_position` function around line 115, add:

```c
    if (state->switch_lock || state->gaming_mode)
        return SWITCH_NONE;

    if (new_x + offset_x < MIN_SCREEN_COORD) {
        DEBUG_STATE("Mouse at LEFT edge, switching output");
        return SWITCH_LEFT;
    }

    if (new_x + offset_x > MAX_SCREEN_COORD) {
        DEBUG_STATE("Mouse at RIGHT edge, switching output");
        return SWITCH_RIGHT;
    }
```

**Step 2: Add logging to mouse report processing**

In `src/mouse.c`, in `process_mouse_report` around line 330, add:

```c
void process_mouse_report(uint8_t *raw_report, int len, uint8_t device_idx, hid_interface_t *iface) {
    mouse_values_t values = {0};

    extract_report_values(raw_report, len, iface, &values);

    DEBUG_HID("Mouse: dx=%d dy=%d buttons=0x%02x",
              values.move_x, values.move_y, values.buttons);
```

**Step 3: Verify it compiles**

Run: `docker-compose -f misc/docker.yml run --rm build_container`
Expected: Builds successfully

**Step 4: Commit**

```bash
git add src/mouse.c
git commit -m "feat: add mouse position and edge detection logging"
```

---

## Task 7: Add Config Mode Detection Logging

**Files:**
- Modify: `src/setup.c` (is_config_mode_active)

**Step 1: Add logging to config mode detection**

In `src/setup.c`, in `is_config_mode_active` function around line 112:

```c
bool is_config_mode_active(device_t *state) {
    // ... existing code ...

    bool is_active = /* existing logic */;

    if (is_active) {
        DEBUG_STATE("Config mode ACTIVE");
    }

    return is_active;
}
```

Find the exact logic and add the debug statement.

**Step 2: Verify it compiles**

Run: `docker-compose -f misc/docker.yml run --rm build_container`
Expected: Builds successfully

**Step 3: Commit**

```bash
git add src/setup.c
git commit -m "feat: add config mode detection logging"
```

---

## Task 8: Create Build Debug Script

**Files:**
- Create: `scripts/build-debug.sh`

**Step 1: Create the script**

```bash
#!/bin/bash
set -e

echo "=== Building DeskHop with DEBUG enabled ==="

# Build with DH_DEBUG flag
docker-compose -f misc/docker.yml run --rm \
  -e CMAKE_ARGS="-DDH_DEBUG=ON" \
  build_container

echo "=== Debug build complete ==="
echo "Output: build/deskhop.uf2"
```

**Step 2: Make it executable**

Run: `chmod +x scripts/build-debug.sh`

**Step 3: Test the build**

Run: `./scripts/build-debug.sh`
Expected: Builds successfully with debug symbols

**Step 4: Commit**

```bash
git add scripts/build-debug.sh
git commit -m "feat: add debug build script"
```

---

## Task 9: Create Automated Flash Script (Part 1 - Build & Trigger)

**Files:**
- Create: `scripts/flash-debug.sh`

**Step 1: Create script skeleton**

```bash
#!/bin/bash
set -e

echo "=== DeskHop Automated Flash Script ==="
echo ""

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

# Configuration
TIMEOUT=30
MOUNT_PATH="/Volumes/DESKHOP"
SERIAL_DEVICE="/dev/cu.usbmodem*"

# Step 1: Build debug firmware
echo -e "${GREEN}Step 1: Building debug firmware...${NC}"
./scripts/build-debug.sh

if [ ! -f "build/deskhop.uf2" ]; then
    echo -e "${RED}ERROR: Build failed, deskhop.uf2 not found${NC}"
    exit 1
fi

echo -e "${GREEN}Build successful!${NC}"
echo ""
```

**Step 2: Make it executable**

Run: `chmod +x scripts/flash-debug.sh`

**Step 3: Test build step**

Run: `./scripts/flash-debug.sh`
Expected: Builds successfully, then exits (we'll add more steps next)

**Step 4: Commit**

```bash
git add scripts/flash-debug.sh
git commit -m "feat: add flash script part 1 - build step"
```

---

## Task 10: Create Automated Flash Script (Part 2 - Mount Detection)

**Files:**
- Modify: `scripts/flash-debug.sh`

**Step 1: Add config mode trigger prompt**

Append to `scripts/flash-debug.sh`:

```bash
# Step 2: Trigger config mode
echo -e "${YELLOW}Step 2: Enter config mode${NC}"
echo "Press the config mode hotkey on your DeskHop now:"
echo "  Left Ctrl + Right Shift + C + O"
echo ""
echo "Waiting for DESKHOP drive to mount..."

# Step 3: Wait for drive to mount
START_TIME=$SECONDS
while [ ! -d "$MOUNT_PATH" ]; do
    sleep 0.5
    ELAPSED=$((SECONDS - START_TIME))

    if [ $ELAPSED -gt $TIMEOUT ]; then
        echo -e "${RED}ERROR: Timeout waiting for DESKHOP drive${NC}"
        echo "Make sure:"
        echo "  1. DeskHop is connected via USB"
        echo "  2. You pressed the config mode hotkey"
        echo "  3. The drive mounted at $MOUNT_PATH"
        exit 1
    fi
done

echo -e "${GREEN}DESKHOP drive detected at $MOUNT_PATH${NC}"
sleep 1  # Let it stabilize
echo ""
```

**Step 2: Test mount detection**

Run: `./scripts/flash-debug.sh`
Then press config mode hotkey when prompted
Expected: Script detects the drive mounting

**Step 3: Commit**

```bash
git add scripts/flash-debug.sh
git commit -m "feat: add flash script part 2 - mount detection"
```

---

## Task 11: Create Automated Flash Script (Part 3 - Flash & Reconnect)

**Files:**
- Modify: `scripts/flash-debug.sh`

**Step 1: Add firmware flashing**

Append to `scripts/flash-debug.sh`:

```bash
# Step 4: Copy firmware
echo -e "${GREEN}Step 4: Flashing firmware...${NC}"
cp build/deskhop.uf2 "$MOUNT_PATH/"
sync

if [ $? -ne 0 ]; then
    echo -e "${RED}ERROR: Failed to copy firmware${NC}"
    exit 1
fi

echo -e "${GREEN}Firmware copied successfully${NC}"
echo "Device will reboot now..."
echo ""

# Wait for drive to unmount (device rebooting)
while [ -d "$MOUNT_PATH" ]; do
    sleep 0.5
done

echo "Device rebooting..."
```

**Step 2: Add serial reconnection**

Append to `scripts/flash-debug.sh`:

```bash
# Step 5: Wait for device to come back and connect to serial
echo -e "${GREEN}Step 5: Waiting for device to reboot...${NC}"

START_TIME=$SECONDS
while [ ! -e $SERIAL_DEVICE ]; do
    sleep 0.5
    ELAPSED=$((SECONDS - START_TIME))

    if [ $ELAPSED -gt $TIMEOUT ]; then
        echo -e "${RED}ERROR: Timeout waiting for serial device${NC}"
        echo "Device may have rebooted but serial port not found"
        echo "Check for devices at: ls /dev/cu.usb*"
        exit 1
    fi
done

echo -e "${GREEN}Device ready!${NC}"
sleep 1  # Let it stabilize

echo ""
echo -e "${GREEN}=== Flash Complete ===${NC}"
echo "Connecting to serial console..."
echo "Press Ctrl+A then K to exit screen"
echo ""
sleep 2

# Connect to serial console
screen $(ls $SERIAL_DEVICE | head -1) 115200
```

**Step 3: Test complete script**

Run: `./scripts/flash-debug.sh`
Follow prompts, press config mode hotkey
Expected: Builds, flashes, reconnects to serial showing debug output

**Step 4: Commit**

```bash
git add scripts/flash-debug.sh
git commit -m "feat: add flash script part 3 - flash and serial reconnect"
```

---

## Task 12: Update CMakeLists.txt for Debug Build

**Files:**
- Modify: `CMakeLists.txt`

**Step 1: Ensure DH_DEBUG can be set via environment**

The CMakeLists.txt already supports DH_DEBUG (line 117-119), but let's add a message to confirm it's active:

After line 118, add:

```cmake
## Support building a debug version
if (DH_DEBUG)
  add_definitions(-DDH_DEBUG)
  message(STATUS "DEBUG BUILD ENABLED - CDC serial logging active")
endif()
```

**Step 2: Verify it builds with flag**

Run: `./scripts/build-debug.sh`
Expected: See "DEBUG BUILD ENABLED" message in build output

**Step 3: Commit**

```bash
git add CMakeLists.txt
git commit -m "feat: add debug build status message to CMake"
```

---

## Task 13: Fix Docker Build Script to Pass CMAKE_ARGS

**Files:**
- Modify: `misc/docker.yml` or create wrapper

**Step 1: Check current docker setup**

Read: `misc/docker.yml`
Determine how to pass CMAKE_ARGS to the build

**Step 2: Update build-debug.sh to pass args correctly**

The docker command needs to pass the DH_DEBUG flag properly. Update `scripts/build-debug.sh`:

```bash
#!/bin/bash
set -e

echo "=== Building DeskHop with DEBUG enabled ==="

# Clean build directory to ensure fresh build
rm -rf build
mkdir -p build

# Build with DH_DEBUG flag using docker
docker-compose -f misc/docker.yml run --rm build_container bash -c "\
  cmake -S . -B build -DDH_DEBUG=ON && \
  cmake --build build"

echo "=== Debug build complete ==="
echo "Output: build/deskhop.uf2"
echo "Size: $(ls -lh build/deskhop.uf2 | awk '{print $5}')"
```

**Step 3: Test the updated script**

Run: `./scripts/build-debug.sh`
Expected: Builds successfully with DH_DEBUG enabled

**Step 4: Commit**

```bash
git add scripts/build-debug.sh
git commit -m "fix: properly pass DH_DEBUG flag in docker build"
```

---

## Task 14: Add Usage Documentation

**Files:**
- Modify: `README.md`

**Step 1: Add debug workflow section**

Add a new section to README.md after the "Upgrading firmware" section:

```markdown
## Development Workflow (Debug Mode)

For faster development cycles with real-time debug logging:

### Prerequisites
- Docker and docker-compose installed
- DeskHop connected via USB

### Quick Start

1. **Build and flash debug firmware:**
   ```bash
   ./scripts/flash-debug.sh
   ```

2. **When prompted, press config mode hotkey:**
   ```
   Left Ctrl + Right Shift + C + O
   ```

3. **Watch debug logs in real-time:**
   - USB device events (mount/unmount, enumeration)
   - HID reports (raw bytes and parsed values)
   - State changes (output switching, config mode)
   - Mouse movements and edge detection

4. **Exit serial console:**
   ```
   Ctrl+A then K
   ```

### Manual Steps

If you want to build and flash separately:

```bash
# Build debug firmware
./scripts/build-debug.sh

# Flash manually (enter config mode first)
cp build/deskhop.uf2 /Volumes/DESKHOP/

# Connect to serial
screen /dev/cu.usbmodem* 115200
```

### Debug Output Example

```
[1234] USB: Device mounted addr=6 proto=KEYBOARD
[1235] HID: Report[6] len=8: 00 00 04 00 00 00 00 00
[1236] HID: Device addr=6 assigned device_idx=0 proto=KBD
[2100] STATE: Output switched to B
[2150] HID: Mouse: dx=5 dy=-3 buttons=0x00
```
```

**Step 2: Commit**

```bash
git add README.md
git commit -m "docs: add debug workflow documentation"
```

---

## Task 15: Create Scripts Directory and Add README

**Files:**
- Create: `scripts/README.md`

**Step 1: Create scripts README**

```markdown
# Development Scripts

## build-debug.sh

Builds DeskHop firmware with debug logging enabled (DH_DEBUG=ON).

**Usage:**
```bash
./scripts/build-debug.sh
```

**Output:**
- `build/deskhop.uf2` - Debug firmware with CDC serial logging

## flash-debug.sh

Automated development workflow:
1. Builds debug firmware
2. Waits for config mode activation
3. Automatically flashes firmware
4. Reconnects serial console for logs

**Usage:**
```bash
./scripts/flash-debug.sh
```

**Requirements:**
- Docker and docker-compose
- DeskHop connected via USB
- macOS (for /Volumes/DESKHOP mount path)

**Workflow:**
1. Run script
2. Press config mode hotkey: `Left Ctrl + Right Shift + C + O`
3. Script automatically flashes and reconnects
4. View real-time debug logs
5. Exit with `Ctrl+A` then `K`

## Troubleshooting

**Drive doesn't mount:**
- Check USB connection
- Verify config mode hotkey was pressed correctly
- Try manual config mode: hold BOOTSEL button while connecting

**Serial device not found:**
- Check: `ls /dev/cu.usb*`
- Device should appear as `/dev/cu.usbmodem*`
- Wait a few seconds after reboot

**Build fails:**
- Ensure Docker is running
- Check disk space
- Try: `rm -rf build && ./scripts/build-debug.sh`
```

**Step 2: Commit**

```bash
git add scripts/README.md
git commit -m "docs: add scripts documentation"
```

---

## Task 16: Test Complete Workflow

**Files:**
- None (manual testing)

**Step 1: Clean build and test**

```bash
# Clean everything
rm -rf build

# Run complete automated workflow
./scripts/flash-debug.sh
```

**Step 2: Verify each stage**

- ✅ Builds successfully
- ✅ Prompts for config mode
- ✅ Detects drive mounting
- ✅ Flashes firmware
- ✅ Reconnects serial
- ✅ Shows debug logs

**Step 3: Test debug output**

While connected to serial:
- Plug in a keyboard → See USB mount logs
- Type keys → See HID report logs
- Move mouse → See mouse movement logs
- Switch outputs → See state change logs
- Unplug device → See USB unmount logs

**Step 4: Document any issues found**

Create an issue for any problems discovered during testing.

**Step 5: Final commit**

```bash
git add .
git commit -m "test: verify complete debug workflow"
```

---

## Task 17: Create Quick Reference Card

**Files:**
- Create: `docs/debug-quick-reference.md`

**Step 1: Create reference document**

```markdown
# Debug Workflow Quick Reference

## Fast Development Cycle

```bash
# Edit code
vim src/usb.c

# Build, flash, and connect (one command)
./scripts/flash-debug.sh

# When prompted, press: Left Ctrl + Right Shift + C + O

# See logs, test changes

# Exit console: Ctrl+A then K

# Repeat
```

## Debug Log Categories

| Prefix | Category | Examples |
|--------|----------|----------|
| `USB:` | Device events | Mount, unmount, enumeration |
| `HID:` | Report data | Raw bytes, parsed values |
| `STATE:` | System state | Output switch, config mode |

## Common Debug Scenarios

### Check if hub-attached device is detected
```
Look for: [xxx] USB: Device mounted addr=6 proto=KEYBOARD
```

### Verify keyboard reports
```
Look for: [xxx] HID: Report[1] len=8: 00 00 04 ...
          [xxx] HID: Device addr=1 assigned device_idx=0 proto=KBD
```

### Monitor output switching
```
Look for: [xxx] STATE: Output switched to B
          [xxx] STATE: Mouse at LEFT edge, switching output
```

### Debug mouse movement
```
Look for: [xxx] HID: Mouse: dx=5 dy=-3 buttons=0x00
```

## Hotkeys Reference

| Hotkey | Function |
|--------|----------|
| `Left Ctrl + Right Shift + C + O` | Enter config mode |
| `Ctrl + Caps Lock` | Switch outputs |
| `Left Shift + Right Shift + S` | Screen border setup |

## Serial Console Commands

| Command | Action |
|---------|--------|
| `Ctrl+A` then `K` | Exit screen |
| `Ctrl+A` then `[` | Scroll mode (arrows to scroll, q to exit) |
| `Ctrl+A` then `H` | Save log to file |

## Troubleshooting

### No debug output
- Verify debug build: `./scripts/build-debug.sh`
- Check serial device: `ls /dev/cu.usb*`
- Reconnect: `screen /dev/cu.usbmodem* 115200`

### Output too verbose
- Reduce logging by commenting out specific DEBUG_* calls
- Focus on specific categories (USB, HID, STATE)

### Can't read fast-scrolling logs
- Use screen scroll mode: `Ctrl+A` then `[`
- Save to file: `Ctrl+A` then `H`
- Or redirect: `screen /dev/cu.usbmodem* 115200 | tee debug.log`
```

**Step 2: Commit**

```bash
git add docs/debug-quick-reference.md
git commit -m "docs: add debug workflow quick reference"
```

---

## Testing Strategy

For each task:
1. **Build verification** - Code compiles without errors
2. **Manual testing** - Actual firmware behavior matches expectations
3. **Log verification** - Debug output appears and is readable

## Success Criteria

- ✅ Single command builds, flashes, and connects to debug console
- ✅ Complete cycle takes < 30 seconds
- ✅ Comprehensive logs for USB, HID, and state events
- ✅ No manual file copying or device unplugging required
- ✅ Works reliably on macOS

## Future Enhancements

- Linux support (different mount paths)
- Auto-trigger config mode via USB HID injection
- Log filtering/verbosity levels
- Integration with automated testing
