/*
 * Motion: turns a film move in mm into a half-step schedule for each nip. Pure C, no ESP-IDF.
 *
 * - A trapezoidal profile in mm (cruise 6 mm/s, max 9 mm/s, 20 mm/s², all est.), clamped to the
 *   limits in rl_config.h.
 * - Two-nip coordination: the downstream nip, in the current direction of travel, leads by
 *   lead_pct and starts pretension_mm early (backlash_mm after a change of direction).
 * - Reverse moves overshoot by max(2 × backlash_mm, 1 mm) and finish forward by the same amount;
 *   raw moves (≤ 10 mm) do neither.
 * - Each nip's film mm per half-step comes from the calib block, never a constant.
 *
 * The planner follows the simulator, the executable reference of the protocol
 * (lobster_roll/sim/robolobster.py: _Profile, _Leg, SimRobolobster._start and _tension), so a plan
 * here gives the same eta_ms and moved_mm as the simulator for the same settings and calibration.
 *
 * How a plan is used: motion_plan_move() (or _advance, _tension) checks the arguments and builds a
 * plan of one or two legs; the step timer asks motion_plan_targets() for each nip's half-step count
 * at the current time and steps towards it; a ramped stop is motion_plan_cut(); when the motion
 * ends, motion_commit() records which way each nip's drive train is now loaded, which decides the
 * pre-tension of the next move.
 *
 * See protocol/SPEC.md §5.2-§5.4, §5.8, §8 and LH-AIO §5, §6.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "rl_config.h"

#ifdef __cplusplus
extern "C" {
#endif

/* The two sections, as in main/board_config.h: first = left (the film enters here), second = right. */
typedef enum {
    MOTION_NIP_FIRST = 0,
    MOTION_NIP_SECOND = 1,
    MOTION_NIP_COUNT = 2,
} motion_nip_t;

/* Forward: film left to right, away from the entry side (positive mm). */
typedef enum {
    MOTION_FORWARD = 1,
    MOTION_REVERSE = -1,
} motion_dir_t;

/* The downstream (pulling) nip in a direction of travel: the second (right) section when moving
 * forward, the first (left) when moving back. It swaps with the direction, including on the
 * forward-finish leg of a reverse move. */
static inline motion_nip_t motion_downstream_nip(motion_dir_t dir)
{
    return dir == MOTION_FORWARD ? MOTION_NIP_SECOND : MOTION_NIP_FIRST;
}

/* The smallest reverse overshoot (SPEC §5.2): max(2 × backlash_mm, 1 mm). */
#define MOTION_MIN_OVERSHOOT_MM 1.0

/* Why a plan was refused. The protocol layer maps these to the SPEC §7 codes of the same name. */
typedef enum {
    MOTION_OK = 0,
    MOTION_ERR_BAD_ARG,        /* not a finite number, a speed ≤ 0, frames < 1, a bad calibration */
    MOTION_ERR_LIMIT,          /* over max_move_mm, the 10 mm raw cap or max_tension_mm */
    MOTION_ERR_NOT_CONFIGURED, /* advance with pitch_mm unset */
} motion_err_t;

/* What the motion needs from the calib block: film mm per half-step for each nip, and the trim, a
 * factor on the second nip's steps (protocol/CALIB.md, version 2). Never a constant. */
typedef struct {
    double mm_per_step[MOTION_NIP_COUNT];
    double trim;
} motion_calib_t;

/* The built-in estimate, RL_CALIB_EST_HALF_STEPS_PER_MM at both nips and trim 1. The default calib
 * block in rl_config.c holds the same values rounded to its 1e-9 mm units. */
void motion_calib_default(motion_calib_t *cal);

/* A distance-over-time profile as pieces of constant acceleration. A trapezoid has three pieces (or
 * two for a triangle); a cut adds a ramp down, so four is the most a profile ever has. */
#define MOTION_PROFILE_MAX_PIECES 4

typedef struct {
    double dur_s; /* > 0 */
    double v0;    /* mm/s at the start of the piece */
    double acc;   /* mm/s² */
} motion_piece_t;

typedef struct {
    int n;
    motion_piece_t piece[MOTION_PROFILE_MAX_PIECES];
    double distance_mm;
    double duration_s;
} motion_profile_t;

/* A trapezoid over length_mm at cruise speed_mm_s and acceleration accel_mm_s2, or a triangle when
 * the length is too short to reach the cruise speed. length_mm ≤ 0 gives an empty profile. */
void motion_trapezoid(motion_profile_t *p, double length_mm, double speed_mm_s, double accel_mm_s2);

/* Distance (mm) and speed (mm/s) t_s seconds into the profile. speed_mm_s may be NULL. */
double motion_profile_at(const motion_profile_t *p, double t_s, double *speed_mm_s);

typedef enum {
    MOTION_LEG_MOVE,    /* both nips: the upstream one runs u, the downstream one u × lead + early */
    MOTION_LEG_TENSION, /* the downstream nip only, the upstream one holds still */
} motion_leg_kind_t;

/* One run in one direction: a move, its overshoot, its forward finish, or a tension. */
typedef struct {
    motion_leg_kind_t kind;
    motion_dir_t dir;
    motion_profile_t profile; /* the upstream nip's travel u over time */
    double t0_s;              /* start, from the start of the plan */
    double lead;              /* the downstream nip runs this many times the upstream's travel ... */
    double early_mm;          /* ... plus this much, taken up over the first early_mm of the leg */
} motion_leg_t;

#define MOTION_MAX_LEGS 2

typedef struct {
    int n_legs; /* 0: nothing to do, the motion is done at once (SPEC §5.2) */
    motion_leg_t leg[MOTION_MAX_LEGS];
    motion_calib_t calib; /* the calibration the step targets use */
    double accel_mm_s2;   /* the ramp of a ramped stop */
    double moved_mm;      /* the net film move, rounded to whole steps: the reply's moved_mm */
    double duration_s;    /* the whole profile, overshoot and forward finish included */
    uint32_t eta_ms;      /* duration_s in ms, rounded */
} motion_plan_t;

/* What the planner remembers between moves: the direction each nip's drive train was last driven,
 * so it knows whether the next move changes direction (backlash_mm early) or not (pretension_mm). */
typedef struct {
    motion_dir_t loaded[MOTION_NIP_COUNT];
} motion_t;

/* After boot, and after a reset: the device assumes the film was fed forward. */
void motion_init(motion_t *m);

/* A requested cruise speed clamped to limits.max_speed_mm_s (SPEC §5.2: clamped, not refused). */
double motion_clamp_speed(double speed_mm_s);

/* mm rounded to whole half-steps of the first nip, then to 0.001 mm (SPEC §5.2); never -0.0. */
double motion_round_mm(const motion_calib_t *cal, double mm);

/* move {mm, speed_mm_s?, raw?}. The caller passes cfg->cruise_mm_s when the request has no speed.
 * BAD_ARG: mm not finite, speed not finite or ≤ 0. LIMIT: |mm| > max_move_mm, or raw and |mm| > 10. */
motion_err_t motion_plan_move(const motion_t *m, const rl_config_t *cfg, const motion_calib_t *cal,
                              double mm, double speed_mm_s, bool raw, motion_plan_t *out);

/* advance {frames}: a forward move of frames × pitch_mm at the cruise speed.
 * BAD_ARG: frames < 1. NOT_CONFIGURED: pitch_mm unset. LIMIT: frames × pitch_mm > max_move_mm. */
motion_err_t motion_plan_advance(const motion_t *m, const rl_config_t *cfg, const motion_calib_t *cal,
                                 long frames, motion_plan_t *out);

/* tension {mm?}: the downstream (forward: second) nip turns forward by mm, the upstream one holds
 * still; the net move is 0. The caller passes cfg->pretension_mm when the request has no mm; 0 gives
 * an empty plan (done at once). BAD_ARG: mm not finite or < 0. LIMIT: mm > max_tension_mm. */
motion_err_t motion_plan_tension(const motion_t *m, const rl_config_t *cfg, const motion_calib_t *cal,
                                 double mm, motion_plan_t *out);

/* Each nip's signed film travel in mm (forward positive), t_s seconds into the plan. */
void motion_plan_nip_mm(const motion_plan_t *p, double t_s, double nip_mm[MOTION_NIP_COUNT]);

/* Each nip's signed half-step count from the start of the plan, t_s seconds in: the target the step
 * timer steps towards. The second nip's count includes the trim. */
void motion_plan_targets(const motion_plan_t *p, double t_s, int32_t steps[MOTION_NIP_COUNT]);

/* The net film move (mm, not rounded) t_s seconds into the plan: the move legs only, a tension
 * counts 0. The stopped event reports motion_round_mm() of this. */
double motion_plan_net_mm(const motion_plan_t *p, double t_s);

/* End the plan at t_s: ramp down at decel_mm_s2 (a stop), or at once when decel_mm_s2 ≤ 0 (an
 * e-stop, a fault). Later legs are dropped; duration_s becomes the new end. eta_ms and moved_mm keep
 * the values of the reply. */
void motion_plan_cut(motion_plan_t *p, double t_s, double decel_mm_s2);

/* The motion ended at t_s (done, or cut short): record the direction each nip was last driven. */
void motion_commit(motion_t *m, const motion_plan_t *p, double t_s);

#ifdef __cplusplus
}
#endif
