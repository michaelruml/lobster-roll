#include "device_fixture.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

#include "cJSON.h"
#include "unity.h"

static void write_line(void *ctx, const char *line, size_t len)
{
    fixture_t *f = ctx;
    TEST_ASSERT_TRUE_MESSAGE(len >= 1 && len <= PROTO_LINE_MAX, "a device line is 1 to 512 bytes");
    TEST_ASSERT_EQUAL_CHAR_MESSAGE('\n', line[len - 1], "a device line ends with \\n");
    TEST_ASSERT_NULL_MESSAGE(memchr(line, '\n', len - 1), "one line, one \\n");
    TEST_ASSERT_TRUE_MESSAGE(f->n_out < FX_MAX_LINES, "fixture output full");
    memcpy(f->out[f->n_out], line, len - 1);
    f->out[f->n_out][len - 1] = '\0';
    f->n_out++;
}

static void save_config(void *ctx, const rl_config_t *cfg)
{
    fixture_t *f = ctx;
    f->nvs = *cfg;
    f->saves++;
}

static void watch_drive(fixture_t *f)
{
    const bool on = proto_drive_on(&f->dev);
    const proto_state_t state = proto_state(&f->dev);
    if (on && state != PROTO_STATE_MOVING && state != PROTO_STATE_STOPPING) {
        f->drive_on_outside_motion = true;
    }
    if (f->drive_on && !on) {
        f->drive_off_us = f->now_us;
    }
    f->drive_on = on;
}

void fx_init_io(fixture_t *f, const rl_config_t *cfg, const proto_io_t *io, proto_boot_reason_t reason)
{
    memset(f, 0, sizeof(*f));
    if (cfg != NULL) {
        f->nvs = *cfg;
    } else {
        rl_config_defaults(&f->nvs);
    }
    f->io = *io;
    f->io.write_line = write_line;
    f->io.save_config = save_config;
    f->io.ctx = f;
    f->stall_s = -1.0;
    f->keepalive = true;
    f->now_us = 1000000; /* boot one second into the virtual clock: uptime starts at 0 anyway */
    f->last_host_line_us = f->now_us;
    proto_init(&f->dev, &f->io, &f->nvs, reason, f->now_us);
    watch_drive(f);
}

void fx_init(fixture_t *f, const rl_config_t *cfg, bool pinmap_verified)
{
    const proto_io_t io = {
        .fw = RL_FW_VERSION,
        .hw = "AIO-A",
        .serial = "F412FA6B1C30",
        .pinmap_verified = pinmap_verified,
    };
    fx_init_io(f, cfg, &io, PROTO_BOOT_POR);
}

void fx_reboot(fixture_t *f, proto_boot_reason_t reason)
{
    proto_init(&f->dev, &f->io, &f->nvs, reason, f->now_us);
    f->stall_s = -1.0;
    f->was_active = false;
    watch_drive(f);
}

void fx_send_raw(fixture_t *f, const void *data, size_t len)
{
    if (memchr(data, '\n', len) != NULL) {
        f->last_host_line_us = f->now_us;
    }
    proto_rx(&f->dev, data, len, f->now_us);
    watch_drive(f);
}

void fx_send(fixture_t *f, const char *line)
{
    char buf[4096];
    const size_t n = strlen(line);
    TEST_ASSERT_TRUE(n + 1 < sizeof(buf));
    memcpy(buf, line, n);
    buf[n] = '\n';
    fx_send_raw(f, buf, n + 1);
}

static void executor(fixture_t *f)
{
    const motion_plan_t *plan = proto_active_plan(&f->dev);
    if (plan == NULL) {
        f->was_active = false;
        return;
    }
    const int64_t start = proto_motion_start_us(&f->dev);
    if (!f->was_active || start != f->plan_start_us) {
        f->plan_start_us = start;
        f->steps[0] = f->steps[1] = 0;
    }
    double t = fmin((double)(f->now_us - start) / 1e6, plan->duration_s);
    if (f->stall_s >= 0.0) {
        t = fmin(t, f->stall_s);
    }
    int32_t target[MOTION_NIP_COUNT];
    motion_plan_targets(plan, t, target);
    if (target[0] != f->steps[0] || target[1] != f->steps[1]) {
        f->last_step_us = f->now_us;
        f->steps[0] = target[0];
        f->steps[1] = target[1];
    }
    if (f->stall_s < 0.0 && plan->n_legs > 0 && t >= plan->leg[plan->n_legs - 1].t0_s) {
        int32_t final[MOTION_NIP_COUNT];
        motion_plan_targets(plan, plan->duration_s, final);
        if (final[0] == target[0] && final[1] == target[1]) {
            t = plan->duration_s; /* the last step is made: the motion is over */
        }
    }
    proto_motion_progress(&f->dev, t, f->now_us);
    f->was_active = proto_active_plan(&f->dev) != NULL;
}

static void tick(fixture_t *f, int64_t to_us)
{
    f->now_us = to_us;
    if (f->keepalive && f->now_us - f->last_host_line_us >= FX_KEEPALIVE_US) {
        fx_send_raw(f, "\n", 1);
    }
    executor(f);
    proto_tick(&f->dev, f->now_us);
    watch_drive(f);
}

void fx_advance_to(fixture_t *f, int64_t t_us)
{
    while (f->now_us < t_us) {
        const int64_t next = f->now_us + FX_TICK_US;
        tick(f, next < t_us ? next : t_us);
    }
}

void fx_advance_ms(fixture_t *f, double ms)
{
    fx_advance_to(f, f->now_us + llround(ms * 1000.0));
}

bool fx_wait_output(fixture_t *f, double max_s)
{
    const int64_t end = f->now_us + llround(max_s * 1e6);
    while (fx_pending(f) == 0 && f->now_us < end) {
        tick(f, f->now_us + FX_TICK_US);
    }
    return fx_pending(f) > 0;
}

bool fx_run(fixture_t *f, double max_s)
{
    const int64_t end = f->now_us + llround(max_s * 1e6);
    while (proto_active_plan(&f->dev) != NULL && f->now_us < end) {
        tick(f, f->now_us + FX_TICK_US);
    }
    return proto_active_plan(&f->dev) == NULL;
}

int fx_pending(const fixture_t *f)
{
    int n = 0;
    for (int i = f->head; i < f->n_out; i++) {
        if (!(f->skip_logs && strncmp(f->out[i], "{\"ev\":\"log\"", 11) == 0)) {
            n++;
        }
    }
    return n;
}

const char *fx_pop(fixture_t *f)
{
    while (f->head < f->n_out) {
        const char *line = f->out[f->head++];
        if (!(f->skip_logs && strncmp(line, "{\"ev\":\"log\"", 11) == 0)) {
            return line;
        }
    }
    return NULL;
}

void fx_clear(fixture_t *f)
{
    f->head = f->n_out;
}

const char *fx_request(fixture_t *f, const char *line)
{
    fx_send(f, line);
    const char *reply = fx_pop(f);
    TEST_ASSERT_NOT_NULL_MESSAGE(reply, line);
    return reply;
}

static double net_at(const motion_plan_t *plan, double t, bool ramped)
{
    double net = motion_plan_net_mm(plan, t);
    if (ramped && t > 1e-6) {
        const double v = (net - motion_plan_net_mm(plan, t - 1e-6)) / 1e-6;
        net += copysign(v * v / (2.0 * plan->accel_mm_s2), v);
    }
    return net;
}

double fx_time_for_net(const fixture_t *f, double x_mm, bool ramped)
{
    const motion_plan_t *plan = proto_active_plan(&f->dev);
    TEST_ASSERT_NOT_NULL_MESSAGE(plan, "no motion runs");
    const double sign = x_mm >= 0.0 ? 1.0 : -1.0;
    double lo = f->dev.exec_s;
    double hi = plan->duration_s;
    for (int i = 0; i < 80; i++) {
        const double mid = (lo + hi) / 2.0;
        if (sign * net_at(plan, mid, ramped) >= sign * x_mm) {
            hi = mid;
        } else {
            lo = mid;
        }
    }
    return hi;
}

static cJSON *field(const char *line, const char *key, cJSON **root)
{
    *root = cJSON_Parse(line);
    TEST_ASSERT_NOT_NULL_MESSAGE(*root, line);
    return cJSON_GetObjectItemCaseSensitive(*root, key);
}

double fx_num(const char *line, const char *key)
{
    cJSON *root;
    const cJSON *item = field(line, key, &root);
    TEST_ASSERT_TRUE_MESSAGE(cJSON_IsNumber(item), key);
    const double v = item->valuedouble;
    cJSON_Delete(root);
    return v;
}

const char *fx_str(const char *line, const char *key)
{
    static char buf[PROTO_LINE_MAX + 1];
    cJSON *root;
    const cJSON *item = field(line, key, &root);
    TEST_ASSERT_TRUE_MESSAGE(cJSON_IsString(item), key);
    snprintf(buf, sizeof(buf), "%s", item->valuestring);
    cJSON_Delete(root);
    return buf;
}

bool fx_has(const char *line, const char *key)
{
    cJSON *root;
    const bool has = field(line, key, &root) != NULL;
    cJSON_Delete(root);
    return has;
}

bool fx_is_null(const char *line, const char *key)
{
    cJSON *root;
    const bool is_null = cJSON_IsNull(field(line, key, &root));
    cJSON_Delete(root);
    return is_null;
}

bool fx_bool(const char *line, const char *key)
{
    cJSON *root;
    const cJSON *item = field(line, key, &root);
    TEST_ASSERT_TRUE_MESSAGE(cJSON_IsBool(item), key);
    const bool v = cJSON_IsTrue(item);
    cJSON_Delete(root);
    return v;
}
