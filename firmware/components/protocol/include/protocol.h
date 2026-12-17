/*
 * Robolobster protocol v1.0 (protocol/SPEC.md): NDJSON requests, replies and events, parsed and
 * built with cJSON, and the device's state machine behind them. Pure C, no ESP-IDF: the glue hands
 * it the bytes from the host, the time and the step executor's progress, and it writes whole lines
 * back through a callback.
 *
 * The protocol is film-level only: no message names or addresses a motor or a nip.
 *
 * How the glue drives it (all calls from one task, or under one lock):
 *   - proto_init() at boot: emits `boot` with the reset reason.
 *   - proto_rx() with every chunk of bytes from the host (framing, the 512-byte cap, the requests).
 *   - proto_tick() every few ms: keep-alive and time limit.
 *   - The step executor runs proto_active_plan() from proto_motion_start_us(): at each tick it steps
 *     both nips towards motion_plan_targets() and reports how far into the plan its steps have got
 *     with proto_motion_progress(). The motion ends (done, or the end of a ramped stop) when that
 *     reaches the plan's duration; in the plan's last leg (where each nip moves one way only) the
 *     executor may report the end as soon as both nips stand on their final targets, which turns
 *     the drive off at the last step (SPEC §9). A plan can be cut
 *     short at any call that handles a request or a tick: the executor re-reads it when
 *     proto_plan_generation() changes.
 *   - proto_drive_on() says whether the coils may be energised; when false, all eight lines low.
 *   - proto_disconnect() on a DTR drop or USB suspend: an immediate stop.
 *
 * Simulator parity: the replies, events and numbers follow lobster_roll/sim/robolobster.py, the
 * executable reference; the golden files in protocol/examples/v1.0/ are replayed against this code
 * by test/host/test_golden.c.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "motion.h"
#include "rl_config.h"
#include "safety.h"

#ifdef __cplusplus
extern "C" {
#endif

#define PROTO_VERSION "1.0"
#define PROTO_VERSION_MAJOR 1
#define PROTO_DEVICE_NAME "Robolobster" /* hello.device and the USB product string */
#define PROTO_LINE_MAX 512              /* bytes per line, including the \n (SPEC §1) */
#define PROTO_MAX_ID 2147483647         /* request ids run 1 ... PROTO_MAX_ID (SPEC §2.1) */
#define PROTO_MAX_CLIENT 64             /* characters in hello.client (SPEC §3) */

/* SPEC §10 */
typedef enum {
    PROTO_STATE_IDLE,
    PROTO_STATE_MOVING,
    PROTO_STATE_STOPPING,
    PROTO_STATE_ESTOP,
    PROTO_STATE_FAULT,
} proto_state_t;

/* SPEC §7 */
typedef enum {
    PROTO_ERR_NONE = 0,
    PROTO_ERR_BUSY,
    PROTO_ERR_BAD_ARG,
    PROTO_ERR_LIMIT,
    PROTO_ERR_ESTOP,
    PROTO_ERR_FAULT,
    PROTO_ERR_UNKNOWN_CMD,
    PROTO_ERR_PROTO_VERSION,
    PROTO_ERR_LINE_TOO_LONG,
    PROTO_ERR_TIMEOUT,
    PROTO_ERR_NOT_CONFIGURED,
    PROTO_ERR_HOST_TIMEOUT,
} proto_err_t;

static inline const char *proto_state_name(proto_state_t state)
{
    switch (state) {
    case PROTO_STATE_IDLE: return "IDLE";
    case PROTO_STATE_MOVING: return "MOVING";
    case PROTO_STATE_STOPPING: return "STOPPING";
    case PROTO_STATE_ESTOP: return "ESTOP";
    case PROTO_STATE_FAULT: return "FAULT";
    }
    return "?";
}

static inline const char *proto_err_name(proto_err_t err)
{
    switch (err) {
    case PROTO_ERR_NONE: return NULL;
    case PROTO_ERR_BUSY: return "BUSY";
    case PROTO_ERR_BAD_ARG: return "BAD_ARG";
    case PROTO_ERR_LIMIT: return "LIMIT";
    case PROTO_ERR_ESTOP: return "ESTOP";
    case PROTO_ERR_FAULT: return "FAULT";
    case PROTO_ERR_UNKNOWN_CMD: return "UNKNOWN_CMD";
    case PROTO_ERR_PROTO_VERSION: return "PROTO_VERSION";
    case PROTO_ERR_LINE_TOO_LONG: return "LINE_TOO_LONG";
    case PROTO_ERR_TIMEOUT: return "TIMEOUT";
    case PROTO_ERR_NOT_CONFIGURED: return "NOT_CONFIGURED";
    case PROTO_ERR_HOST_TIMEOUT: return "HOST_TIMEOUT";
    }
    return "?";
}

/* SPEC §6, boot.reason */
typedef enum {
    PROTO_BOOT_POR,
    PROTO_BOOT_WDT,
    PROTO_BOOT_BROWNOUT,
    PROTO_BOOT_SW,
} proto_boot_reason_t;

/* Why a running motion is ending early (SPEC §6, stopped.reason). */
typedef enum {
    PROTO_STOP_NONE,
    PROTO_STOP_STOP,
    PROTO_STOP_ESTOP,
    PROTO_STOP_HOST_TIMEOUT,
    PROTO_STOP_TIMEOUT,
    PROTO_STOP_DISCONNECT,
} proto_stop_reason_t;

/* What the device is and how it talks to the rest of the firmware. */
typedef struct {
    const char *fw;       /* firmware version (SemVer), PROJECT_VER */
    const char *hw;       /* hardware revision, CONFIG_ROBOLOBSTER_HW_REV */
    const char *serial;   /* 12 upper-case hex digits of the eFuse MAC, as the USB serial */
    bool pinmap_verified; /* BOARD_PINMAP_VERIFIED: false reports "unverified", motion refused */
    bool log_events;      /* debug builds: "log" in caps, and `log` events */
    /* One complete line, '\n' included, at most PROTO_LINE_MAX bytes. */
    void (*write_line)(void *ctx, const char *line, size_t len);
    /* A setting changed (config.set): store it (NVS). May be NULL. */
    void (*save_config)(void *ctx, const rl_config_t *cfg);
    void *ctx;
} proto_io_t;

typedef struct {
    proto_io_t io;
    rl_config_t cfg;
    motion_calib_t calib; /* read from cfg.calib */
    motion_t motion;      /* which way each drive train is loaded */
    safety_t safety;
    proto_state_t state;
    proto_err_t fault; /* the FAULT code, or PROTO_ERR_NONE */
    double pos_mm;     /* commanded position at the end of the last motion (SPEC §8) */
    bool zeroed;
    int64_t boot_us;

    /* The running motion (MOVING or STOPPING). */
    bool active;
    int32_t ref;
    motion_plan_t plan;
    int64_t start_us;
    double start_pos_mm;
    double exec_s; /* how far into the plan the executor's steps have got */
    proto_stop_reason_t reason; /* a ramped stop under way: PROTO_STOP_STOP or _HOST_TIMEOUT */
    uint32_t plan_gen;

    /* Framing: the line being received. */
    char line[PROTO_LINE_MAX];
    size_t line_len;
    bool overflow; /* over the cap: discarding up to the next '\n' */
} proto_device_t;

/* Boot: start in IDLE with the stored settings (cfg, from NVS) and emit `boot` with the reason. A
 * calib block the device cannot read falls back to the built-in estimate. */
void proto_init(proto_device_t *dev, const proto_io_t *io, const rl_config_t *cfg, proto_boot_reason_t reason,
                int64_t now_us);

/* Bytes from the host. Complete lines are handled in order; replies and events go to write_line. */
void proto_rx(proto_device_t *dev, const void *data, size_t len, int64_t now_us);

/* Time-driven rules: the time limit and the keep-alive (SPEC §9). Call every few ms. */
void proto_tick(proto_device_t *dev, int64_t now_us);

/* The step executor's progress: its steps have reached t_s seconds into the active plan. The motion
 * ends when t_s reaches the plan's duration. */
void proto_motion_progress(proto_device_t *dev, double t_s, int64_t now_us);

/* DTR dropped or the USB bus suspended: stop at once, `stopped` (disconnect), IDLE (SPEC §9). The
 * partial line in the receive buffer is dropped. */
void proto_disconnect(proto_device_t *dev, int64_t now_us);

/* The plan the executor runs, or NULL when no motion runs. */
const motion_plan_t *proto_active_plan(const proto_device_t *dev);
int64_t proto_motion_start_us(const proto_device_t *dev);
/* Changes whenever a plan starts or is cut short. */
uint32_t proto_plan_generation(const proto_device_t *dev);

/* Whether the coils may be energised: only in MOVING and STOPPING (SPEC §9). */
bool proto_drive_on(const proto_device_t *dev);

proto_state_t proto_state(const proto_device_t *dev);

/* The commanded position now, mid-motion included (status.pos_mm). */
double proto_pos_mm(const proto_device_t *dev);

/* --- Wire helpers (proto_wire.c), public for the tests ------------------------------------- */

/* A number as the device writes it: the shortest text that reads back as the same double, with
 * ".0" on whole numbers (38.0, 21.35, 0.62), like the simulator's JSON. buf ≥ 32 bytes. */
const char *proto_fmt_number(double value, char *buf, size_t size);

/* Whether s[0..len) is valid UTF-8 (no overlong forms, no surrogates). */
bool proto_utf8_valid(const char *s, size_t len);

/* Characters (code points) in a valid UTF-8 string. */
size_t proto_utf8_chars(const char *s);

/* The calib block (SPEC §5.10): opaque to the host, version 2 (protocol/CALIB.md, rl_calib.h), the
 * same format as the simulator's. Fills the motion's calibration and, when `backlash_mm` is not
 * NULL, the block's backlash. False, with the reason, when the block is not one this device can read. */
bool proto_calib_parse(const char *block, motion_calib_t *out, double *backlash_mm, const char **why);

#ifdef __cplusplus
}
#endif
