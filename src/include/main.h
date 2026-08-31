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

/* Debug logging - only active when DH_DEBUG is defined */
#ifdef DH_DEBUG
    #include <stdio.h>
    #include <inttypes.h>

    enum dh_log_cat {
        DH_LOG_USB    = 1u << 0, /* mount/unmount, addresses, protocols */
        DH_LOG_DESC   = 1u << 1, /* raw HID report descriptor dumps */
        DH_LOG_PARSE  = 1u << 2, /* parser interpretation, unhandled usages */
        DH_LOG_HIDIN  = 1u << 3, /* raw incoming HID reports */
        DH_LOG_HIDOUT = 1u << 4, /* reports we emit to the host */
        DH_LOG_STATE  = 1u << 5, /* output switching, config mode, hotkeys */
        DH_LOG_UART   = 1u << 6, /* inter-board packets */
    };

    extern int         dh_debug_printf(const char *format, ...);
    extern void        dh_log_init(void);
    extern void        dh_log_drain(void);
    extern bool        dh_log_enabled(uint32_t cat);
    extern void        dh_log_set(uint32_t cat, bool on);
    extern uint32_t    dh_log_mask(void);
    extern int         dh_log_cat_from_name(const char *name);
    extern const char *dh_log_cat_name(uint32_t bit);

    #define DH_LOG(cat, tag, fmt, ...)                                        \
        do {                                                                  \
            if (dh_log_enabled(cat))                                          \
                dh_debug_printf("[%" PRIu64 "] " tag ": " fmt "\n",           \
                                time_us_64() / 1000, ##__VA_ARGS__);          \
        } while (0)

    #define DEBUG_LOG(fmt, ...)    DH_LOG(DH_LOG_STATE,  "LOG",    fmt, ##__VA_ARGS__)
    #define DEBUG_USB(fmt, ...)    DH_LOG(DH_LOG_USB,    "USB",    fmt, ##__VA_ARGS__)
    #define DEBUG_HID(fmt, ...)    DH_LOG(DH_LOG_HIDIN,  "HIDIN",  fmt, ##__VA_ARGS__)
    #define DEBUG_STATE(fmt, ...)  DH_LOG(DH_LOG_STATE,  "STATE",  fmt, ##__VA_ARGS__)
    #define DEBUG_DESC(fmt, ...)   DH_LOG(DH_LOG_DESC,   "DESC",   fmt, ##__VA_ARGS__)
    #define DEBUG_PARSE(fmt, ...)  DH_LOG(DH_LOG_PARSE,  "PARSE",  fmt, ##__VA_ARGS__)
    #define DEBUG_HIDOUT(fmt, ...) DH_LOG(DH_LOG_HIDOUT, "HIDOUT", fmt, ##__VA_ARGS__)
    #define DEBUG_UART(fmt, ...)   DH_LOG(DH_LOG_UART,   "UART",   fmt, ##__VA_ARGS__)
#else
    #define DEBUG_LOG(fmt, ...)
    #define DEBUG_USB(fmt, ...)
    #define DEBUG_HID(fmt, ...)
    #define DEBUG_STATE(fmt, ...)
    #define DEBUG_DESC(fmt, ...)
    #define DEBUG_PARSE(fmt, ...)
    #define DEBUG_HIDOUT(fmt, ...)
    #define DEBUG_UART(fmt, ...)
#endif
