/*
 * The device side of protocol v1.0: framing, request parsing, the state machine (SPEC §10), every
 * command (§5), event (§6) and error code (§7), and the safety rules of §9 through components/safety.
 * It follows the simulator (lobster_roll/sim/robolobster.py, SimRobolobster), the executable
 * reference; the error messages are the golden files' (protocol/examples/v1.0/).
 */
#include "protocol.h"

#include <math.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cJSON.h"

#define MAX_AFTER 4 /* events one request can cause after its reply: estop + stopped, done, log */

/* --- Output ----------------------------------------------------------------------------------- */

static void add_number(cJSON *obj, const char *key, double value)
{
    char buf[40];
    cJSON_AddRawToObject(obj, key, proto_fmt_number(value, buf, sizeof(buf)));
}

static void add_int(cJSON *obj, const char *key, long long value)
{
    char buf[24];
    snprintf(buf, sizeof(buf), "%lld", value);
    cJSON_AddRawToObject(obj, key, buf);
}

static void add_id(cJSON *obj, int32_t id)
{
    if (id > 0) {
        add_int(obj, "id", id);
    } else {
        cJSON_AddNullToObject(obj, "id");
    }
}

/* The line for obj, '\n' included, into buf; its length, or 0 when it does not fit in one line. */
static size_t render(const cJSON *obj, char *buf)
{
    char *text = cJSON_PrintUnformatted(obj);
    if (text == NULL) {
        return 0;
    }
    const size_t n = strlen(text);
    size_t len = 0;
    if (n + 1 <= PROTO_LINE_MAX) {
        memcpy(buf, text, n);
        buf[n] = '\n';
        len = n + 1;
    }
    cJSON_free(text);
    return len;
}

static cJSON *error_reply(int32_t id, proto_err_t err, const char *fmt, ...)
    __attribute__((format(printf, 3, 4)));

/* Send one message and free it. A message over the line cap is never sent; a reply is replaced by
 * an error reply (in practice unreachable: config.set refuses a calib block it could not echo). */
static void send_msg(proto_device_t *dev, cJSON *obj)
{
    if (obj == NULL) {
        return;
    }
    char line[PROTO_LINE_MAX];
    size_t len = render(obj, line);
    if (len == 0) {
        const cJSON *id = cJSON_GetObjectItemCaseSensitive(obj, "id");
        if (id != NULL) {
            cJSON *err = error_reply(cJSON_IsNumber(id) ? (int32_t)id->valuedouble : 0, PROTO_ERR_BAD_ARG,
                                     "reply over %d bytes", PROTO_LINE_MAX);
            len = render(err, line);
            cJSON_Delete(err);
        }
    }
    cJSON_Delete(obj);
    if (len > 0 && dev->io.write_line != NULL) {
        dev->io.write_line(dev->io.ctx, line, len);
    }
}

static cJSON *ok_reply(int32_t id)
{
    cJSON *obj = cJSON_CreateObject();
    add_id(obj, id);
    cJSON_AddTrueToObject(obj, "ok");
    return obj;
}

static cJSON *error_reply(int32_t id, proto_err_t err, const char *fmt, ...)
{
    char msg[160];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(msg, sizeof(msg), fmt, ap);
    va_end(ap);
    cJSON *obj = cJSON_CreateObject();
    add_id(obj, id);
    cJSON_AddFalseToObject(obj, "ok");
    cJSON_AddStringToObject(obj, "err", proto_err_name(err));
    cJSON_AddStringToObject(obj, "msg", msg);
    return obj;
}

static cJSON *event(const char *ev)
{
    cJSON *obj = cJSON_CreateObject();
    cJSON_AddStringToObject(obj, "ev", ev);
    return obj;
}

static cJSON *log_event(const proto_device_t *dev, const char *level, const char *fmt, ...)
    __attribute__((format(printf, 3, 4)));

/* A `log` event (debug builds only, SPEC §6), or NULL. */
static cJSON *log_event(const proto_device_t *dev, const char *level, const char *fmt, ...)
{
    if (!dev->io.log_events) {
        return NULL;
    }
    char msg[160];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(msg, sizeof(msg), fmt, ap);
    va_end(ap);
    cJSON *obj = event("log");
    cJSON_AddStringToObject(obj, "level", level);
    cJSON_AddStringToObject(obj, "msg", msg);
    return obj;
}

static const char *stop_reason_name(proto_stop_reason_t reason)
{
    switch (reason) {
    case PROTO_STOP_STOP: return "stop";
    case PROTO_STOP_ESTOP: return "estop";
    case PROTO_STOP_HOST_TIMEOUT: return "host_timeout";
    case PROTO_STOP_TIMEOUT: return "timeout";
    case PROTO_STOP_DISCONNECT: return "disconnect";
    case PROTO_STOP_NONE: break;
    }
    return "?";
}

static cJSON *motion_event(const char *ev, int32_t ref, double moved_mm, double pos_mm)
{
    cJSON *obj = event(ev);
    add_int(obj, "ref", ref);
    add_number(obj, "moved_mm", moved_mm);
    add_number(obj, "pos_mm", pos_mm);
    return obj;
}

static cJSON *stopped_event(int32_t ref, double moved_mm, double pos_mm, proto_stop_reason_t reason)
{
    cJSON *obj = motion_event("stopped", ref, moved_mm, pos_mm);
    cJSON_AddStringToObject(obj, "reason", stop_reason_name(reason));
    return obj;
}

static cJSON *fault_event(proto_err_t code, const char *msg)
{
    cJSON *obj = event("fault");
    cJSON_AddStringToObject(obj, "code", proto_err_name(code));
    cJSON_AddStringToObject(obj, "msg", msg);
    return obj;
}

/* --- Motion ----------------------------------------------------------------------------------- */

static double round_mm(const proto_device_t *dev, double mm)
{
    return motion_round_mm(&dev->calib, mm);
}

/* The running motion ran out: done, or the end of a ramped stop (SPEC §10.1). */
static void motion_finish(proto_device_t *dev)
{
    motion_plan_t *plan = &dev->plan;
    const proto_stop_reason_t reason = dev->reason;
    motion_commit(&dev->motion, plan, plan->duration_s);
    dev->active = false;
    dev->plan_gen++;
    safety_motion_end(&dev->safety);
    const double moved = reason == PROTO_STOP_NONE ? plan->moved_mm : round_mm(dev, motion_plan_net_mm(plan, plan->duration_s));
    dev->pos_mm = round_mm(dev, dev->start_pos_mm + moved);
    if (reason == PROTO_STOP_NONE) {
        dev->state = PROTO_STATE_IDLE;
        send_msg(dev, motion_event("done", dev->ref, moved, dev->pos_mm));
        return;
    }
    send_msg(dev, stopped_event(dev->ref, moved, dev->pos_mm, reason));
    if (reason == PROTO_STOP_HOST_TIMEOUT) {
        dev->state = PROTO_STATE_FAULT;
        dev->fault = PROTO_ERR_HOST_TIMEOUT;
        send_msg(dev, fault_event(PROTO_ERR_HOST_TIMEOUT, "no line from the host for 1.5 s"));
    } else {
        dev->state = PROTO_STATE_IDLE;
    }
}

/* Stop the running motion at once, no ramp (e-stop, disconnect, time limit). Returns the `stopped`
 * event for the caller to send. */
static cJSON *motion_halt(proto_device_t *dev, proto_stop_reason_t reason, proto_state_t state)
{
    motion_plan_t *plan = &dev->plan;
    const double t = dev->exec_s;
    motion_plan_cut(plan, t, 0.0);
    motion_commit(&dev->motion, plan, t);
    dev->active = false;
    dev->plan_gen++;
    safety_motion_end(&dev->safety);
    const double moved = round_mm(dev, motion_plan_net_mm(plan, t));
    dev->pos_mm = round_mm(dev, dev->start_pos_mm + moved);
    dev->state = state;
    return stopped_event(dev->ref, moved, dev->pos_mm, reason);
}

/* A ramped stop (stop, keep-alive lapse). A stop already under way keeps its ramp; the reason is
 * the latest one, so a keep-alive lapse during a stop still ends in FAULT (as the simulator). */
static void motion_ramp_down(proto_device_t *dev, proto_stop_reason_t reason)
{
    if (dev->reason == PROTO_STOP_NONE) {
        motion_plan_cut(&dev->plan, dev->exec_s, dev->plan.accel_mm_s2);
        dev->plan_gen++;
    }
    dev->reason = reason;
    dev->state = PROTO_STATE_STOPPING;
}

/* Fill in the reply to an accepted motion and start it; a plan with nothing to do is done at once. */
static void motion_begin(proto_device_t *dev, int32_t ref, const motion_plan_t *plan, cJSON *reply,
                         cJSON **after, int *n_after, int64_t now_us)
{
    cJSON_AddStringToObject(reply, "state", proto_state_name(PROTO_STATE_MOVING));
    add_int(reply, "eta_ms", plan->eta_ms);
    add_number(reply, "moved_mm", plan->moved_mm);
    if (plan->n_legs == 0) {
        after[(*n_after)++] = motion_event("done", ref, plan->moved_mm, dev->pos_mm);
        return;
    }
    dev->active = true;
    dev->ref = ref;
    dev->plan = *plan;
    dev->start_us = now_us;
    dev->start_pos_mm = dev->pos_mm;
    dev->exec_s = 0.0;
    dev->reason = PROTO_STOP_NONE;
    dev->plan_gen++;
    dev->state = PROTO_STATE_MOVING;
    safety_motion_begin(&dev->safety, now_us, plan->duration_s);
}

/* --- Requests --------------------------------------------------------------------------------- */

typedef struct {
    proto_device_t *dev;
    const cJSON *req;
    int32_t id;
    int64_t now_us;
    cJSON *after[MAX_AFTER];
    int n_after;
} req_t;

typedef enum { ARG_ABSENT, ARG_OK, ARG_BAD } arg_t;

static const cJSON *arg(const req_t *r, const char *name)
{
    return cJSON_GetObjectItemCaseSensitive(r->req, name);
}

/* A JSON number (not a boolean, not null). */
static arg_t opt_number(const req_t *r, const char *name, double *out)
{
    const cJSON *item = arg(r, name);
    if (item == NULL) {
        return ARG_ABSENT;
    }
    if (!cJSON_IsNumber(item) || !isfinite(item->valuedouble)) {
        return ARG_BAD;
    }
    *out = item->valuedouble;
    return ARG_OK;
}

static void push_after(req_t *r, cJSON *ev)
{
    if (ev != NULL && r->n_after < MAX_AFTER) {
        r->after[r->n_after++] = ev;
    }
}

/* SPEC §7's order after BAD_ARG, for the motion commands: NOT_CONFIGURED (unverified), then the
 * state (ESTOP, FAULT, BUSY). */
static cJSON *state_refused(const req_t *r)
{
    const proto_device_t *dev = r->dev;
    switch (dev->state) {
    case PROTO_STATE_ESTOP:
        return error_reply(r->id, PROTO_ERR_ESTOP, "e-stop is latched; send reset");
    case PROTO_STATE_FAULT:
        return error_reply(r->id, PROTO_ERR_FAULT, "in FAULT (%s); send reset", proto_err_name(dev->fault));
    case PROTO_STATE_MOVING:
    case PROTO_STATE_STOPPING:
        return error_reply(r->id, PROTO_ERR_BUSY, "a move is running");
    case PROTO_STATE_IDLE:
        break;
    }
    return NULL;
}

static cJSON *motion_refused(const req_t *r)
{
    if (!r->dev->io.pinmap_verified) {
        return error_reply(r->id, PROTO_ERR_NOT_CONFIGURED, "film transport not verified on the bench");
    }
    return state_refused(r);
}

/* A plan the planner refused, as a reply (the protocol layer has checked the arguments and the caps
 * already, so this is a backstop). */
static cJSON *plan_refused(const req_t *r, motion_err_t err)
{
    switch (err) {
    case MOTION_ERR_LIMIT: return error_reply(r->id, PROTO_ERR_LIMIT, "over the cap");
    case MOTION_ERR_NOT_CONFIGURED: return error_reply(r->id, PROTO_ERR_NOT_CONFIGURED, "pitch_mm is not set");
    default: return error_reply(r->id, PROTO_ERR_BAD_ARG, "the move cannot be planned");
    }
}

static bool proto_major(const char *proto, unsigned long *major)
{
    /* "major.minor": (0|[1-9][0-9]*)\.(0|[1-9][0-9]*) */
    const char *p = proto;
    for (int part = 0; part < 2; part++) {
        const char *start = p;
        while (*p >= '0' && *p <= '9') {
            p++;
        }
        if (p == start || (*start == '0' && p - start > 1)) {
            return false;
        }
        if (part == 0) {
            if (*p != '.') {
                return false;
            }
            *major = strtoul(start, NULL, 10);
            p++;
        }
    }
    return *p == '\0';
}

static cJSON *cmd_hello(req_t *r)
{
    proto_device_t *dev = r->dev;
    const cJSON *proto = arg(r, "proto");
    if (proto == NULL) {
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "proto is required");
    }
    if (!cJSON_IsString(proto)) {
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "proto must be a string");
    }
    unsigned long major = 0;
    if (!proto_major(proto->valuestring, &major)) {
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "proto must be major.minor");
    }
    const cJSON *client = arg(r, "client");
    if (client == NULL) {
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "client is required");
    }
    if (!cJSON_IsString(client) || proto_utf8_chars(client->valuestring) > PROTO_MAX_CLIENT) {
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "client must be a string of at most %d characters",
                           PROTO_MAX_CLIENT);
    }
    if (major != PROTO_VERSION_MAJOR) {
        cJSON *err = error_reply(r->id, PROTO_ERR_PROTO_VERSION, "device speaks %s", PROTO_VERSION);
        cJSON_AddStringToObject(err, "proto", PROTO_VERSION);
        return err;
    }
    cJSON *reply = ok_reply(r->id);
    cJSON_AddStringToObject(reply, "device", PROTO_DEVICE_NAME);
    cJSON_AddStringToObject(reply, "fw", dev->io.fw);
    cJSON_AddStringToObject(reply, "proto", PROTO_VERSION);
    cJSON_AddStringToObject(reply, "hw", dev->io.hw);
    cJSON_AddStringToObject(reply, "serial", dev->io.serial);
    static const char *const caps[] = {"status", "move",   "raw",  "advance", "stop", "estop",
                                       "reset",  "tension", "zero", "config",  "ping"};
    cJSON *list = cJSON_AddArrayToObject(reply, "caps");
    for (size_t i = 0; i < sizeof(caps) / sizeof(caps[0]); i++) {
        cJSON_AddItemToArray(list, cJSON_CreateString(caps[i]));
    }
    if (dev->io.log_events) {
        cJSON_AddItemToArray(list, cJSON_CreateString("log"));
    }
    if (!dev->io.pinmap_verified) {
        cJSON_AddItemToArray(list, cJSON_CreateString("unverified"));
    }
    cJSON_AddBoolToObject(reply, "calibrated", dev->cfg.calibrated);
    cJSON *limits = cJSON_AddObjectToObject(reply, "limits");
    add_int(limits, "max_move_mm", (long long)RL_LIMIT_MAX_MOVE_MM);
    add_int(limits, "max_speed_mm_s", (long long)RL_LIMIT_MAX_SPEED_MM_S);
    add_int(limits, "max_tension_mm", (long long)RL_LIMIT_MAX_TENSION_MM);
    cJSON *pitch = cJSON_AddArrayToObject(limits, "pitch_mm");
    cJSON_AddItemToArray(pitch, cJSON_CreateNumber(RL_LIMIT_PITCH_MIN_MM));
    cJSON_AddItemToArray(pitch, cJSON_CreateNumber(RL_LIMIT_PITCH_MAX_MM));
    push_after(r, log_event(dev, "info", "host %s connected", client->valuestring));
    return reply;
}

static cJSON *cmd_status(req_t *r)
{
    const proto_device_t *dev = r->dev;
    cJSON *reply = ok_reply(r->id);
    cJSON_AddStringToObject(reply, "state", proto_state_name(dev->state));
    add_number(reply, "pos_mm", proto_pos_mm(dev));
    cJSON_AddBoolToObject(reply, "zeroed", dev->zeroed);
    cJSON_AddStringToObject(reply, "drive", proto_drive_on(dev) ? "on" : "off");
    if (dev->state == PROTO_STATE_FAULT) {
        cJSON_AddStringToObject(reply, "fault", proto_err_name(dev->fault));
    } else {
        cJSON_AddNullToObject(reply, "fault");
    }
    cJSON_AddBoolToObject(reply, "calibrated", dev->cfg.calibrated);
    add_int(reply, "uptime_ms", (r->now_us - dev->boot_us) / 1000);
    return reply;
}

static cJSON *cmd_move(req_t *r)
{
    proto_device_t *dev = r->dev;
    double mm = 0.0;
    double speed = dev->cfg.cruise_mm_s;
    switch (opt_number(r, "mm", &mm)) {
    case ARG_ABSENT: return error_reply(r->id, PROTO_ERR_BAD_ARG, "mm is required");
    case ARG_BAD: return error_reply(r->id, PROTO_ERR_BAD_ARG, "mm must be a number");
    case ARG_OK: break;
    }
    const arg_t has_speed = opt_number(r, "speed_mm_s", &speed);
    if (has_speed == ARG_BAD) {
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "speed_mm_s must be a number");
    }
    if (has_speed == ARG_OK && !(speed > 0.0)) {
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "speed_mm_s must be above 0");
    }
    bool raw = false;
    const cJSON *raw_item = arg(r, "raw");
    if (raw_item != NULL) {
        if (!cJSON_IsBool(raw_item)) {
            return error_reply(r->id, PROTO_ERR_BAD_ARG, "raw must be true or false");
        }
        raw = cJSON_IsTrue(raw_item);
    }
    cJSON *refused = motion_refused(r);
    if (refused != NULL) {
        return refused;
    }
    if (!safety_move_cap_ok(mm, false)) {
        return error_reply(r->id, PROTO_ERR_LIMIT, "|mm| %g is above max_move_mm %g", fabs(mm), RL_LIMIT_MAX_MOVE_MM);
    }
    if (!safety_move_cap_ok(mm, raw)) {
        return error_reply(r->id, PROTO_ERR_LIMIT, "a raw move is limited to %g mm", RL_LIMIT_RAW_MOVE_MM);
    }
    motion_plan_t plan;
    const motion_err_t err = motion_plan_move(&dev->motion, &dev->cfg, &dev->calib, mm, speed, raw, &plan);
    if (err != MOTION_OK) {
        return plan_refused(r, err);
    }
    cJSON *reply = ok_reply(r->id);
    motion_begin(dev, r->id, &plan, reply, r->after, &r->n_after, r->now_us);
    return reply;
}

static cJSON *cmd_advance(req_t *r)
{
    proto_device_t *dev = r->dev;
    double frames = 1.0;
    const arg_t has_frames = opt_number(r, "frames", &frames);
    if (has_frames == ARG_BAD || (has_frames == ARG_OK && (frames < 1.0 || frames != floor(frames)))) {
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "frames must be an integer of at least 1");
    }
    cJSON *refused = motion_refused(r);
    if (refused != NULL) {
        return refused;
    }
    if (dev->cfg.pitch_set && !safety_move_cap_ok(frames * dev->cfg.pitch_mm, false)) {
        return error_reply(r->id, PROTO_ERR_LIMIT, "%.0f frames of %g mm is above max_move_mm %g", frames,
                           dev->cfg.pitch_mm, RL_LIMIT_MAX_MOVE_MM);
    }
    if (!dev->cfg.pitch_set) {
        return error_reply(r->id, PROTO_ERR_NOT_CONFIGURED, "pitch_mm is not set");
    }
    motion_plan_t plan;
    const motion_err_t err = motion_plan_advance(&dev->motion, &dev->cfg, &dev->calib, (long)frames, &plan);
    if (err != MOTION_OK) {
        return plan_refused(r, err);
    }
    cJSON *reply = ok_reply(r->id);
    motion_begin(dev, r->id, &plan, reply, r->after, &r->n_after, r->now_us);
    return reply;
}

static cJSON *cmd_tension(req_t *r)
{
    proto_device_t *dev = r->dev;
    double mm = dev->cfg.pretension_mm;
    const arg_t has_mm = opt_number(r, "mm", &mm);
    if (has_mm == ARG_BAD) {
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "mm must be a number");
    }
    if (has_mm == ARG_OK && !(mm > 0.0)) {
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "mm must be above 0");
    }
    cJSON *refused = motion_refused(r);
    if (refused != NULL) {
        return refused;
    }
    if (!safety_tension_cap_ok(mm)) {
        return error_reply(r->id, PROTO_ERR_LIMIT, "tension mm %g is above max_tension_mm %g", mm,
                           RL_LIMIT_MAX_TENSION_MM);
    }
    motion_plan_t plan;
    const motion_err_t err = motion_plan_tension(&dev->motion, &dev->cfg, &dev->calib, mm, &plan);
    if (err != MOTION_OK) {
        return plan_refused(r, err);
    }
    cJSON *reply = ok_reply(r->id);
    motion_begin(dev, r->id, &plan, reply, r->after, &r->n_after, r->now_us);
    return reply;
}

static cJSON *state_reply(const req_t *r)
{
    cJSON *reply = ok_reply(r->id);
    cJSON_AddStringToObject(reply, "state", proto_state_name(r->dev->state));
    return reply;
}

static cJSON *cmd_stop(req_t *r)
{
    if (r->dev->state == PROTO_STATE_MOVING) {
        motion_ramp_down(r->dev, PROTO_STOP_STOP);
    }
    return state_reply(r);
}

static cJSON *cmd_estop(req_t *r)
{
    proto_device_t *dev = r->dev;
    cJSON *stopped = dev->active ? motion_halt(dev, PROTO_STOP_ESTOP, PROTO_STATE_ESTOP) : NULL;
    safety_estop(&dev->safety);
    dev->state = PROTO_STATE_ESTOP;
    dev->fault = PROTO_ERR_NONE;
    cJSON *ev = event("estop");
    add_number(ev, "pos_mm", dev->pos_mm);
    push_after(r, ev); /* the estop event first, then the motion's stopped (SPEC §6) */
    push_after(r, stopped);
    return state_reply(r);
}

static cJSON *cmd_reset(req_t *r)
{
    proto_device_t *dev = r->dev;
    if (dev->state == PROTO_STATE_MOVING || dev->state == PROTO_STATE_STOPPING) {
        return error_reply(r->id, PROTO_ERR_BUSY, "a move is running");
    }
    if (dev->state == PROTO_STATE_ESTOP || dev->state == PROTO_STATE_FAULT) {
        safety_reset(&dev->safety);
        dev->state = PROTO_STATE_IDLE;
        dev->fault = PROTO_ERR_NONE;
        dev->pos_mm = 0.0; /* an e-stop skips the ramp: the old position is void (SPEC §5.7) */
        dev->zeroed = false;
    }
    cJSON *reply = state_reply(r);
    add_number(reply, "pos_mm", dev->pos_mm);
    return reply;
}

static cJSON *cmd_zero(req_t *r)
{
    cJSON *refused = state_refused(r);
    if (refused != NULL) {
        return refused;
    }
    r->dev->pos_mm = 0.0;
    r->dev->zeroed = true;
    cJSON *reply = ok_reply(r->id);
    add_number(reply, "pos_mm", 0.0);
    return reply;
}

static cJSON *config_key(const req_t *r, rl_cfg_key_t *key)
{
    const cJSON *item = arg(r, "key");
    if (item == NULL) {
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "key is required");
    }
    if (!cJSON_IsString(item)) {
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "key must be a string");
    }
    *key = rl_cfg_key_from_name(item->valuestring);
    if (*key == RL_CFG_UNKNOWN) {
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "unknown key %.60s", item->valuestring);
    }
    return NULL;
}

static double *config_number(rl_config_t *cfg, rl_cfg_key_t key)
{
    switch (key) {
    case RL_CFG_PITCH_MM: return &cfg->pitch_mm;
    case RL_CFG_CRUISE_MM_S: return &cfg->cruise_mm_s;
    case RL_CFG_ACCEL_MM_S2: return &cfg->accel_mm_s2;
    case RL_CFG_BACKLASH_MM: return &cfg->backlash_mm;
    case RL_CFG_PRETENSION_MM: return &cfg->pretension_mm;
    case RL_CFG_LEAD_PCT: return &cfg->lead_pct;
    default: return NULL;
    }
}

static cJSON *config_reply(const req_t *r, rl_cfg_key_t key)
{
    const rl_config_t *cfg = &r->dev->cfg;
    cJSON *reply = ok_reply(r->id);
    cJSON_AddStringToObject(reply, "key", rl_cfg_key_name(key));
    if (key == RL_CFG_CALIB) {
        cJSON_AddStringToObject(reply, "value", cfg->calib);
    } else if (key == RL_CFG_PITCH_MM && !cfg->pitch_set) {
        cJSON_AddNullToObject(reply, "value");
    } else {
        add_number(reply, "value", *config_number((rl_config_t *)cfg, key));
    }
    return reply;
}

static cJSON *cmd_config_get(req_t *r)
{
    rl_cfg_key_t key;
    cJSON *bad = config_key(r, &key);
    return bad != NULL ? bad : config_reply(r, key);
}

/* Why a number is out of range for a setting (SPEC §5.10), in the golden files' words. */
static cJSON *config_range_error(const req_t *r, rl_cfg_key_t key, double value)
{
    const char *name = rl_cfg_key_name(key);
    switch (key) {
    case RL_CFG_PITCH_MM:
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "pitch_mm %g is outside limits.pitch_mm [%g, %g]", value,
                           RL_LIMIT_PITCH_MIN_MM, RL_LIMIT_PITCH_MAX_MM);
    case RL_CFG_CRUISE_MM_S:
        if (value <= 0.0) {
            return error_reply(r->id, PROTO_ERR_BAD_ARG, "%s must be above 0", name);
        }
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "%s must be at most %g", name, RL_LIMIT_MAX_SPEED_MM_S);
    case RL_CFG_ACCEL_MM_S2:
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "%s must be above 0 and at most %g", name,
                           RL_LIMIT_MAX_ACCEL_MM_S2);
    case RL_CFG_BACKLASH_MM:
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "%s must be 0 to %g", name, RL_LIMIT_MAX_BACKLASH_MM);
    case RL_CFG_PRETENSION_MM:
        if (value < 0.0) {
            return error_reply(r->id, PROTO_ERR_BAD_ARG, "%s must be at least 0", name);
        }
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "%s must be at most %g", name, RL_LIMIT_MAX_TENSION_MM);
    case RL_CFG_LEAD_PCT:
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "%s must be 0 to %g", name, RL_LIMIT_MAX_LEAD_PCT);
    default:
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "%s is out of range", name);
    }
}

/* Whether a config.set reply carrying this calib block fits in one line. */
static bool calib_reply_fits(int32_t id, const char *block)
{
    cJSON *reply = ok_reply(id);
    cJSON_AddStringToObject(reply, "key", "calib");
    cJSON_AddStringToObject(reply, "value", block);
    char line[PROTO_LINE_MAX];
    const bool fits = render(reply, line) > 0;
    cJSON_Delete(reply);
    return fits;
}

static cJSON *cmd_config_set(req_t *r)
{
    proto_device_t *dev = r->dev;
    rl_cfg_key_t key;
    cJSON *bad = config_key(r, &key);
    if (bad != NULL) {
        return bad;
    }
    const char *name = rl_cfg_key_name(key);
    const cJSON *value = arg(r, "value");
    if (value == NULL) {
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "value is required");
    }
    motion_calib_t calib;
    double calib_backlash_mm = 0.0;
    if (key == RL_CFG_CALIB) {
        if (!cJSON_IsString(value)) {
            return error_reply(r->id, PROTO_ERR_BAD_ARG, "calib must be a string");
        }
        const char *block = value->valuestring;
        if (proto_utf8_chars(block) > RL_CALIB_MAX_LEN || strlen(block) > RL_CALIB_MAX_LEN ||
            !calib_reply_fits(r->id, block)) {
            return error_reply(r->id, PROTO_ERR_BAD_ARG, "calib must be at most %d characters", RL_CALIB_MAX_LEN);
        }
        const char *why = NULL;
        if (!proto_calib_parse(block, &calib, &calib_backlash_mm, &why)) {
            return error_reply(r->id, PROTO_ERR_BAD_ARG, "calib block not readable: %s", why);
        }
    } else if (key == RL_CFG_PITCH_MM && cJSON_IsNull(value)) {
        /* pitch_mm may be unset again */
    } else if (!cJSON_IsNumber(value) || !isfinite(value->valuedouble)) {
        return error_reply(r->id, PROTO_ERR_BAD_ARG, "%s must be a number%s", name,
                           key == RL_CFG_PITCH_MM ? " or null" : "");
    } else if (!rl_cfg_number_ok(key, value->valuedouble)) {
        return config_range_error(r, key, value->valuedouble);
    }
    if (dev->state == PROTO_STATE_MOVING || dev->state == PROTO_STATE_STOPPING) {
        return error_reply(r->id, PROTO_ERR_BUSY, "a move is running");
    }
    if (key == RL_CFG_CALIB) {
        snprintf(dev->cfg.calib, sizeof(dev->cfg.calib), "%s", value->valuestring);
        dev->cfg.calibrated = true;
        dev->calib = calib;
        dev->cfg.backlash_mm = calib_backlash_mm; /* the measured backlash (protocol/CALIB.md) */
    } else if (key == RL_CFG_PITCH_MM && cJSON_IsNull(value)) {
        dev->cfg.pitch_set = false;
        dev->cfg.pitch_mm = 0.0;
    } else {
        *config_number(&dev->cfg, key) = value->valuedouble;
        if (key == RL_CFG_PITCH_MM) {
            dev->cfg.pitch_set = true;
        }
    }
    if (dev->io.save_config != NULL) {
        dev->io.save_config(dev->io.ctx, &dev->cfg);
    }
    return config_reply(r, key);
}

static cJSON *cmd_ping(req_t *r)
{
    cJSON *reply = ok_reply(r->id);
    cJSON_AddTrueToObject(reply, "pong");
    return reply;
}

static const struct {
    const char *name;
    cJSON *(*run)(req_t *r);
} k_commands[] = {
    {"hello", cmd_hello},   {"status", cmd_status},         {"move", cmd_move},
    {"advance", cmd_advance}, {"stop", cmd_stop},           {"estop", cmd_estop},
    {"reset", cmd_reset},   {"tension", cmd_tension},       {"zero", cmd_zero},
    {"config.get", cmd_config_get}, {"config.set", cmd_config_set}, {"ping", cmd_ping},
};

/* The integer id of a request, or 0 when it has none the device can echo (SPEC §2.2). */
static int32_t request_id(const cJSON *req)
{
    const cJSON *id = cJSON_GetObjectItemCaseSensitive(req, "id");
    if (!cJSON_IsNumber(id)) {
        return 0;
    }
    const double v = id->valuedouble;
    if (!(v >= 1.0 && v <= (double)PROTO_MAX_ID) || v != floor(v)) {
        return 0;
    }
    return (int32_t)v;
}

/* One complete line (no '\n', no trailing '\r', not empty), NUL-terminated at line[len]. */
static void handle_line(proto_device_t *dev, const char *line, size_t len, int64_t now_us)
{
    cJSON *req = NULL;
    if (memchr(line, '\0', len) == NULL && proto_utf8_valid(line, len)) {
        req = cJSON_ParseWithOpts(line, NULL, true);
    }
    if (!cJSON_IsObject(req)) {
        cJSON_Delete(req);
        send_msg(dev, error_reply(0, PROTO_ERR_BAD_ARG, "not a JSON object"));
        return;
    }
    req_t r = {.dev = dev, .req = req, .id = request_id(req), .now_us = now_us};
    cJSON *reply = NULL;
    const cJSON *cmd = cJSON_GetObjectItemCaseSensitive(req, "cmd");
    if (r.id == 0) {
        reply = error_reply(0, PROTO_ERR_BAD_ARG, "id must be an integer from 1 to %d", PROTO_MAX_ID);
    } else if (cmd == NULL || cJSON_IsNull(cmd)) {
        reply = error_reply(r.id, PROTO_ERR_BAD_ARG, "cmd is missing");
    } else if (!cJSON_IsString(cmd)) {
        reply = error_reply(r.id, PROTO_ERR_BAD_ARG, "cmd must be a string");
    } else {
        for (size_t i = 0; i < sizeof(k_commands) / sizeof(k_commands[0]); i++) {
            if (strcmp(cmd->valuestring, k_commands[i].name) == 0) {
                reply = k_commands[i].run(&r);
                break;
            }
        }
        if (reply == NULL) {
            reply = error_reply(r.id, PROTO_ERR_UNKNOWN_CMD, "unknown command %.60s", cmd->valuestring);
        }
    }
    send_msg(dev, reply);
    for (int i = 0; i < r.n_after; i++) {
        send_msg(dev, r.after[i]);
    }
    cJSON_Delete(req);
}

/* --- The device ------------------------------------------------------------------------------- */

static const char *boot_reason_name(proto_boot_reason_t reason)
{
    switch (reason) {
    case PROTO_BOOT_POR: return "por";
    case PROTO_BOOT_WDT: return "wdt";
    case PROTO_BOOT_BROWNOUT: return "brownout";
    case PROTO_BOOT_SW: return "sw";
    }
    return "por";
}

void proto_init(proto_device_t *dev, const proto_io_t *io, const rl_config_t *cfg, proto_boot_reason_t reason,
                int64_t now_us)
{
    memset(dev, 0, sizeof(*dev));
    dev->io = *io;
    dev->cfg = *cfg;
    if (!proto_calib_parse(dev->cfg.calib, &dev->calib, NULL, NULL)) {
        /* Unreadable storage: the built-in estimate, and say so (calibrated false). */
        rl_config_t defaults;
        rl_config_defaults(&defaults);
        memcpy(dev->cfg.calib, defaults.calib, sizeof(dev->cfg.calib));
        dev->cfg.calibrated = false;
        proto_calib_parse(dev->cfg.calib, &dev->calib, NULL, NULL);
    }
    motion_init(&dev->motion);
    safety_init(&dev->safety, now_us);
    dev->state = PROTO_STATE_IDLE;
    dev->fault = PROTO_ERR_NONE;
    dev->boot_us = now_us;
    cJSON *boot = event("boot");
    cJSON_AddStringToObject(boot, "reason", boot_reason_name(reason));
    send_msg(dev, boot);
}

void proto_tick(proto_device_t *dev, int64_t now_us)
{
    if (!dev->active) {
        return;
    }
    if (dev->exec_s >= dev->plan.duration_s) {
        motion_finish(dev);
        return;
    }
    switch (safety_check(&dev->safety, now_us)) {
    case SAFETY_TIME_LIMIT: {
        const uint32_t limit_ms = dev->safety.limit_ms;
        send_msg(dev, motion_halt(dev, PROTO_STOP_TIMEOUT, PROTO_STATE_FAULT));
        dev->fault = PROTO_ERR_TIMEOUT;
        char msg[64];
        snprintf(msg, sizeof(msg), "motion ran past its %u ms time limit", (unsigned)limit_ms);
        send_msg(dev, fault_event(PROTO_ERR_TIMEOUT, msg));
        break;
    }
    case SAFETY_HOST_TIMEOUT:
        send_msg(dev, log_event(dev, "warn", "no line from the host for 1.5 s during a motion"));
        motion_ramp_down(dev, PROTO_STOP_HOST_TIMEOUT);
        if (dev->exec_s >= dev->plan.duration_s) {
            motion_finish(dev);
        }
        break;
    case SAFETY_OK:
        break;
    }
}

void proto_motion_progress(proto_device_t *dev, double t_s, int64_t now_us)
{
    if (!dev->active) {
        return;
    }
    dev->exec_s = fmax(dev->exec_s, fmin(t_s, dev->plan.duration_s));
    proto_tick(dev, now_us);
}

void proto_rx(proto_device_t *dev, const void *data, size_t len, int64_t now_us)
{
    proto_tick(dev, now_us);
    const char *bytes = data;
    for (size_t i = 0; i < len; i++) {
        const char c = bytes[i];
        if (c != '\n') {
            if (dev->overflow) {
                continue;
            }
            if (dev->line_len < PROTO_LINE_MAX - 1) { /* room for this byte and the '\n' */
                dev->line[dev->line_len++] = c;
            } else {
                dev->overflow = true;
            }
            continue;
        }
        /* A complete line: it counts for the keep-alive, whatever it holds (SPEC §9). */
        safety_rx(&dev->safety, now_us);
        size_t n = dev->line_len;
        dev->line_len = 0;
        if (dev->overflow) {
            dev->overflow = false;
            send_msg(dev, error_reply(0, PROTO_ERR_LINE_TOO_LONG, "line over %d bytes discarded", PROTO_LINE_MAX));
            continue;
        }
        if (n > 0 && dev->line[n - 1] == '\r') {
            n--;
        }
        if (n == 0) {
            continue; /* empty lines are ignored */
        }
        dev->line[n] = '\0';
        handle_line(dev, dev->line, n, now_us);
    }
}

void proto_disconnect(proto_device_t *dev, int64_t now_us)
{
    proto_tick(dev, now_us);
    dev->line_len = 0;
    dev->overflow = false;
    if (dev->active) {
        send_msg(dev, motion_halt(dev, PROTO_STOP_DISCONNECT, PROTO_STATE_IDLE));
        send_msg(dev, log_event(dev, "warn", "host disconnected during a move"));
    }
}

const motion_plan_t *proto_active_plan(const proto_device_t *dev)
{
    return dev->active ? &dev->plan : NULL;
}

int64_t proto_motion_start_us(const proto_device_t *dev)
{
    return dev->start_us;
}

uint32_t proto_plan_generation(const proto_device_t *dev)
{
    return dev->plan_gen;
}

bool proto_drive_on(const proto_device_t *dev)
{
    return safety_drive_allowed(&dev->safety);
}

proto_state_t proto_state(const proto_device_t *dev)
{
    return dev->state;
}

double proto_pos_mm(const proto_device_t *dev)
{
    if (!dev->active) {
        return dev->pos_mm;
    }
    return round_mm(dev, dev->start_pos_mm + motion_plan_net_mm(&dev->plan, dev->exec_s));
}
