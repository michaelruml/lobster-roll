/*
 * Host unit tests for the Wokwi custom chip firmware/wokwi/chips/uln2003-28byj48.chip.c (one
 * ULN2003 + 28BYJ-48), built against a fake Chips API (wokwi_fake/wokwi-api.h, implemented here).
 *
 * The coil patterns come from components/stepper, and each pattern is written one line after the
 * other as rl_hal writes them (IN1 first), so the chip sees the same bursts as in the simulator.
 *
 * Checked: forward and reverse half-steps are counted with their sign; the single-line bursts of a
 * pattern change and of coils-off never count as steps; a jump of two or more places and a pattern
 * outside the table are phase errors; coils off holds the phase, and re-energising the same phase or
 * a neighbour is fine; the gear ratio attribute (63.68395 by default, 64 as an option) gives the
 * shaft angle; the label attribute names the chip.
 */
#include <string.h>

#include "stepper.h"
#include "unity.h"

/* The chip itself, so the test can read its state. */
#include "../../wokwi/chips/uln2003-28byj48.chip.c"

#define MAX_ATTRS 8

/* ---- the fake Chips API ---- */

static uint32_t s_pins[4];
static pin_watch_config_t s_watch;
static timer_config_t s_timer;
static bool s_timer_pending;
static uint32_t s_timer_us;
static uint64_t s_now_ns;

static struct {
    const char *name;
    bool is_float;
    float value;
    bool set;
} s_attrs[MAX_ATTRS];
static int s_attr_count;
static const char *s_label;

pin_t pin_init(const char *name, uint32_t mode)
{
    (void)mode;
    return (pin_t)(name[2] - '1'); /* "IN1".."IN4" -> 0..3 */
}

uint32_t pin_read(pin_t pin)
{
    return s_pins[pin];
}

bool pin_watch(pin_t pin, const pin_watch_config_t *config)
{
    (void)pin;
    s_watch = *config;
    return true;
}

static uint32_t attr_find(const char *name, bool is_float, float default_value)
{
    for (int i = 0; i < s_attr_count; i++) {
        if (strcmp(s_attrs[i].name, name) == 0) {
            s_attrs[i].is_float = is_float;
            if (!s_attrs[i].set) {
                s_attrs[i].value = default_value;
            }
            return (uint32_t)i;
        }
    }
    s_attrs[s_attr_count].name = name;
    s_attrs[s_attr_count].is_float = is_float;
    s_attrs[s_attr_count].value = default_value;
    return (uint32_t)s_attr_count++;
}

uint32_t attr_init(const char *name, uint32_t default_value)
{
    return attr_find(name, false, (float)default_value);
}

uint32_t attr_init_float(const char *name, float default_value)
{
    return attr_find(name, true, default_value);
}

uint32_t attr_read(uint32_t attr_id)
{
    return (uint32_t)s_attrs[attr_id].value;
}

float attr_read_float(uint32_t attr_id)
{
    return s_attrs[attr_id].value;
}

string_t attr_string_init(const char *name)
{
    (void)name;
    return s_label ? 1 : STRING_NULL;
}

uint32_t string_get_length(string_t string)
{
    return string ? (uint32_t)strlen(s_label) : 0;
}

uint32_t string_read(string_t string, char *buf, uint32_t buffer_size)
{
    (void)string;
    snprintf(buf, buffer_size, "%s", s_label);
    return (uint32_t)strlen(buf);
}

timer_t timer_init(const timer_config_t *config)
{
    s_timer = *config;
    return 1;
}

void timer_start(const timer_t timer, uint32_t micros, bool repeat)
{
    (void)timer;
    (void)repeat;
    s_timer_pending = true;
    s_timer_us = micros;
}

uint64_t get_sim_nanos(void)
{
    return s_now_ns;
}

/* ---- helpers ---- */

static void set_attr(const char *name, float value)
{
    s_attrs[s_attr_count].name = name;
    s_attrs[s_attr_count].value = value;
    s_attrs[s_attr_count].set = true;
    s_attr_count++;
}

static chip_state_t *start_chip(void)
{
    chip_init();
    return s_watch.user_data;
}

/* Write a pattern the way rl_hal does, one line after the other, then let the lines settle. */
static void write_pattern(uint8_t pattern)
{
    for (int i = 0; i < 4; i++) {
        const uint32_t level = (pattern >> i) & 1U;
        if (s_pins[i] != level) {
            s_pins[i] = level;
            s_now_ns += 50; /* a few CPU cycles between two gpio_set_level calls */
            s_watch.pin_change(s_watch.user_data, (pin_t)i, level);
        }
    }
    if (s_timer_pending) {
        s_timer_pending = false;
        s_now_ns += (uint64_t)s_timer_us * 1000;
        s_timer.callback(s_timer.user_data);
    }
    s_now_ns += 250000; /* the next step tick */
}

static void run_steps(stepper_t *st, int dir, int n)
{
    for (int i = 0; i < n; i++) {
        write_pattern(stepper_step(st, dir));
    }
}

void setUp(void)
{
    memset(s_pins, 0, sizeof s_pins);
    memset(&s_watch, 0, sizeof s_watch);
    memset(s_attrs, 0, sizeof s_attrs);
    s_attr_count = 0;
    s_timer_pending = false;
    s_now_ns = 0;
    s_label = NULL;
}

void tearDown(void) {}

/* ---- tests ---- */

static void test_counts_forward_and_reverse_half_steps(void)
{
    chip_state_t *chip = start_chip();
    stepper_t st;
    stepper_init(&st, false);

    write_pattern(stepper_pattern(&st)); /* energise: sets the phase, no step */
    TEST_ASSERT_EQUAL_INT64(0, chip->net);
    run_steps(&st, +1, 100);
    TEST_ASSERT_EQUAL_INT64(100, chip->net);
    run_steps(&st, -1, 30);
    TEST_ASSERT_EQUAL_INT64(70, chip->net);
    TEST_ASSERT_EQUAL_UINT32(100, chip->fwd);
    TEST_ASSERT_EQUAL_UINT32(30, chip->back);
    TEST_ASSERT_EQUAL_UINT32(0, chip->errors);
}

static void test_inverted_motor_counts_the_other_way(void)
{
    chip_state_t *chip = start_chip();
    stepper_t st;
    stepper_init(&st, true);

    write_pattern(stepper_pattern(&st));
    run_steps(&st, +1, 17);
    TEST_ASSERT_EQUAL_INT64(-17, chip->net);
    TEST_ASSERT_EQUAL_UINT32(0, chip->errors);
}

static void test_coils_off_and_back_on_hold_the_phase(void)
{
    chip_state_t *chip = start_chip();
    stepper_t st;
    stepper_init(&st, false);

    write_pattern(stepper_pattern(&st));
    run_steps(&st, +1, 9); /* ends on a two-coil pattern: coils-off is a two-line burst */
    TEST_ASSERT_EQUAL_HEX8(0x3, stepper_pattern(&st));
    write_pattern(0);
    TEST_ASSERT_EQUAL_INT64(9, chip->net);
    TEST_ASSERT_FALSE(chip->moved_since_off);

    write_pattern(stepper_pattern(&st)); /* the same phase again */
    TEST_ASSERT_EQUAL_INT64(9, chip->net);
    write_pattern(0);
    run_steps(&st, +1, 1); /* straight to the next phase */
    TEST_ASSERT_EQUAL_INT64(10, chip->net);
    TEST_ASSERT_EQUAL_UINT32(0, chip->errors);
}

static void test_skipped_phase_is_an_error(void)
{
    chip_state_t *chip = start_chip();
    write_pattern(0x1);
    write_pattern(0x2); /* two places on */
    TEST_ASSERT_EQUAL_UINT32(1, chip->errors);
    TEST_ASSERT_EQUAL_INT64(0, chip->net);
    write_pattern(0x0);
    write_pattern(0x8); /* four places from 0x2 after coils off */
    TEST_ASSERT_EQUAL_UINT32(2, chip->errors);
}

static void test_pattern_outside_the_table_is_an_error(void)
{
    chip_state_t *chip = start_chip();
    write_pattern(0x1);
    write_pattern(0x5); /* IN1 + IN3: opposite coils */
    TEST_ASSERT_EQUAL_UINT32(1, chip->errors);
    write_pattern(0xF);
    TEST_ASSERT_EQUAL_UINT32(2, chip->errors);
    write_pattern(0x3); /* back in the table: one step on from 0x1, where the rotor stayed */
    TEST_ASSERT_EQUAL_INT64(1, chip->net);
    TEST_ASSERT_EQUAL_UINT32(2, chip->errors);
}

static void test_without_settling_a_burst_would_look_like_a_step(void)
{
    /* Why the chip waits: 0x3 -> off passes through 0x2, the next phase. */
    chip_state_t *chip = start_chip();
    write_pattern(0x1);
    write_pattern(0x3);
    TEST_ASSERT_EQUAL_INT64(1, chip->net);
    decode(chip, 0x2); /* what an unsettled read in the middle of the burst would see */
    TEST_ASSERT_EQUAL_INT64(2, chip->net);
}

static void test_default_gear_ratio_and_label(void)
{
    chip_state_t *chip = start_chip();
    TEST_ASSERT_EQUAL_FLOAT(63.68395f, chip->gear_ratio);
    TEST_ASSERT_EQUAL_STRING("uln2003", chip->label);
    TEST_ASSERT_EQUAL_UINT32(5, chip->settle_us);
    chip->net = 4076; /* 64 x 63.68395 = 4075.77 half-steps per shaft turn */
    TEST_ASSERT_DOUBLE_WITHIN(0.05, 360.0, shaft_deg(chip));
}

static void test_gear_ratio_64_option(void)
{
    set_attr("gearRatio", 64.0f);
    s_label = "first nip";
    chip_state_t *chip = start_chip();
    TEST_ASSERT_EQUAL_FLOAT(64.0f, chip->gear_ratio);
    TEST_ASSERT_EQUAL_STRING("first nip", chip->label);
    chip->net = -2048;
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, -180.0, shaft_deg(chip));
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_counts_forward_and_reverse_half_steps);
    RUN_TEST(test_inverted_motor_counts_the_other_way);
    RUN_TEST(test_coils_off_and_back_on_hold_the_phase);
    RUN_TEST(test_skipped_phase_is_an_error);
    RUN_TEST(test_pattern_outside_the_table_is_an_error);
    RUN_TEST(test_without_settling_a_burst_would_look_like_a_step);
    RUN_TEST(test_default_gear_ratio_and_label);
    RUN_TEST(test_gear_ratio_64_option);
    return UNITY_END();
}
