#include "stepper.h"

/* Half-step sequence for a unipolar 4-phase motor: one coil, then two, then the next one, ... */
static const uint8_t k_half_step[STEPPER_HALF_STEPS_PER_CYCLE] = {
    0x1, /* IN1 */
    0x3, /* IN1 + IN2 */
    0x2, /* IN2 */
    0x6, /* IN2 + IN3 */
    0x4, /* IN3 */
    0xC, /* IN3 + IN4 */
    0x8, /* IN4 */
    0x9, /* IN4 + IN1 */
};

void stepper_init(stepper_t *s, bool invert)
{
    s->phase = 0;
    s->invert = invert;
    s->steps = 0;
}

uint8_t stepper_step(stepper_t *s, int dir)
{
    const int table_dir = s->invert ? -dir : dir;
    s->phase = (uint8_t)((s->phase + (table_dir > 0 ? 1 : STEPPER_HALF_STEPS_PER_CYCLE - 1)) %
                         STEPPER_HALF_STEPS_PER_CYCLE);
    s->steps += dir > 0 ? 1 : -1;
    return k_half_step[s->phase];
}

uint8_t stepper_pattern(const stepper_t *s)
{
    return k_half_step[s->phase];
}
