/*
 * Safety rules (protocol/SPEC.md §9). Pure C, no ESP-IDF: the caller passes in the time.
 *
 * - Keep-alive: during motion a host line at least every 500 ms; after 1.5 s of silence a ramped
 *   stop, `stopped` (host_timeout) and `fault HOST_TIMEOUT`.
 * - Move cap (max_move_mm 250, raw 10 mm) and the time limit (profile × 1.5 + 1 s).
 * - Tension cap (max_tension_mm 2).
 * - E-stop latch: only `reset` leaves ESTOP.
 * - Coils off in every state except MOVING and STOPPING, within 50 ms (est.) of the last step.
 * All values est.
 *
 * The protocol state machine (components/protocol) owns a safety_t and asks it: may the drive be
 * energised, has the keep-alive lapsed, has the time limit passed, is a distance over its cap. The
 * motion planner (components/motion) uses the same cap checks, so the caps live in one place.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define SAFETY_KEEPALIVE_INTERVAL_MS 500u  /* what the host must keep to */
#define SAFETY_KEEPALIVE_TIMEOUT_MS 1500u  /* silence that stops a motion */
#define SAFETY_TIME_LIMIT_FACTOR 1.5       /* motion time limit: profile × 1.5 ... */
#define SAFETY_TIME_LIMIT_EXTRA_MS 1000u   /* ... + 1 s */
#define SAFETY_COILS_OFF_MS 50u            /* coils off at most this long after the last step */
#define SAFETY_ESTOP_LATENCY_MS 10u        /* target for handling an e-stop */

/* --- Caps (SPEC §5.2, §5.3, §5.8; rl_config.h holds the values) ------------------------------ */

/* |mm| within max_move_mm, and within the 10 mm raw cap for a raw move. False for NaN. */
bool safety_move_cap_ok(double mm, bool raw);

/* A tension take-up within max_tension_mm. False for NaN. */
bool safety_tension_cap_ok(double mm);

/* --- Keep-alive, time limit, e-stop latch, drive ------------------------------------------- */

typedef enum {
    SAFETY_OK = 0,
    SAFETY_HOST_TIMEOUT, /* no line from the host for 1.5 s during a motion: ramped stop, FAULT */
    SAFETY_TIME_LIMIT,   /* the motion ran past its time limit: immediate stop, FAULT */
} safety_trip_t;

typedef struct {
    int64_t last_rx_us;     /* the last complete line from the host (an empty one counts) */
    bool motion;            /* a motion is running: MOVING or STOPPING */
    bool keepalive_tripped; /* this motion's keep-alive lapse has been reported */
    int64_t limit_us;       /* when the running motion's time limit passes */
    uint32_t limit_ms;      /* that limit, from the start of the motion */
    bool estop;             /* the e-stop latch */
} safety_t;

/* At boot: no motion, no latch, the keep-alive clock starts now. */
void safety_init(safety_t *s, int64_t now_us);

/* A complete line arrived from the host (any line, an empty one too, SPEC §1, §9). */
void safety_rx(safety_t *s, int64_t now_us);

/* A motion's time limit: its profile time × 1.5 + 1 s, in whole ms (SPEC §9). */
uint32_t safety_time_limit_ms(double profile_s);

/* A motion started now, its profile taking profile_s. Arms the keep-alive and the time limit. */
void safety_motion_begin(safety_t *s, int64_t now_us, double profile_s);

/* The motion ended (done, or stopped for any reason). */
void safety_motion_end(safety_t *s);

/* What is due at now_us while a motion runs: the time limit first (an immediate stop), then the
 * keep-alive lapse (a ramped stop, reported once per motion). SAFETY_OK when idle. */
safety_trip_t safety_check(safety_t *s, int64_t now_us);

/* The e-stop latch: set by `estop` from any state, cleared only by `reset` (SPEC §5.6, §5.7). */
void safety_estop(safety_t *s);
void safety_reset(safety_t *s);

/* Coils: energised only while a motion runs (MOVING, STOPPING) and never while the e-stop is
 * latched. Everything else (boot, IDLE, ESTOP, FAULT) is drive off (SPEC §9). The motion ends when
 * the step executor reports its last step, so the drive goes off within SAFETY_COILS_OFF_MS of it. */
bool safety_drive_allowed(const safety_t *s);

#ifdef __cplusplus
}
#endif
