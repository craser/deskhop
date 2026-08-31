#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "log_ring.h"

static uint8_t storage[16];
static log_ring_t ring;

static void setup(void) {
    memset(storage, 0, sizeof(storage));
    log_ring_init(&ring, storage, sizeof(storage));
}

static void test_roundtrip(void) {
    setup();
    uint8_t out[16] = {0};
    assert(log_ring_write(&ring, (const uint8_t *)"hello", 5) == 5);
    assert(log_ring_used(&ring) == 5);
    assert(log_ring_read(&ring, out, sizeof(out)) == 5);
    assert(memcmp(out, "hello", 5) == 0);
    assert(log_ring_used(&ring) == 0);
}

static void test_write_is_all_or_nothing(void) {
    setup();
    /* 16-byte ring; write 10, leaving 6 free, then attempt 10 more. */
    assert(log_ring_write(&ring, (const uint8_t *)"0123456789", 10) == 10);
    assert(log_ring_write(&ring, (const uint8_t *)"abcdefghij", 10) == 0);
    assert(log_ring_used(&ring) == 10);
    /* Peeking is read-only: repeated calls return the same count until
       acknowledged. */
    assert(log_ring_dropped_pending(&ring) == 10);
    assert(log_ring_dropped_pending(&ring) == 10);
    log_ring_ack_dropped(&ring, 10);
    assert(log_ring_dropped_pending(&ring) == 0);
}

static void test_zero_size_ring_rejects_write(void) {
    /* Deliberately NOT log_ring_init'd: all fields zero (size=0, buf=NULL),
       matching the real window on boot before dh_log_init() runs. A write
       here must reject cleanly rather than deref a NULL buf or compute a
       bogus mask from (size - 1) underflowing when size is 0. */
    log_ring_t zero_ring;
    memset(&zero_ring, 0, sizeof(zero_ring));

    assert(log_ring_write(&zero_ring, (const uint8_t *)"x", 1) == 0);
    assert(log_ring_used(&zero_ring) == 0);
    assert(log_ring_dropped_pending(&zero_ring) == 1);
}

static void test_wraparound(void) {
    setup();
    uint8_t out[16] = {0};
    /* Fill, drain, then write again so head/tail straddle the end of storage. */
    assert(log_ring_write(&ring, (const uint8_t *)"0123456789", 10) == 10);
    assert(log_ring_read(&ring, out, 10) == 10);
    assert(log_ring_write(&ring, (const uint8_t *)"ABCDEFGH", 8) == 8);
    memset(out, 0, sizeof(out));
    assert(log_ring_read(&ring, out, sizeof(out)) == 8);
    assert(memcmp(out, "ABCDEFGH", 8) == 0);
}

static void test_partial_read(void) {
    setup();
    uint8_t out[4] = {0};
    assert(log_ring_write(&ring, (const uint8_t *)"abcdefgh", 8) == 8);
    assert(log_ring_read(&ring, out, 4) == 4);
    assert(memcmp(out, "abcd", 4) == 0);
    assert(log_ring_used(&ring) == 4);
}

static void test_free_accounting(void) {
    setup();
    assert(log_ring_free(&ring) == 16);
    log_ring_write(&ring, (const uint8_t *)"abc", 3);
    assert(log_ring_free(&ring) == 13);
}

static void test_read_line_single_short_line(void) {
    setup();
    uint8_t out[16] = {0};
    assert(log_ring_write(&ring, (const uint8_t *)"hi\n", 3) == 3);
    assert(log_ring_read_line(&ring, out, sizeof(out)) == 3);
    assert(memcmp(out, "hi\n", 3) == 0);
    assert(log_ring_used(&ring) == 0);
}

static void test_read_line_two_queued_returns_only_first(void) {
    setup();
    uint8_t out[16] = {0};
    assert(log_ring_write(&ring, (const uint8_t *)"ab\n", 3) == 3);
    assert(log_ring_write(&ring, (const uint8_t *)"cde\n", 4) == 4);
    assert(log_ring_read_line(&ring, out, sizeof(out)) == 3);
    assert(memcmp(out, "ab\n", 3) == 0);
    assert(log_ring_used(&ring) == 4);

    memset(out, 0, sizeof(out));
    assert(log_ring_read_line(&ring, out, sizeof(out)) == 4);
    assert(memcmp(out, "cde\n", 4) == 0);
    assert(log_ring_used(&ring) == 0);
}

static void test_read_line_over_length_returns_max_no_newline(void) {
    setup();
    uint8_t out[8] = {0};
    /* 16-byte ring: write exactly 16 bytes with no newline anywhere. A
       real message this long would still be in progress (dh_debug_printf
       caps single messages, but the ring itself has no such opinion), so
       log_ring_read_line must hand back a bounded chunk rather than
       blocking or scanning past what the caller asked for. */
    assert(log_ring_write(&ring, (const uint8_t *)"0123456789ABCDEF", 16) == 16);
    assert(log_ring_read_line(&ring, out, 8) == 8);
    assert(memcmp(out, "01234567", 8) == 0);
    assert(out[7] != '\n');
    assert(log_ring_used(&ring) == 8);
}

static void test_read_line_over_length_with_newline_beyond_max(void) {
    setup();
    uint8_t out[8] = {0};
    /* 16-byte ring: write 15 bytes with the only '\n' at index 14, past an
       8-byte read window. This is the common production path with a
       64-byte CDC TX FIFO (used > max with a newline further out than the
       window), not a corner case. A regression that scanned the whole
       `used` region instead of capping the scan at `max` would find this
       newline and either overrun `out` or wrongly report a complete
       15-byte line through an 8-byte buffer; every existing test before
       this one has a newline within its window or none at all, so none of
       them would have caught that. */
    assert(log_ring_write(&ring, (const uint8_t *)"0123456789ABCD\n", 15) == 15);

    assert(log_ring_read_line(&ring, out, 8) == 8);
    assert(memcmp(out, "01234567", 8) == 0);
    assert(out[7] != '\n');
    assert(log_ring_used(&ring) == 7);

    /* The rest, including the newline, completes on the next call. */
    uint8_t out2[16] = {0};
    assert(log_ring_read_line(&ring, out2, sizeof(out2)) == 7);
    assert(memcmp(out2, "89ABCD\n", 7) == 0);
    assert(log_ring_used(&ring) == 0);
}

static void test_read_line_partial_trailing_no_newline_returns_zero(void) {
    setup();
    uint8_t out[16] = {0};
    /* used <= max and no newline anywhere yet: a message still being written
       to the ring by its producer (or simply shorter than the ring can
       hold so far). Must return 0 and leave the bytes for a later call,
       not hand back a fragment. */
    assert(log_ring_write(&ring, (const uint8_t *)"abc", 3) == 3);
    assert(log_ring_read_line(&ring, out, sizeof(out)) == 0);
    assert(log_ring_used(&ring) == 3);
}

static void test_read_line_wraparound(void) {
    setup();
    uint8_t out[16] = {0};

    /* Push tail/head near the end of the 16-byte storage first. */
    assert(log_ring_write(&ring, (const uint8_t *)"0123456789", 10) == 10);
    assert(log_ring_read(&ring, out, 10) == 10);

    /* Now write a line whose newline sits across the wraparound point:
       storage has 10 bytes free contiguously at [10..15] then wraps to
       [0..], and this write is 12 bytes with the terminator past the
       wrap. */
    memset(out, 0, sizeof(out));
    assert(log_ring_write(&ring, (const uint8_t *)"ABCDEFGHIJK\n", 12) == 12);
    assert(log_ring_read_line(&ring, out, sizeof(out)) == 12);
    assert(memcmp(out, "ABCDEFGHIJK\n", 12) == 0);
    assert(log_ring_used(&ring) == 0);
}

int main(void) {
    test_roundtrip();
    test_write_is_all_or_nothing();
    test_zero_size_ring_rejects_write();
    test_wraparound();
    test_partial_read();
    test_free_accounting();
    test_read_line_single_short_line();
    test_read_line_two_queued_returns_only_first();
    test_read_line_over_length_returns_max_no_newline();
    test_read_line_over_length_with_newline_beyond_max();
    test_read_line_partial_trailing_no_newline_returns_zero();
    test_read_line_wraparound();
    printf("log_ring: all tests passed\n");
    return 0;
}
