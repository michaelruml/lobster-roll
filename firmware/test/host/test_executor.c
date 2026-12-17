/*
 * Host unit tests for components/executor: the protocol core, the step executor and a simulated
 * step timer, wired as main/main.c wires them on the device (a step ISR every EXEC_TICK_US, the
 * motion task every 2 ms, requests handled between them), on a virtual clock.
 *
 * Checked: a move steps each nip exactly to its plan's final targets, at most one half-step per
 * tick and per nip, one way in a forward move and with one reversal in a reverse move (overshoot,
 * forward finish); the coils are energised only in MOVING and STOPPING and go off within 50 ms of
 * the last step (here: within one motion-task period); an e-stop, a disconnect and a fault turn
 * them off in the same call that handles them; a ramped stop never steps backwards; a stuck step
 * timer ends in the time-limit fault; the coil phase carries over from one motion to the next; the
 * unverified device never energises a coil.
 */
#include <math.h>
#include <stdio.h>
#include <string.h>

#include "executor.h"
#include "protocol.h"
#include "unity.h"

#define TASK_PERIOD_US 2000 /* the motion task in main/main.c */
#define KEEPALIVE_US 400000 /* the fake host's keep-alive line during motion */
#define MAX_LINES 64

typedef struct {
    proto_device_t dev;
    exec_t ex;
    int64_t now_us;
    int64_t last_keepalive_us;
    bool isr_stalled;
    int depth; /* the executor's lock, never nested */

    uint8_t coils[MOTION_NIP_COUNT];
    uint8_t last_on[MOTION_NIP_COUNT]; /* the last non-zero pattern written */
    uint8_t first_on[MOTION_NIP_COUNT]; /* the first pattern of the current motion */
    bool energised_outside_motion;
    int64_t last_step_us;
    int64_t coils_off_us;
    int steps_fwd[MOTION_NIP_COUNT], steps_back[MOTION_NIP_COUNT];
    int reversals[MOTION_NIP_COUNT];
    int last_dir[MOTION_NIP_COUNT];
    bool stepped_while_locked_off;

    char out[MAX_LINES][PROTO_LINE_MAX + 1];
    int n_out;
} rig_t;

static rig_t rig;

static void write_line(void *ctx, const char *line, size_t len)
{
    rig_t *r = ctx;
    TEST_ASSERT_TRUE(r->n_out < MAX_LINES);
    memcpy(r->out[r->n_out], line, len - 1);
    r->out[r->n_out][len - 1] = '\0';
    r->n_out++;
}

static void write_coils(void *ctx, int nip, uint8_t pattern)
{
    rig_t *r = ctx;
    TEST_ASSERT_EQUAL_INT_MESSAGE(1, r->depth, "coils written outside the lock");
    const bool was_on = r->coils[0] || r->coils[1];
    r->coils[nip] = pattern;
    const bool on = r->coils[0] || r->coils[1];
    if (pattern != 0) {
        if (!was_on) {
            r->first_on[0] = r->first_on[1] = 0;
        }
        if (r->first_on[nip] == 0) {
            r->first_on[nip] = pattern;
        }
        r->last_on[nip] = pattern;
    }
    if (was_on && !on) {
        r->coils_off_us = r->now_us;
    }
}

static void lock(void *ctx)
{
    rig_t *r = ctx;
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, r->depth, "executor lock nested");
    r->depth++;
}

static void unlock(void *ctx)
{
    rig_t *r = ctx;
    TEST_ASSERT_EQUAL_INT_MESSAGE(1, r->depth, "executor unlock without lock");
    r->depth--;
}

static void check_coils_rule(void)
{
    const proto_state_t s = proto_state(&rig.dev);
    if ((rig.coils[0] || rig.coils[1]) && s != PROTO_STATE_MOVING && s != PROTO_STATE_STOPPING) {
        rig.energised_outside_motion = true;
    }
}

static void boot(bool verified)
{
    memset(&rig, 0, sizeof(rig));
    rig.now_us = 1000000;
    const exec_io_t eio = {.write_coils = write_coils, .lock = lock, .unlock = unlock, .ctx = &rig};
    const bool invert[MOTION_NIP_COUNT] = {false, true};
    exec_init(&rig.ex, &eio, invert);
    const proto_io_t pio = {
        .fw = "0.1.0", .hw = "AIO-A", .serial = "F412FA6B1C30", .pinmap_verified = verified,
        .write_line = write_line, .ctx = &rig,
    };
    rl_config_t cfg;
    rl_config_defaults(&cfg);
    proto_init(&rig.dev, &pio, &cfg, PROTO_BOOT_POR, rig.now_us);
    exec_apply(&rig.ex, &rig.dev);
}

/* What main.c does with every chunk of bytes from the host. */
static void send(const char *line)
{
    char buf[PROTO_LINE_MAX + 2];
    const size_t n = strlen(line);
    memcpy(buf, line, n);
    buf[n] = '\n';
    exec_sync(&rig.ex, &rig.dev, rig.now_us);
    proto_rx(&rig.dev, buf, n + 1, rig.now_us);
    exec_apply(&rig.ex, &rig.dev);
    check_coils_rule();
}

static void step_isr(void)
{
    const int32_t before[MOTION_NIP_COUNT] = {rig.ex.pos[0], rig.ex.pos[1]};
    const bool drive = rig.ex.drive;
    lock(&rig);
    exec_isr_tick(&rig.ex);
    unlock(&rig);
    for (int nip = 0; nip < MOTION_NIP_COUNT; nip++) {
        const int d = rig.ex.pos[nip] - before[nip];
        TEST_ASSERT_TRUE_MESSAGE(d >= -1 && d <= 1, "more than one half-step in one tick");
        if (d == 0) {
            continue;
        }
        if (!drive) {
            rig.stepped_while_locked_off = true;
        }
        rig.last_step_us = rig.now_us;
        if (d > 0) {
            rig.steps_fwd[nip]++;
        } else {
            rig.steps_back[nip]++;
        }
        if (rig.last_dir[nip] != 0 && rig.last_dir[nip] != d) {
            rig.reversals[nip]++;
        }
        rig.last_dir[nip] = d;
    }
}

/* Advance the virtual clock: the step timer every tick, the motion task every TASK_PERIOD_US, the
 * host's keep-alive while a motion runs. */
static void run_ms(double ms)
{
    const int64_t end = rig.now_us + llround(ms * 1000.0);
    while (rig.now_us < end) {
        rig.now_us += EXEC_TICK_US;
        if (!rig.isr_stalled) {
            step_isr();
        }
        if (rig.now_us % TASK_PERIOD_US == 0) {
            if (proto_active_plan(&rig.dev) != NULL && rig.now_us - rig.last_keepalive_us >= KEEPALIVE_US) {
                rig.last_keepalive_us = rig.now_us;
                send("");
            }
            exec_sync(&rig.ex, &rig.dev, rig.now_us);
            proto_tick(&rig.dev, rig.now_us);
            exec_apply(&rig.ex, &rig.dev);
            check_coils_rule();
        }
    }
}

/* Run until the motion has ended, at most max_s. */
static void run_to_idle(double max_s)
{
    const int64_t end = rig.now_us + llround(max_s * 1e6);
    while (proto_active_plan(&rig.dev) != NULL && rig.now_us < end) {
        run_ms(1);
    }
    TEST_ASSERT_NULL_MESSAGE(proto_active_plan(&rig.dev), "the motion did not end");
}

static const char *find_line(const char *needle)
{
    for (int i = 0; i < rig.n_out; i++) {
        if (strstr(rig.out[i], needle) != NULL) {
            return rig.out[i];
        }
    }
    return NULL;
}

static void hello(void)
{
    send("{\"id\":1,\"cmd\":\"hello\",\"proto\":\"1.0\",\"client\":\"test_executor\"}");
    TEST_ASSERT_NOT_NULL(find_line("\"device\":\"Robolobster\""));
}

/* Start a move and return a copy of its plan. */
static motion_plan_t start_move(const char *line)
{
    send(line);
    const motion_plan_t *plan = proto_active_plan(&rig.dev);
    TEST_ASSERT_NOT_NULL_MESSAGE(plan, rig.out[rig.n_out - 1]);
    TEST_ASSERT_TRUE(rig.ex.drive);
    return *plan;
}

static void final_targets(const motion_plan_t *plan, int32_t out[MOTION_NIP_COUNT])
{
    motion_plan_targets(plan, plan->duration_s, out);
}

void setUp(void)
{
    boot(true);
    hello();
}

void tearDown(void) {}

static void test_boot_leaves_every_coil_off(void)
{
    boot(true);
    TEST_ASSERT_EQUAL_UINT8(0, rig.coils[0]);
    TEST_ASSERT_EQUAL_UINT8(0, rig.coils[1]);
    TEST_ASSERT_FALSE(rig.ex.drive);
    run_ms(100);
    TEST_ASSERT_EQUAL_INT(0, rig.steps_fwd[0] + rig.steps_fwd[1] + rig.steps_back[0] + rig.steps_back[1]);
}

static void test_forward_move_steps_to_its_final_targets(void)
{
    const motion_plan_t plan = start_move("{\"id\":2,\"cmd\":\"move\",\"mm\":38.0}");
    const int64_t t0 = rig.now_us;
    run_to_idle(plan.duration_s + 1.0);
    int32_t final[MOTION_NIP_COUNT];
    final_targets(&plan, final);
    TEST_ASSERT_EQUAL_INT32(final[0], rig.ex.pos[0]);
    TEST_ASSERT_EQUAL_INT32(final[1], rig.ex.pos[1]);
    TEST_ASSERT_EQUAL_INT(0, rig.steps_back[0]);
    TEST_ASSERT_EQUAL_INT(0, rig.steps_back[1]);
    TEST_ASSERT_TRUE(final[1] > final[0]); /* the downstream (second) nip leads forward */
    TEST_ASSERT_NOT_NULL(find_line("{\"ev\":\"done\",\"ref\":2,"));
    /* The motion takes its profile time, give or take the motion task's period. */
    const double took_s = (rig.now_us - t0) / 1e6;
    TEST_ASSERT_DOUBLE_WITHIN(0.02, plan.duration_s, took_s);
}

static void test_coils_go_off_within_50_ms_of_the_last_step(void)
{
    const motion_plan_t plan = start_move("{\"id\":2,\"cmd\":\"move\",\"mm\":5.0}");
    run_to_idle(plan.duration_s + 1.0);
    TEST_ASSERT_EQUAL_UINT8(0, rig.coils[0]);
    TEST_ASSERT_EQUAL_UINT8(0, rig.coils[1]);
    TEST_ASSERT_FALSE(rig.ex.drive);
    TEST_ASSERT_TRUE(rig.coils_off_us >= rig.last_step_us);
    TEST_ASSERT_TRUE_MESSAGE(rig.coils_off_us - rig.last_step_us <= SAFETY_COILS_OFF_MS * 1000,
                             "coils on longer than 50 ms after the last step");
    /* In fact within one motion-task period. */
    TEST_ASSERT_TRUE(rig.coils_off_us - rig.last_step_us <= TASK_PERIOD_US);
    TEST_ASSERT_FALSE(rig.energised_outside_motion);
}

static void test_reverse_move_overshoots_and_finishes_forward(void)
{
    const motion_plan_t plan = start_move("{\"id\":2,\"cmd\":\"move\",\"mm\":-20.0}");
    TEST_ASSERT_EQUAL_INT(2, plan.n_legs);
    run_to_idle(plan.duration_s + 1.0);
    int32_t final[MOTION_NIP_COUNT];
    final_targets(&plan, final);
    TEST_ASSERT_EQUAL_INT32(final[0], rig.ex.pos[0]);
    TEST_ASSERT_EQUAL_INT32(final[1], rig.ex.pos[1]);
    for (int nip = 0; nip < MOTION_NIP_COUNT; nip++) {
        TEST_ASSERT_EQUAL_INT_MESSAGE(1, rig.reversals[nip], "one reversal: overshoot, then forward finish");
        TEST_ASSERT_TRUE(rig.steps_fwd[nip] > 0);
    }
    TEST_ASSERT_NOT_NULL(find_line("{\"ev\":\"done\",\"ref\":2,"));
    TEST_ASSERT_FALSE(rig.energised_outside_motion);
}

static void test_estop_turns_the_coils_off_in_the_call_that_handles_it(void)
{
    start_move("{\"id\":2,\"cmd\":\"move\",\"mm\":38.0}");
    run_ms(1000);
    TEST_ASSERT_TRUE(rig.coils[0] || rig.coils[1]);
    const int32_t pos = rig.ex.pos[0];
    TEST_ASSERT_TRUE(pos > 0);
    send("{\"id\":3,\"cmd\":\"estop\"}");
    TEST_ASSERT_EQUAL_UINT8(0, rig.coils[0]);
    TEST_ASSERT_EQUAL_UINT8(0, rig.coils[1]);
    TEST_ASSERT_FALSE(rig.ex.drive);
    TEST_ASSERT_EQUAL_INT64(rig.now_us, rig.coils_off_us); /* no time passed: 0 ms of the 10 ms target */
    TEST_ASSERT_EQUAL(PROTO_STATE_ESTOP, proto_state(&rig.dev));
    TEST_ASSERT_NOT_NULL(find_line("\"reason\":\"estop\""));
    run_ms(500);
    TEST_ASSERT_EQUAL_INT32(pos, rig.ex.pos[0]);
    TEST_ASSERT_FALSE(rig.stepped_while_locked_off);
    TEST_ASSERT_FALSE(rig.energised_outside_motion);
}

static void test_ramped_stop_never_steps_backwards(void)
{
    start_move("{\"id\":2,\"cmd\":\"move\",\"mm\":38.0}");
    run_ms(2000);
    const int32_t at_stop = rig.ex.pos[1];
    send("{\"id\":3,\"cmd\":\"stop\"}");
    TEST_ASSERT_EQUAL(PROTO_STATE_STOPPING, proto_state(&rig.dev));
    TEST_ASSERT_TRUE(rig.ex.drive); /* energised through the ramp */
    run_to_idle(2.0);
    TEST_ASSERT_TRUE(rig.ex.pos[1] > at_stop); /* the ramp went on forward */
    TEST_ASSERT_EQUAL_INT(0, rig.steps_back[0]);
    TEST_ASSERT_EQUAL_INT(0, rig.steps_back[1]);
    TEST_ASSERT_NOT_NULL(find_line("\"reason\":\"stop\""));
    TEST_ASSERT_EQUAL_UINT8(0, rig.coils[0] | rig.coils[1]);
    TEST_ASSERT_TRUE(rig.coils_off_us - rig.last_step_us <= SAFETY_COILS_OFF_MS * 1000);
}

static void test_disconnect_stops_at_once(void)
{
    start_move("{\"id\":2,\"cmd\":\"move\",\"mm\":38.0}");
    run_ms(1000);
    exec_sync(&rig.ex, &rig.dev, rig.now_us);
    proto_disconnect(&rig.dev, rig.now_us);
    exec_apply(&rig.ex, &rig.dev);
    TEST_ASSERT_EQUAL_UINT8(0, rig.coils[0] | rig.coils[1]);
    TEST_ASSERT_FALSE(rig.ex.drive);
    TEST_ASSERT_EQUAL(PROTO_STATE_IDLE, proto_state(&rig.dev));
    TEST_ASSERT_NOT_NULL(find_line("\"reason\":\"disconnect\""));
}

static void test_stuck_step_timer_ends_in_the_time_limit_fault(void)
{
    const motion_plan_t plan = start_move("{\"id\":2,\"cmd\":\"move\",\"mm\":10.0}");
    run_ms(500);
    rig.isr_stalled = true;
    const int32_t pos = rig.ex.pos[0];
    run_ms((plan.duration_s * SAFETY_TIME_LIMIT_FACTOR) * 1000.0 + SAFETY_TIME_LIMIT_EXTRA_MS + 100);
    TEST_ASSERT_EQUAL(PROTO_STATE_FAULT, proto_state(&rig.dev));
    TEST_ASSERT_NOT_NULL(find_line("\"reason\":\"timeout\""));
    TEST_ASSERT_EQUAL_UINT8(0, rig.coils[0] | rig.coils[1]);
    TEST_ASSERT_EQUAL_INT32(pos, rig.ex.pos[0]);
    TEST_ASSERT_FALSE(rig.energised_outside_motion);
}

static void test_coil_phase_carries_over_to_the_next_motion(void)
{
    const motion_plan_t plan = start_move("{\"id\":2,\"cmd\":\"move\",\"mm\":3.0}");
    run_to_idle(plan.duration_s + 1.0);
    const uint8_t last[MOTION_NIP_COUNT] = {rig.last_on[0], rig.last_on[1]};
    start_move("{\"id\":3,\"cmd\":\"move\",\"mm\":3.0}");
    TEST_ASSERT_EQUAL_UINT8(last[0], rig.first_on[0]);
    TEST_ASSERT_EQUAL_UINT8(last[1], rig.first_on[1]);
    run_to_idle(plan.duration_s + 1.0);
}

static void test_tension_turns_only_the_downstream_nip(void)
{
    send("{\"id\":2,\"cmd\":\"tension\",\"mm\":1.0}");
    const motion_plan_t *plan = proto_active_plan(&rig.dev);
    TEST_ASSERT_NOT_NULL(plan);
    const motion_plan_t copy = *plan;
    run_to_idle(copy.duration_s + 1.0);
    int32_t final[MOTION_NIP_COUNT];
    final_targets(&copy, final);
    TEST_ASSERT_EQUAL_INT32(0, rig.ex.pos[MOTION_NIP_FIRST]);
    TEST_ASSERT_EQUAL_INT32(final[MOTION_NIP_SECOND], rig.ex.pos[MOTION_NIP_SECOND]);
    TEST_ASSERT_TRUE(rig.ex.pos[MOTION_NIP_SECOND] > 0);
    TEST_ASSERT_EQUAL_UINT8(0, rig.coils[0] | rig.coils[1]);
}

static void test_unverified_device_never_energises_a_coil(void)
{
    boot(false);
    hello();
    send("{\"id\":2,\"cmd\":\"move\",\"mm\":38.0}");
    TEST_ASSERT_NOT_NULL(find_line("\"err\":\"NOT_CONFIGURED\""));
    send("{\"id\":3,\"cmd\":\"tension\"}");
    send("{\"id\":4,\"cmd\":\"advance\",\"frames\":1}");
    run_ms(500);
    TEST_ASSERT_FALSE(rig.ex.drive);
    TEST_ASSERT_EQUAL_UINT8(0, rig.last_on[0] | rig.last_on[1]);
    TEST_ASSERT_EQUAL_INT(0, rig.steps_fwd[0] + rig.steps_fwd[1] + rig.steps_back[0] + rig.steps_back[1]);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_boot_leaves_every_coil_off);
    RUN_TEST(test_forward_move_steps_to_its_final_targets);
    RUN_TEST(test_coils_go_off_within_50_ms_of_the_last_step);
    RUN_TEST(test_reverse_move_overshoots_and_finishes_forward);
    RUN_TEST(test_estop_turns_the_coils_off_in_the_call_that_handles_it);
    RUN_TEST(test_ramped_stop_never_steps_backwards);
    RUN_TEST(test_disconnect_stops_at_once);
    RUN_TEST(test_stuck_step_timer_ends_in_the_time_limit_fault);
    RUN_TEST(test_coil_phase_carries_over_to_the_next_motion);
    RUN_TEST(test_tension_turns_only_the_downstream_nip);
    RUN_TEST(test_unverified_device_never_energises_a_coil);
    return UNITY_END();
}
