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
    r->buf     = storage;
    r->size    = size;
    r->head    = 0;
    r->tail    = 0;
    r->dropped = 0;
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

uint32_t log_ring_take_dropped(log_ring_t *r) {
    uint32_t n = r->dropped;
    r->dropped = 0;
    return n;
}
