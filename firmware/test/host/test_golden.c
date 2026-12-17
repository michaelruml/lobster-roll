/*
 * Replays every golden file in protocol/examples/v1.0/ against the protocol core: each request line
 * is sent to the device, and each reply and event line the file shows must come back from it,
 * byte for byte.
 *
 * The files are illustrative in a few places (protocol/examples/README.md), so the replay settles
 * them like this:
 *
 * - Numbers: the device under test has a built-in calibration of exactly 100 half-steps per mm, so
 *   the files' exact-mm `moved_mm`, `pos_mm` and `eta_ms` come out exactly. (At the real built-in
 *   estimate of 102.2 half-steps per mm a 38 mm move reports 38.004 and 6634 ms, as the simulator
 *   does; test_protocol.c pins those.)
 * - `calib`: the files' placeholder blocks ("1:est:...", "1:cal:...") stand for blocks the device
 *   can read. The device's format is the version 2 block of protocol/CALIB.md, the simulator's
 *   too; the replay swaps each placeholder for one from protocol/examples/calib/vectors.ndjson
 *   (100 steps per mm, and the "measured" vector), in what it sends and in what it expects.
 * - Where a motion stops early (`stopped`, or a `status` while MOVING), the replay steers the cause
 *   to the file's position: it sends the `stop` or `estop`, drops the link, falls silent or stalls
 *   the step executor at the moment that makes the device report the file's `moved_mm`.
 * - `uptime_ms` is not compared (any whole number passes), and `log` events are skipped: they are
 *   free text for people (SPEC §6).
 * - Lines the files show without their request (the `id: null` replies) are provoked: a 600-byte
 *   line for LINE_TOO_LONG, `[1,2,3]` for "not a JSON object".
 * - The device's identity (fw, hw, serial, "unverified", "log") is taken from the file's first
 *   hello reply; test_fw_matches_project_ver checks fw against PROJECT_VER.
 */
#include <dirent.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cJSON.h"
#include "device_fixture.h"
#include "unity.h"

#define MAX_FILE_LINES 128
#define BUILTIN_BLOCK "TFICAICWmACAlpgAAMqaOyChBwBZyfrS"  /* 0.01 mm per step at both sections */
#define MEASURED_BLOCK "TFICAECJlQDgD5cAgE65O+B1CQBNZH6w" /* 0.0098 and 0.0099, trim 1.002, 0.62 mm */

static fixture_t fx;

void setUp(void) {}
void tearDown(void) {}

typedef struct {
    char *line[MAX_FILE_LINES];
    int n;
    char name[64];
} golden_t;

/* The JSON string tokens "1:est:<hex>" and "1:cal:<hex>" replaced by readable blocks. */
static char *swap_calib(const char *in)
{
    char *out = malloc(strlen(in) * 4 + 256);
    char *o = out;
    const char *p = in;
    while (*p != '\0') {
        const bool est = strncmp(p, "\"1:est:", 7) == 0;
        const bool cal = strncmp(p, "\"1:cal:", 7) == 0;
        if (est || cal) {
            const char *end = strchr(p + 7, '"');
            if (end != NULL) {
                o += sprintf(o, "\"%s\"", est ? BUILTIN_BLOCK : MEASURED_BLOCK);
                p = end + 1;
                continue;
            }
        }
        *o++ = *p++;
    }
    *o = '\0';
    return out;
}

static void load(golden_t *g, const char *name)
{
    char path[512];
    snprintf(path, sizeof(path), "%s/%s", GOLDEN_DIR, name);
    FILE *file = fopen(path, "r");
    TEST_ASSERT_NOT_NULL_MESSAGE(file, path);
    snprintf(g->name, sizeof(g->name), "%s", name);
    g->n = 0;
    char buf[2048];
    while (fgets(buf, sizeof(buf), file) != NULL) {
        buf[strcspn(buf, "\r\n")] = '\0';
        if (buf[0] == '\0') {
            continue;
        }
        TEST_ASSERT_TRUE(g->n < MAX_FILE_LINES);
        g->line[g->n++] = swap_calib(buf);
    }
    fclose(file);
}

static void unload(golden_t *g)
{
    for (int i = 0; i < g->n; i++) {
        free(g->line[i]);
    }
    g->n = 0;
}

typedef enum { LINE_REQUEST, LINE_REPLY, LINE_EVENT } kind_t;

static kind_t kind(const char *line)
{
    if (strncmp(line, "{\"ev\":", 6) == 0) {
        return LINE_EVENT;
    }
    return fx_has(line, "ok") ? LINE_REPLY : LINE_REQUEST;
}

static bool is_ev(const char *line, const char *ev)
{
    char prefix[48];
    snprintf(prefix, sizeof(prefix), "{\"ev\":\"%s\"", ev);
    return strncmp(line, prefix, strlen(prefix)) == 0;
}

static bool has_cap(const char *hello_reply, const char *cap)
{
    char token[32];
    snprintf(token, sizeof(token), "\"%s\"", cap);
    const char *caps = strstr(hello_reply, "\"caps\":[");
    const char *end = caps != NULL ? strchr(caps, ']') : NULL;
    const char *hit = caps != NULL ? strstr(caps, token) : NULL;
    return hit != NULL && hit < end;
}

/* The device the file talks to: identity from its first hello reply. */
static void boot_device(const golden_t *g, proto_io_t *io, char *fw, char *hw, char *serial)
{
    memset(io, 0, sizeof(*io));
    for (int i = 0; i < g->n; i++) {
        if (kind(g->line[i]) == LINE_REPLY && fx_has(g->line[i], "device")) {
            strcpy(fw, fx_str(g->line[i], "fw"));
            strcpy(hw, fx_str(g->line[i], "hw"));
            strcpy(serial, fx_str(g->line[i], "serial"));
            io->pinmap_verified = !has_cap(g->line[i], "unverified");
            io->log_events = has_cap(g->line[i], "log");
            break;
        }
    }
    io->fw = fw;
    io->hw = hw;
    io->serial = serial;
    rl_config_t cfg;
    rl_config_defaults(&cfg);
    snprintf(cfg.calib, sizeof(cfg.calib), "%s", BUILTIN_BLOCK);
    proto_boot_reason_t reason = PROTO_BOOT_POR;
    if (is_ev(g->line[0], "boot")) {
        const char *r = fx_str(g->line[0], "reason");
        reason = strcmp(r, "wdt") == 0 ? PROTO_BOOT_WDT
                 : strcmp(r, "brownout") == 0 ? PROTO_BOOT_BROWNOUT
                 : strcmp(r, "sw") == 0      ? PROTO_BOOT_SW
                                             : PROTO_BOOT_POR;
    }
    fx_init_io(&fx, &cfg, io, reason);
    fx.skip_logs = true;
    if (!is_ev(g->line[0], "boot")) {
        fx_clear(&fx); /* the connection began after the boot */
    }
}

/* The first device line after index i that matches (an event, or the reply to req_id). */
static const char *find_after(const golden_t *g, int i, const char *ev, int32_t req_id)
{
    for (int k = i + 1; k < g->n; k++) {
        const char *line = g->line[k];
        if (ev != NULL && is_ev(line, ev)) {
            return line;
        }
        if (ev == NULL && kind(line) == LINE_REPLY && !fx_is_null(line, "id") && fx_num(line, "id") == req_id) {
            return line;
        }
    }
    return NULL;
}

/* The `stopped` event that ends the running motion, if the file shows one with this reason. */
static const char *stopped_for_running(const golden_t *g, int i, const char *reason)
{
    const char *stopped = find_after(g, i, "stopped", 0);
    if (stopped == NULL || fx_num(stopped, "ref") != fx.dev.ref || strcmp(fx_str(stopped, "reason"), reason) != 0) {
        return NULL;
    }
    return stopped;
}

static void advance_to_plan_time(double t_s)
{
    fx_advance_to(&fx, proto_motion_start_us(&fx.dev) + llround(t_s * 1e6));
}

/* Before sending request i: let the running motion reach the point the file implies. */
static void prepare(const golden_t *g, int i)
{
    if (proto_active_plan(&fx.dev) == NULL) {
        return;
    }
    const char *req = g->line[i];
    const char *cmd = fx_has(req, "cmd") ? fx_str(req, "cmd") : "";
    if (strcmp(cmd, "stop") == 0 && proto_state(&fx.dev) == PROTO_STATE_MOVING) {
        const char *stopped = stopped_for_running(g, i, "stop");
        if (stopped != NULL) {
            advance_to_plan_time(fx_time_for_net(&fx, fx_num(stopped, "moved_mm"), true));
        }
    } else if (strcmp(cmd, "estop") == 0) {
        const char *stopped = stopped_for_running(g, i, "estop");
        if (stopped != NULL) {
            advance_to_plan_time(fx_time_for_net(&fx, fx_num(stopped, "moved_mm"), false));
        }
    } else if (strcmp(cmd, "status") == 0) {
        const char *reply = find_after(g, i, NULL, (int32_t)fx_num(req, "id"));
        if (reply != NULL && fx_has(reply, "state") && strcmp(fx_str(reply, "state"), "MOVING") == 0) {
            const double net = fx_num(reply, "pos_mm") - fx.dev.start_pos_mm;
            advance_to_plan_time(fx_time_for_net(&fx, net, false));
        }
    }
}

/* The device owes expected line i but has sent nothing yet: make it happen. */
static void provoke(const golden_t *g, int i, const char *where)
{
    const char *line = g->line[i];
    if (kind(line) == LINE_REPLY) {
        TEST_ASSERT_TRUE_MESSAGE(fx_is_null(line, "id"), where); /* a reply to a request: owed already */
        if (strcmp(fx_str(line, "err"), "LINE_TOO_LONG") == 0) {
            char lng[602];
            memset(lng, 'x', 600);
            lng[600] = '\0';
            fx_send(&fx, lng);
        } else {
            fx_send(&fx, "[1,2,3]");
        }
        return;
    }
    if (is_ev(line, "boot")) {
        const char *r = fx_str(line, "reason");
        fx_reboot(&fx, strcmp(r, "wdt") == 0 ? PROTO_BOOT_WDT
                       : strcmp(r, "brownout") == 0 ? PROTO_BOOT_BROWNOUT
                       : strcmp(r, "sw") == 0      ? PROTO_BOOT_SW
                                                   : PROTO_BOOT_POR);
        return;
    }
    if (is_ev(line, "stopped") && proto_active_plan(&fx.dev) != NULL) {
        const char *reason = fx_str(line, "reason");
        const double moved = fx_num(line, "moved_mm");
        if (strcmp(reason, "host_timeout") == 0) {
            /* The last line from the host goes 1.5 s before the ramp down must start. */
            const double t = fx_time_for_net(&fx, moved, true);
            advance_to_plan_time(t - SAFETY_KEEPALIVE_TIMEOUT_MS / 1000.0);
            fx_send_raw(&fx, "\n", 1);
            fx.keepalive = false;
            fx_wait_output(&fx, 5.0);
            fx.keepalive = true;
            return;
        }
        if (strcmp(reason, "timeout") == 0) {
            const double t = fx_time_for_net(&fx, moved, false);
            advance_to_plan_time(t);
            fx.stall_s = t;
            fx_wait_output(&fx, 600.0);
            fx.stall_s = -1.0;
            return;
        }
        if (strcmp(reason, "disconnect") == 0) {
            advance_to_plan_time(fx_time_for_net(&fx, moved, false));
            proto_disconnect(&fx.dev, fx.now_us);
            return;
        }
    }
    fx_wait_output(&fx, 600.0); /* done, the end of a ramped stop */
}

/* `"uptime_ms":<digits>` in actual takes expected's digits (both must be whole numbers). */
static void copy_uptime(const char *expected, char *actual, const char *where)
{
    const char *key = "\"uptime_ms\":";
    const char *e = strstr(expected, key);
    char *a = strstr(actual, key);
    if (e == NULL || a == NULL) {
        return;
    }
    e += strlen(key);
    a += strlen(key);
    const size_t en = strspn(e, "0123456789");
    const size_t an = strspn(a, "0123456789");
    TEST_ASSERT_TRUE_MESSAGE(an > 0, where);
    char rest[PROTO_LINE_MAX + 1];
    snprintf(rest, sizeof(rest), "%s", a + an);
    memcpy(a, e, en);
    strcpy(a + en, rest);
}

static void replay(const char *name)
{
    golden_t g;
    load(&g, name);
    proto_io_t io;
    char fw[32] = "", hw[32] = "", serial[32] = "";
    boot_device(&g, &io, fw, hw, serial);

    for (int i = 0; i < g.n; i++) {
        char where[96];
        snprintf(where, sizeof(where), "%s line %d", name, i + 1);
        const char *line = g.line[i];
        if (kind(line) == LINE_REQUEST) {
            prepare(&g, i);
            fx_send(&fx, line);
            continue;
        }
        if (is_ev(line, "log")) {
            continue;
        }
        if (fx_pending(&fx) == 0) {
            provoke(&g, i, where);
        }
        const char *got = fx_pop(&fx);
        char msg[1200];
        snprintf(msg, sizeof(msg), "%s: the device sent nothing; expected %s", where, line);
        TEST_ASSERT_NOT_NULL_MESSAGE(got, msg);
        char actual[PROTO_LINE_MAX + 1];
        snprintf(actual, sizeof(actual), "%s", got);
        copy_uptime(line, actual, where);
        TEST_ASSERT_EQUAL_STRING_MESSAGE(line, actual, where);
    }
    const char *extra = fx_pop(&fx);
    char msg[700];
    snprintf(msg, sizeof(msg), "%s: the device sent more than the file shows: %s", name, extra ? extra : "");
    TEST_ASSERT_NULL_MESSAGE(extra, msg);
    TEST_ASSERT_FALSE_MESSAGE(fx.drive_on_outside_motion, "the drive was on outside MOVING and STOPPING");
    unload(&g);
}

#define GOLDEN(file, fn)                                                                                    \
    static void fn(void)                                                                                    \
    {                                                                                                       \
        replay(file);                                                                                       \
    }

GOLDEN("advance.ndjson", test_advance)
GOLDEN("config.get.ndjson", test_config_get)
GOLDEN("config.set.ndjson", test_config_set)
GOLDEN("estop.ndjson", test_estop)
GOLDEN("events.ndjson", test_events)
GOLDEN("hello.ndjson", test_hello)
GOLDEN("move.ndjson", test_move)
GOLDEN("ping.ndjson", test_ping)
GOLDEN("rejected.ndjson", test_rejected)
GOLDEN("reset.ndjson", test_reset)
GOLDEN("session.ndjson", test_session)
GOLDEN("status.ndjson", test_status)
GOLDEN("stop.ndjson", test_stop)
GOLDEN("tension.ndjson", test_tension)
GOLDEN("unverified.ndjson", test_unverified)
GOLDEN("zero.ndjson", test_zero)

static const char *const k_replayed[] = {
    "advance.ndjson", "config.get.ndjson", "config.set.ndjson", "estop.ndjson",   "events.ndjson",
    "hello.ndjson",   "move.ndjson",       "ping.ndjson",       "rejected.ndjson", "reset.ndjson",
    "session.ndjson", "status.ndjson",     "stop.ndjson",       "tension.ndjson",  "unverified.ndjson",
    "zero.ndjson",
};

/* Every golden file has a replay above: a new file fails here until it gets one. */
static void test_every_golden_file_is_replayed(void)
{
    DIR *dir = opendir(GOLDEN_DIR);
    TEST_ASSERT_NOT_NULL_MESSAGE(dir, GOLDEN_DIR);
    int files = 0;
    for (struct dirent *e = readdir(dir); e != NULL; e = readdir(dir)) {
        const size_t n = strlen(e->d_name);
        if (n < 7 || strcmp(e->d_name + n - 7, ".ndjson") != 0) {
            continue;
        }
        files++;
        bool found = false;
        for (size_t k = 0; k < sizeof(k_replayed) / sizeof(k_replayed[0]); k++) {
            found = found || strcmp(k_replayed[k], e->d_name) == 0;
        }
        TEST_ASSERT_TRUE_MESSAGE(found, e->d_name);
    }
    closedir(dir);
    TEST_ASSERT_EQUAL_INT((int)(sizeof(k_replayed) / sizeof(k_replayed[0])), files);
}

/* The release builds' hello.fw is PROJECT_VER; the debug build in events.ndjson adds "-dev". */
static void test_fw_matches_project_ver(void)
{
    for (size_t k = 0; k < sizeof(k_replayed) / sizeof(k_replayed[0]); k++) {
        golden_t g;
        load(&g, k_replayed[k]);
        for (int i = 0; i < g.n; i++) {
            if (kind(g.line[i]) == LINE_REPLY && fx_has(g.line[i], "device")) {
                char fw[64];
                snprintf(fw, sizeof(fw), "%s", fx_str(g.line[i], "fw"));
                const bool dev_build = has_cap(g.line[i], "log");
                TEST_ASSERT_EQUAL_STRING_MESSAGE(dev_build ? RL_FW_VERSION "-dev" : RL_FW_VERSION, fw, k_replayed[k]);
            }
        }
        unload(&g);
    }
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_every_golden_file_is_replayed);
    RUN_TEST(test_fw_matches_project_ver);
    RUN_TEST(test_hello);
    RUN_TEST(test_status);
    RUN_TEST(test_move);
    RUN_TEST(test_advance);
    RUN_TEST(test_stop);
    RUN_TEST(test_estop);
    RUN_TEST(test_reset);
    RUN_TEST(test_tension);
    RUN_TEST(test_zero);
    RUN_TEST(test_config_get);
    RUN_TEST(test_config_set);
    RUN_TEST(test_ping);
    RUN_TEST(test_session);
    RUN_TEST(test_events);
    RUN_TEST(test_unverified);
    RUN_TEST(test_rejected);
    return UNITY_END();
}
