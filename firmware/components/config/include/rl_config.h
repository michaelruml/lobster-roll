/*
 * Film-level settings (protocol/SPEC.md §5.10, §5.12) and the device limits reported in `hello`.
 * Every value marked est. is an estimate, to be tuned on the bench.
 *
 * rl_config.c is pure C (no ESP-IDF); rl_config_load() and rl_config_save() store the settings in
 * NVS on the device.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Limits (hello.limits, SPEC §5.12, all est.) */
#define RL_LIMIT_MAX_MOVE_MM 250.0    /* largest |mm| of one move, and of one advance */
#define RL_LIMIT_MAX_SPEED_MM_S 9.0   /* moves asking for more are clamped to this */
#define RL_LIMIT_MAX_TENSION_MM 2.0   /* largest tension take-up */
#define RL_LIMIT_PITCH_MIN_MM 10.0    /* range of pitch_mm */
#define RL_LIMIT_PITCH_MAX_MM 120.0
#define RL_LIMIT_MAX_ACCEL_MM_S2 50.0 /* accel_mm_s2 ceiling */
#define RL_LIMIT_MAX_BACKLASH_MM 5.0
#define RL_LIMIT_MAX_LEAD_PCT 2.0
#define RL_LIMIT_RAW_MOVE_MM 10.0     /* largest |mm| of a raw move (decision D9) */
#define RL_CALIB_MAX_LEN 400          /* characters in the calib block */

/* The built-in calibration estimate, used until a measured calib block is written: about 102.2
 * half-steps per mm of film at each nip (LH-AIO §3, est.). The real value comes from NVS. */
#define RL_CALIB_EST_HALF_STEPS_PER_MM 102.2

typedef enum {
    RL_CFG_PITCH_MM,
    RL_CFG_CRUISE_MM_S,
    RL_CFG_ACCEL_MM_S2,
    RL_CFG_BACKLASH_MM,
    RL_CFG_PRETENSION_MM,
    RL_CFG_LEAD_PCT,
    RL_CFG_CALIB,
    RL_CFG_KEY_COUNT,
    RL_CFG_UNKNOWN = -1,
} rl_cfg_key_t;

typedef struct {
    bool pitch_set;       /* false: pitch_mm is null (unset after a fresh flash) */
    double pitch_mm;      /* mm per advance frame */
    double cruise_mm_s;   /* default move speed, 6 (est.) */
    double accel_mm_s2;   /* every ramp, 20 (est.) */
    double backlash_mm;   /* drive-train play, 0.5 (est.) */
    double pretension_mm; /* slack taken up early in an unchanged direction, 0.1 (est.) */
    double lead_pct;      /* the pulling section's lead over the feeding one, 0.3 (est.) */
    bool calibrated;      /* false while calib is the built-in estimate */
    char calib[RL_CALIB_MAX_LEN + 1]; /* opaque to the host; protocol/CALIB.md */
} rl_config_t;

/* Fill in the defaults: the values of SPEC §5.12 and the built-in calib estimate. */
void rl_config_defaults(rl_config_t *cfg);

/* Key name <-> key. rl_cfg_key_from_name() returns RL_CFG_UNKNOWN for an unknown name. */
rl_cfg_key_t rl_cfg_key_from_name(const char *name);
const char *rl_cfg_key_name(rl_cfg_key_t key);

/* Whether a number is in range for a numeric key (SPEC §5.10). A setting is never clamped. */
bool rl_cfg_number_ok(rl_cfg_key_t key, double value);

/* NVS (device only). Load: defaults, then whatever NVS holds. Save: write every setting. */
#ifdef ESP_PLATFORM
#include "esp_err.h"
esp_err_t rl_config_load(rl_config_t *cfg);
esp_err_t rl_config_save(const rl_config_t *cfg);
#endif

#ifdef __cplusplus
}
#endif
