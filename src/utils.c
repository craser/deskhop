/*
 * This file is part of DeskHop (https://github.com/hrvach/deskhop).
 * Copyright (c) 2025 Hrvoje Cavrak
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, version 3.
 *
 * See the file LICENSE for the full license text.
 */

#include "main.h"

/* ================================================== *
 * ==============  Checksum Functions  ============== *
 * ================================================== */

uint8_t calc_checksum(const uint8_t *data, int length) {
    uint8_t checksum = 0;

    for (int i = 0; i < length; i++) {
        checksum ^= data[i];
    }

    return checksum;
}

bool verify_checksum(const uart_packet_t *packet) {
    uint8_t checksum = calc_checksum(packet->data, PACKET_DATA_LENGTH);
    return checksum == packet->checksum;
}

uint32_t crc32_iter(uint32_t crc, const uint8_t byte) {
    return crc32_lookup_table[(byte ^ crc) & 0xff] ^ (crc >> 8);
}

/* TODO - use DMA sniffer's built-in CRC32 */
uint32_t calc_crc32(const uint8_t *s, size_t n) {
    uint32_t crc = 0xffffffff;

    for(size_t i=0; i < n; i++) {
        crc = crc32_iter(crc, s[i]);
    }

    return ~crc;
}

uint32_t calculate_firmware_crc32(void) {
    return calc_crc32(ADDR_FW_RUNNING, STAGING_IMAGE_SIZE - FLASH_SECTOR_SIZE);
}

/* ================================================== *
 * Flash and config functions
 * ================================================== */

void wipe_config(void) {
    uint32_t ints = save_and_disable_interrupts();
    flash_range_erase((uint32_t)ADDR_CONFIG - XIP_BASE, FLASH_SECTOR_SIZE);
    restore_interrupts(ints);
}

void write_flash_page(uint32_t target_addr, uint8_t *buffer) {
    /* Start of sector == first 256-byte page in a 4096 byte block */
    bool is_sector_start = (target_addr & 0xf00) == 0;

    uint32_t ints = save_and_disable_interrupts();
    if (is_sector_start)
        flash_range_erase(target_addr, FLASH_SECTOR_SIZE);

    flash_range_program(target_addr, buffer, FLASH_PAGE_SIZE);
    restore_interrupts(ints);
}

void load_config(device_t *state) {
    const config_t *config   = ADDR_CONFIG;
    config_t *running_config = &state->config;

    /* Load the flash config first, including the checksum */
    memcpy(running_config, config, sizeof(config_t));

    /* Calculate and update checksum, size without checksum */
    uint8_t checksum = calc_crc32((uint8_t *)running_config, sizeof(config_t) - sizeof(uint32_t));

    /* We expect a certain byte to start the config header */
    bool magic_header_fail = (running_config->magic_header != 0xB00B1E5);

    /* We expect the checksum to match */
    bool checksum_fail = (running_config->checksum != checksum);

    /* We expect the config version to match exactly, to avoid erroneous values */
    bool version_fail = (running_config->version != CURRENT_CONFIG_VERSION);

    /* On any condition failing, we fall back to default config */
    if (magic_header_fail || checksum_fail || version_fail)
        memcpy(running_config, &default_config, sizeof(config_t));
}

void save_config(device_t *state) {
    uint8_t *raw_config = (uint8_t *)&state->config;

    /* Calculate and update checksum, size without checksum */
    uint8_t checksum       = calc_crc32(raw_config, sizeof(config_t) - sizeof(uint32_t));
    state->config.checksum = checksum;

    /* Copy the config to buffer and pad the rest with zeros */
    memcpy(state->page_buffer, raw_config, sizeof(config_t));
    memset(state->page_buffer + sizeof(config_t), 0, FLASH_PAGE_SIZE - sizeof(config_t));

    /* Write the new config to flash */
    write_flash_page((uint32_t)ADDR_CONFIG - XIP_BASE, state->page_buffer);
}

void reset_config_timer(device_t *state) {
    /* Once this is reached, we leave the config mode */
    state->config_mode_timer = time_us_64() + CONFIG_MODE_TIMEOUT;
}

void _configure_flash_cs(enum gpio_override gpo, uint pin_index) {
  hw_write_masked(&ioqspi_hw->io[pin_index].ctrl,
                  gpo << IO_QSPI_GPIO_QSPI_SS_CTRL_OEOVER_LSB,
                  IO_QSPI_GPIO_QSPI_SS_CTRL_OEOVER_BITS);
}

bool is_bootsel_pressed(void) {
  const uint CS_PIN_INDEX = 1;
  uint32_t flags = save_and_disable_interrupts();

  /* Set chip select to high impedance */
  _configure_flash_cs(GPIO_OVERRIDE_LOW, CS_PIN_INDEX);
  sleep_us(20);

  /* Button pressed pulls pin DOWN, so invert */
  bool button_pressed = !(sio_hw->gpio_hi_in & (1u << CS_PIN_INDEX));

  /* Restore chip select state */
  _configure_flash_cs(GPIO_OVERRIDE_NORMAL, CS_PIN_INDEX);
  restore_interrupts(flags);

  return button_pressed;
}

void request_byte(device_t *state, uint32_t address) {
    uart_packet_t packet = {
        .data32[0] = address,
        .type = REQUEST_BYTE_MSG,
    };
    state->fw.byte_done = false;

    queue_try_add(&global_state.uart_tx_queue, &packet);
}

void reboot(void) {
    *((volatile uint32_t*)(PPB_BASE + 0x0ED0C)) = 0x5FA0004;
}

bool is_start_of_packet(device_t *state) {
    return (uart_rxbuf[state->dma_ptr] == START1 && uart_rxbuf[NEXT_RING_IDX(state->dma_ptr)] == START2);
}

uint32_t get_ptr_delta(uint32_t current_pointer, device_t *state) {
    uint32_t delta;

    if (current_pointer >= state->dma_ptr)
        delta = current_pointer - state->dma_ptr;
    else
        delta = DMA_RX_BUFFER_SIZE - state->dma_ptr + current_pointer;

    /* Clamp to 12 bits since it can never be bigger */
    delta = delta & 0x3FF;

    return delta;
}

void fetch_packet(device_t *state) {
    uint8_t *dst = (uint8_t *)&state->in_packet;

    for (int i = 0; i < RAW_PACKET_LENGTH; i++) {
        /* Skip the header preamble */
        if (i >= START_LENGTH)
            dst[i - START_LENGTH] = uart_rxbuf[state->dma_ptr];

        state->dma_ptr = NEXT_RING_IDX(state->dma_ptr);
    }
}

/* Validating any input is mandatory. Only packets of these type are allowed
   to be sent to the device over configuration endpoint. */
bool validate_packet(uart_packet_t *packet) {
    const enum packet_type_e ALLOWED_PACKETS[] = {
        FLASH_LED_MSG,
        GET_VAL_MSG,
        GET_ALL_VALS_MSG,
        SET_VAL_MSG,
        WIPE_CONFIG_MSG,
        SAVE_CONFIG_MSG,
        REBOOT_MSG,
        PROXY_PACKET_MSG,
    };
    uint8_t packet_type = packet->type;

    /* Proxied packets are encapsulated in the data field, but same rules apply */
    if (packet->type == PROXY_PACKET_MSG)
        packet_type = packet->data[0];

    for (int i = 0; i < ARRAY_SIZE(ALLOWED_PACKETS); i++) {
        if (ALLOWED_PACKETS[i] == packet_type)
            return true;
    }
    return false;
}


/* ================================================== *
 * Debug functions
 * ================================================== */
#ifdef DH_DEBUG

#include "log_ring.h"
#include "pico/multicore.h"

/* Ring sizes are asymmetric on purpose. Ring 0 is core0's own log (STATE
   lines, command replies) - low volume, no bursts. Ring 1 is core1's -
   the entire USB host callback path, which at device-mount time emits a
   burst of roughly 3-4 KB in about 1 ms (descriptor dumps plus
   unhandled-usage lines for a multi-interface device). A 4096-byte ring
   cannot absorb that burst before the drain catches up, so ring 1 gets
   16384 bytes; ring 0 stays at 4096 since it never sees anything like
   that volume. Adds ~12.5 KB of RAM total. */
#define DH_LOG_RING0_SIZE 4096
#define DH_LOG_RING1_SIZE 16384

/* log_ring_write/read/read_line all mask indices with (size - 1), which
   only behaves correctly when size is a nonzero power of two. This is
   free at compile time and replaces a runtime assert we decided not to
   add. */
_Static_assert(DH_LOG_RING0_SIZE > 0 && (DH_LOG_RING0_SIZE & (DH_LOG_RING0_SIZE - 1)) == 0,
               "DH_LOG_RING0_SIZE must be a nonzero power of two");
_Static_assert(DH_LOG_RING1_SIZE > 0 && (DH_LOG_RING1_SIZE & (DH_LOG_RING1_SIZE - 1)) == 0,
               "DH_LOG_RING1_SIZE must be a nonzero power of two");

static uint8_t    _log_storage0[DH_LOG_RING0_SIZE];
static uint8_t    _log_storage1[DH_LOG_RING1_SIZE];
static log_ring_t _log_rings[2];

/* Which ring dh_log_drain() visits first. Alternated every call so that
   sustained output on one ring can never starve the other. */
static uint8_t _drain_turn = 0;

/* Ring index we are mid-line on, or -1 if neither ring is mid-line.
   Every message a ring holds is complete and newline-terminated (see
   log_ring_read_line in log_ring.c: log_ring_write is all-or-nothing, and
   every producer - DH_LOG, ctrl_reply via dh_debug_printf - appends '\n').
   So a chunk NOT ending in '\n' can only mean one thing: the message is
   longer than the chunk buffer passed to log_ring_read_line below. That
   chunk buffer is 256 bytes, matching dh_debug_printf's 256-byte message
   cap, so want = min(space, 256) reads an entire message in one shot
   whenever the 512-byte CDC TX FIFO currently has at least that much room
   free - which, at this FIFO size, is the common case, not the rare one.
   The lock now only engages when the FIFO is genuinely short on room right
   now (several long lines queued back to back, or a slow-polling host),
   not on essentially every message the way it did against the old 64-byte
   FIFO. _drain_locked pins the drain to that ring until it finishes the
   line, so the other ring's bytes can never land inside it - e.g. a
   control-channel "<ok pong>" reply splicing into the middle of a "HID:"
   line. Because log_ring_read_line only ever returns a partial,
   non-newline-terminated chunk for this one reason, the lock is bounded
   by construction: it resolves once enough CDC TX FIFO space has drained
   to fit the rest of the line. dh_log_drain() retries the locked ring
   immediately within the same call (see the over-length branch below), so
   the lock can clear within one invocation if FIFO space frees up via the
   endpoint's IRQ-driven completion during that call; failing that, it
   resolves on a later call, bounded by the CDC drain rate (how fast the
   host polls), not by a fixed pass count. */
static int _drain_locked = -1;

void dh_log_init(void) {
    log_ring_init(&_log_rings[0], _log_storage0, DH_LOG_RING0_SIZE);
    log_ring_init(&_log_rings[1], _log_storage1, DH_LOG_RING1_SIZE);
}

/* Quiet by default: USB and STATE are low-volume and almost always wanted.
   HIDIN in particular is a firehose and is opt-in. */
static volatile uint32_t _log_mask = DH_LOG_USB | DH_LOG_STATE;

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

/* Lets callers (cmd_log's "log status") iterate every known category
   without hardcoding the count, so adding a category to _log_cats can
   never silently leave it out of that listing. */
size_t dh_log_cat_count(void) {
    return sizeof(_log_cats) / sizeof(_log_cats[0]);
}

uint32_t dh_log_cat_bit_at(size_t idx) {
    if (idx >= dh_log_cat_count())
        return 0;
    return _log_cats[idx].bit;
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
    if ((size_t)string_len > sizeof(buffer) - 1) {
        string_len = sizeof(buffer) - 1;

        /* Truncation can cut off whatever the format string would have
           ended with, including its trailing '\n'. log_ring_read_line and
           dh_log_drain's _drain_locked both depend on every message in a
           ring being newline-terminated (see log_ring_read_line's
           contract) to ever unlock again. Force the last byte so a
           clamped message can never violate that invariant - currently
           unreachable (longest call site is ~150 bytes, ctrl_reply is
           capped at 200) but nothing else enforces it. */
        buffer[string_len - 1] = '\n';
    }

    log_ring_write(&_log_rings[get_core_num()], (const uint8_t *)buffer, string_len);

    return string_len;
}

/* Maximum log lines dh_log_drain() will emit in a single invocation. This
   task shares core0 with usb_device_task (see main.c's task table), so the
   drain loop below MUST return control in bounded time every call rather
   than draining a whole burst in one shot - otherwise a big mount-time
   burst (see the size comment on DH_LOG_RING1_SIZE above) could starve
   TinyUSB servicing for however long that burst takes to drain.

   This line count is a backstop, not the binding constraint in the burst
   regime. The real per-call byte ceiling is the 512-byte CDC TX FIFO
   itself - tud_cdc_n_write_available(0) is rechecked before every line
   (see below), so total bytes written in one call cannot exceed however
   much FIFO room existed at the start of the call - plus at most one
   ~64-byte LOST note, so roughly 576 bytes worst case. That is nowhere
   near the 500 ms watchdog. 16 lines only becomes the thing that stops a
   call when lines are short enough that FIFO space would otherwise allow
   well more than 16 of them (e.g. many short STATE lines), which is why
   this cap exists at all rather than relying on FIFO space alone. */
#define DH_LOG_DRAIN_MAX_LINES 16

/* Drains both rings into the CDC endpoint. Runs on core0 only.

   Which ring is served first alternates every call (_drain_turn). Ring 0
   is core0's own log; ring 1 carries 9 of the 14 DEBUG_* call sites (the
   entire USB host path on core1). If ring 0 were always served first and
   the loop bailed out the instant the CDC buffer filled up, sustained
   core0 log output could starve ring 1 forever - exactly the host-path
   diagnostics this logging exists to capture would silently never appear.
   Do not "simplify" this back to a fixed 0,1 order.

   A single call now drains up to DH_LOG_DRAIN_MAX_LINES lines (rather
   than one), so a mount-time burst empties out over a handful of task
   passes instead of trickling out one line per pass. Real DESC/PARSE
   lines measured on hardware average ~94 bytes, so in the burst regime
   the 512-byte CDC TX FIFO - not the 16-line cap - is normally what ends
   a call (see DH_LOG_DRAIN_MAX_LINES's comment above for the actual
   per-call byte ceiling, ~576 bytes). The outer `while` below is what
   makes this possible; it is bounded on two independent axes so it can
   never run long enough to matter to the 500 ms watchdog or to
   usb_device_task, which shares this core:
     - `lines` is capped at DH_LOG_DRAIN_MAX_LINES, and
     - tud_cdc_n_write_available(0) is rechecked before every line, so the
       loop stops the instant the CDC TX FIFO is out of room rather than
       spinning on a full FIFO.
   It also stops the moment a full pass over both rings makes no progress
   (both empty, or the non-locked ring can't be touched) - see `progress`
   below - so it never spins on empty rings either. _drain_turn is still
   flipped exactly once per call, at the very end, exactly as before:
   whether a call drained 1 line or DH_LOG_DRAIN_MAX_LINES, the *next*
   call's starting ring still alternates, which is the property the
   starvation proof in the comment above actually depends on. */
void dh_log_drain(void) {
    if (!tud_cdc_n_connected(0))
        return;

    int lines = 0;

    while (lines < DH_LOG_DRAIN_MAX_LINES && tud_cdc_n_write_available(0) > 0) {
        int first = (_drain_locked >= 0) ? _drain_locked : (_drain_turn & 1);
        bool progress = false;

        for (int n = 0; n < 2; n++) {
            int i = (first + n) & 1;

            /* Mid-line on the other ring: leave it alone until the lock
               clears, rather than interleaving a chunk from this ring into
               the middle of that line. */
            if (_drain_locked >= 0 && i != _drain_locked)
                break;

            /* Only report drops when not mid-line on this ring. A LOST note
               is written straight to the endpoint, ahead of whatever
               log_ring_read_line returns below; emitting it while locked to
               this same ring would splice it in front of that ring's own
               continuation bytes - landing in the middle of the very message
               the lock exists to protect, which is the exact corruption this
               function exists to prevent. */
            if (_drain_locked < 0) {
                /* Peek only - does not mark anything as reported yet. We must
                   know the exact byte count before we know whether the note
                   even fits in the TX FIFO right now (tud_cdc_n_write_available
                   is read below only for our own local check, since we need to
                   know `m` first to decide, not the other way around). */
                uint32_t dropped = log_ring_dropped_pending(&_log_rings[i]);

                if (dropped) {
                    char note[64];
                    int  m = snprintf(note, sizeof(note), "[%" PRIu64 "] LOST: %lu bytes (core%d)\n",
                                      time_us_64() / 1000, (unsigned long)dropped, i);

                    /* snprintf returns the length it *would* have written; clamp it
                       and guard against a negative (encoding error) return before
                       using it as a byte count into a 64-byte stack buffer. */
                    if (m < 0)
                        m = 0;
                    else if (m > (int)sizeof(note) - 1)
                        m = (int)sizeof(note) - 1;

                    /* tud_cdc_n_write (tu_fifo_write_n) truncates to whatever
                       space is left and returns the truncated count - it does
                       NOT tell us it dropped bytes. Writing an unconditionally-
                       large note into a near-full FIFO would both lose part of
                       the "LOST: N bytes" text (destroying the very count we're
                       trying to report) and leave a newline-less fragment in
                       the FIFO that the next real log line would be
                       concatenated onto, corrupting a line-oriented parser's
                       framing. So check available space FIRST and only emit -
                       and only acknowledge the count via log_ring_ack_dropped -
                       when the whole note fits. If it doesn't fit right now,
                       we simply don't ack: log_ring_dropped_pending will return
                       this same count (plus anything newly dropped meanwhile)
                       on a later call, so the loss is reported late rather than
                       erased. */
                    if (m > 0 && (uint32_t)m <= tud_cdc_n_write_available(0)) {
                        tud_cdc_n_write(0, (const uint8_t *)note, (uint32_t)m);

                        /* Written straight to the CDC endpoint, NOT through
                           log_ring_write: core0 already owns the endpoint here,
                           and core0 is not the producer for ring 1 (core1's
                           ring). Routing this through log_ring_write(&_log_rings[i],
                           ...) would make core0 a second producer on core1's
                           ring, breaking the single-producer/single-consumer
                           contract the ring depends on for its lock-free
                           head/tail arithmetic - on Cortex-M0+ (no LDREX/STREX)
                           that is a real, not theoretical, race. Do not
                           "restore" that call. Likewise log_ring_ack_dropped
                           only ever writes `reported`, never `dropped` itself,
                           for the same single-writer-per-field reason - see
                           log_ring_t's field-ownership comment in log_ring.h. */
                        log_ring_ack_dropped(&_log_rings[i], dropped);
                    }
                }
            }

            uint32_t space = tud_cdc_n_write_available(0);

            if (space == 0)
                break;

            uint8_t  chunk[256];
            uint32_t want = (space < sizeof(chunk)) ? space : sizeof(chunk);
            uint32_t got  = log_ring_read_line(&_log_rings[i], chunk, want);

            if (got == 0)
                continue; /* no complete line ready on this ring yet */

            tud_cdc_n_write(0, chunk, got);
            progress = true;
            lines++;

            if (chunk[got - 1] != '\n') {
                /* Over-length message: log_ring_read_line only ever returns a
                   chunk that doesn't end in '\n' when the message is longer
                   than "want" bytes (see log_ring_read_line's contract). With
                   chunk[] now 256 bytes - matching dh_debug_printf's 256-byte
                   message cap - this only fires when the 512-byte CDC TX
                   FIFO does not currently have enough free room to take the
                   *rest* of the message, not merely because the message is
                   longer than 64 bytes. That is now the rare case, not the
                   common one.

                   Stay locked to this ring; do NOT return out of
                   dh_log_drain() here. `break` out of just the inner ring
                   loop instead, so the outer `while` gets another iteration:
                   it recomputes `first` from `_drain_locked` (still set) and
                   retries the same ring immediately. If the CDC endpoint's
                   IRQ-driven completion frees FIFO space between iterations
                   of this same call, the rest of the line can go out in this
                   same invocation instead of waiting for the next 1 ms task
                   pass. The lock guard above (`i != _drain_locked`) still
                   keeps the other ring untouched the whole time, so this
                   cannot splice a line from the other ring into the middle
                   of this one. If space genuinely runs out, the outer
                   while's own `tud_cdc_n_write_available(0) > 0` check (or
                   the `lines` cap) ends the call the same as before - this
                   is still bounded by the CDC drain rate, just no longer
                   forced to wait a full task pass to make progress. */
                _drain_locked = i;
                break;
            }

            _drain_locked = -1;

            /* Cap reached mid-pass: stop touching rings immediately rather
               than letting the second ring in this pass squeeze out one more
               line past the limit. The outer while's `lines < MAX` check
               would catch it on the next pass anyway, but breaking here keeps
               the bound exact rather than "MAX, or MAX+1 if the timing lines
               up a certain way". */
            if (lines >= DH_LOG_DRAIN_MAX_LINES)
                break;
        }

        /* Neither ring produced anything this pass (both empty, or the
           non-locked ring couldn't be touched because we're mid-line on the
           other one): nothing more is available right now, so stop rather
           than spinning the outer while on log_ring_read_line() returning 0
           forever. */
        if (!progress)
            break;
    }

    _drain_turn ^= 1;

    tud_cdc_n_write_flush(0);
}

#else

int dh_debug_printf(const char *format, ...) {
    return 0;
}

#endif
