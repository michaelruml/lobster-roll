/*
 * Wokwi custom chip: one ULN2003 driver board with a 28BYJ-48 unipolar stepper (Robolobster, one
 * per nip). Wokwi has no such part (its stepper is bipolar), so this chip stands in for both.
 *
 * It watches IN1..IN4, decodes the half-step sequence of components/stepper/stepper.c (IN1, IN1+IN2,
 * IN2, IN2+IN3, IN3, IN3+IN4, IN4, IN4+IN1), and counts the half-steps the motor makes: +1 for the
 * next pattern in that table, -1 for the previous one. Everything else is a phase error: a jump of
 * two or more places (the rotor would miss it or jerk), or a pattern that is not in the table
 * (two opposite coils, three or four coils on).
 *
 * The firmware writes the four lines one after another (rl_hal), so a pattern change shows up as a
 * burst of single-line changes a few CPU cycles apart. The chip decodes the lines only once they
 * have been still for `settleUs` (default 5 us; the firmware steps at most every 250 us). Within one
 * half-step only one line changes, so the settle time never hides a step.
 *
 * Coils off (all four lines low) holds the position. When they come back on, the same pattern as
 * before or a neighbour of it is fine (the firmware may re-energise the old phase or step at once);
 * anything else is a phase error. The first pattern after reset sets the phase without a step.
 *
 * Attributes (diagram.json "attrs", all optional):
 *   label      name in the log lines, e.g. "first nip" (default "uln2003")
 *   gearRatio  28BYJ-48 gearbox ratio, default 63.68395 (the real gear train,
 *              32*22*26*31 / (9*11*9*10)); "64" is the rounded value many datasheets give
 *   verbose    1 logs every half-step, 0 (default) only phase errors and a summary at coils off
 *
 * Reporting goes to the chip's debug output (printf: the "Chips Console" in VS Code, the CLI's
 * output under wokwi-cli). At every coils-off it prints
 *   [label] coils off: half-steps=<net> (+<fwd> -<back>) shaft=<deg> deg errors=<n>
 * where shaft is the output shaft angle: net half-steps / (64 half-steps per motor turn x gearRatio)
 * x 360. The sign of "forward" here is the table order (IN1 -> IN4), the same convention as
 * BOARD_*_NIP_DIR_INVERT = 0 in main/board_config.h.
 *
 * Build: wokwi-cli chip compile uln2003-28byj48.chip.c -o uln2003-28byj48.chip.wasm
 * (see firmware/wokwi/README.md). Host unit test: firmware/test/host/test_uln2003_chip.c.
 */
#include <wokwi-api.h>

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

#define HALF_STEPS_PER_CYCLE 8
#define MOTOR_HALF_STEPS_PER_TURN 64 /* 32 full steps per rotor turn, before the gearbox */
#define LABEL_MAX 32

static const uint8_t k_half_step[HALF_STEPS_PER_CYCLE] = {0x1, 0x3, 0x2, 0x6, 0x4, 0xC, 0x8, 0x9};

typedef struct {
    pin_t in[4];
    timer_t settle;
    uint32_t settle_us;
    float gear_ratio;
    bool verbose;
    char label[LABEL_MAX];

    uint8_t pattern; /* last decoded pattern, bit 0 = IN1 */
    int phase;       /* index into k_half_step, -1 until the first pattern */
    int64_t net;     /* signed half-steps, + = table order */
    uint32_t fwd;
    uint32_t back;
    uint32_t errors;
    bool moved_since_off; /* a summary is due at the next coils-off */
} chip_state_t;

static int phase_of(uint8_t pattern)
{
    for (int i = 0; i < HALF_STEPS_PER_CYCLE; i++) {
        if (k_half_step[i] == pattern) {
            return i;
        }
    }
    return -1;
}

static double shaft_deg(const chip_state_t *chip)
{
    return (double)chip->net * 360.0 / ((double)MOTOR_HALF_STEPS_PER_TURN * chip->gear_ratio);
}

static void phase_error(chip_state_t *chip, uint8_t from, uint8_t to)
{
    chip->errors++;
    printf("[%s] PHASE ERROR #%u at %llu us: 0x%X -> 0x%X\n", chip->label, chip->errors,
           (unsigned long long)(get_sim_nanos() / 1000), from, to);
}

static void decode(chip_state_t *chip, uint8_t pattern)
{
    const uint8_t prev = chip->pattern;
    if (pattern == prev) {
        return;
    }
    chip->pattern = pattern;

    if (pattern == 0) {
        if (chip->moved_since_off) {
            printf("[%s] coils off: half-steps=%lld (+%u -%u) shaft=%.3f deg errors=%u\n",
                   chip->label, (long long)chip->net, chip->fwd, chip->back, shaft_deg(chip),
                   chip->errors);
            chip->moved_since_off = false;
        }
        return;
    }

    const int phase = phase_of(pattern);
    if (phase < 0) {
        phase_error(chip, prev, pattern);
        return; /* the rotor's phase stays where it was */
    }
    if (chip->phase < 0) {
        chip->phase = phase; /* first energisation: the rotor snaps to it, no step counted */
        return;
    }

    const int delta = (phase - chip->phase + HALF_STEPS_PER_CYCLE) % HALF_STEPS_PER_CYCLE;
    if (delta == 1) {
        chip->net++;
        chip->fwd++;
    } else if (delta == HALF_STEPS_PER_CYCLE - 1) {
        chip->net--;
        chip->back++;
    } else if (delta != 0) {
        phase_error(chip, prev, pattern);
    }
    chip->phase = phase;
    if (delta != 0) {
        chip->moved_since_off = true;
        if (chip->verbose) {
            printf("[%s] half-step %+d -> 0x%X net=%lld\n", chip->label, delta == 1 ? 1 : -1,
                   pattern, (long long)chip->net);
        }
    }
}

static uint8_t read_pattern(const chip_state_t *chip)
{
    uint8_t pattern = 0;
    for (int i = 0; i < 4; i++) {
        if (pin_read(chip->in[i]) == HIGH) {
            pattern |= (uint8_t)(1U << i);
        }
    }
    return pattern;
}

static void on_settled(void *user_data)
{
    chip_state_t *chip = user_data;
    decode(chip, read_pattern(chip));
}

static void on_pin_change(void *user_data, pin_t pin, uint32_t value)
{
    (void)pin;
    (void)value;
    chip_state_t *chip = user_data;
    timer_start(chip->settle, chip->settle_us, false); /* restarts the settle time */
}

void chip_init(void)
{
    chip_state_t *chip = calloc(1, sizeof(chip_state_t));
    chip->phase = -1;

    static const char *const names[4] = {"IN1", "IN2", "IN3", "IN4"};
    for (int i = 0; i < 4; i++) {
        chip->in[i] = pin_init(names[i], INPUT_PULLDOWN); /* the ULN2003 board's inputs idle low */
    }

    const uint32_t gear = attr_init_float("gearRatio", 63.68395f);
    const uint32_t settle = attr_init("settleUs", 5);
    const uint32_t verbose = attr_init("verbose", 0);
    const string_t label = attr_string_init("label");
    chip->gear_ratio = attr_read_float(gear);
    chip->settle_us = attr_read(settle);
    chip->verbose = attr_read(verbose) != 0;
    if (chip->gear_ratio <= 0.0f) {
        chip->gear_ratio = 63.68395f;
    }
    if (chip->settle_us == 0) {
        chip->settle_us = 1;
    }
    if (label == STRING_NULL || string_get_length(label) == 0) {
        snprintf(chip->label, sizeof chip->label, "uln2003");
    } else {
        string_read(label, chip->label, sizeof chip->label);
        chip->label[LABEL_MAX - 1] = '\0';
    }

    const timer_config_t timer = {.user_data = chip, .callback = on_settled};
    chip->settle = timer_init(&timer);

    const pin_watch_config_t watch = {.user_data = chip, .edge = BOTH, .pin_change = on_pin_change};
    for (int i = 0; i < 4; i++) {
        pin_watch(chip->in[i], &watch);
    }

    printf("[%s] ULN2003 + 28BYJ-48, gear ratio %.5f (%.2f half-steps per shaft turn)\n",
           chip->label, (double)chip->gear_ratio,
           (double)MOTOR_HALF_STEPS_PER_TURN * chip->gear_ratio);
}
