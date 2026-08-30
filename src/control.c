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

#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "main.h"
#include "misc.h"
#include "watchdog.h"

#ifndef DH_BUILD_ID
    #define DH_BUILD_ID "unknown"
#endif

/* Replies share the log ring so that ordering between a command's reply and
   surrounding log lines is preserved. Framing keeps them distinguishable:
   replies are <ok ...> / <err ...>, dumps are <begin X> ... <end X>. */
void ctrl_reply(const char *fmt, ...) {
    va_list args;
    va_start(args, fmt);
    char buffer[256];
    int  n = vsnprintf(buffer, sizeof(buffer), fmt, args);
    va_end(args);

    if (n > 0)
        dh_debug_printf("%s\n", buffer);
}

static void cmd_ping(device_t *state, int argc, char **argv) {
    ctrl_reply("<ok pong>");
}

static void cmd_whoami(device_t *state, int argc, char **argv) {
    ctrl_reply("<begin whoami>");
    ctrl_reply("role=%c", state->board_role == OUTPUT_A ? 'A' : 'B');
    ctrl_reply("version=%u", state->_running_fw.version);
    ctrl_reply("build_id=%s", DH_BUILD_ID);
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
    ctrl_reply("<ok config rebooting>");
    state->reboot_requested = true;
}

static void cmd_reboot(device_t *state, int argc, char **argv) {
    ctrl_reply("<ok reboot>");
    state->reboot_requested = true;
}

static void cmd_bootsel(device_t *state, int argc, char **argv) {
    ctrl_reply("<ok bootsel>");
    dh_log_drain(); /* push the reply out before we vanish */
    reset_usb_boot(1 << PICO_DEFAULT_LED_PIN, 0);
}

static void cmd_log(device_t *state, int argc, char **argv) {
    if (argc == 2 && strcmp(argv[1], "status") == 0) {
        uint32_t mask = dh_log_mask();
        ctrl_reply("<begin log>");
        for (int bit = 0; bit < 7; bit++) {
            uint32_t b = 1u << bit;
            ctrl_reply("%s=%d", dh_log_cat_name(b), (mask & b) ? 1 : 0);
        }
        ctrl_reply("<end log>");
        return;
    }

    if (argc != 3) {
        ctrl_reply("<err usage: log <category|all> <on|off> | log status>");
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

/* Reads the CDC OUT endpoint, which the descriptor has always advertised but
   nothing ever read. Core0 only. */
void control_task(device_t *state) {
    static char line[CTRL_MAX_LINE];
    static int  len = 0;

    if (!tud_cdc_n_available(0))
        return;

    while (tud_cdc_n_available(0)) {
        int32_t c = tud_cdc_n_read_char(0);

        if (c < 0)
            break;

        if (c == '\n' || c == '\r') {
            if (len > 0) {
                line[len] = '\0';
                dispatch(state, line);
                len = 0;
            }
            continue;
        }

        /* Overlong lines are discarded rather than silently truncated into a
           different, valid command. */
        if (len >= CTRL_MAX_LINE - 1) {
            len = 0;
            ctrl_reply("<err line too long>");
            continue;
        }

        line[len++] = (char)c;
    }
}

/* Standard RP2040 convention: host opens the port at 1200 baud to request
   the bootloader. Survives a wedged command parser. */
void tud_cdc_line_coding_cb(uint8_t itf, cdc_line_coding_t const *coding) {
    if (coding->bit_rate == 1200)
        reset_usb_boot(1 << PICO_DEFAULT_LED_PIN, 0);
}

#endif /* DH_DEBUG */
