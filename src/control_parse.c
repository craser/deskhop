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

static int is_space(char c) {
    return c == ' ' || c == '\t' || c == '\r' || c == '\n';
}

int ctrl_split(char *line, char **argv, int max_argv) {
    int argc = 0;
    char *p  = line;

    while (*p && argc < max_argv) {
        while (*p && is_space(*p))
            p++;

        if (!*p)
            break;

        argv[argc++] = p;

        while (*p && !is_space(*p))
            p++;

        if (*p)
            *p++ = '\0';
    }

    return argc;
}
