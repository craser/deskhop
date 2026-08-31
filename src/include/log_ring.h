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
    uint32_t          size;     /* power of two */
    volatile uint32_t head;     /* producer only */
    volatile uint32_t tail;     /* consumer only */
    volatile uint32_t dropped;  /* producer only: bytes discarded because they did not fit */
    volatile uint32_t reported; /* consumer only (core0): dropped bytes already surfaced via LOST: */
} log_ring_t;

void     log_ring_init(log_ring_t *r, uint8_t *storage, uint32_t size);

/* All-or-nothing. Returns len on success, 0 if the message did not fit
   (in which case dropped grows by len). Never writes a partial message. */
uint32_t log_ring_write(log_ring_t *r, const uint8_t *data, uint32_t len);

uint32_t log_ring_read(log_ring_t *r, uint8_t *out, uint32_t max);

/* Reads at most one line. Returns the byte count read.
   - If a '\n' occurs within the first min(used, max) bytes, reads up to and
     including it, so the caller gets exactly one complete line.
   - If no '\n' occurs and used > max, the message is longer than the
     caller's window: reads max bytes so the caller can emit it in pieces.
     The caller must then stay on this ring until a returned chunk ends in
     '\n'.
   - Otherwise returns 0, leaving the bytes for a later call.
   Every message log_ring_write accepts is newline-terminated and written
   whole, so a chunk not ending in '\n' only ever means "message longer
   than max", never a mid-message split by the ring itself. */
uint32_t log_ring_read_line(log_ring_t *r, uint8_t *out, uint32_t max);

uint32_t log_ring_used(const log_ring_t *r);
uint32_t log_ring_free(const log_ring_t *r);

/* Peeks the number of bytes dropped and not yet acknowledged. Read-only:
   does not mark anything as reported. Consumer-only (core0). */
uint32_t log_ring_dropped_pending(const log_ring_t *r);

/* Acknowledges `n` previously-peeked dropped bytes (see
   log_ring_dropped_pending) so they are not reported again. `n` must come
   from a prior log_ring_dropped_pending() call on this ring, not a fresh
   read of the producer's counter - see log_ring.c for why. Consumer-only
   (core0): this is the only function that writes `reported`. */
void log_ring_ack_dropped(log_ring_t *r, uint32_t n);
