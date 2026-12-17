/*
 * Half-step sequencer for one 28BYJ-48 on one ULN2003 channel. Pure C, no ESP-IDF.
 *
 * It only computes coil patterns (bit 0 = IN1 ... bit 3 = IN4); the caller writes them out through
 * rl_hal/. The direction-invert flag is the per-motor constant from main/board_config.h, so +1 always
 * means "move the film forward" whatever the wiring turns out to be.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define STEPPER_HALF_STEPS_PER_CYCLE 8

typedef struct {
    uint8_t phase; /* index into the half-step table, 0..7 */
    bool invert;   /* run the table backwards for forward film travel */
    int32_t steps; /* signed half-steps taken, forward positive */
} stepper_t;

void stepper_init(stepper_t *s, bool invert);

/* Take one half-step, dir +1 (film forward) or -1 (film reverse). Returns the new coil pattern. */
uint8_t stepper_step(stepper_t *s, int dir);

/* The coil pattern for the current phase, e.g. to re-energise after the coils were off. */
uint8_t stepper_pattern(const stepper_t *s);

#ifdef __cplusplus
}
#endif
