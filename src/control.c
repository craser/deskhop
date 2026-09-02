/*
 * This file is part of DeskHop (https://github.com/hrvach/deskhop).
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, version 3.
 *
 * See the file LICENSE for the full license text.
 */
#include "control.h"

#ifdef DH_DEBUG

#include <ctype.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "main.h"
#include "misc.h"
#include "hid_parser.h"
#include "watchdog.h"

#ifndef DH_BUILD_ID
    #define DH_BUILD_ID "unknown"
#endif

/* Replies share the log ring so that ordering between a command's reply and
   surrounding log lines is preserved. Framing keeps them distinguishable:
   replies are <ok ...> / <err ...>, dumps are <begin X> ... <end X>.

   Buffer is capped below dh_debug_printf's own 256-byte buffer: ctrl_reply
   hands "%s\n" to dh_debug_printf, which reformats it into a second
   256-byte buffer. A reply at or past that length would lose its trailing
   newline there and merge with whatever comes next, which breaks framing
   for a line-oriented parser. Nothing today comes close to 200 bytes, but
   keeping this buffer smaller than dh_debug_printf's keeps that failure
   mode unreachable rather than merely unlikely.

   Note: dh_debug_printf's return value (i.e. log_ring_write's) is not
   checked here. If the ring is saturated the write is dropped; the drop
   is atomic, LOST: is reported out of band by dh_log_drain, and the
   command's handler has already run by the time ctrl_reply is called, so
   the command still takes effect even if its reply does not make it out.
   That is intentional, not an oversight - see dh_log_drain in utils.c. */
void ctrl_reply(const char *fmt, ...) {
    va_list args;
    va_start(args, fmt);
    char buffer[200];
    int  n = vsnprintf(buffer, sizeof(buffer), fmt, args);
    va_end(args);

    if (n > 0)
        dh_debug_printf("%s\n", buffer);
}

static void cmd_ping(device_t *state, int argc, char **argv) {
    ctrl_reply("<ok pong>");
}

static void cmd_whoami(device_t *state, int argc, char **argv) {
    /* Same value used as the USB serial number - see tud_descriptor_string_cb
       in usb_descriptors.c. Recomputed here rather than shared with that
       translation unit's cache since it's cheap and this call is rare. */
    char board_id[PICO_UNIQUE_BOARD_ID_SIZE_BYTES * 2 + 1];
    pico_get_unique_board_id_string(board_id, sizeof(board_id));

    ctrl_reply("<begin whoami>");
    ctrl_reply("role=%c", state->board_role == OUTPUT_A ? 'A' : 'B');
    ctrl_reply("version=%u", state->_running_fw.version);
    ctrl_reply("build_id=%s", DH_BUILD_ID);
    ctrl_reply("board_id=%s", board_id);
    ctrl_reply("active_output=%c", state->active_output == OUTPUT_A ? 'A' : 'B');
    ctrl_reply("config_mode=%d", state->config_mode_active ? 1 : 0);
    ctrl_reply("<end whoami>");
}

/* Mirrors config_enable_hotkey_handler in handlers.c. The magic words survive
   the reboot in watchdog scratch registers; setting reboot_requested makes
   kick_watchdog_task stop kicking, so the 500ms watchdog reboots us. */
static void cmd_config(device_t *state, int argc, char **argv) {
    if (!state->config_mode_active) {
        watchdog_hw->scratch[5] = MAGIC_WORD_1;
        watchdog_hw->scratch[6] = MAGIC_WORD_2;
    }
    /* Mirror config_enable_hotkey_handler fully: nothing is necessarily
       held over CDC, but if a key IS down when this command arrives,
       leaving it held would carry a stuck key across the reboot. */
    release_all_keys(state);
    ctrl_reply("<ok config rebooting>");
    state->reboot_requested = true;
}

static void cmd_reboot(device_t *state, int argc, char **argv) {
    ctrl_reply("<ok reboot>");
    state->reboot_requested = true;
}

static void cmd_bootsel(device_t *state, int argc, char **argv) {
    ctrl_reply("<ok bootsel>");

    /* dh_log_drain() only queues the IN transfer with tud_cdc_n_write();
       the bytes actually move the next time the host polls the endpoint,
       which requires tud_task() to run. reset_usb_boot() below executes
       on the very next instruction and resets the USB block, so without
       giving the stack a chance to service that poll, the reply never
       leaves the device. Spin for a bounded few milliseconds servicing
       both, then go - bounded so a host that never polls can't wedge us
       here forever. Note that reset_usb_boot() below discards whatever is
       still queued in the CDC TX FIFO at that point, which can now be up
       to 512 bytes instead of 64 (see CFG_TUD_CDC_TX_BUFSIZE) - the
       trailing-log-loss window on a bootsel grew with the FIFO. Net
       effect is a wash: this spin also drains and ships more per
       tud_task()/dh_log_drain() pass than before, and the "<ok bootsel>"
       reply above is queued first, ahead of it. */
    uint64_t deadline = time_us_64() + 5000;
    while (time_us_64() < deadline) {
        tud_task();
        dh_log_drain();
    }

    reset_usb_boot(1 << PICO_DEFAULT_LED_PIN, 0);
}

static void cmd_log(device_t *state, int argc, char **argv) {
    if (argc == 2 && strcmp(argv[1], "status") == 0) {
        uint32_t mask = dh_log_mask();
        ctrl_reply("<begin log>");
        /* Derived from the category table itself (not a hardcoded count)
           so a future category added to _log_cats can't silently be left
           out of "log status". */
        for (size_t idx = 0; idx < dh_log_cat_count(); idx++) {
            uint32_t b = dh_log_cat_bit_at(idx);
            ctrl_reply("%s=%d", dh_log_cat_name(b), (mask & b) ? 1 : 0);
        }
        ctrl_reply("<end log>");
        return;
    }

    if (argc != 3) {
        ctrl_reply("<err usage: log category|all on|off, or log status>");
        return;
    }

    int bits = dh_log_cat_from_name(argv[1]);

    if (bits == 0) {
        ctrl_reply("<err unknown category %s>", argv[1]);
        return;
    }

    bool on = (strcmp(argv[2], "on") == 0);

    if (!on && strcmp(argv[2], "off") != 0) {
        ctrl_reply("<err expected on or off>");
        return;
    }

    dh_log_set((uint32_t)bits, on);
    ctrl_reply("<ok log %s %s>", argv[1], on ? "on" : "off");
}

/* Cross-core read of host-stack state: this runs on core0 (control_task,
   see main.c's tasks_core0[]), while core1 is inside tuh_task() (see
   usb_host_task() in tasks.c) writing these same structures --
   tuh_hid_mount_cb populates an iface slot and tuh_hid_umount_cb memsets
   it, both invoked from tuh_task() on core1. There is no lock between the
   two cores here, and that is deliberate, not an oversight: every access
   below is read-only and bounds-checked (the addr/inst loop stays inside
   MAX_DEVICES/MAX_INTERFACES), so this cannot corrupt state or crash --
   the worst case is printing a stale or torn line (e.g. vid/pid read a
   moment before or after iface->mounted flips, or a half-written line
   from a umount's memset landing mid-read) for a device that is mid
   enumeration or mid-disconnect. That is an acceptable, understood cost
   for the one command whose entire job is a live snapshot of what's
   attached; it is not worth a lock (which core1's USB host timing budget
   cannot readily afford) to close. */
static void cmd_devices(device_t *state, int argc, char **argv) {
    ctrl_reply("<begin devices>");
    for (int addr = 0; addr < MAX_DEVICES; addr++) {
        for (int inst = 0; inst < MAX_INTERFACES; inst++) {
            hid_interface_t *iface = &state->iface[addr][inst];

            /* iface->mounted is set unconditionally on mount and cleared by
               umount's memset, so this also lists an interface the parser
               recognised nothing in - the primary use case for this
               command. Neither keyboard/mouse "is_found" nor "protocol"
               alone can distinguish that case from a never-mounted slot:
               protocol defaults to 0 (BOOT) in TinyUSB for anything not
               explicitly switched to report protocol. */
            if (!iface->mounted)
                continue;

            /* tuh_vid_pid_get takes the device address, which is 1-based
               (addr here is the 0-based array index), matching the addr+1
               already used below. Print zeros rather than skipping the
               line if it fails, so the line's field count/order never
               varies. */
            uint16_t vid = 0, pid = 0;
            tuh_vid_pid_get((uint8_t)(addr + 1), &vid, &pid);

            ctrl_reply("addr=%d inst=%d vid=0x%04x pid=0x%04x proto=%d kbd=%d mouse=%d nkro=%d report_id=%d",
                       addr + 1, inst, vid, pid, iface->protocol,
                       iface->keyboard.is_found ? 1 : 0,
                       iface->mouse.is_found ? 1 : 0,
                       iface->keyboard.is_nkro ? 1 : 0,
                       iface->uses_report_id ? 1 : 0);
        }
    }
    ctrl_reply("<end devices>");
}

static void dump_report_val(const char *name, const report_val_t *v) {
    ctrl_reply("%s report_id=%d offset=%d size=%d usage_page=0x%04x usage=0x%04x",
               name, v->report_id, v->offset, v->size, v->usage_page, v->usage);
}

/* atoi() returns 0 for a non-numeric string, indistinguishable from a
   genuine "0" - which matters here because 0 is a valid instance number.
   Reject anything that isn't a non-empty run of digits before trusting the
   atoi() result. */
static bool is_numeric(const char *s) {
    if (!s || !*s)
        return false;

    for (const char *p = s; *p; p++)
        if (!isdigit((unsigned char)*p))
            return false;

    return true;
}

/* Same cross-core caveat as cmd_devices() above: `iface` below is
   host-stack state written by core1's tuh_task() (tuh_hid_mount_cb /
   tuh_hid_umount_cb), read here from core0's control_task with no lock
   between the two. Tolerated for the same reason -- read-only,
   bounds-checked (addr/inst are range-validated just above), so the only
   possible cost is a stale or torn read of one interface's descriptor
   info while that device is mid-enumeration, never memory corruption or
   a crash. */
static void cmd_parsed(device_t *state, int argc, char **argv) {
    if (argc != 3) {
        ctrl_reply("<err usage: parsed addr instance>");
        return;
    }

    if (!is_numeric(argv[1])) {
        ctrl_reply("<err addr must be numeric>");
        return;
    }

    if (!is_numeric(argv[2])) {
        ctrl_reply("<err instance must be numeric>");
        return;
    }

    int addr = atoi(argv[1]);
    int inst = atoi(argv[2]);

    if (addr < 1 || addr > MAX_DEVICES || inst < 0 || inst >= MAX_INTERFACES) {
        ctrl_reply("<err addr 1-%d instance 0-%d>", MAX_DEVICES, MAX_INTERFACES - 1);
        return;
    }

    hid_interface_t *iface = &state->iface[addr - 1][inst];

    ctrl_reply("<begin parsed>");
    ctrl_reply("addr=%d inst=%d proto=%d uses_report_id=%d",
               addr, inst, iface->protocol, iface->uses_report_id ? 1 : 0);

    if (iface->mouse.is_found) {
        ctrl_reply("mouse found report_id=%d", iface->mouse.report_id);
        dump_report_val("mouse.buttons", &iface->mouse.buttons);
        dump_report_val("mouse.move_x", &iface->mouse.move_x);
        dump_report_val("mouse.move_y", &iface->mouse.move_y);
        dump_report_val("mouse.wheel", &iface->mouse.wheel);
        dump_report_val("mouse.pan", &iface->mouse.pan);
    } else {
        ctrl_reply("mouse not found");
    }

    if (iface->keyboard.is_found) {
        ctrl_reply("keyboard found report_id=%d nkro=%d",
                   iface->keyboard.report_id, iface->keyboard.is_nkro ? 1 : 0);
        dump_report_val("kbd.modifier", &iface->keyboard.modifier);
        dump_report_val("kbd.nkro", &iface->keyboard.nkro);
    } else {
        ctrl_reply("keyboard not found");
    }

    ctrl_reply("<end parsed>");
}

static void cmd_help(device_t *state, int argc, char **argv);

static const struct {
    const char *name;
    void (*fn)(device_t *, int, char **);
    const char *help;
} _commands[] = {
    {"ping",    cmd_ping,    "liveness check"},
    {"help",    cmd_help,    "list commands"},
    {"whoami",  cmd_whoami,  "board role, version, build id"},
    {"config",  cmd_config,  "reboot into config mode (mounts DESKHOP drive)"},
    {"bootsel", cmd_bootsel, "reboot into ROM bootloader (mounts RPI-RP2)"},
    {"reboot",  cmd_reboot,  "plain reboot"},
    {"log",     cmd_log,     "log <cat|all> <on|off> | log status"},
    {"devices", cmd_devices, "list connected HID interfaces"},
    {"parsed",  cmd_parsed,  "parsed <addr> <instance>: dump parsed descriptor"},
};

#define NUM_COMMANDS (sizeof(_commands) / sizeof(_commands[0]))

static void cmd_help(device_t *state, int argc, char **argv) {
    ctrl_reply("<begin help>");
    for (size_t i = 0; i < NUM_COMMANDS; i++)
        ctrl_reply("%-8s %s", _commands[i].name, _commands[i].help);
    ctrl_reply("<end help>");
}

static void dispatch(device_t *state, char *line) {
    char *argv[CTRL_MAX_ARGS];
    int   argc = ctrl_split(line, argv, CTRL_MAX_ARGS);

    if (argc == 0)
        return;

    for (size_t i = 0; i < NUM_COMMANDS; i++) {
        if (strcmp(argv[0], _commands[i].name) == 0) {
            _commands[i].fn(state, argc, argv);
            return;
        }
    }

    ctrl_reply("<err unknown command %s>", argv[0]);
}

static char line[CTRL_MAX_LINE];
static int  len = 0;

/* True from the point a line overflows CTRL_MAX_LINE until the next
   newline. While set, every byte up to and including that newline is
   thrown away rather than accumulated into a fresh, shorter buffer -
   see control_task for why that distinction matters. */
static bool discarding = false;

/* Zeroes the in-progress command line. Call whenever the CDC connection
   drops: without this, host A can type a partial line (e.g. "boot") and
   disconnect before pressing enter, and host B connecting afterward and
   typing "sel\n" would complete host A's line and trigger the bootloader -
   a command neither session actually typed. */
void control_reset(void) {
    len        = 0;
    discarding = false;
}

/* Reads the CDC OUT endpoint, which the descriptor has always advertised but
   nothing ever read. Core0 only. */
void control_task(device_t *state) {
    if (!tud_cdc_n_available(0))
        return;

    while (tud_cdc_n_available(0)) {
        int32_t c = tud_cdc_n_read_char(0);

        if (c < 0)
            break;

        if (c == '\n' || c == '\r') {
            if (discarding) {
                ctrl_reply("<err line too long>");
                discarding = false;
                len        = 0;
            } else if (len > 0) {
                line[len] = '\0';
                dispatch(state, line);
                len = 0;
            }
            continue;
        }

        if (discarding)
            continue;

        /* Overlong lines are discarded in full, not truncated into a
           shorter, different, valid command: resetting len here (instead
           of just entering the discarding state) would let bytes past the
           64th start filling a fresh buffer, so e.g. 64 garbage bytes
           followed by "bootsel\n" would still dispatch bootsel. */
        if (len >= CTRL_MAX_LINE - 1) {
            discarding = true;
            len        = 0;
            continue;
        }

        line[len++] = (char)c;
    }
}

/* Standard RP2040 "1200 bps touch" convention: host opens the port at 1200
   baud, then drops DTR, to request the bootloader. This survives a wedged
   command parser.

   Baud alone is NOT sufficient to act on: this device owns the user's
   keyboard and mouse, and plenty of ordinary, non-hostile host activity
   opens a serial port at 1200 baud without meaning "reboot into BOOTSEL" -
   Linux ModemManager probing a freshly-enumerated ttyACM, a stray `stty`,
   an over-eager IDE or serial monitor auto-detecting ports. If any of those
   alone could drop the board into the ROM bootloader, the user could lose
   their only keyboard with no way to recover. The actual Arduino/RP2040
   convention pairs the baud rate with the host then closing the port
   (DTR low), so we require both: remember the requested rate here, and
   only act on it in tud_cdc_line_state_cb once DTR goes false. */
static uint32_t _requested_baud = 0;

void tud_cdc_line_coding_cb(uint8_t itf, cdc_line_coding_t const *coding) {
    if (itf != 0)
        return;

    _requested_baud = coding->bit_rate;
}

void tud_cdc_line_state_cb(uint8_t itf, bool dtr, bool rts) {
    (void)rts;

    if (itf != 0)
        return;

    if (_requested_baud == 1200 && !dtr)
        reset_usb_boot(1 << PICO_DEFAULT_LED_PIN, 0);
}

#endif /* DH_DEBUG */
