/*
 * Host unit tests for components/protocol: the state machine (SPEC §10), every command and error
 * code (§5, §7) and their order, framing and the 512-byte cap (§1, §2.4), hello and the unverified
 * device (§3), the keep-alive, the time limit, the e-stop latch, the disconnect stop and the coils
 * rule (§9), settings and the calib block (§5.10). The golden files are replayed in test_golden.c.
 *
 * The device runs on the fixture's virtual clock with a fake host and step executor
 * (device_fixture.h). Unless a test says otherwise it has the default settings and the built-in
 * calibration estimate, 102.2 half-steps per mm, so a 38 mm move reports 38.004 (as the simulator).
 */
#include <math.h>
#include <stdio.h>
#include <string.h>

#include "device_fixture.h"
#include "unity.h"

static fixture_t fx;

#define EXACT_CALIB "TFICAICWmACAlpgAAMqaOyChBwBZyfrS" /* 0.01 mm per step (protocol/examples/calib/) */
#define MEASURED_CALIB "TFICAECJlQDgD5cAgE65O+B1CQBNZH6w" /* 0.0098, 0.0099, trim 1.002, 0.62 mm */

void setUp(void)
{
    fx_init(&fx, NULL, true);
    fx_clear(&fx);
}

void tearDown(void) {}

/* A request whose reply must be an error with this code. */
static void expect_err(const char *line, const char *err)
{
    const char *reply = fx_request(&fx, line);
    TEST_ASSERT_FALSE_MESSAGE(fx_bool(reply, "ok"), line);
    TEST_ASSERT_EQUAL_STRING_MESSAGE(err, fx_str(reply, "err"), line);
}

static const char *expect_ok(const char *line)
{
    const char *reply = fx_request(&fx, line);
    TEST_ASSERT_TRUE_MESSAGE(fx_bool(reply, "ok"), reply);
    return reply;
}

static const char *state_now(void)
{
    static char state[16];
    snprintf(state, sizeof(state), "%s", fx_str(fx_request(&fx, "{\"id\":900,\"cmd\":\"status\"}"), "state"));
    return state;
}

static void exact_calibration(void)
{
    rl_config_t cfg;
    rl_config_defaults(&cfg);
    snprintf(cfg.calib, sizeof(cfg.calib), "%s", EXACT_CALIB);
    fx_init(&fx, &cfg, true);
    fx_clear(&fx);
}

/* --- Reaching each state --------------------------------------------------------------------- */

static void to_moving(void)
{
    expect_ok("{\"id\":800,\"cmd\":\"move\",\"mm\":100.0}");
    fx_advance_ms(&fx, 1000);
    TEST_ASSERT_EQUAL(PROTO_STATE_MOVING, proto_state(&fx.dev));
}

static void to_stopping(void)
{
    to_moving();
    expect_ok("{\"id\":801,\"cmd\":\"stop\"}");
    TEST_ASSERT_EQUAL(PROTO_STATE_STOPPING, proto_state(&fx.dev));
}

static void to_estop(void)
{
    expect_ok("{\"id\":802,\"cmd\":\"estop\"}");
    fx_clear(&fx);
}

static void to_fault(void)
{
    expect_ok("{\"id\":803,\"cmd\":\"move\",\"mm\":100.0}");
    fx.keepalive = false;
    fx_advance_ms(&fx, 2500);
    fx.keepalive = true;
    TEST_ASSERT_EQUAL(PROTO_STATE_FAULT, proto_state(&fx.dev));
    fx_clear(&fx);
}

typedef void (*enter_fn)(void);

static void enter_idle(void) {}

static const struct {
    const char *name;
    enter_fn enter;
} k_states[] = {
    {"IDLE", enter_idle}, {"MOVING", to_moving}, {"STOPPING", to_stopping}, {"ESTOP", to_estop}, {"FAULT", to_fault},
};

/* --- Boot and hello -------------------------------------------------------------------------- */

static void test_boot_event_first_then_idle_with_the_drive_off(void)
{
    fx_init(&fx, NULL, true);
    TEST_ASSERT_EQUAL_STRING("{\"ev\":\"boot\",\"reason\":\"por\"}", fx_pop(&fx));
    TEST_ASSERT_NULL(fx_pop(&fx));
    TEST_ASSERT_EQUAL(PROTO_STATE_IDLE, proto_state(&fx.dev));
    TEST_ASSERT_FALSE(proto_drive_on(&fx.dev));
    fx_reboot(&fx, PROTO_BOOT_BROWNOUT);
    TEST_ASSERT_EQUAL_STRING("{\"ev\":\"boot\",\"reason\":\"brownout\"}", fx_pop(&fx));
}

static void test_hello_reply(void)
{
    const char *reply = fx_request(&fx, "{\"id\":1,\"cmd\":\"hello\",\"proto\":\"1.0\",\"client\":\"Lobster Roll 0.1.0\"}");
    TEST_ASSERT_EQUAL_STRING("{\"id\":1,\"ok\":true,\"device\":\"Robolobster\",\"fw\":\"" RL_FW_VERSION "\","
                             "\"proto\":\"1.0\",\"hw\":\"AIO-A\",\"serial\":\"F412FA6B1C30\",\"caps\":[\"status\","
                             "\"move\",\"raw\",\"advance\",\"stop\",\"estop\",\"reset\",\"tension\",\"zero\","
                             "\"config\",\"ping\"],\"calibrated\":false,\"limits\":{\"max_move_mm\":250,"
                             "\"max_speed_mm_s\":9,\"max_tension_mm\":2,\"pitch_mm\":[10,120]}}",
                             reply);
}

static void test_hello_versions(void)
{
    TEST_ASSERT_EQUAL_STRING("{\"id\":2,\"ok\":false,\"err\":\"PROTO_VERSION\",\"msg\":\"device speaks 1.0\",\"proto\":\"1.0\"}",
                             fx_request(&fx, "{\"id\":2,\"cmd\":\"hello\",\"proto\":\"2.0\",\"client\":\"x\"}"));
    expect_ok("{\"id\":3,\"cmd\":\"hello\",\"proto\":\"1.7\",\"client\":\"x\"}"); /* minor: additive */
    expect_err("{\"id\":4,\"cmd\":\"hello\",\"proto\":\"0.9\",\"client\":\"x\"}", "PROTO_VERSION");
    const char *bad[] = {
        "{\"id\":5,\"cmd\":\"hello\",\"proto\":\"1\",\"client\":\"x\"}",
        "{\"id\":5,\"cmd\":\"hello\",\"proto\":\"1.0.0\",\"client\":\"x\"}",
        "{\"id\":5,\"cmd\":\"hello\",\"proto\":\"01.0\",\"client\":\"x\"}",
        "{\"id\":5,\"cmd\":\"hello\",\"proto\":1.0,\"client\":\"x\"}",
        "{\"id\":5,\"cmd\":\"hello\",\"client\":\"x\"}",
        "{\"id\":5,\"cmd\":\"hello\",\"proto\":\"1.0\"}",
    };
    for (size_t i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
        expect_err(bad[i], "BAD_ARG");
    }
    /* client: at most 64 characters, counted as characters, not bytes */
    char line[300];
    char client[200] = "\xc3\xa9\xc3\xa9"; /* two characters, four bytes */
    memset(client + 4, 'x', 62);
    client[66] = '\0';
    snprintf(line, sizeof(line), "{\"id\":6,\"cmd\":\"hello\",\"proto\":\"1.0\",\"client\":\"%s\"}", client);
    expect_ok(line);
    client[66] = 'x';
    client[67] = '\0';
    snprintf(line, sizeof(line), "{\"id\":7,\"cmd\":\"hello\",\"proto\":\"1.0\",\"client\":\"%s\"}", client);
    expect_err(line, "BAD_ARG");
}

static void test_hello_works_in_every_state_and_changes_nothing(void)
{
    for (size_t i = 0; i < sizeof(k_states) / sizeof(k_states[0]); i++) {
        setUp();
        k_states[i].enter();
        const proto_state_t before = proto_state(&fx.dev);
        expect_ok("{\"id\":10,\"cmd\":\"hello\",\"proto\":\"1.0\",\"client\":\"x\"}");
        TEST_ASSERT_EQUAL_MESSAGE(before, proto_state(&fx.dev), k_states[i].name);
        TEST_ASSERT_EQUAL_STRING(k_states[i].name, state_now());
    }
}

static void test_unverified_device_refuses_motion_with_not_configured(void)
{
    fx_init(&fx, NULL, false);
    fx_clear(&fx);
    const char *hello = expect_ok("{\"id\":1,\"cmd\":\"hello\",\"proto\":\"1.0\",\"client\":\"x\"}");
    TEST_ASSERT_NOT_NULL(strstr(hello, "\"ping\",\"unverified\"]"));
    const char *motion[] = {
        "{\"id\":2,\"cmd\":\"move\",\"mm\":10.0}",
        "{\"id\":2,\"cmd\":\"move\",\"mm\":300.0}", /* NOT_CONFIGURED comes before LIMIT */
        "{\"id\":2,\"cmd\":\"advance\"}",
        "{\"id\":2,\"cmd\":\"tension\"}",
    };
    for (int pass = 0; pass < 2; pass++) { /* in IDLE, then in ESTOP */
        for (size_t i = 0; i < sizeof(motion) / sizeof(motion[0]); i++) {
            expect_err(motion[i], "NOT_CONFIGURED");
        }
        expect_err("{\"id\":3,\"cmd\":\"move\"}", "BAD_ARG"); /* BAD_ARG still comes first */
        to_estop();
    }
    expect_ok("{\"id\":4,\"cmd\":\"reset\"}");
    expect_ok("{\"id\":5,\"cmd\":\"zero\"}");
    expect_ok("{\"id\":6,\"cmd\":\"config.set\",\"key\":\"pitch_mm\",\"value\":38.0}");
    expect_ok("{\"id\":7,\"cmd\":\"stop\"}");
    expect_ok("{\"id\":8,\"cmd\":\"ping\"}");
    TEST_ASSERT_FALSE(fx.drive_on);
    TEST_ASSERT_FALSE(fx.drive_on_outside_motion);
}

/* --- What each state accepts (SPEC §10.2) ------------------------------------------------------ */

static void test_state_table(void)
{
    /* For each command, the outcome in IDLE, MOVING, STOPPING, ESTOP, FAULT: "ok" or an error code. */
    static const struct {
        const char *line;
        const char *outcome[5];
    } rows[] = {
        {"{\"id\":20,\"cmd\":\"status\"}", {"ok", "ok", "ok", "ok", "ok"}},
        {"{\"id\":20,\"cmd\":\"ping\"}", {"ok", "ok", "ok", "ok", "ok"}},
        {"{\"id\":20,\"cmd\":\"config.get\",\"key\":\"lead_pct\"}", {"ok", "ok", "ok", "ok", "ok"}},
        {"{\"id\":20,\"cmd\":\"move\",\"mm\":1.0}", {"ok", "BUSY", "BUSY", "ESTOP", "FAULT"}},
        {"{\"id\":20,\"cmd\":\"tension\"}", {"ok", "BUSY", "BUSY", "ESTOP", "FAULT"}},
        {"{\"id\":20,\"cmd\":\"zero\"}", {"ok", "BUSY", "BUSY", "ESTOP", "FAULT"}},
        {"{\"id\":20,\"cmd\":\"config.set\",\"key\":\"lead_pct\",\"value\":0.5}", {"ok", "BUSY", "BUSY", "ok", "ok"}},
        {"{\"id\":20,\"cmd\":\"stop\"}", {"ok", "ok", "ok", "ok", "ok"}},
        {"{\"id\":20,\"cmd\":\"estop\"}", {"ok", "ok", "ok", "ok", "ok"}},
        {"{\"id\":20,\"cmd\":\"reset\"}", {"ok", "BUSY", "BUSY", "ok", "ok"}},
    };
    for (size_t r = 0; r < sizeof(rows) / sizeof(rows[0]); r++) {
        for (size_t st = 0; st < 5; st++) {
            setUp();
            k_states[st].enter();
            char what[200];
            snprintf(what, sizeof(what), "%s in %s", rows[r].line, k_states[st].name);
            const char *reply = fx_request(&fx, rows[r].line);
            if (strcmp(rows[r].outcome[st], "ok") == 0) {
                TEST_ASSERT_TRUE_MESSAGE(fx_bool(reply, "ok"), what);
            } else {
                TEST_ASSERT_FALSE_MESSAGE(fx_bool(reply, "ok"), what);
                TEST_ASSERT_EQUAL_STRING_MESSAGE(rows[r].outcome[st], fx_str(reply, "err"), what);
            }
        }
    }
}

static void test_advance_in_each_state(void)
{
    const char *outcome[5] = {"ok", "BUSY", "BUSY", "ESTOP", "FAULT"};
    for (size_t st = 0; st < 5; st++) {
        setUp();
        expect_ok("{\"id\":1,\"cmd\":\"config.set\",\"key\":\"pitch_mm\",\"value\":38.0}");
        k_states[st].enter();
        const char *reply = fx_request(&fx, "{\"id\":21,\"cmd\":\"advance\"}");
        if (st == 0) {
            TEST_ASSERT_TRUE(fx_bool(reply, "ok"));
        } else {
            TEST_ASSERT_EQUAL_STRING_MESSAGE(outcome[st], fx_str(reply, "err"), k_states[st].name);
        }
    }
}

static void test_error_order(void)
{
    /* SPEC §7: BAD_ARG, NOT_CONFIGURED (unverified), ESTOP, FAULT, BUSY, LIMIT, NOT_CONFIGURED (no pitch). */
    to_moving();
    expect_err("{\"id\":30,\"cmd\":\"move\",\"mm\":\"x\"}", "BAD_ARG");
    expect_err("{\"id\":31,\"cmd\":\"move\",\"mm\":300.0}", "BUSY");
    expect_err("{\"id\":32,\"cmd\":\"advance\",\"frames\":99}", "BUSY");
    expect_err("{\"id\":33,\"cmd\":\"tension\",\"mm\":3.0}", "BUSY");
    setUp();
    to_estop();
    expect_err("{\"id\":34,\"cmd\":\"move\",\"mm\":300.0}", "ESTOP");
    expect_err("{\"id\":35,\"cmd\":\"move\",\"speed_mm_s\":0}", "BAD_ARG");
    setUp();
    to_fault();
    expect_err("{\"id\":36,\"cmd\":\"move\",\"mm\":300.0}", "FAULT");
    setUp();
    expect_err("{\"id\":37,\"cmd\":\"advance\"}", "NOT_CONFIGURED"); /* no pitch */
    expect_err("{\"id\":38,\"cmd\":\"advance\",\"frames\":1000}", "NOT_CONFIGURED");
    expect_ok("{\"id\":39,\"cmd\":\"config.set\",\"key\":\"pitch_mm\",\"value\":120.0}");
    expect_err("{\"id\":40,\"cmd\":\"advance\",\"frames\":3}", "LIMIT");
    expect_ok("{\"id\":41,\"cmd\":\"advance\",\"frames\":2}");
}

/* --- Framing (SPEC §1, §2.4) ------------------------------------------------------------------- */

/* A ping line of exactly `size` bytes, '\n' included. */
static void ping_of_size(char *buf, int id, size_t size)
{
    int n = snprintf(buf, size, "{\"id\":%d,\"cmd\":\"ping\",\"pad\":\"", id);
    while ((size_t)n < size - 3) {
        buf[n++] = 'x';
    }
    buf[n++] = '"';
    buf[n++] = '}';
    buf[n++] = '\n';
    buf[n] = '\0';
    TEST_ASSERT_EQUAL_size_t(size, strlen(buf));
}

static void test_a_512_byte_line_is_read_and_513_is_line_too_long(void)
{
    char buf[4000];
    ping_of_size(buf, 50, 512);
    fx_send_raw(&fx, buf, strlen(buf));
    TEST_ASSERT_EQUAL_STRING("{\"id\":50,\"ok\":true,\"pong\":true}", fx_pop(&fx));
    /* the 512 bytes may include a \r */
    ping_of_size(buf, 51, 512);
    buf[510] = '\r';
    buf[509] = '}';
    buf[508] = '"';
    fx_send_raw(&fx, buf, strlen(buf));
    TEST_ASSERT_EQUAL_STRING("{\"id\":51,\"ok\":true,\"pong\":true}", fx_pop(&fx));
    const size_t sizes[] = {513, 2000};
    for (size_t i = 0; i < 2; i++) {
        ping_of_size(buf, 52, sizes[i]);
        fx_send_raw(&fx, buf, strlen(buf));
        TEST_ASSERT_EQUAL_STRING("{\"id\":null,\"ok\":false,\"err\":\"LINE_TOO_LONG\",\"msg\":\"line over 512 bytes discarded\"}",
                                 fx_pop(&fx));
        TEST_ASSERT_NULL_MESSAGE(fx_pop(&fx), "one LINE_TOO_LONG per discarded line");
        expect_ok("{\"id\":53,\"cmd\":\"ping\"}"); /* resynchronised */
    }
}

static void test_lines_split_and_joined_across_chunks(void)
{
    const char *two = "{\"id\":60,\"cmd\":\"ping\"}\n{\"id\":61,\"cmd\":\"status\"}\n{\"id\":62,";
    fx_send_raw(&fx, two, strlen(two));
    TEST_ASSERT_EQUAL_INT(60, (int)fx_num(fx_pop(&fx), "id"));
    TEST_ASSERT_EQUAL_INT(61, (int)fx_num(fx_pop(&fx), "id"));
    TEST_ASSERT_NULL(fx_pop(&fx));
    const char *rest = "\"cmd\":\"ping\"}\r\n";
    for (size_t i = 0; i < strlen(rest); i++) { /* byte by byte */
        fx_send_raw(&fx, rest + i, 1);
    }
    TEST_ASSERT_EQUAL_STRING("{\"id\":62,\"ok\":true,\"pong\":true}", fx_pop(&fx));
}

static void test_replies_keep_the_order_and_ids(void)
{
    const char *lines = "{\"id\":7,\"cmd\":\"ping\"}\n{\"id\":2147483647,\"cmd\":\"status\"}\n{\"id\":3,\"cmd\":\"config.get\","
                        "\"key\":\"backlash_mm\"}\n{\"id\":42,\"cmd\":\"ping\"}\n";
    fx_send_raw(&fx, lines, strlen(lines));
    const int ids[] = {7, 2147483647, 3, 42};
    for (int i = 0; i < 4; i++) {
        const char *reply = fx_pop(&fx);
        TEST_ASSERT_EQUAL_DOUBLE((double)ids[i], fx_num(reply, "id"));
        TEST_ASSERT_TRUE(fx_bool(reply, "ok"));
    }
}

static void test_empty_lines_are_ignored(void)
{
    fx_send_raw(&fx, "\n\r\n\n", 4);
    TEST_ASSERT_NULL(fx_pop(&fx));
}

static void test_unreadable_lines_get_bad_arg_with_a_null_id(void)
{
    const char *lines[] = {
        "not json",
        "\xff\xfe{}",
        "{\"id\":1,\"cmd\":\"ping\"",
        "[1,2,3]",
        "42",
        "\"ping\"",
        "null",
        "{}",
        "{\"cmd\":\"ping\"}",
        "{\"id\":null,\"cmd\":\"ping\"}",
        "{\"id\":\"5\",\"cmd\":\"ping\"}",
        "{\"id\":5.5,\"cmd\":\"ping\"}",
        "{\"id\":true,\"cmd\":\"ping\"}",
        "{\"id\":0,\"cmd\":\"ping\"}",
        "{\"id\":2147483648,\"cmd\":\"ping\"}",
        "{\"id\":1,\"cmd\":\"ping\"} trailing",
        "{\"id\":1,\"cmd\":\"ping\",\"x\":\"\xc3\"}", /* cut UTF-8 */
    };
    for (size_t i = 0; i < sizeof(lines) / sizeof(lines[0]); i++) {
        fx_send(&fx, lines[i]);
        const char *reply = fx_pop(&fx);
        TEST_ASSERT_NOT_NULL_MESSAGE(reply, lines[i]);
        TEST_ASSERT_TRUE_MESSAGE(fx_is_null(reply, "id"), lines[i]);
        TEST_ASSERT_EQUAL_STRING_MESSAGE("BAD_ARG", fx_str(reply, "err"), lines[i]);
        TEST_ASSERT_NULL(fx_pop(&fx));
    }
    /* a NUL inside a line */
    fx_send_raw(&fx, "{\"id\":1,\0\"cmd\":\"ping\"}\n", 23);
    TEST_ASSERT_TRUE(fx_is_null(fx_pop(&fx), "id"));
}

static void test_cmd_problems_keep_the_id(void)
{
    TEST_ASSERT_EQUAL_STRING("{\"id\":3,\"ok\":false,\"err\":\"BAD_ARG\",\"msg\":\"cmd is missing\"}",
                             fx_request(&fx, "{\"id\":3}"));
    TEST_ASSERT_EQUAL_STRING("{\"id\":4,\"ok\":false,\"err\":\"BAD_ARG\",\"msg\":\"cmd must be a string\"}",
                             fx_request(&fx, "{\"id\":4,\"cmd\":5}"));
    expect_err("{\"id\":5,\"cmd\":null}", "BAD_ARG");
    const char *unknown[] = {"home", "HELLO", "config", "move.raw", ""};
    for (size_t i = 0; i < sizeof(unknown) / sizeof(unknown[0]); i++) {
        char line[80];
        snprintf(line, sizeof(line), "{\"id\":6,\"cmd\":\"%s\"}", unknown[i]);
        expect_err(line, "UNKNOWN_CMD");
    }
}

static void test_bad_arguments(void)
{
    const char *bad[] = {
        "{\"id\":70,\"cmd\":\"move\"}",
        "{\"id\":70,\"cmd\":\"move\",\"mm\":\"10\"}",
        "{\"id\":70,\"cmd\":\"move\",\"mm\":null}",
        "{\"id\":70,\"cmd\":\"move\",\"mm\":true}",
        "{\"id\":70,\"cmd\":\"move\",\"mm\":1.0,\"speed_mm_s\":0}",
        "{\"id\":70,\"cmd\":\"move\",\"mm\":1.0,\"speed_mm_s\":-2.0}",
        "{\"id\":70,\"cmd\":\"move\",\"mm\":1.0,\"speed_mm_s\":\"fast\"}",
        "{\"id\":70,\"cmd\":\"move\",\"mm\":1.0,\"raw\":\"yes\"}",
        "{\"id\":70,\"cmd\":\"move\",\"mm\":1.0,\"raw\":1}",
        "{\"id\":70,\"cmd\":\"advance\",\"frames\":0}",
        "{\"id\":70,\"cmd\":\"advance\",\"frames\":-1}",
        "{\"id\":70,\"cmd\":\"advance\",\"frames\":1.5}",
        "{\"id\":70,\"cmd\":\"advance\",\"frames\":\"2\"}",
        "{\"id\":70,\"cmd\":\"tension\",\"mm\":0}",
        "{\"id\":70,\"cmd\":\"tension\",\"mm\":-1.0}",
        "{\"id\":70,\"cmd\":\"tension\",\"mm\":\"1\"}",
        "{\"id\":70,\"cmd\":\"config.get\"}",
        "{\"id\":70,\"cmd\":\"config.get\",\"key\":\"speed\"}",
        "{\"id\":70,\"cmd\":\"config.get\",\"key\":5}",
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"lead_pct\"}",
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"speed\",\"value\":1.0}",
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"backlash_mm\",\"value\":6.0}",
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"backlash_mm\",\"value\":-0.1}",
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"backlash_mm\",\"value\":null}",
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"accel_mm_s2\",\"value\":0}",
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"accel_mm_s2\",\"value\":51.0}",
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"lead_pct\",\"value\":2.5}",
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"cruise_mm_s\",\"value\":0}",
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"cruise_mm_s\",\"value\":\"6\"}",
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"cruise_mm_s\",\"value\":10}", /* never clamped */
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"pretension_mm\",\"value\":2.5}",
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"pretension_mm\",\"value\":-0.1}",
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"pitch_mm\",\"value\":9}",
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"pitch_mm\",\"value\":121}",
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"pitch_mm\",\"value\":\"38\"}",
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"calib\",\"value\":12}",
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"calib\",\"value\":\"1:cal:3f9a0c11e2\"}",
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"calib\",\"value\":\"{\\\"v\\\":1,\\\"mm_per_step\\\":[0.01,0.01]}\"}",
        "{\"id\":70,\"cmd\":\"config.set\",\"key\":\"calib\",\"value\":\"TFICAECIlQDgD5cAgE65O+B1CQBNZH6w\"}", /* one bit changed */
    };
    rl_config_t before = fx.dev.cfg;
    for (size_t i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
        expect_err(bad[i], "BAD_ARG");
    }
    TEST_ASSERT_EQUAL_MEMORY(&before, &fx.dev.cfg, sizeof(before));
    TEST_ASSERT_EQUAL_INT(0, fx.saves);
    TEST_ASSERT_EQUAL_STRING("IDLE", state_now());
    fx_advance_ms(&fx, 200);
    TEST_ASSERT_NULL_MESSAGE(fx_pop(&fx), "a refused request started nothing");
}

static void test_unknown_fields_are_ignored(void)
{
    expect_ok("{\"id\":80,\"cmd\":\"hello\",\"proto\":\"1.0\",\"client\":\"x\",\"colour\":\"red\",\"extra\":{\"a\":[1,2]}}");
    expect_ok("{\"id\":81,\"cmd\":\"ping\",\"seq\":3}");
    const char *reply = expect_ok("{\"id\":82,\"cmd\":\"move\",\"mm\":1.0,\"why\":\"a test\",\"crc\":null}");
    TEST_ASSERT_DOUBLE_WITHIN(0.01, 1.0, fx_num(reply, "moved_mm")); /* whole steps of the estimate */
}

/* --- Motion ---------------------------------------------------------------------------------- */

static void test_move_at_the_built_in_estimate_reports_whole_steps_as_the_simulator(void)
{
    TEST_ASSERT_EQUAL_STRING("{\"id\":90,\"ok\":true,\"state\":\"MOVING\",\"eta_ms\":6634,\"moved_mm\":38.004}",
                             fx_request(&fx, "{\"id\":90,\"cmd\":\"move\",\"mm\":38.0}"));
    TEST_ASSERT_TRUE(fx_run(&fx, 20.0));
    TEST_ASSERT_EQUAL_STRING("{\"ev\":\"done\",\"ref\":90,\"moved_mm\":38.004,\"pos_mm\":38.004}", fx_pop(&fx));
}

static void test_move_reply_done_and_pos(void)
{
    exact_calibration();
    TEST_ASSERT_EQUAL_STRING("{\"id\":91,\"ok\":true,\"state\":\"MOVING\",\"eta_ms\":7247,\"moved_mm\":-38.0}",
                             fx_request(&fx, "{\"id\":91,\"cmd\":\"move\",\"mm\":-38.0}"));
    TEST_ASSERT_TRUE(fx.drive_on);
    TEST_ASSERT_EQUAL_STRING("MOVING", state_now());
    TEST_ASSERT_TRUE(fx_wait_output(&fx, 20.0));
    TEST_ASSERT_EQUAL_STRING("{\"ev\":\"done\",\"ref\":91,\"moved_mm\":-38.0,\"pos_mm\":-38.0}", fx_pop(&fx));
    TEST_ASSERT_EQUAL_STRING("IDLE", state_now());
    /* a speed above the limit is clamped, not refused: 100 mm at 9 mm/s */
    TEST_ASSERT_EQUAL_DOUBLE(11561, fx_num(fx_request(&fx, "{\"id\":92,\"cmd\":\"move\",\"mm\":100,\"speed_mm_s\":50}"), "eta_ms"));
}

static void test_move_zero_is_done_at_once(void)
{
    TEST_ASSERT_EQUAL_STRING("{\"id\":93,\"ok\":true,\"state\":\"MOVING\",\"eta_ms\":0,\"moved_mm\":0.0}",
                             fx_request(&fx, "{\"id\":93,\"cmd\":\"move\",\"mm\":0}"));
    TEST_ASSERT_EQUAL_STRING("{\"ev\":\"done\",\"ref\":93,\"moved_mm\":0.0,\"pos_mm\":0.0}", fx_pop(&fx));
    TEST_ASSERT_EQUAL(PROTO_STATE_IDLE, proto_state(&fx.dev));
    TEST_ASSERT_FALSE(fx.drive_on);
}

static void test_caps_give_limit(void)
{
    expect_err("{\"id\":94,\"cmd\":\"move\",\"mm\":250.01}", "LIMIT");
    expect_err("{\"id\":94,\"cmd\":\"move\",\"mm\":-260}", "LIMIT");
    expect_err("{\"id\":94,\"cmd\":\"move\",\"mm\":10.5,\"raw\":true}", "LIMIT");
    expect_err("{\"id\":94,\"cmd\":\"tension\",\"mm\":2.01}", "LIMIT");
    expect_ok("{\"id\":95,\"cmd\":\"move\",\"mm\":-10,\"raw\":true}");
}

static void test_tension_keeps_the_position(void)
{
    exact_calibration();
    const char *reply = fx_request(&fx, "{\"id\":96,\"cmd\":\"tension\",\"mm\":0.5}");
    TEST_ASSERT_EQUAL_STRING("{\"id\":96,\"ok\":true,\"state\":\"MOVING\",\"eta_ms\":316,\"moved_mm\":0.0}", reply);
    TEST_ASSERT_TRUE(fx_run(&fx, 5.0));
    TEST_ASSERT_EQUAL_STRING("{\"ev\":\"done\",\"ref\":96,\"moved_mm\":0.0,\"pos_mm\":0.0}", fx_pop(&fx));
    /* pretension_mm 0 and no mm: nothing to do, done at once */
    expect_ok("{\"id\":97,\"cmd\":\"config.set\",\"key\":\"pretension_mm\",\"value\":0}");
    TEST_ASSERT_EQUAL_DOUBLE(0, fx_num(fx_request(&fx, "{\"id\":98,\"cmd\":\"tension\"}"), "eta_ms"));
    TEST_ASSERT_EQUAL_STRING("{\"ev\":\"done\",\"ref\":98,\"moved_mm\":0.0,\"pos_mm\":0.0}", fx_pop(&fx));
}

static void test_ramped_stop(void)
{
    exact_calibration();
    expect_ok("{\"id\":100,\"cmd\":\"stop\"}"); /* in IDLE: a no-op */
    TEST_ASSERT_EQUAL_STRING("IDLE", state_now());
    expect_ok("{\"id\":101,\"cmd\":\"move\",\"mm\":100}");
    fx_advance_ms(&fx, 2000); /* at cruise, 0.9 + 1.7 × 6 = 11.1 mm */
    TEST_ASSERT_EQUAL_STRING("{\"id\":102,\"ok\":true,\"state\":\"STOPPING\"}", fx_request(&fx, "{\"id\":102,\"cmd\":\"stop\"}"));
    TEST_ASSERT_EQUAL_STRING("{\"id\":103,\"ok\":true,\"state\":\"STOPPING\"}", fx_request(&fx, "{\"id\":103,\"cmd\":\"stop\"}"));
    TEST_ASSERT_TRUE(fx.drive_on); /* still decelerating */
    TEST_ASSERT_TRUE(fx_wait_output(&fx, 1.0));
    /* the 0.3 s ramp from 6 mm/s adds 0.9 mm */
    TEST_ASSERT_EQUAL_STRING("{\"ev\":\"stopped\",\"ref\":101,\"moved_mm\":12.0,\"pos_mm\":12.0,\"reason\":\"stop\"}", fx_pop(&fx));
    TEST_ASSERT_EQUAL_STRING("IDLE", state_now());
    TEST_ASSERT_FALSE(fx.drive_on);
}

/* --- Keep-alive and time limit (SPEC §9) --------------------------------------------------------- */

static void test_keepalive_lapse_stops_and_faults(void)
{
    exact_calibration();
    expect_ok("{\"id\":110,\"cmd\":\"move\",\"mm\":100}");
    fx.keepalive = false;
    fx_advance_ms(&fx, 1499);
    TEST_ASSERT_EQUAL(PROTO_STATE_MOVING, proto_state(&fx.dev));
    fx_advance_ms(&fx, 1);
    TEST_ASSERT_EQUAL(PROTO_STATE_STOPPING, proto_state(&fx.dev)); /* a ramped stop, not a halt */
    TEST_ASSERT_TRUE(fx_wait_output(&fx, 1.0));
    /* 0.9 + 1.2 × 6 = 8.1 mm when the host fell silent, plus the 0.9 mm ramp */
    TEST_ASSERT_EQUAL_STRING("{\"ev\":\"stopped\",\"ref\":110,\"moved_mm\":9.0,\"pos_mm\":9.0,\"reason\":\"host_timeout\"}", fx_pop(&fx));
    TEST_ASSERT_EQUAL_STRING("{\"ev\":\"fault\",\"code\":\"HOST_TIMEOUT\",\"msg\":\"no line from the host for 1.5 s\"}", fx_pop(&fx));
    fx.keepalive = true;
    const char *status = fx_request(&fx, "{\"id\":111,\"cmd\":\"status\"}");
    TEST_ASSERT_EQUAL_STRING("FAULT", fx_str(status, "state"));
    TEST_ASSERT_EQUAL_STRING("HOST_TIMEOUT", fx_str(status, "fault"));
    TEST_ASSERT_EQUAL_STRING("off", fx_str(status, "drive"));
    TEST_ASSERT_EQUAL_STRING("{\"id\":112,\"ok\":false,\"err\":\"FAULT\",\"msg\":\"in FAULT (HOST_TIMEOUT); send reset\"}",
                             fx_request(&fx, "{\"id\":112,\"cmd\":\"move\",\"mm\":1}"));
    TEST_ASSERT_EQUAL_STRING("{\"id\":113,\"ok\":true,\"state\":\"IDLE\",\"pos_mm\":0.0}", fx_request(&fx, "{\"id\":113,\"cmd\":\"reset\"}"));
    TEST_ASSERT_TRUE(fx_is_null(fx_request(&fx, "{\"id\":114,\"cmd\":\"status\"}"), "fault"));
}

static void test_pings_or_any_line_keep_a_motion_alive(void)
{
    expect_ok("{\"id\":120,\"cmd\":\"move\",\"mm\":60}");
    fx.keepalive = false;
    for (int i = 0; i < 40 && proto_active_plan(&fx.dev) != NULL; i++) {
        fx_advance_ms(&fx, 490);
        if (i % 2 == 0) {
            fx_send(&fx, "{\"id\":121,\"cmd\":\"ping\"}");
        } else {
            fx_send_raw(&fx, "\n", 1); /* an empty line counts too */
        }
    }
    fx.keepalive = true;
    TEST_ASSERT_NULL(proto_active_plan(&fx.dev));
    bool done = false;
    for (const char *line = fx_pop(&fx); line != NULL; line = fx_pop(&fx)) {
        TEST_ASSERT_NULL_MESSAGE(strstr(line, "stopped"), line);
        done = done || strstr(line, "\"ev\":\"done\"") != NULL;
    }
    TEST_ASSERT_TRUE(done);
    TEST_ASSERT_EQUAL(PROTO_STATE_IDLE, proto_state(&fx.dev));
}

static void test_idle_needs_no_keepalive(void)
{
    fx.keepalive = false;
    fx_advance_ms(&fx, 60000);
    TEST_ASSERT_NULL(fx_pop(&fx));
    TEST_ASSERT_EQUAL_STRING("IDLE", state_now());
}

static void test_a_stop_followed_by_silence_still_faults(void)
{
    expect_ok("{\"id\":125,\"cmd\":\"move\",\"mm\":100}");
    fx_advance_ms(&fx, 1000);
    expect_ok("{\"id\":126,\"cmd\":\"stop\"}");
    fx.keepalive = false;
    fx_advance_ms(&fx, 200);
    TEST_ASSERT_EQUAL(PROTO_STATE_STOPPING, proto_state(&fx.dev));
    /* the ramp ends after 300 ms: before the lapse, so this one ends with a plain stop */
    fx_advance_ms(&fx, 200);
    TEST_ASSERT_EQUAL_STRING("stop", fx_str(fx_pop(&fx), "reason"));
    /* with a slower ramp the lapse comes first and wins (as the simulator) */
    setUp();
    expect_ok("{\"id\":127,\"cmd\":\"config.set\",\"key\":\"accel_mm_s2\",\"value\":2}");
    expect_ok("{\"id\":128,\"cmd\":\"move\",\"mm\":100}");
    fx_advance_ms(&fx, 4000);
    expect_ok("{\"id\":129,\"cmd\":\"stop\"}"); /* 3 s of ramp at 6 mm/s and 2 mm/s² */
    fx.keepalive = false;
    TEST_ASSERT_TRUE(fx_wait_output(&fx, 5.0));
    TEST_ASSERT_EQUAL_STRING("host_timeout", fx_str(fx_pop(&fx), "reason"));
    TEST_ASSERT_EQUAL_STRING("HOST_TIMEOUT", fx_str(fx_pop(&fx), "code"));
    TEST_ASSERT_EQUAL(PROTO_STATE_FAULT, proto_state(&fx.dev));
}

static void test_time_limit_halts_and_faults(void)
{
    exact_calibration();
    expect_ok("{\"id\":130,\"cmd\":\"move\",\"mm\":38}");
    fx.stall_s = 2.0; /* the step timer gets stuck at 0.9 + 1.7 × 6 = 11.1 mm */
    const int64_t start = proto_motion_start_us(&fx.dev);
    fx_advance_to(&fx, start + 10950000 - 1000);
    TEST_ASSERT_EQUAL(PROTO_STATE_MOVING, proto_state(&fx.dev));
    TEST_ASSERT_NULL(fx_pop(&fx));
    fx_advance_to(&fx, start + 10950000);
    TEST_ASSERT_EQUAL_STRING("{\"ev\":\"stopped\",\"ref\":130,\"moved_mm\":11.1,\"pos_mm\":11.1,\"reason\":\"timeout\"}", fx_pop(&fx));
    TEST_ASSERT_EQUAL_STRING("{\"ev\":\"fault\",\"code\":\"TIMEOUT\",\"msg\":\"motion ran past its 10950 ms time limit\"}", fx_pop(&fx));
    TEST_ASSERT_EQUAL(PROTO_STATE_FAULT, proto_state(&fx.dev));
    TEST_ASSERT_FALSE(fx.drive_on);
    TEST_ASSERT_EQUAL_INT64(fx.now_us, fx.drive_off_us); /* at once */
}

/* --- E-stop (SPEC §5.6, §5.7) ---------------------------------------------------------------- */

static void test_estop_is_immediate_and_latched(void)
{
    exact_calibration();
    expect_ok("{\"id\":140,\"cmd\":\"zero\"}");
    expect_ok("{\"id\":141,\"cmd\":\"move\",\"mm\":38}");
    fx_advance_ms(&fx, 2000);
    TEST_ASSERT_TRUE(fx.drive_on);
    TEST_ASSERT_EQUAL_STRING("{\"id\":142,\"ok\":true,\"state\":\"ESTOP\"}", fx_request(&fx, "{\"id\":142,\"cmd\":\"estop\"}"));
    TEST_ASSERT_FALSE(fx.drive_on); /* within the same call: well inside the 10 ms target */
    TEST_ASSERT_EQUAL_INT64(fx.now_us, fx.drive_off_us);
    TEST_ASSERT_EQUAL_STRING("{\"ev\":\"estop\",\"pos_mm\":11.1}", fx_pop(&fx));
    TEST_ASSERT_EQUAL_STRING("{\"ev\":\"stopped\",\"ref\":141,\"moved_mm\":11.1,\"pos_mm\":11.1,\"reason\":\"estop\"}", fx_pop(&fx));
    expect_ok("{\"id\":143,\"cmd\":\"config.set\",\"key\":\"pitch_mm\",\"value\":38}");
    const char *refused[] = {"{\"id\":144,\"cmd\":\"move\",\"mm\":1}", "{\"id\":144,\"cmd\":\"advance\"}",
                             "{\"id\":144,\"cmd\":\"tension\"}", "{\"id\":144,\"cmd\":\"zero\"}"};
    for (size_t i = 0; i < 4; i++) {
        expect_err(refused[i], "ESTOP");
    }
    expect_ok("{\"id\":145,\"cmd\":\"stop\"}");
    fx_advance_ms(&fx, 5000);
    TEST_ASSERT_EQUAL_STRING("ESTOP", state_now()); /* only reset leaves */
    const char *status = fx_request(&fx, "{\"id\":146,\"cmd\":\"status\"}");
    TEST_ASSERT_TRUE(fx_bool(status, "zeroed"));
    TEST_ASSERT_EQUAL_DOUBLE(11.1, fx_num(status, "pos_mm"));
    TEST_ASSERT_EQUAL_STRING("{\"id\":147,\"ok\":true,\"state\":\"IDLE\",\"pos_mm\":0.0}", fx_request(&fx, "{\"id\":147,\"cmd\":\"reset\"}"));
    TEST_ASSERT_FALSE(fx_bool(fx_request(&fx, "{\"id\":148,\"cmd\":\"status\"}"), "zeroed"));
    expect_ok("{\"id\":149,\"cmd\":\"move\",\"mm\":1}");
}

static void test_estop_from_fault_clears_the_fault(void)
{
    to_fault();
    expect_ok("{\"id\":150,\"cmd\":\"estop\"}");
    TEST_ASSERT_EQUAL_STRING("{\"ev\":\"estop\",\"pos_mm\":9.002}", fx_pop(&fx)); /* where the fault left it */
    TEST_ASSERT_NULL_MESSAGE(fx_pop(&fx), "no motion ran: no stopped");
    const char *status = fx_request(&fx, "{\"id\":151,\"cmd\":\"status\"}");
    TEST_ASSERT_EQUAL_STRING("ESTOP", fx_str(status, "state"));
    TEST_ASSERT_TRUE(fx_is_null(status, "fault"));
}

/* --- Coils (SPEC §9) ------------------------------------------------------------------------- */

static void test_coils_off_within_50_ms_of_the_last_step(void)
{
    /* A slow ramp makes the last half-step long: the motion ends at the last step, not at the end of
     * the profile, so the drive still goes off at once. */
    const char *setups[][2] = {
        {"{\"id\":160,\"cmd\":\"config.set\",\"key\":\"accel_mm_s2\",\"value\":20}", "{\"id\":161,\"cmd\":\"move\",\"mm\":5}"},
        {"{\"id\":160,\"cmd\":\"config.set\",\"key\":\"accel_mm_s2\",\"value\":0.5}", "{\"id\":161,\"cmd\":\"move\",\"mm\":2,\"speed_mm_s\":0.5}"},
        {"{\"id\":160,\"cmd\":\"config.set\",\"key\":\"accel_mm_s2\",\"value\":0.5}", "{\"id\":161,\"cmd\":\"move\",\"mm\":-2,\"speed_mm_s\":0.5}"},
        {"{\"id\":160,\"cmd\":\"config.set\",\"key\":\"accel_mm_s2\",\"value\":0.5}", "{\"id\":161,\"cmd\":\"tension\",\"mm\":0.5}"},
    };
    for (size_t i = 0; i < sizeof(setups) / sizeof(setups[0]); i++) {
        setUp();
        expect_ok(setups[i][0]);
        expect_ok(setups[i][1]);
        TEST_ASSERT_TRUE(fx.drive_on);
        TEST_ASSERT_TRUE(fx_run(&fx, 60.0));
        TEST_ASSERT_FALSE(fx.drive_on);
        TEST_ASSERT_TRUE_MESSAGE(fx.drive_off_us - fx.last_step_us <= SAFETY_COILS_OFF_MS * 1000, setups[i][1]);
        TEST_ASSERT_FALSE(fx.drive_on_outside_motion);
    }
    /* after a ramped stop too */
    setUp();
    expect_ok("{\"id\":162,\"cmd\":\"config.set\",\"key\":\"accel_mm_s2\",\"value\":0.5}");
    expect_ok("{\"id\":163,\"cmd\":\"move\",\"mm\":50}");
    fx_advance_ms(&fx, 3000);
    expect_ok("{\"id\":164,\"cmd\":\"stop\"}");
    TEST_ASSERT_TRUE(fx_run(&fx, 60.0));
    TEST_ASSERT_TRUE(fx.drive_off_us - fx.last_step_us <= SAFETY_COILS_OFF_MS * 1000);
}

/* --- Disconnect (SPEC §9) -------------------------------------------------------------------- */

static void test_disconnect_stops_at_once_and_returns_to_idle(void)
{
    exact_calibration();
    expect_ok("{\"id\":170,\"cmd\":\"move\",\"mm\":38}");
    fx_advance_ms(&fx, 1000);
    fx_send_raw(&fx, "{\"id\":171,\"cm", 13); /* a partial line when the link drops */
    proto_disconnect(&fx.dev, fx.now_us);
    TEST_ASSERT_EQUAL_STRING("{\"ev\":\"stopped\",\"ref\":170,\"moved_mm\":5.1,\"pos_mm\":5.1,\"reason\":\"disconnect\"}", fx_pop(&fx));
    TEST_ASSERT_EQUAL(PROTO_STATE_IDLE, proto_state(&fx.dev));
    TEST_ASSERT_FALSE(proto_drive_on(&fx.dev));
    /* the next host starts on a clean line */
    TEST_ASSERT_EQUAL_STRING("{\"id\":172,\"ok\":true,\"pong\":true}", fx_request(&fx, "{\"id\":172,\"cmd\":\"ping\"}"));
    /* idle: a disconnect changes nothing */
    proto_disconnect(&fx.dev, fx.now_us);
    TEST_ASSERT_NULL(fx_pop(&fx));
}

static void test_reboot_loses_the_position_and_keeps_the_settings(void)
{
    expect_ok("{\"id\":180,\"cmd\":\"config.set\",\"key\":\"pitch_mm\",\"value\":38.5}");
    expect_ok("{\"id\":181,\"cmd\":\"zero\"}");
    expect_ok("{\"id\":182,\"cmd\":\"move\",\"mm\":20}");
    fx_advance_ms(&fx, 1000);
    fx_reboot(&fx, PROTO_BOOT_WDT);
    TEST_ASSERT_EQUAL_STRING("{\"ev\":\"boot\",\"reason\":\"wdt\"}", fx_pop(&fx));
    fx_advance_ms(&fx, 5000);
    TEST_ASSERT_NULL_MESSAGE(fx_pop(&fx), "no done or stopped for a motion lost in a restart");
    const char *status = fx_request(&fx, "{\"id\":183,\"cmd\":\"status\"}");
    TEST_ASSERT_EQUAL_DOUBLE(0.0, fx_num(status, "pos_mm"));
    TEST_ASSERT_FALSE(fx_bool(status, "zeroed"));
    TEST_ASSERT_EQUAL_DOUBLE(5000, fx_num(status, "uptime_ms"));
    TEST_ASSERT_EQUAL_DOUBLE(38.5, fx_num(fx_request(&fx, "{\"id\":184,\"cmd\":\"config.get\",\"key\":\"pitch_mm\"}"), "value"));
}

/* --- Settings and the calib block (SPEC §5.10) ------------------------------------------------- */

static void test_config_defaults_and_round_trip(void)
{
    const char *expected[][2] = {
        {"pitch_mm", "null"},      {"cruise_mm_s", "6.0"}, {"accel_mm_s2", "20.0"}, {"backlash_mm", "0.5"},
        {"pretension_mm", "0.1"}, {"lead_pct", "0.3"},
    };
    for (size_t i = 0; i < sizeof(expected) / sizeof(expected[0]); i++) {
        char line[120], want[160];
        snprintf(line, sizeof(line), "{\"id\":190,\"cmd\":\"config.get\",\"key\":\"%s\"}", expected[i][0]);
        snprintf(want, sizeof(want), "{\"id\":190,\"ok\":true,\"key\":\"%s\",\"value\":%s}", expected[i][0], expected[i][1]);
        TEST_ASSERT_EQUAL_STRING(want, fx_request(&fx, line));
    }
    TEST_ASSERT_EQUAL_STRING("{\"id\":191,\"ok\":true,\"key\":\"backlash_mm\",\"value\":0.62}",
                             fx_request(&fx, "{\"id\":191,\"cmd\":\"config.set\",\"key\":\"backlash_mm\",\"value\":0.62}"));
    TEST_ASSERT_EQUAL_DOUBLE(0.62, fx.nvs.backlash_mm); /* stored */
    expect_ok("{\"id\":192,\"cmd\":\"config.set\",\"key\":\"pitch_mm\",\"value\":38}");
    TEST_ASSERT_TRUE(fx.nvs.pitch_set);
    TEST_ASSERT_EQUAL_STRING("{\"id\":193,\"ok\":true,\"key\":\"pitch_mm\",\"value\":null}",
                             fx_request(&fx, "{\"id\":193,\"cmd\":\"config.set\",\"key\":\"pitch_mm\",\"value\":null}"));
    TEST_ASSERT_FALSE(fx.nvs.pitch_set);
    TEST_ASSERT_EQUAL_INT(3, fx.saves);
    /* range edges are inclusive where SPEC §5.10 says so */
    expect_ok("{\"id\":194,\"cmd\":\"config.set\",\"key\":\"cruise_mm_s\",\"value\":9}");
    expect_ok("{\"id\":194,\"cmd\":\"config.set\",\"key\":\"accel_mm_s2\",\"value\":50}");
    expect_ok("{\"id\":194,\"cmd\":\"config.set\",\"key\":\"backlash_mm\",\"value\":0}");
    expect_ok("{\"id\":194,\"cmd\":\"config.set\",\"key\":\"pretension_mm\",\"value\":2}");
    expect_ok("{\"id\":194,\"cmd\":\"config.set\",\"key\":\"lead_pct\",\"value\":2}");
    expect_ok("{\"id\":194,\"cmd\":\"config.set\",\"key\":\"pitch_mm\",\"value\":10}");
}

static void test_calib_block(void)
{
    const char *block = MEASURED_CALIB;
    char line[300], want[300];
    snprintf(line, sizeof(line), "{\"id\":200,\"cmd\":\"config.set\",\"key\":\"calib\",\"value\":\"%s\"}", block);
    snprintf(want, sizeof(want), "{\"id\":200,\"ok\":true,\"key\":\"calib\",\"value\":\"%s\"}", block);
    TEST_ASSERT_FALSE(fx_bool(fx_request(&fx, "{\"id\":199,\"cmd\":\"status\"}"), "calibrated"));
    TEST_ASSERT_EQUAL_STRING(want, fx_request(&fx, line));
    TEST_ASSERT_TRUE(fx_bool(fx_request(&fx, "{\"id\":201,\"cmd\":\"status\"}"), "calibrated"));
    TEST_ASSERT_TRUE(fx_bool(fx_request(&fx, "{\"id\":202,\"cmd\":\"hello\",\"proto\":\"1.0\",\"client\":\"x\"}"), "calibrated"));
    TEST_ASSERT_EQUAL_DOUBLE(0.0098, fx.dev.calib.mm_per_step[0]);
    TEST_ASSERT_EQUAL_DOUBLE(0.0099, fx.dev.calib.mm_per_step[1]);
    TEST_ASSERT_EQUAL_DOUBLE(1.002, fx.dev.calib.trim);
    /* the block's backlash is the backlash_mm setting now */
    TEST_ASSERT_EQUAL_DOUBLE(0.62, fx_num(fx_request(&fx, "{\"id\":202,\"cmd\":\"config.get\",\"key\":\"backlash_mm\"}"), "value"));
    /* moves now round to whole steps of 0.0098 mm */
    TEST_ASSERT_EQUAL_DOUBLE(9.996, fx_num(fx_request(&fx, "{\"id\":203,\"cmd\":\"move\",\"mm\":10}"), "moved_mm"));
    TEST_ASSERT_TRUE(fx_run(&fx, 10.0));
    /* kept over a restart */
    fx_reboot(&fx, PROTO_BOOT_SW);
    TEST_ASSERT_TRUE(fx.dev.cfg.calibrated);
    TEST_ASSERT_EQUAL_DOUBLE(0.0098, fx.dev.calib.mm_per_step[0]);
    TEST_ASSERT_EQUAL_DOUBLE(0.62, fx.dev.cfg.backlash_mm);
    /* a damaged block: refused with the reason, nothing changed */
    fx_clear(&fx); /* the done and boot events */
    const char *bad = fx_request(&fx, "{\"id\":205,\"cmd\":\"config.set\",\"key\":\"calib\",\"value\":"
                                      "\"TFICAECIlQDgD5cAgE65O+B1CQBNZH6w\"}");
    TEST_ASSERT_EQUAL_STRING("BAD_ARG", fx_str(bad, "err"));
    TEST_ASSERT_EQUAL_STRING("calib block not readable: checksum does not match", fx_str(bad, "msg"));
    TEST_ASSERT_EQUAL_STRING(MEASURED_CALIB, fx.dev.cfg.calib);
    /* too long */
    char lng[520];
    int n = snprintf(lng, sizeof(lng), "{\"id\":204,\"cmd\":\"config.set\",\"key\":\"calib\",\"value\":\"");
    memset(lng + n, 'x', 401);
    strcpy(lng + n + 401, "\"}");
    expect_err(lng, "BAD_ARG");
}

static void test_unreadable_stored_calib_falls_back_to_the_estimate(void)
{
    rl_config_t cfg;
    rl_config_defaults(&cfg);
    snprintf(cfg.calib, sizeof(cfg.calib), "garbage");
    cfg.calibrated = true;
    fx_init(&fx, &cfg, true);
    fx_clear(&fx);
    TEST_ASSERT_FALSE(fx_bool(fx_request(&fx, "{\"id\":210,\"cmd\":\"status\"}"), "calibrated"));
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, 1.0 / RL_CALIB_EST_HALF_STEPS_PER_MM, fx.dev.calib.mm_per_step[0]);
    rl_config_t defaults;
    rl_config_defaults(&defaults);
    TEST_ASSERT_EQUAL_STRING(defaults.calib, fx_str(fx_request(&fx, "{\"id\":211,\"cmd\":\"config.get\",\"key\":\"calib\"}"), "value"));
}

static void test_log_events_in_debug_builds(void)
{
    const proto_io_t io = {.fw = "0.1.0-dev", .hw = "AIO-A", .serial = "X", .pinmap_verified = true, .log_events = true};
    fx_init_io(&fx, NULL, &io, PROTO_BOOT_POR);
    fx_clear(&fx);
    const char *hello = fx_request(&fx, "{\"id\":220,\"cmd\":\"hello\",\"proto\":\"1.0\",\"client\":\"Lobster Roll 0.1.0\"}");
    TEST_ASSERT_NOT_NULL(strstr(hello, "\"ping\",\"log\"]"));
    TEST_ASSERT_EQUAL_STRING("{\"ev\":\"log\",\"level\":\"info\",\"msg\":\"host Lobster Roll 0.1.0 connected\"}", fx_pop(&fx));
}

/* --- Wire helpers ---------------------------------------------------------------------------- */

static void test_number_text(void)
{
    static const struct {
        double v;
        const char *text;
    } cases[] = {
        {38.0, "38.0"},  {38.004, "38.004"}, {21.35, "21.35"}, {0.1, "0.1"},   {0.62, "0.62"},  {-38.0, "-38.0"},
        {0.0, "0.0"},    {-0.0, "0.0"},      {1e-05, "1e-05"}, {303.0, "303.0"}, {3000.0, "3000.0"}, {9.1, "9.1"},
        {1.0 / 102.2, "0.009784735812133072"},
    };
    char buf[40];
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        TEST_ASSERT_EQUAL_STRING(cases[i].text, proto_fmt_number(cases[i].v, buf, sizeof(buf)));
    }
}

static void test_utf8(void)
{
    TEST_ASSERT_TRUE(proto_utf8_valid("abc", 3));
    TEST_ASSERT_TRUE(proto_utf8_valid("\xc3\xa9\xe2\x82\xac\xf0\x9f\x98\x80", 9));
    TEST_ASSERT_FALSE(proto_utf8_valid("\xff", 1));
    TEST_ASSERT_FALSE(proto_utf8_valid("\xc3", 1));         /* cut short */
    TEST_ASSERT_FALSE(proto_utf8_valid("\xc0\xaf", 2));     /* overlong */
    TEST_ASSERT_FALSE(proto_utf8_valid("\xed\xa0\x80", 3)); /* a surrogate */
    TEST_ASSERT_FALSE(proto_utf8_valid("\xf4\x90\x80\x80", 4)); /* above U+10FFFF */
    TEST_ASSERT_EQUAL_size_t(3, proto_utf8_chars("\xc3\xa9\xe2\x82\xac" "a"));
}

static void test_calib_parse(void)
{
    motion_calib_t cal;
    double backlash = 0.0;
    const char *why = NULL;
    TEST_ASSERT_TRUE(proto_calib_parse(MEASURED_CALIB, &cal, &backlash, &why));
    TEST_ASSERT_NULL(why);
    TEST_ASSERT_EQUAL_DOUBLE(0.0098, cal.mm_per_step[0]);
    TEST_ASSERT_EQUAL_DOUBLE(0.0099, cal.mm_per_step[1]);
    TEST_ASSERT_EQUAL_DOUBLE(1.002, cal.trim);
    TEST_ASSERT_EQUAL_DOUBLE(0.62, backlash);
    rl_config_t defaults;
    rl_config_defaults(&defaults);
    TEST_ASSERT_EQUAL_STRING("TFICAKBNlQCgTZUAAMqaOyChBwC/T2St", defaults.calib); /* the built-in estimate */
    TEST_ASSERT_TRUE(proto_calib_parse(defaults.calib, &cal, NULL, NULL));
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, 1.0 / RL_CALIB_EST_HALF_STEPS_PER_MM, cal.mm_per_step[0]);
    TEST_ASSERT_EQUAL_DOUBLE(0.009784736, cal.mm_per_step[1]);
    /* every refused block is in test_calib.c; the reasons pass through */
    TEST_ASSERT_FALSE(proto_calib_parse("{\"v\":1,\"mm_per_step\":[0.01,0.01]}", &cal, NULL, &why));
    TEST_ASSERT_EQUAL_STRING("not base64", why);
    TEST_ASSERT_FALSE(proto_calib_parse("TFICAKBNlQCgTZUAAMqaOyChBwAAAAAA", &cal, NULL, &why));
    TEST_ASSERT_EQUAL_STRING("checksum does not match", why);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_boot_event_first_then_idle_with_the_drive_off);
    RUN_TEST(test_hello_reply);
    RUN_TEST(test_hello_versions);
    RUN_TEST(test_hello_works_in_every_state_and_changes_nothing);
    RUN_TEST(test_unverified_device_refuses_motion_with_not_configured);
    RUN_TEST(test_state_table);
    RUN_TEST(test_advance_in_each_state);
    RUN_TEST(test_error_order);
    RUN_TEST(test_a_512_byte_line_is_read_and_513_is_line_too_long);
    RUN_TEST(test_lines_split_and_joined_across_chunks);
    RUN_TEST(test_replies_keep_the_order_and_ids);
    RUN_TEST(test_empty_lines_are_ignored);
    RUN_TEST(test_unreadable_lines_get_bad_arg_with_a_null_id);
    RUN_TEST(test_cmd_problems_keep_the_id);
    RUN_TEST(test_bad_arguments);
    RUN_TEST(test_unknown_fields_are_ignored);
    RUN_TEST(test_move_at_the_built_in_estimate_reports_whole_steps_as_the_simulator);
    RUN_TEST(test_move_reply_done_and_pos);
    RUN_TEST(test_move_zero_is_done_at_once);
    RUN_TEST(test_caps_give_limit);
    RUN_TEST(test_tension_keeps_the_position);
    RUN_TEST(test_ramped_stop);
    RUN_TEST(test_keepalive_lapse_stops_and_faults);
    RUN_TEST(test_pings_or_any_line_keep_a_motion_alive);
    RUN_TEST(test_idle_needs_no_keepalive);
    RUN_TEST(test_a_stop_followed_by_silence_still_faults);
    RUN_TEST(test_time_limit_halts_and_faults);
    RUN_TEST(test_estop_is_immediate_and_latched);
    RUN_TEST(test_estop_from_fault_clears_the_fault);
    RUN_TEST(test_coils_off_within_50_ms_of_the_last_step);
    RUN_TEST(test_disconnect_stops_at_once_and_returns_to_idle);
    RUN_TEST(test_reboot_loses_the_position_and_keeps_the_settings);
    RUN_TEST(test_config_defaults_and_round_trip);
    RUN_TEST(test_calib_block);
    RUN_TEST(test_unreadable_stored_calib_falls_back_to_the_estimate);
    RUN_TEST(test_log_events_in_debug_builds);
    RUN_TEST(test_number_text);
    RUN_TEST(test_utf8);
    RUN_TEST(test_calib_parse);
    return UNITY_END();
}
