#include "rl_config.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

static const char *const k_names[RL_CFG_KEY_COUNT] = {
    [RL_CFG_PITCH_MM] = "pitch_mm",
    [RL_CFG_CRUISE_MM_S] = "cruise_mm_s",
    [RL_CFG_ACCEL_MM_S2] = "accel_mm_s2",
    [RL_CFG_BACKLASH_MM] = "backlash_mm",
    [RL_CFG_PRETENSION_MM] = "pretension_mm",
    [RL_CFG_LEAD_PCT] = "lead_pct",
    [RL_CFG_CALIB] = "calib",
};

void rl_config_defaults(rl_config_t *cfg)
{
    memset(cfg, 0, sizeof(*cfg));
    cfg->pitch_set = false;
    cfg->pitch_mm = 0.0;
    cfg->cruise_mm_s = 6.0;
    cfg->accel_mm_s2 = 20.0;
    cfg->backlash_mm = 0.5;
    cfg->pretension_mm = 0.1;
    cfg->lead_pct = 0.3;
    cfg->calibrated = false;
    /* The same version 1 block the simulator uses (lobster_roll/sim/robolobster.py, Calib): film mm
     * per half-step for the first and the second section, and the trim on the second. */
    const double mm_per_step = 1.0 / RL_CALIB_EST_HALF_STEPS_PER_MM;
    snprintf(cfg->calib, sizeof(cfg->calib), "{\"v\":1,\"mm_per_step\":[%.17g,%.17g],\"trim\":1.0}",
             mm_per_step, mm_per_step);
}

rl_cfg_key_t rl_cfg_key_from_name(const char *name)
{
    for (int key = 0; key < RL_CFG_KEY_COUNT; key++) {
        if (strcmp(name, k_names[key]) == 0) {
            return (rl_cfg_key_t)key;
        }
    }
    return RL_CFG_UNKNOWN;
}

const char *rl_cfg_key_name(rl_cfg_key_t key)
{
    return (key >= 0 && key < RL_CFG_KEY_COUNT) ? k_names[key] : NULL;
}

bool rl_cfg_number_ok(rl_cfg_key_t key, double value)
{
    if (!isfinite(value)) {
        return false;
    }
    switch (key) {
    case RL_CFG_PITCH_MM:
        return value >= RL_LIMIT_PITCH_MIN_MM && value <= RL_LIMIT_PITCH_MAX_MM;
    case RL_CFG_CRUISE_MM_S:
        return value > 0.0 && value <= RL_LIMIT_MAX_SPEED_MM_S;
    case RL_CFG_ACCEL_MM_S2:
        return value > 0.0 && value <= RL_LIMIT_MAX_ACCEL_MM_S2;
    case RL_CFG_BACKLASH_MM:
        return value >= 0.0 && value <= RL_LIMIT_MAX_BACKLASH_MM;
    case RL_CFG_PRETENSION_MM:
        return value >= 0.0 && value <= RL_LIMIT_MAX_TENSION_MM;
    case RL_CFG_LEAD_PCT:
        return value >= 0.0 && value <= RL_LIMIT_MAX_LEAD_PCT;
    default:
        return false;
    }
}
