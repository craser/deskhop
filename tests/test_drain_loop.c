/* ============================================================================
 * PORTED COPY - NOT A TEST OF THE REAL FUNCTION
 *
 * The drain_once() loop below is a manually maintained PORTED COPY of the
 * control flow inside dh_log_drain() in src/utils.c - the SOURCE OF TRUTH.
 * It exists only because dh_log_drain() itself is not host-testable (it
 * calls real TinyUSB tud_cdc_n_* functions that don't exist on the host).
 *
 * This file does NOT call dh_log_drain() and CANNOT catch a regression
 * introduced there. If src/utils.c's dh_log_drain() control flow changes
 * (the line cap, the space check, the ring-alternation/lock logic, etc.),
 * drain_once() below MUST be updated in lockstep by hand, or this test
 * silently stops meaning anything. Do not mistake a pass here for proof
 * that dh_log_drain() itself is still correct.
 * ============================================================================
 */
/* Throwaway harness proving the bound on dh_log_drain()'s multi-line drain
 * loop (src/utils.c). dh_log_drain() itself is not host-testable directly:
 * it calls real TinyUSB tud_cdc_n_* functions that only exist in the
 * firmware build. So this harness ports the loop's control flow verbatim
 * (the same while/for shape, the same two checks that bound it: a hard
 * line cap and a live tud_cdc_n_write_available() recheck before every
 * line) against fake tud_cdc_n_* stand-ins, and links the real
 * src/log_ring.c so the ring behavior under test is the real thing, not a
 * mock.
 *
 * What this proves:
 *   1. Given ample fake CDC space, one call drains more than one line -
 *      the entire point of change 3 (the pre-fix drain emitted at most one
 *      line per call, which is exactly what let a mount-time burst outrun
 *      the 1 kHz drain task).
 *   2. The loop stops at DRAIN_MAX_LINES even when both more queued data
 *      and more CDC space remain - i.e. it cannot spin unbounded on core0
 *      and starve usb_device_task, which shares this core.
 *   3. The loop also stops the instant the fake CDC FIFO runs out of room,
 *      independent of the line cap.
 *   4. When a message is initially too long to fit in the available fake
 *      CDC space, sets the lock (_drain_locked), and FIFO room then frees
 *      up (simulated here by fake_refill - stands in for the real CDC
 *      endpoint's IRQ-driven completion) DURING the same call, the locked
 *      ring's line finishes draining in that one call rather than waiting
 *      for a second dh_log_drain() invocation. This is precisely the
 *      round-1 review fix: the over-length branch now `break`s the inner
 *      ring loop instead of `return`ing out of the whole function.
 */
#include <assert.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "log_ring.h"

/* ---- Fake CDC endpoint standing in for TinyUSB tud_cdc_n_*() ---- */

#define FAKE_OUT_CAP  4096
#define FAKE_FIFO_CAP 512 /* mirrors CFG_TUD_CDC_TX_BUFSIZE */

static uint8_t  fake_out[FAKE_OUT_CAP];
static uint32_t fake_out_len;
static uint32_t fake_space;  /* what tud_cdc_n_write_available() reports */
static uint32_t fake_refill; /* bytes "freed" on every availability check -
                                 stands in for the real CDC endpoint's
                                 IRQ-driven completion freeing FIFO room
                                 concurrently with dh_log_drain()'s own
                                 execution. 0 unless a test opts in. */

static bool tud_cdc_n_connected(int itf) {
    (void)itf;
    return true;
}

static uint32_t tud_cdc_n_write_available(int itf) {
    (void)itf;
    if (fake_refill) {
        fake_space += fake_refill;
        if (fake_space > FAKE_FIFO_CAP)
            fake_space = FAKE_FIFO_CAP;
    }
    return fake_space;
}

static uint32_t tud_cdc_n_write(int itf, const uint8_t *buf, uint32_t n) {
    (void)itf;
    if (n > fake_space) /* mirrors tu_fifo_write_n's truncate-and-return-count */
        n = fake_space;
    memcpy(fake_out + fake_out_len, buf, n);
    fake_out_len += n;
    fake_space -= n;
    return n;
}

static void tud_cdc_n_write_flush(int itf) {
    (void)itf;
}

/* ---- Ported control flow (see src/utils.c:dh_log_drain) ----
 *
 * This is the same shape as the real function: an outer while bounded by
 * a line cap and a live space check, an inner for that alternates between
 * two rings, and a lock that pins the drain to one ring while a long
 * message is still in flight. The LOST-note bookkeeping is omitted since
 * it is orthogonal to the thing under test (the loop's bound), but the
 * bounding logic itself - the part changed for this fix - is copied
 * unmodified in shape.
 */
#define DRAIN_MAX_LINES 16

static log_ring_t rings[2];
static int        drain_turn   = 0;
static int        drain_locked = -1;

static int drain_once(void) {
    if (!tud_cdc_n_connected(0))
        return 0;

    int lines = 0;

    while (lines < DRAIN_MAX_LINES && tud_cdc_n_write_available(0) > 0) {
        int  first    = (drain_locked >= 0) ? drain_locked : (drain_turn & 1);
        bool progress = false;

        for (int n = 0; n < 2; n++) {
            int i = (first + n) & 1;

            if (drain_locked >= 0 && i != drain_locked)
                break;

            uint32_t space = tud_cdc_n_write_available(0);
            if (space == 0)
                break;

            uint8_t  chunk[256];
            uint32_t want = (space < sizeof(chunk)) ? space : sizeof(chunk);
            uint32_t got  = log_ring_read_line(&rings[i], chunk, want);

            if (got == 0)
                continue;

            tud_cdc_n_write(0, chunk, got);
            progress = true;
            lines++;

            if (chunk[got - 1] != '\n') {
                /* Round-1 fix: break the INNER ring loop, not return out of
                   drain_once() entirely, so the outer while gets another
                   iteration and can retry this same ring immediately - see
                   src/utils.c's dh_log_drain for the full reasoning. */
                drain_locked = i;
                break;
            }

            drain_locked = -1;

            if (lines >= DRAIN_MAX_LINES)
                break;
        }

        if (!progress)
            break;
    }

    drain_turn ^= 1;
    tud_cdc_n_write_flush(0);
    return lines;
}

static uint8_t ring_storage[2][8192];

static void setup(void) {
    log_ring_init(&rings[0], ring_storage[0], sizeof(ring_storage[0]));
    log_ring_init(&rings[1], ring_storage[1], sizeof(ring_storage[1]));
    drain_turn   = 0;
    drain_locked = -1;
    fake_out_len = 0;
    fake_refill  = 0;
    memset(fake_out, 0, sizeof(fake_out));
}

static int count_lines(const uint8_t *buf, uint32_t len) {
    int c = 0;
    for (uint32_t i = 0; i < len; i++)
        if (buf[i] == '\n')
            c++;
    return c;
}

static void test_drains_multiple_lines_in_one_call(void) {
    setup();
    for (int i = 0; i < 5; i++) {
        char line[8];
        int  n = snprintf(line, sizeof(line), "L%d\n", i);
        assert(log_ring_write(&rings[1], (const uint8_t *)line, (uint32_t)n) == (uint32_t)n);
    }

    fake_space = 4096; /* ample room */
    int emitted = drain_once();

    assert(emitted == 5);
    assert(count_lines(fake_out, fake_out_len) == 5);
    assert(log_ring_used(&rings[1]) == 0);
}

static void test_stops_at_cap_not_unbounded(void) {
    setup();
    const int total_lines = 40; /* far more than DRAIN_MAX_LINES */
    for (int i = 0; i < total_lines; i++) {
        char line[8];
        int  n = snprintf(line, sizeof(line), "%03d\n", i); /* 4 bytes each */
        assert(log_ring_write(&rings[1], (const uint8_t *)line, (uint32_t)n) == (uint32_t)n);
    }

    fake_space   = 4096; /* far more than 16 lines need - the cap, not space, must stop it */
    int emitted  = drain_once();

    assert(emitted == DRAIN_MAX_LINES);
    assert(count_lines(fake_out, fake_out_len) == DRAIN_MAX_LINES);
    assert(log_ring_used(&rings[1]) == (uint32_t)(total_lines - DRAIN_MAX_LINES) * 4);

    /* A second call resumes exactly where the first left off, draining the
       next batch rather than losing or re-emitting anything. */
    fake_out_len = 0;
    fake_space   = 4096;
    int emitted2 = drain_once();
    assert(emitted2 == DRAIN_MAX_LINES);
    assert(log_ring_used(&rings[1]) == (uint32_t)(total_lines - 2 * DRAIN_MAX_LINES) * 4);
}

static void test_stops_when_cdc_space_exhausted(void) {
    setup();
    for (int i = 0; i < 10; i++) {
        char line[8];
        int  n = snprintf(line, sizeof(line), "L%d\n", i); /* 3 bytes each */
        assert(log_ring_write(&rings[1], (const uint8_t *)line, (uint32_t)n) == (uint32_t)n);
    }

    fake_space  = 3; /* room for exactly one short line, well under the cap */
    int emitted = drain_once();

    assert(emitted == 1);
    assert(log_ring_used(&rings[1]) == 9 * 3);
}

/* Round-1 review fix, proven directly: a message that starts out too long
   for the available fake CDC space sets the lock, but if room frees up
   *during* the same call (fake_refill simulates the endpoint's IRQ-driven
   completion), the whole line still finishes draining in this one call -
   not the next. Under the pre-fix `return`-based branch, a single
   drain_once() call here would have stopped after the first partial write,
   leaving the ring only partially drained; asserting a fully-drained ring
   and a cleared lock after exactly one call is what distinguishes the fix
   from the bug. */
static void test_locked_ring_completes_within_same_call_when_space_frees(void) {
    setup();

    uint8_t msg[200];
    memset(msg, 'x', sizeof(msg));
    msg[sizeof(msg) - 1] = '\n';
    assert(log_ring_write(&rings[1], msg, sizeof(msg)) == sizeof(msg));

    fake_space  = 50; /* far short of the 200-byte message up front */
    fake_refill = 40; /* simulated room freed on each availability check */

    int emitted = drain_once();

    /* Assembling 200 bytes out of a 50-byte-and-trickling FIFO necessarily
       takes more than one internal write - if it did not, this test
       wouldn't be exercising the lock/retry path at all. */
    assert(emitted >= 2);

    /* The whole point: fully drained and unlocked after ONE drain_once()
       call, not two. */
    assert(log_ring_used(&rings[1]) == 0);
    assert(drain_locked == -1);
    assert(fake_out_len == sizeof(msg));
    assert(fake_out[sizeof(msg) - 1] == '\n');
    assert(memcmp(fake_out, msg, sizeof(msg)) == 0);
}

int main(void) {
    test_drains_multiple_lines_in_one_call();
    test_stops_at_cap_not_unbounded();
    test_stops_when_cdc_space_exhausted();
    test_locked_ring_completes_within_same_call_when_space_frees();
    printf("drain_loop: all tests passed\n");
    return 0;
}
