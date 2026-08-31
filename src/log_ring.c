/*
 * This file is part of DeskHop (https://github.com/hrvach/deskhop).
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, version 3.
 *
 * See the file LICENSE for the full license text.
 */
#include "log_ring.h"

#include <string.h>

/* On the RP2040 the two cores need a data memory barrier so that the buffer
   writes are visible before the index update that publishes them. On the host
   test build there is a single thread and nothing to order. */
#if defined(__ARM_ARCH_6M__) || defined(__ARM_ARCH_7M__)
    #define LOG_RING_BARRIER() __asm__ volatile("dmb" ::: "memory")
#else
    #define LOG_RING_BARRIER() __asm__ volatile("" ::: "memory")
#endif

void log_ring_init(log_ring_t *r, uint8_t *storage, uint32_t size) {
    r->buf      = storage;
    r->size     = size;
    r->head     = 0;
    r->tail     = 0;
    r->dropped  = 0;
    r->reported = 0;
}

uint32_t log_ring_used(const log_ring_t *r) {
    return r->head - r->tail;
}

uint32_t log_ring_free(const log_ring_t *r) {
    return r->size - log_ring_used(r);
}

uint32_t log_ring_write(log_ring_t *r, const uint8_t *data, uint32_t len) {
    if (len == 0)
        return 0;

    if (len > log_ring_free(r)) {
        /* Producer-owned field (see log_ring_t): this core is the only
           writer of `dropped`, so a plain non-atomic += is safe even
           without LDREX/STREX. The consumer (core0) only ever reads it
           indirectly via log_ring_dropped_pending()/log_ring_ack_dropped()
           and never writes `dropped` itself - see those functions. */
        r->dropped += len;
        return 0;
    }

    uint32_t head_idx  = r->head & (r->size - 1);
    uint32_t first_run = r->size - head_idx;

    if (first_run > len)
        first_run = len;

    memcpy(&r->buf[head_idx], data, first_run);
    if (len > first_run)
        memcpy(&r->buf[0], data + first_run, len - first_run);

    LOG_RING_BARRIER();
    r->head += len;

    return len;
}

uint32_t log_ring_read(log_ring_t *r, uint8_t *out, uint32_t max) {
    uint32_t avail = log_ring_used(r);

    if (avail > max)
        avail = max;
    if (avail == 0)
        return 0;

    uint32_t tail_idx  = r->tail & (r->size - 1);
    uint32_t first_run = r->size - tail_idx;

    if (first_run > avail)
        first_run = avail;

    memcpy(out, &r->buf[tail_idx], first_run);
    if (avail > first_run)
        memcpy(out + first_run, &r->buf[0], avail - first_run);

    LOG_RING_BARRIER();
    r->tail += avail;

    return avail;
}

/* Reads at most one line. Returns the byte count read.
   - If a '\n' occurs within the first min(used, max) bytes, reads up to and
     including it, so the caller gets exactly one complete line.
   - If no '\n' occurs and used > max, the message is longer than the
     caller's window: reads max bytes so the caller can emit it in pieces.
     The caller must then stay on this ring until a returned chunk ends in
     '\n'.
   - Otherwise returns 0, leaving the bytes in the ring for a later call.

   Every message log_ring_write ever accepts is newline-terminated (DH_LOG
   appends "\n"; ctrl_reply goes through dh_debug_printf("%s\n", ...)), and
   log_ring_write is all-or-nothing, so a ring only ever holds complete,
   newline-terminated messages back to back. The only reason a returned
   chunk would ever NOT end in '\n' is a single message longer than max.

   Scans with the same masked indexing log_ring_write/log_ring_read use,
   then delegates the actual copy (and the wraparound-aware memcpy that
   goes with it) to log_ring_read, so that logic stays in exactly one
   place. This function never writes to the ring - consumer-side only,
   same as log_ring_read. */
uint32_t log_ring_read_line(log_ring_t *r, uint8_t *out, uint32_t max) {
    uint32_t used = log_ring_used(r);
    uint32_t scan = (used < max) ? used : max;
    uint32_t mask = r->size - 1;

    for (uint32_t k = 0; k < scan; k++) {
        if (r->buf[(r->tail + k) & mask] == '\n')
            return log_ring_read(r, out, k + 1);
    }

    if (used > max)
        return log_ring_read(r, out, max);

    return 0;
}

/* Consumer-only (core0), read-only: peeks how many bytes are dropped and
   not yet acknowledged, without writing anything. Safe to call regardless
   of what the producer core is doing to `dropped` concurrently, because it
   never writes `dropped` and `reported` is written only here on core0. */
uint32_t log_ring_dropped_pending(const log_ring_t *r) {
    return r->dropped - r->reported;
}

/* Consumer-only (core0): acknowledges `n` previously-peeked dropped bytes
   so a later log_ring_dropped_pending() does not report them again. `n`
   must be a value obtained from log_ring_dropped_pending() on this same
   ring (or less) - NOT a fresh re-read of `dropped`, since the producer
   may have advanced `dropped` again in the meantime and re-reading it here
   would silently mark those newer, not-yet-reported bytes as reported too.
   `reported` is written only by this function, on core0, so this can never
   race with log_ring_write's `dropped += len` on the producer core. */
void log_ring_ack_dropped(log_ring_t *r, uint32_t n) {
    r->reported += n;
}
