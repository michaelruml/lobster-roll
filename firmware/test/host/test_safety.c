/*
 * Host unit tests for components/safety: the caps, the time limit, the keep-alive, the e-stop latch
 * and the drive rule (protocol/SPEC.md §9). test_protocol.c checks the same rules end to end.
 */
#include <math.h>

#include "rl_config.h"
#include "safety.h"
#include "unity.h"

static safety_t s;

#define MS 1000LL /* µs */

void setUp(void)
{
    safety_init(&s, 0);
}

void tearDown(void) {}

static void test_move_cap(void)
{
    TEST_ASSERT_TRUE(safety_move_cap_ok(250.0, false));
    TEST_ASSERT_TRUE(safety_move_cap_ok(-250.0, false));
    TEST_ASSERT_FALSE(safety_move_cap_ok(250.001, false));
    TEST_ASSERT_FALSE(safety_move_cap_ok(-260.0, false));
    TEST_ASSERT_FALSE(safety_move_cap_ok(NAN, false));
    TEST_ASSERT_TRUE(safety_move_cap_ok(0.0, false));
}

static void test_raw_cap_is_10_mm_whatever_max_move_mm_says(void)
{
    TEST_ASSERT_TRUE(safety_move_cap_ok(10.0, true));
    TEST_ASSERT_TRUE(safety_move_cap_ok(-10.0, true));
    TEST_ASSERT_FALSE(safety_move_cap_ok(10.001, true));
    TEST_ASSERT_FALSE(safety_move_cap_ok(-12.0, true));
    TEST_ASSERT_FALSE(safety_move_cap_ok(NAN, true));
}

static void test_tension_cap(void)
{
    TEST_ASSERT_TRUE(safety_tension_cap_ok(RL_LIMIT_MAX_TENSION_MM));
    TEST_ASSERT_TRUE(safety_tension_cap_ok(0.1));
    TEST_ASSERT_FALSE(safety_tension_cap_ok(2.0001));
    TEST_ASSERT_FALSE(safety_tension_cap_ok(3.0));
    TEST_ASSERT_FALSE(safety_tension_cap_ok(NAN));
}

static void test_time_limit_is_profile_times_1_5_plus_1_s(void)
{
    /* SPEC §5.2's 38 mm move takes 6633.3 ms: limit 10950 ms (golden reset.ndjson). */
    TEST_ASSERT_EQUAL_UINT32(10950, safety_time_limit_ms(0.6 + 36.2 / 6.0));
    TEST_ASSERT_EQUAL_UINT32(1000, safety_time_limit_ms(0.0));
    TEST_ASSERT_EQUAL_UINT32(16000, safety_time_limit_ms(10.0));
}

static void test_time_limit_trips_at_the_limit_not_before(void)
{
    safety_motion_begin(&s, 0, 10.0);
    for (int64_t t = 0; t < 16000 * MS; t += 400 * MS) {
        safety_rx(&s, t); /* keep the host alive */
        TEST_ASSERT_EQUAL(SAFETY_OK, safety_check(&s, t));
    }
    safety_rx(&s, 16000 * MS - 1);
    TEST_ASSERT_EQUAL(SAFETY_OK, safety_check(&s, 16000 * MS - 1));
    TEST_ASSERT_EQUAL(SAFETY_TIME_LIMIT, safety_check(&s, 16000 * MS));
}

static void test_keepalive_lapses_after_1_5_s_of_silence_during_motion(void)
{
    safety_rx(&s, 100 * MS);
    safety_motion_begin(&s, 100 * MS, 30.0);
    TEST_ASSERT_EQUAL(SAFETY_OK, safety_check(&s, 1599 * MS));
    TEST_ASSERT_EQUAL(SAFETY_HOST_TIMEOUT, safety_check(&s, 1600 * MS));
    /* reported once per motion */
    TEST_ASSERT_EQUAL(SAFETY_OK, safety_check(&s, 1700 * MS));
    TEST_ASSERT_EQUAL(SAFETY_OK, safety_check(&s, 5000 * MS));
}

static void test_any_line_resets_the_keepalive(void)
{
    safety_motion_begin(&s, 0, 30.0);
    for (int64_t t = 0; t <= 20000 * MS; t += 500 * MS) {
        safety_rx(&s, t);
        TEST_ASSERT_EQUAL(SAFETY_OK, safety_check(&s, t + 499 * MS));
    }
}

static void test_idle_needs_no_keepalive(void)
{
    TEST_ASSERT_EQUAL(SAFETY_OK, safety_check(&s, 3600000 * MS));
    safety_motion_begin(&s, 0, 1.0);
    safety_motion_end(&s);
    TEST_ASSERT_EQUAL(SAFETY_OK, safety_check(&s, 10000 * MS));
}

static void test_time_limit_comes_before_the_keepalive(void)
{
    safety_motion_begin(&s, 0, 0.1); /* limit 1150 ms */
    TEST_ASSERT_EQUAL(SAFETY_TIME_LIMIT, safety_check(&s, 2000 * MS));
}

static void test_a_new_motion_rearms_the_keepalive(void)
{
    safety_motion_begin(&s, 0, 30.0);
    TEST_ASSERT_EQUAL(SAFETY_HOST_TIMEOUT, safety_check(&s, 1500 * MS));
    safety_motion_end(&s);
    safety_rx(&s, 2000 * MS);
    safety_motion_begin(&s, 2000 * MS, 30.0);
    TEST_ASSERT_EQUAL(SAFETY_HOST_TIMEOUT, safety_check(&s, 3500 * MS));
}

static void test_drive_only_during_motion(void)
{
    TEST_ASSERT_FALSE(safety_drive_allowed(&s)); /* at boot */
    safety_motion_begin(&s, 0, 1.0);
    TEST_ASSERT_TRUE(safety_drive_allowed(&s));
    safety_motion_end(&s);
    TEST_ASSERT_FALSE(safety_drive_allowed(&s));
}

static void test_estop_latches_until_reset_and_forbids_the_drive(void)
{
    safety_motion_begin(&s, 0, 1.0);
    safety_estop(&s);
    TEST_ASSERT_TRUE(s.estop);
    TEST_ASSERT_FALSE(safety_drive_allowed(&s));
    safety_motion_end(&s);
    safety_estop(&s); /* again: still latched */
    TEST_ASSERT_TRUE(s.estop);
    safety_motion_begin(&s, 0, 1.0); /* the protocol never starts one while latched; if it did ... */
    TEST_ASSERT_FALSE(safety_drive_allowed(&s)); /* ... the coils stay off */
    safety_motion_end(&s);
    safety_reset(&s);
    TEST_ASSERT_FALSE(s.estop);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_move_cap);
    RUN_TEST(test_raw_cap_is_10_mm_whatever_max_move_mm_says);
    RUN_TEST(test_tension_cap);
    RUN_TEST(test_time_limit_is_profile_times_1_5_plus_1_s);
    RUN_TEST(test_time_limit_trips_at_the_limit_not_before);
    RUN_TEST(test_keepalive_lapses_after_1_5_s_of_silence_during_motion);
    RUN_TEST(test_any_line_resets_the_keepalive);
    RUN_TEST(test_idle_needs_no_keepalive);
    RUN_TEST(test_time_limit_comes_before_the_keepalive);
    RUN_TEST(test_a_new_motion_rearms_the_keepalive);
    RUN_TEST(test_drive_only_during_motion);
    RUN_TEST(test_estop_latches_until_reset_and_forbids_the_drive);
    return UNITY_END();
}
