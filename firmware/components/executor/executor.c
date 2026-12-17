#include "executor.h"

#include <math.h>
#include <string.h>

static void lock(exec_t *ex)
{
    if (ex->io.lock != NULL) {
        ex->io.lock(ex->io.ctx);
    }
}

static void unlock(exec_t *ex)
{
    if (ex->io.unlock != NULL) {
        ex->io.unlock(ex->io.ctx);
    }
}

/* Under the lock. */
static void coils_off_locked(exec_t *ex)
{
    ex->drive = false;
    ex->tail = ex->head;
    for (int nip = 0; nip < MOTION_NIP_COUNT; nip++) {
        ex->io.write_coils(ex->io.ctx, nip, 0);
    }
}

void exec_init(exec_t *ex, const exec_io_t *io, const bool invert[MOTION_NIP_COUNT])
{
    memset(ex, 0, sizeof(*ex));
    ex->io = *io;
    for (int nip = 0; nip < MOTION_NIP_COUNT; nip++) {
        stepper_init(&ex->stepper[nip], invert[nip]);
    }
    lock(ex);
    coils_off_locked(ex);
    unlock(ex);
}

void exec_isr_tick(exec_t *ex)
{
    if (!ex->drive || ex->tail == ex->head) {
        return; /* drive off, or the queue ran dry: hold (the time limit catches a stuck feeder) */
    }
    const int32_t *target = ex->ring[ex->tail % EXEC_RING_LEN];
    for (int nip = 0; nip < MOTION_NIP_COUNT; nip++) {
        if (target[nip] != ex->pos[nip]) {
            const int dir = target[nip] > ex->pos[nip] ? 1 : -1;
            ex->pos[nip] += dir;
            ex->io.write_coils(ex->io.ctx, nip, stepper_step(&ex->stepper[nip], dir));
        }
    }
    ex->tail++;
    ex->done_ticks++;
}

bool exec_drive(exec_t *ex)
{
    lock(ex);
    const bool on = ex->drive;
    unlock(ex);
    return on;
}

void exec_sync(exec_t *ex, proto_device_t *dev, int64_t now_us)
{
    const motion_plan_t *plan = proto_active_plan(dev);
    if (!ex->running || plan == NULL || proto_plan_generation(dev) != ex->gen) {
        return;
    }
    lock(ex);
    const uint32_t done = ex->done_ticks;
    const int32_t pos[MOTION_NIP_COUNT] = {ex->pos[0], ex->pos[1]};
    unlock(ex);

    double t = fmin(done * EXEC_TICK_S, plan->duration_s);
    /* In the last leg each nip moves one way only: standing on both final targets means the last
     * step is made, so the motion is over (and the coils go off now, not at the end of the ramp's
     * last fraction of a step). */
    if (plan->n_legs > 0 && t >= plan->leg[plan->n_legs - 1].t0_s) {
        int32_t final[MOTION_NIP_COUNT];
        motion_plan_targets(plan, plan->duration_s, final);
        if (final[0] == pos[0] && final[1] == pos[1]) {
            t = plan->duration_s;
        }
    }
    proto_motion_progress(dev, t, now_us);
}

/* Queue targets up to EXEC_QUEUE_TICKS ahead, or to the end of the plan. */
static void refill(exec_t *ex, const motion_plan_t *plan)
{
    lock(ex);
    const uint32_t queued = ex->head - ex->tail;
    unlock(ex);
    uint32_t n = queued < EXEC_QUEUE_TICKS ? EXEC_QUEUE_TICKS - queued : 0;
    if (n > ex->end_ticks - ex->fill_ticks) {
        n = ex->end_ticks - ex->fill_ticks;
    }
    if (n == 0) {
        return;
    }
    int32_t batch[EXEC_QUEUE_TICKS][MOTION_NIP_COUNT];
    for (uint32_t i = 0; i < n; i++) {
        const double t = fmin((ex->fill_ticks + i + 1) * EXEC_TICK_S, plan->duration_s);
        motion_plan_targets(plan, t, batch[i]);
    }
    lock(ex);
    for (uint32_t i = 0; i < n; i++) {
        int32_t *slot = ex->ring[ex->head % EXEC_RING_LEN];
        slot[0] = batch[i][0];
        slot[1] = batch[i][1];
        ex->head++;
    }
    unlock(ex);
    ex->fill_ticks += n;
}

void exec_apply(exec_t *ex, const proto_device_t *dev)
{
    const motion_plan_t *plan = proto_active_plan(dev);
    if (plan == NULL || !proto_drive_on(dev)) {
        if (ex->running || ex->drive) {
            lock(ex);
            coils_off_locked(ex);
            unlock(ex);
        }
        ex->running = false;
        return;
    }

    const uint32_t gen = proto_plan_generation(dev);
    const int64_t start = proto_motion_start_us(dev);
    if (!ex->running || start != ex->start_us) {
        /* A new motion: positions count from its start; the coils take up their current phase. */
        lock(ex);
        ex->tail = ex->head;
        ex->done_ticks = 0;
        ex->pos[0] = ex->pos[1] = 0;
        ex->drive = true;
        for (int nip = 0; nip < MOTION_NIP_COUNT; nip++) {
            ex->io.write_coils(ex->io.ctx, nip, stepper_pattern(&ex->stepper[nip]));
        }
        unlock(ex);
        ex->running = true;
        ex->start_us = start;
        ex->gen = gen;
        ex->fill_ticks = 0;
    } else if (gen != ex->gen) {
        /* The plan was cut (a ramped stop): drop the old targets, go on from the steps made. */
        lock(ex);
        ex->tail = ex->head;
        ex->fill_ticks = ex->done_ticks;
        unlock(ex);
        ex->gen = gen;
    }
    ex->end_ticks = (uint32_t)ceil(plan->duration_s / EXEC_TICK_S - 1e-9);
    if (ex->fill_ticks > ex->end_ticks) {
        ex->fill_ticks = ex->end_ticks;
    }
    refill(ex, plan);
}
