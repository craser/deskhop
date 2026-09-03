# Design Decisions: Firmware Diagnostics and the `dhctl` Loop

This branch (`debugging-loop`) added a debug-only control channel and log
transport to the firmware, and `dhctl`, the host-side tool that drives it
zero-touch: build, flash, capture logs, all without a BOOTSEL button press
or a hotkey combo once the loop is bootstrapped.

Most of the decisions below look, out of context, like unnecessary
complexity a simpler version of the code could drop. They aren't — each one
closes a real failure mode that was found, in most cases, by actually
triggering it (in a host-side simulation, in ASan/UBSan, or on real
hardware). This document records what the code does, why it does that
instead of the obvious simpler thing, and what breaks if a future change
reverses it. The source ledgers this was synthesised from lived under
`.superpowers/sdd/` and are gitignored scratch, not meant to survive; this
document is what's meant to survive in their place.

## Firmware: the logging transport

### Per-core rings, and why core0 drains both

The firmware runs one loop per RP2040 core. Log producers on either core
call `dh_debug_printf` (`src/utils.c:347`), which formats into a stack
buffer and writes it into a single-producer/single-consumer byte ring
(`log_ring_t`, `src/include/log_ring.h`, `src/log_ring.c`) — one ring per
core, indexed by `get_core_num()`. Only `dh_log_drain` (`src/utils.c:428`),
which runs on core0 as part of `control_task`'s task slot, ever touches the
CDC endpoint; only core0 is allowed to call `tud_*` functions at all. That
constraint is why the design uses two independent lock-free rings rather
than one ring guarded by a lock shared across cores: `log_ring_t`'s
head/tail arithmetic needs no atomics because each field has exactly one
writer (see the field-ownership comments in `log_ring.h`), which matters on
a Cortex-M0+ that has no LDREX/STREX. A shared ring would need real
cross-core synchronization core1's USB-host timing budget can't readily
afford.

The two rings are asymmetric in size: `DH_LOG_RING0_SIZE` is 4096 bytes,
`DH_LOG_RING1_SIZE` is 16384 (`src/utils.c:229-230`). Core1 carries 9 of the
14 `DEBUG_*` call sites — the entire USB host path, including the
descriptor dump — and a single multi-interface device mount can emit
several KB in about a millisecond, faster than a 4 KB ring can absorb
before the next drain pass. Measured on hardware before the ring was
enlarged: one 6-interface keyboard mount dropped 4039 bytes across 3 `LOST`
notices and truncated a 182-byte descriptor dump. If someone "simplifies"
this back to two equal-sized rings, that regression comes back on any
multi-interface device.

If `dh_log_drain` always served ring 0 first and stopped the instant the
CDC TX FIFO filled, sustained core0 output could starve ring1 forever —
silently defeating the entire reason this logging exists, since ring1
carries the host-path diagnostics. That's why which ring is served first
alternates every call (`_drain_turn`, `src/utils.c:247`, flipped once per
call at `utils.c:579`): "do not simplify this back to a fixed 0,1 order" is
in the code comment for a reason — with the CDC TX FIFO at its original 64
bytes, alternation was proven not just theoretically fairer but a *hard*
1-in-2 bound, because the FIFO could only ever take one ring's worth of
bytes per pass.

### Line-aware reads and the bounded lock

`dh_log_drain` doesn't read fixed-size chunks off each ring; it calls
`log_ring_read_line` (`src/log_ring.c:114`, declared in
`src/include/log_ring.h:51`), which returns a complete line if one is
available in the requested window, or a partial chunk only when the
message is longer than the window — every message a ring holds is
newline-terminated and written whole (`log_ring_write` is all-or-nothing),
so a non-newline-terminated chunk can only mean "this message is longer
than the read window," never a mid-message split introduced by the ring
itself.

This exists to solve a real, proven bug. An earlier version drained fixed
64-byte chunks with no line awareness and used a lock (`_drain_locked`,
`src/utils.c:274`) to keep one ring's bytes from interleaving into another
ring's line mid-flight. A reviewer simulation found two ways that broke:
(1) a producer whose message lengths pinned the chunk phase at a nonzero
residue held the lock forever — 5000 drain calls, the other ring never
served, a *worse* starvation than the alternation bug the lock was
protecting against; (2) the `LOST:` note bypassed the lock and spliced into
the middle of an in-progress line, recreating the corruption the lock
existed to prevent. Making the read itself line-aware bounds the lock: it
only engages for a message genuinely longer than one read window, and is
released as soon as that one line finishes — proven by simulation to
resolve within `ceil(256/64)` = 4 passes at the smaller buffer sizes, and
observed as 88% of real captured lines exceeding the old 64-byte chunk
size (average 93.6 bytes), which is why raising the chunk buffer to 256
bytes (matching `dh_debug_printf`'s own 256-byte format cap) turned the
lock from "engages on almost every line" into "engages only when the CDC
FIFO is genuinely short on room right now." If you shrink the chunk buffer
back below the message cap without re-deriving this bound, the lock
degenerates back toward the original near-permanent-engagement case.

The lock also gates when a `LOST:` note is allowed to be written: only when
not mid-line on that ring (`src/utils.c:441-453`), because a note written
while locked to a ring would splice ahead of that ring's own continuation
bytes — landing in the middle of the very message the lock protects.

### Alternation and the bounded lock together: a per-call ceiling, not unbounded draining

`dh_log_drain` drains up to `DH_LOG_DRAIN_MAX_LINES` (16) lines per call
(`src/utils.c:395`), rechecking `tud_cdc_n_write_available(0)` before every
line and stopping the moment a full pass over both rings makes no progress.
This task shares core0 with `usb_device_task`, and the whole loop must
return in bounded time every call or a big mount-time burst could starve
TinyUSB servicing for as long as the burst takes to drain. The line cap is
a backstop; the real ceiling in the burst regime is the 512-byte CDC TX
FIFO itself (`CFG_TUD_CDC_TX_BUFSIZE`), giving roughly 576 bytes and
100-250 microseconds worst case per call — a small fraction of the 500 ms
watchdog period. This two-axis bound (line count, FIFO space) is why the
loop is safe to call unconditionally from a task slot that also has to
keep the USB device stack alive; removing either axis reintroduces a case
where a burst can monopolize core0.

### What is accepted, not fixed: reply drops and out-of-order `LOST:` lines

`ctrl_reply` (`src/control.c:47`) does not check `dh_debug_printf`'s return
value. If the ring is saturated, the reply is silently dropped — but the
drop is atomic (never a partial write), `dh_log_drain` reports it out of
band via a `LOST:` line, and the command's handler has already run by the
time `ctrl_reply` is called, so the *command* still takes effect even when
its acknowledgement doesn't arrive. This is deliberate: a second reply path
outside the ring would reintroduce an ordering problem between replies and
log content. The cost, accepted rather than fixed, is that a host waiting
on `<ok ...>` under a saturated firehose times out with only a `LOST:` line
to explain why.

Separately, the `LOST:` note itself is written straight to the CDC endpoint
rather than through `log_ring_write`, specifically so core0 never becomes a
second producer on core1's single-producer ring (see the comment at
`src/utils.c:493-506` for why that would be a real, not theoretical, race
without LDREX/STREX). One side effect: a `LOST:` note can appear out of
timestamp order relative to the ring content it describes, because it
takes a shortcut path around the ring it's reporting on. This is a known,
accepted cosmetic quirk, not a bug — each individual line stays intact.

## Firmware: the control channel

### Why `config` mirrors the hotkey handler instead of calling `reboot()`

`cmd_config` in `src/control.c:82` does not call a generic reboot function.
It sets the same watchdog scratch-register magic words
(`MAGIC_WORD_1`/`MAGIC_WORD_2`) that `config_enable_hotkey_handler` sets,
and calls `release_all_keys` before requesting the reboot, exactly
mirroring what happens when a human presses the config hotkey. If a key
happened to be held down when the command arrives over serial, skipping
that mirror would carry a stuck key across the reboot. The comment in the
code states this plainly: "mirrors config_enable_hotkey_handler in
handlers.c." Diverging from that mirror — e.g. by centralizing on a generic
reboot helper that doesn't release keys — would reintroduce stuck-key risk
specifically for the serial-triggered path.

### Why the 1200-baud bootloader trigger also requires DTR

`tud_cdc_line_coding_cb` and `tud_cdc_line_state_cb`
(`src/control.c:417-432`) implement the standard RP2040 "1200 bps touch,"
but deliberately do not act on baud rate alone — they require baud == 1200
**and** DTR deasserted. This device owns the user's keyboard and mouse.
Plenty of ordinary, non-hostile host activity opens a serial port at 1200
baud without meaning "reboot into BOOTSEL": Linux ModemManager probing a
freshly-enumerated `ttyACM`, a stray `stty`, an IDE or serial monitor
auto-detecting ports. If baud alone triggered the bootloader, any of that
could drop the board into the ROM bootloader with the user's only keyboard
gone and no way to recover. Requiring the host to also close the port
(dropping DTR) is what `dhctl`'s own fallback trigger in
`scripts/dhctl_lib/flash.py`'s `_enter_config_mode` implements: it opens
the tty at 1200 baud and then explicitly closes it, rather than merely
running `stty ... 1200`, precisely to produce the DTR-drop half of this
gate. Removing this check reopens the "any stray port probe reboots the
KVM" hazard the ledger describes.

### Why over-long input is discarded, not truncated

`control_task` (`src/control.c:360`) accumulates a command line byte by
byte into a fixed `CTRL_MAX_LINE` (64-byte) buffer. When a line exceeds
that buffer, the code sets a `discarding` flag and resets the write
position to 0 (`src/control.c:391-395`) — it does **not** let bytes past
the 64th start filling a fresh, shorter buffer. If it did, an over-long
line would silently turn into whatever command happened to follow the
overflow point: the code comment gives the concrete example of 64 bytes of
garbage followed by `"bootsel\n"` still dispatching `bootsel`. A reviewer
simulation of exactly this input confirmed the board jumps to the ROM
bootloader when the naive truncate-and-continue behavior is used. The
`discarding` flag is held until the next newline, and every byte in that
window — including the newline itself in the reply — is thrown away as a
unit, then `"<err line too long>"` is sent.

The same file resets this input state (`control_reset`,
`src/control.c:353`, called from `tud_umount_cb` in `src/usb.c`) on CDC
disconnect, so a partial line typed by one host session (e.g. `"boot"`
without Enter) cannot be completed by a different session that connects
afterward typing `"sel\n"`. Both protections exist because a board reboot
— which this very control channel triggers on purpose via `config` and
`bootsel` — is the single most common transition dhctl's session reads
across, not a rare edge case.

## Firmware: diagnostics

### Why the descriptor dump is emitted at mount, not retained

The HID report descriptor dump lives in `tuh_hid_mount_cb`
(`src/usb.c:145`, the dump block at `:154-169`), gated on
`dh_log_enabled(DH_LOG_DESC)`, and fires
exactly once, at USB mount time — it is never stored for later replay.
This has an operational consequence documented in `docs/dev-loop.md` and
worth repeating here: a category enabled *after* the device is plugged in
captures nothing, with no error to explain why. `dhctl`'s `capture()`
function (`scripts/dhctl_lib/logcap.py:234`) exists specifically to make
category setup complete, and the stale-buffer drain finish, *before* it
invites a human to touch hardware — see "why capture resets the log mask"
below. If a future maintainer decides to retain and replay the last
descriptor dump on request, that changes what "capture before you plug in"
means for every operator instruction that currently assumes mount-time-only
capture.

### Why the unhandled-usage hook is in `hid_report.c`, not `hid_parser.c`

The single highest-value parse-level diagnostic — a device usage the
firmware's HID parser found no handler for — is emitted from `extract_data`
in `src/hid_report.c:216`, guarded by a `matched` flag set inside the
handler-matching loop (`src/hid_report.c:196-214`) and checked once after
the loop. `hid_parser.c` only feeds data into `extract_data`; it is not
where an element silently fails to match anything in the `usage_map_t`
table. Placing the hook at the actual point of silent discard, rather than
upstream in the parser, is what let this diagnostic find a real,
previously-invisible case on hardware: a keyboard exposing usage page
`0xff60` (the QMK/VIA vendor raw-HID interface) sending 32-byte reports
DeskHop discarded without a trace. Moving this hook up into the parser
would either lose the specific usage/report fields available only at the
match site, or require duplicating the matching logic to know when it
applies.

## Tooling: `dhctl`

### Why board role always comes from `whoami`, never from the tty path

`discover()` (`scripts/dhctl_lib/discover.py:35`) determines which board is
"A" and which is "B" exclusively from each board's own `whoami` reply
(`board.role`, populated in `Board.identify()`,
`scripts/dhctl_lib/board.py:192`) — never from `/dev/cu.usbmodemNNNN` or
any other path-derived signal. A dedicated adversarial test enforces this:
role independence from the tty path is treated as a core invariant of the
whole design, not a nicety, specifically because tty paths are assigned by
macOS at enumeration time and are not stable across replug or reboot. If
role were ever inferred from the path, moving a USB cable to a different
port — an entirely routine action — could make `dhctl` flash the wrong
board's image to the wrong physical unit. On a device that is, itself, the
user's only keyboard/mouse switch, that is a self-inflicted lockout.

### Why the debug build has its own directory (`build_debug/`, not `build/`)

`scripts/dhctl_lib/build.py`'s `build()` configures and builds into
`build_debug/`, entirely separate from the production `build/` directory
used by `docker-compose -f misc/docker.yml run --rm build_container`. This
was forced by an empirical finding: CMake cache variables (`DH_DEBUG`,
`DH_BUILD_ID`, set in `CMakeLists.txt:8` and `:120`) are **sticky** —
running the debug build and then the production build in the same
directory left `DH_DEBUG=ON` and a stale `DH_BUILD_ID` in
`CMakeCache.txt`, so a later "release" configure silently produced a debug
binary reporting a previous debug build's id. That's exactly the failure
mode the build-id verification in `flash_board()` exists to catch, and
sharing one build directory defeats it silently. Note `build_debug/` is
wiped (`shutil.rmtree`) before every debug build for the same reason: a
stale cache surviving even within `build_debug/` reintroduces the same
staleness. If a future change tries to unify the two build directories to
"simplify" the CMake invocation, this staleness comes back.

### Why the flash sequence refuses when a volume is already mounted

`flash_board()` (`scripts/dhctl_lib/flash.py:134`) checks
`_mounted_volumes()` for `/Volumes/DESKHOP` and `/Volumes/RPI-RP2` *before*
triggering config/bootloader mode, and raises `FlashError` if either is
already present (`flash.py:158-166`), rather than proceeding and trusting
whichever volume shows up. Both paths are machine-global — they say
nothing about which physical board they belong to — while `flash_board` is
inherently per-board. Without this check, a stale mount left over from a
previous aborted run (or a second board independently in config mode)
would satisfy the "did a volume appear" wait immediately, and the `.uf2`
would land on **the wrong board** — reflashing and rebooting a board the
caller never named, potentially the one holding the user's keyboard, while
the build-id mismatch this produces gets reported against the *intended*
board, pointing the operator at the wrong cause entirely. This was
verified live: putting board A into config mode (so `/Volumes/DESKHOP` was
genuinely mounted and owned by A) and then calling `flash_board(B)`
produced the refusal instead of writing to A. The design choice is to
refuse and tell the user rather than attempt to disambiguate — a
destructive operation on the wrong board is worse than a loud, recoverable
false refusal. The same reasoning is why the volume selected after the
wait must be one that newly appeared during *this* call
(`any_new_volume()`, `flash.py:179-187`), not merely one that exists.

### Why the build id is computed on the host

`scripts/dhctl_lib/build.py` derives the build id from `git rev-parse` and
`git status` on the host (`git_build_id()`), then passes it into the
Docker build as a CMake define, rather than computing it inside the build
container — stated directly in the module docstring: "the build container
has no git binary." That id is what `whoami` echoes back
(`DH_BUILD_ID`, `src/control.c:72`), and it's the entire mechanism by which
`flash_board()` proves the firmware now running on a board is the firmware
that was just built (`flash.py:250-254`), rather than an old image that
happened to still boot. A related, separately-earned fix: `--skip-build`
does not recompute the id from git at flash time — it reads back
`build_id` recorded alongside the artifact in `build_debug/build_id`
(`read_build_id()`), because if any file changed after the build finished,
a fresh `git_build_id()` call would disagree with what's actually baked
into the `.uf2`, and `flash_board` would falsely accuse a successful flash
of "not taking effect."

### Why capture resets the log mask before every session

`set_categories()` (`scripts/dhctl_lib/logcap.py:105`) unconditionally
sends `"log all off"` before turning on the categories a caller actually
requested — every time, regardless of what a previous capture (or a
previous call to this same function) left enabled. The firmware's log
category mask (`_log_mask`, `src/utils.c:283`) persists across
connections; it is not reset by disconnect. Skipping this reset was
observed to silently contaminate a capture with a previous run's
categories, producing a result that looked like a firmware bug but was
purely a tooling artifact. `capture()` (`logcap.py:234`) also holds
category setup and the pre-recording drain (`_drain()`, `logcap.py:138`)
strictly before it calls `on_ready` and only then starts recording — this
ordering is what lets a caller safely print "go plug something in" without
racing the descriptor dump described above.

### Why there is a tty lock, and what it deliberately does not do

`Board.open()` (`scripts/dhctl_lib/board.py:53`) takes an exclusive,
non-blocking `flock` on the tty's file descriptor
(`fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)`, `board.py:77`).
Two readers on one tty steal each other's bytes from the kernel's serial
buffer, and the resulting corruption is indistinguishable from a firmware
defect — this actually happened during hardware verification of this
branch. The lock is tied to the open file description, not to a file on
disk, so the kernel releases it automatically the instant the process's fd
closes, including on a crash or `kill -9` — there is no stale lockfile for
a human to find and remove, verified live including a `SIGKILL` mid-
capture.

What it deliberately does **not** do: guarantee that a busy tty aborts
nothing except the specific operation that needed it. `discover()`
(`discover.py:35`) treats `BoardBusyError` as informational, not fatal — a
board already locked by another `dhctl` invocation is recorded on the
result's `.busy` list and discovery continues with whatever other boards
are free, so a query aimed at board A doesn't fail just because board B is
mid-capture in another shell. An earlier version of this code aborted all
discovery on any locked tty, which meant running a capture on one board
made every other `dhctl` command — including `doctor` and queries against
the *other* board — fail. `require()` is the layer that turns a *specific
requested* role being busy into a hard failure; `discover()` itself never
does. If this distinction is collapsed back together, natural parallel
workflows (a session running in one shell, a query against the other board
in another) stop working.

## Things that look like bugs but aren't

- **The linker reports FLASH at 100% in every build.** `misc/memory_map.ld`
  defines a `.pad` section (`memory_map.ld:292-298`) that intentionally
  fills the FLASH region from the end of the firmware image up to
  `ADDR_DISK_IMAGE`, so `--print-memory-usage` always shows FLASH at or
  near 100%, including in the pre-branch baseline before any of this work
  existed. This is structural, not a sign of exhausted headroom. The actual
  free space is the size of the `.pad` section itself, visible via
  `grep -A3 '^\.pad' build_debug/deskhop.elf.map` (also documented in
  `docs/dev-loop.md`) — do not use the percentage as a signal.

- **`LOST:` lines can appear out of timestamp order relative to the log
  content they describe.** Explained above under "what is accepted, not
  fixed": the note is written directly to the CDC endpoint, bypassing the
  ring it's reporting drops for, specifically to avoid making core0 a
  second producer on core1's single-producer ring. Each individual log
  line stays intact; only the LOST note's position relative to other lines
  can be surprising.

- **`devices` and `cmd_parsed` read host-stack state written by the other
  core with no lock**, and are documented as deliberately unsynchronized
  (`src/control.c:164-178`, `:234-241`). This is not an oversight the
  reviewer missed — it is called out explicitly in-code both places,
  because every access is read-only and bounds-checked, so the worst case
  is a stale or torn field for a device that is mid-enumeration, not
  corruption or a crash. The mirror-image version of this same pattern —
  `dhctl`'s own `devices` command reading `tuh_vid_pid_get`/`iface[][]`
  from core0 while core1 runs `tuh_task()` — carries the same acceptance:
  documented, not redesigned, because a lock here would cost core1's USB
  host timing budget for a cosmetic worst case (one wrong hex digit in a
  diagnostic listing).

## Known limits and accepted risks

- **`screensaver_task` on `tasks_core1` calls `tud_ready()`**
  (`src/tasks.c:116`), a plain volatile read of TinyUSB device-stack state
  from core1 — a violation of the "only core0 touches `tud_*`" discipline
  this same branch enforces everywhere else it touches. It predates this
  work and was left untouched: it is a read, not a blocking FIFO
  operation, and fixing pre-existing code outside this branch's scope was
  judged not worth the risk of a wider, unplanned change. It remains a
  latent cross-core read race for a future pass to address deliberately.

- **Sustained `hidin` capture can outrun the USB link.** The interrupt IN
  endpoint firmware uses for HID input is a hard 64-byte-per-1ms-frame
  throughput ceiling; enabling `hidin` together with other high-volume
  categories on a busy device is a tuning knob only up to that ceiling, not
  beyond it. Operators are told (in `docs/dev-loop.md`) to enable one
  high-volume category at a time rather than expect the ring/drain
  machinery to absorb everything simultaneously.

- **Coverage gaps left in place on purpose:** `log_ring_init` has no
  runtime assertion that its size argument is a power of two — replaced by
  a compile-time `_Static_assert` at each ring's size definition
  (`src/utils.c:236-239`) instead, since every caller's size is a
  compile-time constant and a runtime check would only catch a mistake a
  compile-time one already catches for free. Host-test coverage for the
  mask/category name-lookup logic in `src/utils.c` was deliberately not
  added, because that file is outside the host test build and extracting a
  translation unit just for this was judged not worth the churn.

- **`build(debug=False)` skips `-DDH_BUILD_ID` but still writes a build id
  file.** A later `--skip-build` release flash could carry an id the
  release artifact never actually had baked in. This is accepted rather
  than fixed because `flash_board`'s own `whoami` check catches it first,
  with a clearer message ("you flashed a release build; the control
  channel is compiled out") than a build-id mismatch would give.

- **`dhctl log --help` does not display `--cat`'s default** in its
  generated help text (no `%(default)s` in the help string) — a cosmetic
  gap, not a functional one; the default (`usb,state`) is documented in
  `docs/dev-loop.md` instead.

- **Nested `<begin ...>` blocks are not supported** by
  `scripts/dhctl_lib/replies.py`'s `ReplyCollector`: an inner `<begin>`
  while an outer one is open silently drops the outer block's
  accumulated lines. This is unreachable with the current firmware, which
  dispatches commands synchronously and never emits more than one block at
  a time, and fixing it would add real ambiguity about which block should
  win with no firmware behavior to test it against. Recorded so it isn't
  mistaken for untested when the day comes that something needs it.
