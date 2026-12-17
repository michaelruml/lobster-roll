#include "safety.h"

#include <math.h>

#include "rl_config.h"

bool safety_move_cap_ok(double mm, bool raw)
{
    const double cap = raw ? RL_LIMIT_RAW_MOVE_MM : RL_LIMIT_MAX_MOVE_MM;
    return fabs(mm) <= cap;
}

bool safety_tension_cap_ok(double mm)
{
    return mm <= RL_LIMIT_MAX_TENSION_MM;
}

void safety_init(safety_t *s, int64_t now_us)
{
    *s = (safety_t){.last_rx_us = now_us};
}

void safety_rx(safety_t *s, int64_t now_us)
{
    s->last_rx_us = now_us;
}

uint32_t safety_time_limit_ms(double profile_s)
{
    return (uint32_t)llround(profile_s * SAFETY_TIME_LIMIT_FACTOR * 1000.0) + SAFETY_TIME_LIMIT_EXTRA_MS;
}

void safety_motion_begin(safety_t *s, int64_t now_us, double profile_s)
{
    s->motion = true;
    s->keepalive_tripped = false;
    s->limit_ms = safety_time_limit_ms(profile_s);
    s->limit_us = now_us + (int64_t)s->limit_ms * 1000;
}

void safety_motion_end(safety_t *s)
{
    s->motion = false;
    s->keepalive_tripped = false;
}

safety_trip_t safety_check(safety_t *s, int64_t now_us)
{
    if (!s->motion) {
        return SAFETY_OK;
    }
    if (now_us >= s->limit_us) {
        return SAFETY_TIME_LIMIT;
    }
    if (!s->keepalive_tripped && now_us - s->last_rx_us >= (int64_t)SAFETY_KEEPALIVE_TIMEOUT_MS * 1000) {
        s->keepalive_tripped = true;
        return SAFETY_HOST_TIMEOUT;
    }
    return SAFETY_OK;
}

void safety_estop(safety_t *s)
{
    s->estop = true;
}

void safety_reset(safety_t *s)
{
    s->estop = false;
}

bool safety_drive_allowed(const safety_t *s)
{
    return s->motion && !s->estop;
}
