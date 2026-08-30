# Firmware Control and Diagnostics Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give DeskHop debug firmware a non-blocking log transport, a runtime-controllable log category mask, and a CDC command channel that can trigger config mode without any keyboard hotkey.

**Architecture:** Logging moves from a synchronous `tud_cdc_write_flush()` call (currently made from core1, racing core0's `tud_task()`) to two lock-free single-producer ring buffers, one per core, drained by a new core0 task. A new core0 `control_task` reads the CDC OUT endpoint that already exists in the descriptor but is never read, and dispatches single-line commands. Pure-logic units are written first and tested natively on the host with no Pico SDK.

**Tech Stack:** C11, Pico SDK, TinyUSB, CMake, Docker build container, native `cc` for host tests.

**Spec:** `docs/superpowers/specs/2026-08-30-zero-touch-firmware-loop-design.md`

## Global Constraints

- All new firmware code is compiled **only** under `DH_DEBUG`. Release builds must be byte-identical in behavior to today.
- **Only core0 may call TinyUSB device APIs** (`tud_*`). This is the correctness fix at the heart of this plan; violating it reintroduces the bug.
- Ring buffer sizes: 4096 bytes per core, 2 cores, 8192 bytes total. RAM budget has ~115 KiB free.
- Command input lines are capped at 64 bytes, matching `CFG_TUD_CDC_RX_BUFSIZE` (`src/include/tusb_config.h:101`).
- Reply framing: single-line replies are `<ok ...>` or `<err ...>`; multi-line dumps are delimited by `<begin NAME>` and `<end NAME>`. Log lines keep their existing `[timestamp] CATEGORY: message` format. These must never be ambiguous to a line-oriented host parser.
- Rebooting is done by setting `state->reboot_requested = true` and letting the 500 ms watchdog fire, exactly as `src/handlers.c:147` does. Never call `reboot()` from the control channel.
- Host tests use only C11 and the standard library. No test framework dependency.

---

### Task 1: Lock-free log ring buffer (host-tested)

Pure logic, no hardware. Written and tested natively before it ever touches the firmware.

**Files:**
- Create: `src/include/log_ring.h`
- Create: `src/log_ring.c`
- Create: `tests/test_log_ring.c`
- Create: `tests/Makefile`

**Interfaces:**
- Consumes: nothing.
- Produces: `log_ring_t`; `void log_ring_init(log_ring_t *r, uint8_t *storage, uint32_t size)`; `uint32_t log_ring_write(log_ring_t *r, const uint8_t *data, uint32_t len)`; `uint32_t log_ring_read(log_ring_t *r, uint8_t *out, uint32_t max)`; `uint32_t log_ring_used(const log_ring_t *r)`; `uint32_t log_ring_free(const log_ring_t *r)`; `uint32_t log_ring_take_dropped(log_ring_t *r)`.

**Design notes for the implementer:**

`head` and `tail` are free-running 32-bit counters, not wrapped indices. `used = head - tail` is correct even across `uint32_t` overflow because of modular arithmetic. `size` must be a power of two so masking works. The producer writes only `head`; the consumer writes only `tail`. That is what makes this safe with two cores and no lock.

`log_ring_write` is **all-or-nothing**: if the message does not fit entirely, none of it is written and `dropped` grows by `len`. Partial writes would produce torn log lines, which are worse than a missing line because they silently corrupt the host parser's view.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_log_ring.c`:

```c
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
```

Create `tests/Makefile`:

```make
CC      ?= cc
CFLAGS  ?= -std=c11 -Wall -Wextra -Werror -g -I../src/include -I../src

BINARIES = test_log_ring

.PHONY: all clean test
all: $(BINARIES)

test_log_ring: test_log_ring.c ../src/log_ring.c
	$(CC) $(CFLAGS) -o $@ $^

test: all
	@for b in $(BINARIES); do echo "--- $$b ---"; ./$$b || exit 1; done

clean:
	rm -f $(BINARIES)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd tests && make test`
Expected: FAIL — compiler error, `log_ring.h: No such file or directory`.

- [ ] **Step 3: Write the header**

Create `src/include/log_ring.h`:

```c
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
```

- [ ] **Step 4: Write the implementation**

Create `src/log_ring.c`:

```c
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
#if defined(__arm__) || defined(__ARM_ARCH)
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
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd tests && make test`
Expected: PASS — `log_ring: all tests passed`.

- [ ] **Step 6: Add tests to gitignore and commit**

```bash
cd /Users/craser/dev/cjr/wk/deskhop/repo
printf 'tests/test_log_ring\n' >> .gitignore
git add .gitignore src/include/log_ring.h src/log_ring.c tests/Makefile tests/test_log_ring.c
git commit -m "feat: add lock-free SPSC log ring buffer with host tests"
```

---

### Task 2: Route logging through the rings and drain on core0

This is the correctness fix. After this task no TinyUSB call is made from core1.

**Files:**
- Modify: `src/utils.c:214-236` (the `DH_DEBUG` block)
- Modify: `src/include/main.h:61-75` (macro block)
- Modify: `src/tasks.c` (add `cdc_drain_task`)
- Modify: `src/include/tasks.h` (declare it)
- Modify: `src/main.c:25-32` (register on core0)
- Modify: `CMakeLists.txt:53-73` (add `log_ring.c` to sources)

**Interfaces:**
- Consumes: `log_ring_t` and all `log_ring_*` functions from Task 1.
- Produces: `void dh_log_init(void)`; `void cdc_drain_task(device_t *state)`; `int dh_debug_printf(const char *format, ...)` (same signature as today, new behavior).

- [ ] **Step 1: Add `log_ring.c` to the build**

In `CMakeLists.txt`, inside `set(COMMON_SOURCES ...)`, add after `${SRC_DIR}/utils.c`:

```cmake
  ${SRC_DIR}/log_ring.c
```

- [ ] **Step 2: Replace the debug section of `src/utils.c`**

Replace the entire block from `#ifdef DH_DEBUG` through the closing `#endif` at the end of the file (currently `src/utils.c:214-236`) with:

```c
#ifdef DH_DEBUG

#include "log_ring.h"
#include "pico/multicore.h"

#define DH_LOG_RING_SIZE 4096

static uint8_t   _log_storage[2][DH_LOG_RING_SIZE];
static log_ring_t _log_rings[2];

void dh_log_init(void) {
    for (int i = 0; i < 2; i++)
        log_ring_init(&_log_rings[i], _log_storage[i], DH_LOG_RING_SIZE);
}

/* Formats into a stack buffer and hands the bytes to this core's ring.
   Deliberately touches no TinyUSB state: only core0 may do that, and this
   is called from both cores. Never blocks. */
int dh_debug_printf(const char *format, ...) {
    va_list args;
    va_start(args, format);
    char buffer[256];

    int string_len = vsnprintf(buffer, sizeof(buffer), format, args);
    va_end(args);

    if (string_len <= 0)
        return 0;

    /* vsnprintf returns the length it *would* have written; clamp it. */
    if ((size_t)string_len > sizeof(buffer) - 1)
        string_len = sizeof(buffer) - 1;

    log_ring_write(&_log_rings[get_core_num()], (const uint8_t *)buffer, string_len);

    return string_len;
}

/* Drains both rings into the CDC endpoint. Runs on core0 only. */
void dh_log_drain(void) {
    if (!tud_cdc_n_connected(0))
        return;

    for (int i = 0; i < 2; i++) {
        uint32_t dropped = log_ring_take_dropped(&_log_rings[i]);

        if (dropped) {
            char note[64];
            int  n = snprintf(note, sizeof(note), "[%" PRIu64 "] LOST: %lu bytes (core%d)\n",
                              time_us_64() / 1000, (unsigned long)dropped, i);
            /* If even this does not fit, fold it back into the counter so the
               loss is reported later rather than forgotten. */
            if (log_ring_write(&_log_rings[i], (const uint8_t *)note, n) == 0)
                _log_rings[i].dropped += dropped;
        }

        uint32_t space = tud_cdc_n_write_available(0);

        if (space == 0)
            return;

        uint8_t  chunk[64];
        uint32_t want = (space < sizeof(chunk)) ? space : sizeof(chunk);
        uint32_t got  = log_ring_read(&_log_rings[i], chunk, want);

        if (got)
            tud_cdc_n_write(0, chunk, got);
    }

    tud_cdc_n_write_flush(0);
}

#else

int dh_debug_printf(const char *format, ...) {
    return 0;
}

#endif
```

- [ ] **Step 3: Declare the new functions**

In `src/include/main.h`, inside the existing `#ifdef DH_DEBUG` block (currently line 62), add alongside the existing `dh_debug_printf` declaration:

```c
    extern void dh_log_init(void);
    extern void dh_log_drain(void);
```

- [ ] **Step 4: Add the drain task**

In `src/tasks.c`, add at the end of the file:

```c
/* Drains queued debug log bytes into the CDC endpoint. Core0 only, because
   core0 is the only core permitted to call TinyUSB device APIs. */
void cdc_drain_task(device_t *state) {
#ifdef DH_DEBUG
    dh_log_drain();
#endif
}
```

In `src/include/tasks.h`, add to the task function declarations:

```c
void cdc_drain_task(device_t *);
```

- [ ] **Step 5: Register the task on core0 and initialize the rings**

In `src/main.c`, change the `tasks_core0` array to add a new entry after index 5:

```c
        [6] = {.exec = &cdc_drain_task,            .frequency = _HZ(1000)},   // | Drain debug log rings into CDC (core0 owns TinyUSB)
```

In `src/setup.c`, inside `initial_setup()`, add as the very first statement so that logging works for the rest of setup:

```c
#ifdef DH_DEBUG
    dh_log_init();
#endif
```

- [ ] **Step 6: Build and check it compiles and fits**

Run: `./scripts/build-debug.sh`
Expected: build succeeds; the `--print-memory-usage` output shows RAM usage roughly 8 KiB higher than before and still well under the 256 KiB region.

- [ ] **Step 7: Verify on hardware**

`dhctl` does not exist yet, so flash the old way, once:

```bash
# Press Left Ctrl + Right Shift + C + O on the DeskHop keyboard
cp build/deskhop.uf2 /Volumes/DESKHOP/
# Wait for reboot, then:
screen /dev/cu.usbmodem* 115200
```

Expected: log lines still appear with the same `[timestamp] CATEGORY: message` format. Move the mouse continuously for 30 seconds; the board must not reboot and keystrokes must not drop. If `LOST:` lines appear, note the rate — this is the throughput question flagged in the spec's Risks section, and it is expected to be answered here rather than guessed at.

- [ ] **Step 8: Commit**

```bash
git add src/utils.c src/include/main.h src/tasks.c src/include/tasks.h src/main.c src/setup.c CMakeLists.txt
git commit -m "fix: drain debug logs from core0 instead of calling TinyUSB from core1

dh_debug_printf called tud_cdc_n_write/flush directly. Nine of fourteen
call sites are in the USB host path, which runs on core1, so those calls
raced core0's tud_task() and could stall core1 past the 500ms watchdog.

Logs now go into a per-core lock-free ring; a new core0 task drains them."
```

---

### Task 3: Runtime log category mask

**Files:**
- Modify: `src/include/main.h:61-75`
- Modify: `src/utils.c` (`DH_DEBUG` block)

**Interfaces:**
- Consumes: `dh_debug_printf` from Task 2.
- Produces: `enum dh_log_cat` with members `DH_LOG_USB`, `DH_LOG_DESC`, `DH_LOG_PARSE`, `DH_LOG_HIDIN`, `DH_LOG_HIDOUT`, `DH_LOG_STATE`, `DH_LOG_UART`; `bool dh_log_enabled(uint32_t cat)`; `void dh_log_set(uint32_t cat, bool on)`; `uint32_t dh_log_mask(void)`; `int dh_log_cat_from_name(const char *name)` returning the bit or `0` if unknown; `const char *dh_log_cat_name(uint32_t bit)`.

- [ ] **Step 1: Replace the macro block in `src/include/main.h`**

Replace lines 61-75 with:

```c
/* Debug logging - only active when DH_DEBUG is defined */
#ifdef DH_DEBUG
    #include <stdio.h>
    #include <inttypes.h>

    enum dh_log_cat {
        DH_LOG_USB    = 1u << 0, /* mount/unmount, addresses, protocols */
        DH_LOG_DESC   = 1u << 1, /* raw HID report descriptor dumps */
        DH_LOG_PARSE  = 1u << 2, /* parser interpretation, unhandled usages */
        DH_LOG_HIDIN  = 1u << 3, /* raw incoming HID reports */
        DH_LOG_HIDOUT = 1u << 4, /* reports we emit to the host */
        DH_LOG_STATE  = 1u << 5, /* output switching, config mode, hotkeys */
        DH_LOG_UART   = 1u << 6, /* inter-board packets */
    };

    extern int         dh_debug_printf(const char *format, ...);
    extern void        dh_log_init(void);
    extern void        dh_log_drain(void);
    extern bool        dh_log_enabled(uint32_t cat);
    extern void        dh_log_set(uint32_t cat, bool on);
    extern uint32_t    dh_log_mask(void);
    extern int         dh_log_cat_from_name(const char *name);
    extern const char *dh_log_cat_name(uint32_t bit);

    #define DH_LOG(cat, tag, fmt, ...)                                        \
        do {                                                                  \
            if (dh_log_enabled(cat))                                          \
                dh_debug_printf("[%" PRIu64 "] " tag ": " fmt "\n",           \
                                time_us_64() / 1000, ##__VA_ARGS__);          \
        } while (0)

    #define DEBUG_LOG(fmt, ...)    DH_LOG(DH_LOG_STATE,  "LOG",    fmt, ##__VA_ARGS__)
    #define DEBUG_USB(fmt, ...)    DH_LOG(DH_LOG_USB,    "USB",    fmt, ##__VA_ARGS__)
    #define DEBUG_HID(fmt, ...)    DH_LOG(DH_LOG_HIDIN,  "HID",    fmt, ##__VA_ARGS__)
    #define DEBUG_STATE(fmt, ...)  DH_LOG(DH_LOG_STATE,  "STATE",  fmt, ##__VA_ARGS__)
    #define DEBUG_DESC(fmt, ...)   DH_LOG(DH_LOG_DESC,   "DESC",   fmt, ##__VA_ARGS__)
    #define DEBUG_PARSE(fmt, ...)  DH_LOG(DH_LOG_PARSE,  "PARSE",  fmt, ##__VA_ARGS__)
    #define DEBUG_HIDOUT(fmt, ...) DH_LOG(DH_LOG_HIDOUT, "HIDOUT", fmt, ##__VA_ARGS__)
    #define DEBUG_UART(fmt, ...)   DH_LOG(DH_LOG_UART,   "UART",   fmt, ##__VA_ARGS__)
#else
    #define DEBUG_LOG(fmt, ...)
    #define DEBUG_USB(fmt, ...)
    #define DEBUG_HID(fmt, ...)
    #define DEBUG_STATE(fmt, ...)
    #define DEBUG_DESC(fmt, ...)
    #define DEBUG_PARSE(fmt, ...)
    #define DEBUG_HIDOUT(fmt, ...)
    #define DEBUG_UART(fmt, ...)
#endif
```

- [ ] **Step 2: Implement the mask in `src/utils.c`**

Inside the `#ifdef DH_DEBUG` block, after `dh_log_init`, add:

```c
/* Quiet by default: USB and STATE are low-volume and almost always wanted.
   HIDIN in particular is a firehose and is opt-in. */
static uint32_t _log_mask = DH_LOG_USB | DH_LOG_STATE;

static const struct {
    const char *name;
    uint32_t    bit;
} _log_cats[] = {
    {"usb", DH_LOG_USB},     {"desc", DH_LOG_DESC},     {"parse", DH_LOG_PARSE},
    {"hidin", DH_LOG_HIDIN}, {"hidout", DH_LOG_HIDOUT}, {"state", DH_LOG_STATE},
    {"uart", DH_LOG_UART},
};

bool dh_log_enabled(uint32_t cat) {
    return (_log_mask & cat) != 0;
}

void dh_log_set(uint32_t cat, bool on) {
    if (on)
        _log_mask |= cat;
    else
        _log_mask &= ~cat;
}

uint32_t dh_log_mask(void) {
    return _log_mask;
}

int dh_log_cat_from_name(const char *name) {
    if (strcmp(name, "all") == 0) {
        uint32_t all = 0;
        for (size_t i = 0; i < sizeof(_log_cats) / sizeof(_log_cats[0]); i++)
            all |= _log_cats[i].bit;
        return (int)all;
    }
    for (size_t i = 0; i < sizeof(_log_cats) / sizeof(_log_cats[0]); i++) {
        if (strcmp(name, _log_cats[i].name) == 0)
            return (int)_log_cats[i].bit;
    }
    return 0;
}

const char *dh_log_cat_name(uint32_t bit) {
    for (size_t i = 0; i < sizeof(_log_cats) / sizeof(_log_cats[0]); i++) {
        if (_log_cats[i].bit == bit)
            return _log_cats[i].name;
    }
    return "?";
}
```

- [ ] **Step 3: Build**

Run: `./scripts/build-debug.sh`
Expected: build succeeds. Also run `docker-compose -f misc/docker.yml run --rm build_container sh -c "cmake -S . -B build_rel && cmake --build build_rel"` to confirm the release path still compiles with all macros empty.

- [ ] **Step 4: Verify on hardware**

Flash by hotkey as in Task 2 Step 7. Expected: the log is now noticeably quieter — `USB` and `STATE` lines only, no per-report `HID:` spam. This on its own is the A/B test for the race: run the mouse hard with `HIDIN` off and confirm keys no longer drop.

- [ ] **Step 5: Commit**

```bash
git add src/include/main.h src/utils.c
git commit -m "feat: add runtime-selectable debug log categories

Default mask is USB|STATE, so the HID report firehose is now opt-in.
Enables A/B testing identical firmware with logging on and off."
```

---

### Task 4: Command line parser (host-tested)

Pure logic: splits an input line into argv. Tested natively before wiring to USB.

**Files:**
- Create: `src/include/control.h`
- Create: `src/control_parse.c`
- Create: `tests/test_control_parse.c`
- Modify: `tests/Makefile`

**Interfaces:**
- Consumes: nothing.
- Produces: `#define CTRL_MAX_ARGS 4`; `int ctrl_split(char *line, char **argv, int max_argv)` returning argc. Splits in place on runs of spaces and tabs, ignores leading/trailing whitespace, strips a trailing `\r`, and returns at most `max_argv` tokens.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_control_parse.c`:

```c
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "control.h"

static void test_single_token(void) {
    char  line[] = "ping";
    char *argv[CTRL_MAX_ARGS];
    assert(ctrl_split(line, argv, CTRL_MAX_ARGS) == 1);
    assert(strcmp(argv[0], "ping") == 0);
}

static void test_multiple_tokens(void) {
    char  line[] = "log hidin on";
    char *argv[CTRL_MAX_ARGS];
    assert(ctrl_split(line, argv, CTRL_MAX_ARGS) == 3);
    assert(strcmp(argv[0], "log") == 0);
    assert(strcmp(argv[1], "hidin") == 0);
    assert(strcmp(argv[2], "on") == 0);
}

static void test_extra_whitespace_and_cr(void) {
    char  line[] = "  log   hidin\ton \r";
    char *argv[CTRL_MAX_ARGS];
    assert(ctrl_split(line, argv, CTRL_MAX_ARGS) == 3);
    assert(strcmp(argv[0], "log") == 0);
    assert(strcmp(argv[2], "on") == 0);
}

static void test_empty_line(void) {
    char  line[] = "   ";
    char *argv[CTRL_MAX_ARGS];
    assert(ctrl_split(line, argv, CTRL_MAX_ARGS) == 0);
}

static void test_truncates_at_max_argv(void) {
    char  line[] = "a b c d e f";
    char *argv[CTRL_MAX_ARGS];
    assert(ctrl_split(line, argv, CTRL_MAX_ARGS) == CTRL_MAX_ARGS);
    assert(strcmp(argv[0], "a") == 0);
}

int main(void) {
    test_single_token();
    test_multiple_tokens();
    test_extra_whitespace_and_cr();
    test_empty_line();
    test_truncates_at_max_argv();
    printf("control_parse: all tests passed\n");
    return 0;
}
```

Update `tests/Makefile`, changing the `BINARIES` line and adding a rule:

```make
BINARIES = test_log_ring test_control_parse

test_control_parse: test_control_parse.c ../src/control_parse.c
	$(CC) $(CFLAGS) -o $@ $^
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd tests && make test`
Expected: FAIL — `control.h: No such file or directory`.

- [ ] **Step 3: Write the header**

Create `src/include/control.h`:

```c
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
```

- [ ] **Step 4: Write the implementation**

Create `src/control_parse.c`:

```c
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
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd tests && make test`
Expected: PASS — both `log_ring` and `control_parse` suites report success.

- [ ] **Step 6: Commit**

```bash
printf 'tests/test_control_parse\n' >> .gitignore
git add .gitignore src/include/control.h src/control_parse.c tests/Makefile tests/test_control_parse.c
git commit -m "feat: add control channel line parser with host tests"
```

---

### Task 5: Control channel task and core commands

**Files:**
- Create: `src/control.c`
- Modify: `src/include/control.h`
- Modify: `src/include/tasks.h`
- Modify: `src/main.c:25-32`
- Modify: `CMakeLists.txt:53-73`

**Interfaces:**
- Consumes: `ctrl_split`, `CTRL_MAX_ARGS`, `CTRL_MAX_LINE` (Task 4); `dh_log_set`, `dh_log_mask`, `dh_log_cat_from_name`, `dh_log_cat_name` (Task 3).
- Produces: `void control_task(device_t *state)`; `void ctrl_reply(const char *fmt, ...)`.

**Commands implemented here:** `ping`, `help`, `whoami`, `config`, `bootsel`, `reboot`, `log`. The `devices` and `parsed` commands come in Task 7.

- [ ] **Step 1: Extend the header**

Append to `src/include/control.h`:

```c
#ifdef DH_DEBUG
#include "structs.h"

void control_task(device_t *state);
void ctrl_reply(const char *fmt, ...);
#endif
```

- [ ] **Step 2: Write `src/control.c`**

```c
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
```

- [ ] **Step 3: Add to build and register the task**

In `CMakeLists.txt`, add to `COMMON_SOURCES`:

```cmake
  ${SRC_DIR}/control.c
  ${SRC_DIR}/control_parse.c
```

In `src/include/tasks.h`, nothing is needed — `control_task` is declared in `control.h`.

In `src/main.c`, add `#include "control.h"` near the top, and add a task entry to `tasks_core0`:

```c
        [7] = {.exec = &control_task,              .frequency = _HZ(100)},    // | Read and dispatch CDC control commands (core0 owns TinyUSB)
```

Guard both the include and the entry, since `control_task` does not exist in release builds. Wrap the array entry with `#ifdef DH_DEBUG` is not possible inside a designated-initializer list cleanly, so instead define a no-op in release. Add to the bottom of `src/control_parse.c` (which is always compiled):

```c
#ifndef DH_DEBUG
#include "structs.h"
void control_task(device_t *state) { (void)state; }
#endif
```

and declare `control_task` unconditionally in `src/include/control.h` by moving it outside the `#ifdef DH_DEBUG` guard.

- [ ] **Step 4: Build both configurations**

Run: `./scripts/build-debug.sh`
Expected: succeeds.

Run: `docker-compose -f misc/docker.yml run --rm build_container sh -c "cmake -S . -B build_rel && cmake --build build_rel"`
Expected: succeeds, proving release builds are unaffected.

- [ ] **Step 5: Verify on hardware — the key milestone**

Flash by hotkey one last time, then:

```bash
screen /dev/cu.usbmodem* 115200
```

Type each of these and confirm the reply:

| Input | Expected |
|---|---|
| `ping` | `<ok pong>` |
| `help` | `<begin help>` ... `<end help>` |
| `whoami` | `<begin whoami>` with `role=`, `version=`, `build_id=`, `<end whoami>` |
| `log status` | `<begin log>` with seven category lines |
| `log hidin on` | `<ok log hidin on>` then raw report lines start flowing |
| `log hidin off` | `<ok log hidin off>` then they stop |
| `bogus` | `<err unknown command bogus>` |

Then the milestone test — **flashing with no hotkey**:

```bash
# in screen, type:  config
# then quit screen (Ctrl+A, K) and:
ls /Volumes/DESKHOP        # should exist within ~2s (500ms watchdog + enumeration)
cp build/deskhop.uf2 /Volumes/DESKHOP/
```

Expected: the DESKHOP drive mounts without any key being pressed on the DeskHop keyboard, and the firmware flashes and reboots. **This is the moment the loop closes.**

- [ ] **Step 6: Commit**

```bash
git add src/control.c src/control_parse.c src/include/control.h src/main.c CMakeLists.txt
git commit -m "feat: add CDC control channel with config-mode trigger

Reads the CDC OUT endpoint that the descriptor has always advertised but
nothing ever read. The config command mirrors config_enable_hotkey_handler,
so flashing no longer requires pressing a hotkey on the DeskHop keyboard.

Also adds the 1200-baud bootloader trigger as a fallback for a wedged
command parser."
```

---

### Task 6: Build ID injection

**Files:**
- Modify: `CMakeLists.txt:116-120`

**Interfaces:**
- Consumes: nothing.
- Produces: the `DH_BUILD_ID` compile definition, already consumed by `cmd_whoami` in Task 5.

The build runs inside Docker, which has no git binary and no usable `.git`, so the value must be supplied from outside as a CMake cache variable.

- [ ] **Step 1: Accept the build ID in CMake**

In `CMakeLists.txt`, replace the `DH_DEBUG` block at lines 116-120 with:

```cmake
## Support building a debug version
set(DH_BUILD_ID "unknown" CACHE STRING "Build identifier reported by the whoami command")

if (DH_DEBUG)
  add_definitions(-DDH_DEBUG)
  add_definitions(-DDH_BUILD_ID="${DH_BUILD_ID}")
  message(STATUS "DEBUG BUILD ENABLED - CDC serial logging active, build id ${DH_BUILD_ID}")
endif()
```

- [ ] **Step 2: Pass it from the build script**

In `scripts/build-debug.sh`, replace the docker invocation with:

```bash
BUILD_ID="$(git rev-parse --short HEAD)"
if ! git diff-index --quiet HEAD --; then
  BUILD_ID="${BUILD_ID}-dirty"
fi
echo "Build ID: ${BUILD_ID}"

docker-compose -f misc/docker.yml run --rm build_container sh -c "\
  cmake -S . -B build -DDH_DEBUG=ON -DDH_BUILD_ID=${BUILD_ID} && \
  cmake --build build"
```

`scripts/build-debug.sh` is deleted in the tooling plan, but it is the only build entry point that exists right now, so it carries the build ID until `dhctl build` replaces it.

- [ ] **Step 3: Build and verify**

Run: `./scripts/build-debug.sh`
Expected: output includes `Build ID: <sha>` and the CMake status line shows the same value.

- [ ] **Step 4: Verify on hardware**

Flash via the `config` command from Task 5 (no hotkey), reconnect, and run `whoami`.
Expected: `build_id=<sha>` matching `git rev-parse --short HEAD`.

- [ ] **Step 5: Commit**

```bash
git add CMakeLists.txt scripts/build-debug.sh
git commit -m "feat: inject git build id into debug firmware

Computed on the host, since the build container has no git. Lets the
flash sequence verify that the firmware now running is the firmware
that was just built."
```

---

### Task 7: Diagnostic content and the devices/parsed commands

**Files:**
- Modify: `src/usb.c:127-145` (mount callback, add `DESC` dump)
- Modify: `src/usb.c:199-221` (report dump, move to `DEBUG_HID`, remove length cap)
- Modify: `src/hid_parser.c` (add `PARSE` unhandled-usage lines)
- Modify: `src/mouse.c:331` (add `HIDOUT` pairing)
- Modify: `src/control.c` (add `devices` and `parsed` commands)

**Interfaces:**
- Consumes: `DEBUG_DESC`, `DEBUG_PARSE`, `DEBUG_HIDOUT` (Task 3); `ctrl_reply`, `_commands` table (Task 5).
- Produces: no new external interfaces; extends the command table with `devices` and `parsed <addr>`.

- [ ] **Step 1: Dump the raw report descriptor at mount**

In `src/usb.c`, in `tuh_hid_mount_cb`, immediately after the existing `DEBUG_USB(...)` call at line 140, add:

```c
#ifdef DH_DEBUG
    if (dh_log_enabled(DH_LOG_DESC)) {
        DEBUG_DESC("addr=%d instance=%d desc_len=%d", dev_addr, instance, desc_len);
        /* 16 bytes per line keeps each log message well under the 256-byte
           format buffer and makes the dump easy to read and to reassemble. */
        for (uint16_t off = 0; off < desc_len; off += 16) {
            char     hex[16 * 3 + 1];
            int      n   = 0;
            uint16_t end = (off + 16 < desc_len) ? off + 16 : desc_len;

            for (uint16_t i = off; i < end; i++)
                n += sprintf(hex + n, "%02x ", desc_report[i]);

            DEBUG_DESC("%04x: %s", off, hex);
        }
        DEBUG_DESC("addr=%d end", dev_addr);
    }
#endif
```

- [ ] **Step 2: Remove the 16-byte cap on report dumps**

In `src/usb.c`, replace `debug_print_report` (lines 199-212) with:

```c
#ifdef DH_DEBUG
static void debug_print_report(uint8_t dev_addr, uint8_t instance, const uint8_t *report, uint16_t len) {
    if (!dh_log_enabled(DH_LOG_HIDIN))
        return;

    char hex[32 * 3 + 1];
    int  n = 0;
    /* Reports longer than 32 bytes are rare; truncation is marked so a reader
       never mistakes a clipped dump for a short report. */
    uint16_t shown = (len > 32) ? 32 : len;

    for (uint16_t i = 0; i < shown; i++)
        n += sprintf(hex + n, "%02x ", report[i]);

    DEBUG_HID("in addr=%d inst=%d len=%d: %s%s",
              dev_addr, instance, len, hex, (len > shown) ? "(truncated)" : "");
}
#endif
```

Update the call site at line 221 to pass `instance`:

```c
#ifdef DH_DEBUG
    debug_print_report(dev_addr, instance, report, len);
#endif
```

- [ ] **Step 3: Log unhandled usages in the parser**

In `src/hid_parser.c`, find the point where a parsed usage is matched against known usages and discarded when unrecognized. Add, in the branch where no match is found:

```c
    DEBUG_PARSE("unhandled usage_page=0x%04x usage=0x%04x report_id=%d size=%d offset=%d",
                val->usage_page, val->usage, val->report_id, val->size, val->offset);
```

This is the single highest-value diagnostic in the plan: a mouse that does not work usually has a usage the parser silently drops, and today that leaves no trace at all.

- [ ] **Step 4: Log the outgoing report**

In `src/mouse.c`, at line 331 where `DEBUG_HID("Mouse: dx=%d dy=%d buttons=0x%02x", ...)` currently sits, change the macro to `DEBUG_HIDOUT` so the emitted report is separable from the raw incoming one:

```c
    DEBUG_HIDOUT("mouse dx=%d dy=%d wheel=%d pan=%d buttons=0x%02x",
                 mouse_values->move_x, mouse_values->move_y,
                 mouse_values->wheel, mouse_values->pan, mouse_values->buttons);
```

Pairing an `HID: in ...` line with the `HIDOUT: mouse ...` line it produced is what establishes whether a fault is upstream or downstream of DeskHop.

- [ ] **Step 5: Add the devices and parsed commands**

In `src/control.c`, add before the `_commands` table:

```c
static void cmd_devices(device_t *state, int argc, char **argv) {
    ctrl_reply("<begin devices>");
    for (int addr = 0; addr < MAX_DEVICES; addr++) {
        for (int inst = 0; inst < MAX_INTERFACES; inst++) {
            hid_interface_t *iface = &state->iface[addr][inst];

            if (!iface->keyboard.is_found && !iface->mouse.is_found && iface->protocol == 0)
                continue;

            ctrl_reply("addr=%d inst=%d proto=%d kbd=%d mouse=%d nkro=%d report_id=%d",
                       addr + 1, inst, iface->protocol,
                       iface->keyboard.is_found ? 1 : 0,
                       iface->mouse.is_found ? 1 : 0,
                       iface->keyboard.is_nkro ? 1 : 0,
                       iface->uses_report_id ? 1 : 0);
        }
    }
    ctrl_reply("<end devices>");
}

static void dump_report_val(const char *name, const report_val_t *v) {
    ctrl_reply("%s report_id=%d offset=%d size=%d usage_page=0x%04x usage=0x%04x",
               name, v->report_id, v->offset, v->size, v->usage_page, v->usage);
}

static void cmd_parsed(device_t *state, int argc, char **argv) {
    if (argc != 3) {
        ctrl_reply("<err usage: parsed <addr> <instance>>");
        return;
    }

    int addr = atoi(argv[1]);
    int inst = atoi(argv[2]);

    if (addr < 1 || addr > MAX_DEVICES || inst < 0 || inst >= MAX_INTERFACES) {
        ctrl_reply("<err addr 1-%d instance 0-%d>", MAX_DEVICES, MAX_INTERFACES - 1);
        return;
    }

    hid_interface_t *iface = &state->iface[addr - 1][inst];

    ctrl_reply("<begin parsed>");
    ctrl_reply("addr=%d inst=%d proto=%d uses_report_id=%d",
               addr, inst, iface->protocol, iface->uses_report_id ? 1 : 0);

    if (iface->mouse.is_found) {
        ctrl_reply("mouse found report_id=%d", iface->mouse.report_id);
        dump_report_val("mouse.buttons", &iface->mouse.buttons);
        dump_report_val("mouse.move_x", &iface->mouse.move_x);
        dump_report_val("mouse.move_y", &iface->mouse.move_y);
        dump_report_val("mouse.wheel", &iface->mouse.wheel);
        dump_report_val("mouse.pan", &iface->mouse.pan);
    } else {
        ctrl_reply("mouse not found");
    }

    if (iface->keyboard.is_found) {
        ctrl_reply("keyboard found report_id=%d nkro=%d",
                   iface->keyboard.report_id, iface->keyboard.is_nkro ? 1 : 0);
        dump_report_val("kbd.modifier", &iface->keyboard.modifier);
        dump_report_val("kbd.nkro", &iface->keyboard.nkro);
    } else {
        ctrl_reply("keyboard not found");
    }

    ctrl_reply("<end parsed>");
}
```

Add `#include <stdlib.h>` for `atoi` and `#include "hid_parser.h"` to the includes, and add two rows to the `_commands` table:

```c
    {"devices", cmd_devices, "list connected HID interfaces"},
    {"parsed",  cmd_parsed,  "parsed <addr> <instance>: dump parsed descriptor"},
```

- [ ] **Step 6: Build**

Run: `./scripts/build-debug.sh`
Expected: succeeds. Confirm the `--print-memory-usage` output still shows headroom.

- [ ] **Step 7: Verify on hardware**

Flash via `config` (no hotkey). Then:

```bash
screen /dev/cu.usbmodem* 115200
# type:  log desc on
# unplug and replug the mouse
```

Expected: a `DESC:` hex dump of the mouse's report descriptor appears at mount. Then run `devices` and confirm the mouse's address and instance are listed, and `parsed <addr> <instance>` shows non-zero `move_x`/`move_y` offsets and sizes.

- [ ] **Step 8: Commit**

```bash
git add src/usb.c src/hid_parser.c src/mouse.c src/control.c
git commit -m "feat: add descriptor dumps, unhandled-usage logging, and introspection

Captures the full causal chain for device compatibility bugs: raw report
descriptor at mount, the parser's interpretation of it, raw incoming
reports, and the report DeskHop emits in response.

Unhandled usages were previously dropped silently, which is where most
new-mouse bugs actually live."
```

---

## Phase Complete

At the end of this plan the loop is closed on the firmware side: firmware can be flashed and interrogated with no physical interaction, and the cross-core logging race is fixed. The remaining work — a non-interactive `dhctl` CLI that drives all of this without a human at a `screen` prompt — is covered by `docs/superpowers/plans/2026-08-30-dhctl-tooling.md`.
