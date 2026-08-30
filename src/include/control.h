/*
 * This file is part of DeskHop (https://github.com/hrvach/deskhop).
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, version 3.
 *
 * See the file LICENSE for the full license text.
 */
#pragma once

/* Longest command is "log <category> <on|off>", so four is ample. */
#define CTRL_MAX_ARGS 4

/* Maximum accepted input line, matching CFG_TUD_CDC_RX_BUFSIZE. */
#define CTRL_MAX_LINE 64

/* Splits line in place into at most max_argv tokens. Returns argc. */
int ctrl_split(char *line, char **argv, int max_argv);

#ifdef DH_DEBUG
/* device_t lives in structs.h, but structs.h assumes prerequisites
   (constants.h, hid_parser.h, pico/util/queue.h, ...) that are only
   guaranteed to precede it inside main.h's own include order. Pull in
   main.h rather than structs.h directly so control.h is safe to include
   first, as control.c and control_parse.c both do. */
#include "main.h"

void control_task(device_t *state);
void ctrl_reply(const char *fmt, ...);

/* Zeroes the in-progress command line state. Call on CDC disconnect so a
   partial line typed by one host session cannot be completed by a
   different session that connects afterward. */
void control_reset(void);
#endif
