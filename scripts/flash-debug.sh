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

if [ ! -f "build_debug/deskhop.uf2" ]; then
    echo -e "${RED}ERROR: Build failed, deskhop.uf2 not found${NC}"
    exit 1
fi

echo -e "${GREEN}Build successful!${NC}"
echo ""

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

# Step 4: Copy firmware
echo -e "${GREEN}Step 4: Flashing firmware...${NC}"
cp build_debug/deskhop.uf2 "$MOUNT_PATH/"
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
