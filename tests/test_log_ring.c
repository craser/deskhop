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
    assert(log_ring_take_dropped(&ring) == 10);
    /* take_dropped clears the counter */
    assert(log_ring_take_dropped(&ring) == 0);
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

int main(void) {
    test_roundtrip();
    test_write_is_all_or_nothing();
    test_wraparound();
    test_partial_read();
    test_free_accounting();
    printf("log_ring: all tests passed\n");
    return 0;
}
