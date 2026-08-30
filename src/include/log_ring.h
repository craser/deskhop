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

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* Single-producer / single-consumer byte ring.
 *
 * One core writes (advancing head), one core reads (advancing tail). Because
 * each index has exactly one writer, no lock is needed. head and tail are
 * free-running counters; modular arithmetic makes used/free correct across
 * uint32_t overflow. size must be a power of two.
 */
typedef struct {
    uint8_t          *buf;
    uint32_t          size;    /* power of two */
    volatile uint32_t head;    /* producer only */
    volatile uint32_t tail;    /* consumer only */
    volatile uint32_t dropped; /* bytes discarded because they did not fit */
} log_ring_t;

void     log_ring_init(log_ring_t *r, uint8_t *storage, uint32_t size);

/* All-or-nothing. Returns len on success, 0 if the message did not fit
   (in which case dropped grows by len). Never writes a partial message. */
uint32_t log_ring_write(log_ring_t *r, const uint8_t *data, uint32_t len);

uint32_t log_ring_read(log_ring_t *r, uint8_t *out, uint32_t max);
uint32_t log_ring_used(const log_ring_t *r);
uint32_t log_ring_free(const log_ring_t *r);

/* Returns the dropped-byte count and resets it to zero. */
uint32_t log_ring_take_dropped(log_ring_t *r);
