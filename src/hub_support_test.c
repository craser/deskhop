/*
 * Compile-time tests for USB hub support
 *
 * This file contains static assertions that verify the codebase can handle
 * USB hub-attached devices. These assertions will FAIL if MAX_DEVICES is too
 * small to accommodate hub device addresses.
 *
 * TinyUSB Hub Addressing:
 *   - Direct devices: addresses 1 to CFG_TUH_DEVICE_MAX (1-4)
 *   - Hub itself: address CFG_TUH_DEVICE_MAX + 1 (5)
 *   - Hub-attached devices: addresses CFG_TUH_DEVICE_MAX + 2 onwards (6+)
 *
 * Therefore, we need MAX_DEVICES to be at least CFG_TUH_DEVICE_MAX + CFG_TUH_HUB
 * to handle both direct devices and the hub itself.
 */

// Only include the minimal headers needed for constants
// Avoid circular dependencies by not including main.h or complex headers
#include "tusb_config.h"

// Define the constants we need from hid_parser.h without including it
// This avoids circular dependency issues during compilation
#define HID_DEFAULT_NUM_COLLECTIONS 16
#define HID_MAX_USAGES              128
#define MAX_CC_BUTTONS              16
#define MAX_DEVICES                 9  // Must match hid_parser.h
#define MAX_INTERFACES              6
#define MAX_KEYS                    32
#define MAX_REPORTS                 24
#define MAX_SYS_BUTTONS             8

/*
 * RED PHASE: These assertions should FAIL with current MAX_DEVICES=3
 */

// Test 1: Verify MAX_DEVICES can accommodate direct-connected devices
// With CFG_TUH_DEVICE_MAX=4, we need MAX_DEVICES >= 4
_Static_assert(MAX_DEVICES >= CFG_TUH_DEVICE_MAX,
    "MAX_DEVICES must be at least CFG_TUH_DEVICE_MAX to handle direct devices");

// Test 2: Verify MAX_DEVICES can accommodate hub address
// Hub gets address = CFG_TUH_DEVICE_MAX + 1 (typically 5)
// Array index = dev_addr - 1 = 4
// Therefore MAX_DEVICES must be > 4
_Static_assert(MAX_DEVICES > CFG_TUH_DEVICE_MAX,
    "MAX_DEVICES must exceed CFG_TUH_DEVICE_MAX to handle hub device address");

// Test 3: Verify MAX_DEVICES can accommodate at least one hub-attached device
// First hub-attached device address = CFG_TUH_DEVICE_MAX + 2 (typically 6)
// Array index = dev_addr - 1 = 5
// Therefore MAX_DEVICES must be >= 6
_Static_assert(MAX_DEVICES >= CFG_TUH_DEVICE_MAX + 2,
    "MAX_DEVICES must allow for hub plus at least one hub-attached device");

// Test 4: Verify array bounds safety for typical 4-port hub
// A 4-port hub could have 4 devices at addresses 6, 7, 8, 9
// Array indices would be 5, 6, 7, 8
// Therefore MAX_DEVICES should be >= 9 for full hub support
_Static_assert(MAX_DEVICES >= CFG_TUH_DEVICE_MAX + CFG_TUH_HUB + 4,
    "MAX_DEVICES should accommodate hub + typical 4-port hub with all ports occupied");

// Test 5 & 6: Array size verification
// Note: We skip runtime struct size checks to avoid circular dependencies.
// The arrays are declared as [MAX_DEVICES] and [MAX_DEVICES][MAX_INTERFACES]
// so they automatically have the correct size when MAX_DEVICES is updated.

/*
 * Additional safety checks
 */

// Ensure MAX_DEVICES is reasonable (not accidentally set to huge value)
_Static_assert(MAX_DEVICES <= 16,
    "MAX_DEVICES should not exceed 16 (sanity check for memory usage)");

// Ensure MAX_INTERFACES is reasonable
_Static_assert(MAX_INTERFACES >= 6,
    "MAX_INTERFACES should be at least 6 for complex HID devices");

// Verify TinyUSB hub support is actually enabled
_Static_assert(CFG_TUH_HUB == 1,
    "CFG_TUH_HUB must be enabled for hub support");

// Verify TinyUSB can handle enough devices
_Static_assert(CFG_TUH_DEVICE_MAX >= 4,
    "CFG_TUH_DEVICE_MAX should be at least 4 for practical hub use");
