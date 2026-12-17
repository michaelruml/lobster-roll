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
 */
#pragma once

#ifdef __cplusplus
extern "C" {
#endif

#define SAFETY_KEEPALIVE_INTERVAL_MS 500u  /* what the host must keep to */
#define SAFETY_KEEPALIVE_TIMEOUT_MS 1500u  /* silence that stops a motion */
#define SAFETY_TIME_LIMIT_FACTOR 1.5       /* motion time limit: profile × 1.5 ... */
#define SAFETY_TIME_LIMIT_EXTRA_MS 1000u   /* ... + 1 s */
#define SAFETY_COILS_OFF_MS 50u            /* coils off at most this long after the last step */
#define SAFETY_ESTOP_LATENCY_MS 10u        /* target for handling an e-stop */

#ifdef __cplusplus
}
#endif
