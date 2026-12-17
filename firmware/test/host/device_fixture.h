/*
 * A protocol core (components/protocol) on a virtual clock, with a fake host and a fake step
 * executor around it, for the host tests:
 *
 * - The host: fx_send() writes a line; while `keepalive` is on it also sends an empty line every
 *   250 ms, as a client keeps the device alive during motion (SPEC §9). Empty lines are never
 *   answered, so they do not show in the output.
 * - The executor: at every 1 ms tick it runs the active plan from its start, stepping both nips
 *   towards motion_plan_targets(), and reports its progress. In the plan's last leg it reports the
 *   end as soon as both nips stand on their final targets (protocol.h). `stall_s` stops it at that
 *   plan time, as a stuck step timer would.
 * - The output: every line the device writes, in order; fx_pop() takes the next one.
 * - The drive: the time of the last step and of the last drive on -> off change, for the coils
 *   rule (SPEC §9).
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "protocol.h"

#define FX_MAX_LINES 256
#define FX_TICK_US 1000
#define FX_KEEPALIVE_US 250000

typedef struct {
    proto_device_t dev;
    proto_io_t io;
    rl_config_t nvs; /* what the settings storage holds; config.set writes it, a reboot reads it */
    int saves;       /* save_config calls */
    int64_t now_us;

    bool keepalive;
    int64_t last_host_line_us;
    double stall_s; /* < 0: the executor never stalls */

    /* executor */
    int64_t plan_start_us; /* the plan it is running */
    bool was_active;
    int32_t steps[MOTION_NIP_COUNT];
    int64_t last_step_us;
    bool drive_on;
    int64_t drive_off_us; /* the last drive on -> off change */
    bool drive_on_outside_motion; /* the drive was on in IDLE, ESTOP or FAULT at some tick */

    /* output: lines without their '\n' */
    char out[FX_MAX_LINES][PROTO_LINE_MAX + 1];
    int n_out;
    int head;
    bool skip_logs; /* fx_pop() skips `log` events */
} fixture_t;

/* A booted device with the given settings (NULL: the defaults) and pin map; its `boot` event is the
 * first output line. */
void fx_init(fixture_t *f, const rl_config_t *cfg, bool pinmap_verified);

/* The same, with the identity in io (fw, hw, serial, pinmap_verified, log_events). */
void fx_init_io(fixture_t *f, const rl_config_t *cfg, const proto_io_t *io, proto_boot_reason_t reason);

/* Restart: RAM lost, the settings in nvs kept; emits `boot`. */
void fx_reboot(fixture_t *f, proto_boot_reason_t reason);

/* Send one line (a '\n' is added) or raw bytes. */
void fx_send(fixture_t *f, const char *line);
void fx_send_raw(fixture_t *f, const void *data, size_t len);

/* Move the clock on, in ticks of at most 1 ms, landing exactly on the end. */
void fx_advance_to(fixture_t *f, int64_t t_us);
void fx_advance_ms(fixture_t *f, double ms);

/* Advance until the device writes something, at most max_s. False if nothing came. */
bool fx_wait_output(fixture_t *f, double max_s);

/* Run until the running motion has ended (with the keep-alive on), at most max_s. */
bool fx_run(fixture_t *f, double max_s);

/* The next output line (no '\n'), or NULL. */
const char *fx_pop(fixture_t *f);
int fx_pending(const fixture_t *f);
void fx_clear(fixture_t *f);

/* Send a request and return its reply (the next output line). Fails the test if none. */
const char *fx_request(fixture_t *f, const char *line);

/* The first plan time at which the running motion's net film move reaches x_mm, plus, with
 * `ramped`, the distance a ramp down from that moment adds (where a stop must start to end at x_mm). */
double fx_time_for_net(const fixture_t *f, double x_mm, bool ramped);

/* JSON field helpers on one line (cJSON). */
double fx_num(const char *line, const char *key);
const char *fx_str(const char *line, const char *key); /* static buffer */
bool fx_has(const char *line, const char *key);
bool fx_is_null(const char *line, const char *key);
bool fx_bool(const char *line, const char *key);
