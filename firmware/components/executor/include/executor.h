/*
 * The step executor: runs the protocol core's active plan on the two steppers. Pure C, no ESP-IDF,
 * so the host tests drive it with a virtual clock exactly as the firmware does.
 *
 * Two sides, because the planner's maths is double precision and the step interrupt must stay
 * short and free of floating point:
 *
 *   - Task side (exec_sync, exec_apply), called by the motion task and by every task that hands the
 *     protocol core a request, always under the core lock (protocol.h). It turns the plan into a
 *     queue of per-tick half-step targets, about 20 ms ahead, and reports back to the core how far
 *     the steps have got.
 *   - ISR side (exec_isr_tick), called by the high-priority step timer every EXEC_TICK_US. It takes
 *     the next target pair off the queue and steps each nip at most one half-step towards it,
 *     writing the coils through the caller's write_coils (components/rl_hal).
 *
 * The queue and the stepper state are shared between the two sides; io.lock / io.unlock guard every
 * task-side access, and the ISR's caller holds the same lock around exec_isr_tick (on the ESP32-S3 a
 * spinlock critical section, which also masks the timer interrupt on the other core's behalf).
 *
 * Coils (SPEC §9): energised only while proto_drive_on() is true (MOVING, STOPPING). The moment it
 * turns false (the end of a motion, an e-stop, a fault, a disconnect) exec_apply() drops the queue
 * and writes all eight lines low in the same call, so an e-stop de-energises the drive as soon as
 * the core has handled it. A motion ends at its last step: in the plan's last leg exec_sync()
 * reports the end as soon as both nips stand on their final targets.
 *
 * If the step timer stops (a starved or stuck executor), the queue runs dry, the steps stop, the
 * reported progress stops with them and the core's time limit faults the motion (SPEC §9).
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "motion.h"
#include "protocol.h"
#include "stepper.h"

#ifdef __cplusplus
extern "C" {
#endif

/* The step timer period. The fastest nip runs at about 9 mm/s × 102.2 half-steps per mm × (1 +
 * lead), under 1000 half-steps per second (est.), so one step per tick at most leaves a margin of
 * four; the step timing jitter is at most one tick. */
#define EXEC_TICK_US 250u
#define EXEC_TICK_S (EXEC_TICK_US / 1e6)

/* Targets kept queued ahead of the step timer: 20 ms, ten periods of a 2 ms motion task. */
#define EXEC_QUEUE_TICKS 80u
#define EXEC_RING_LEN 128u /* a power of two, > EXEC_QUEUE_TICKS */

typedef struct {
    /* One nip's four driver inputs, bit 0 = IN1 ... bit 3 = IN4 (rl_hal's hal_coils_write). Called
     * from the step ISR and under the lock, so it must be ISR-safe. */
    void (*write_coils)(void *ctx, int nip, uint8_t pattern);
    /* Guard the state shared with exec_isr_tick. May be NULL when nothing runs concurrently. */
    void (*lock)(void *ctx);
    void (*unlock)(void *ctx);
    void *ctx;
} exec_io_t;

typedef struct {
    exec_io_t io;

    /* Shared with the step ISR: only under io.lock. */
    int32_t ring[EXEC_RING_LEN][MOTION_NIP_COUNT]; /* targets, half-steps from the plan's start */
    uint32_t head, tail;                           /* free-running; head - tail targets queued */
    bool drive;                                    /* the coils are energised */
    uint32_t done_ticks;                           /* targets consumed in this motion */
    int32_t pos[MOTION_NIP_COUNT];                 /* half-steps taken since the plan's start */
    stepper_t stepper[MOTION_NIP_COUNT];           /* coil phase, kept across motions */

    /* Task side only. */
    bool running;         /* executing the core's active plan */
    int64_t start_us;     /* that plan's proto_motion_start_us() */
    uint32_t gen;         /* that plan's proto_plan_generation() */
    uint32_t fill_ticks;  /* targets queued so far in this motion: the next is for tick fill_ticks+1 */
    uint32_t end_ticks;   /* ticks to the end of the plan, rounded up */
} exec_t;

/* Coils off, nothing queued. invert[nip] is the coil-direction constant of each motor
 * (BOARD_NIP_DIR_INVERT in main/board_config.h). Writes all eight lines low. */
void exec_init(exec_t *ex, const exec_io_t *io, const bool invert[MOTION_NIP_COUNT]);

/* The step timer's tick. The caller holds io.lock. Integer only. */
void exec_isr_tick(exec_t *ex);

/* Before every protocol call (proto_rx, proto_tick, proto_disconnect): report the steps made so far
 * with proto_motion_progress(), which may end the motion. */
void exec_sync(exec_t *ex, proto_device_t *dev, int64_t now_us);

/* After every protocol call: follow the core. Drive off -> coils off at once; a new plan -> start
 * it; a cut plan (stop, e-stop) -> drop the queued targets and go on from where the steps are; then
 * top the queue up. */
void exec_apply(exec_t *ex, const proto_device_t *dev);

/* Whether the coils are energised (the drive the executor is applying). */
bool exec_drive(exec_t *ex);

#ifdef __cplusplus
}
#endif
