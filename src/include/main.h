/*
 * This file is part of DeskHop (https://github.com/hrvach/deskhop).
 * Copyright (c) 2025 Hrvoje Cavrak
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, version 3.
 *
 * See the file LICENSE for the full license text.
 */

#pragma once

#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include <pico/util/queue.h>
#include "hid_parser.h"

#include "constants.h"
#include "misc.h"
#include "structs.h"
#include "config.h"

#include "pio_usb.h"
#include "tusb.h"
#include "usb_descriptors.h"
#include "user_config.h"
#include "protocol.h"

#include "dma.h"

#include "firmware.h"
#include "flash.h"
#include "handlers.h"
#include "keyboard.h"
#include "mouse.h"
#include "packet.h"
#include "pinout.h"
#include "screen.h"
#include "serial.h"
#include "setup.h"
#include "tasks.h"
#include "watchdog.h"


#include <hardware/structs/ioqspi.h>
#include <hardware/structs/sio.h>
#include <hardware/dma.h>
#include <hardware/flash.h>
#include <hardware/sync.h>
#include <hardware/watchdog.h>
#include <pico/bootrom.h>
#include <pico/multicore.h>
#include <pico/stdlib.h>
#include <pico/unique_id.h>

/* Debug logging macros - only active when DH_DEBUG is defined */
#ifdef DH_DEBUG
    #include <stdio.h>
    #include <inttypes.h>
    extern int dh_debug_printf(const char *format, ...);
    extern void dh_log_init(void);
    extern void dh_log_drain(void);
    #define DEBUG_LOG(fmt, ...) dh_debug_printf("[%" PRIu64 "] " fmt "\n", time_us_64() / 1000, ##__VA_ARGS__)
    #define DEBUG_USB(fmt, ...) dh_debug_printf("[%" PRIu64 "] USB: " fmt "\n", time_us_64() / 1000, ##__VA_ARGS__)
    #define DEBUG_HID(fmt, ...) dh_debug_printf("[%" PRIu64 "] HID: " fmt "\n", time_us_64() / 1000, ##__VA_ARGS__)
    #define DEBUG_STATE(fmt, ...) dh_debug_printf("[%" PRIu64 "] STATE: " fmt "\n", time_us_64() / 1000, ##__VA_ARGS__)
#else
    #define DEBUG_LOG(fmt, ...)
    #define DEBUG_USB(fmt, ...)
    #define DEBUG_HID(fmt, ...)
    #define DEBUG_STATE(fmt, ...)
#endif
