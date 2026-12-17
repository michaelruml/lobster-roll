#include "motion.h"

#include <math.h>
#include <string.h>

void motion_calib_default(motion_calib_t *cal)
{
    cal->mm_per_step[MOTION_NIP_FIRST] = 1.0 / RL_CALIB_EST_HALF_STEPS_PER_MM;
    cal->mm_per_step[MOTION_NIP_SECOND] = 1.0 / RL_CALIB_EST_HALF_STEPS_PER_MM;
    cal->trim = 1.0;
}

void motion_init(motion_t *m)
{
    m->loaded[MOTION_NIP_FIRST] = MOTION_FORWARD;
    m->loaded[MOTION_NIP_SECOND] = MOTION_FORWARD;
}

/* --- Profiles ------------------------------------------------------------------------------- */

static void profile_add(motion_profile_t *p, double dur_s, double v0, double acc)
{
    if (dur_s > 0.0 && p->n < MOTION_PROFILE_MAX_PIECES) {
        p->piece[p->n++] = (motion_piece_t){dur_s, v0, acc};
        p->duration_s += dur_s;
    }
}

void motion_trapezoid(motion_profile_t *p, double length_mm, double speed_mm_s, double accel_mm_s2)
{
    memset(p, 0, sizeof(*p));
    if (!(length_mm > 0.0)) {
        return;
    }
    p->distance_mm = length_mm;
    if (length_mm <= speed_mm_s * speed_mm_s / accel_mm_s2) {
        /* No room to reach the cruise speed: a triangle. */
        const double t = sqrt(length_mm / accel_mm_s2);
        profile_add(p, t, 0.0, accel_mm_s2);
        profile_add(p, t, accel_mm_s2 * t, -accel_mm_s2);
        return;
    }
    const double ramp = speed_mm_s / accel_mm_s2;
    profile_add(p, ramp, 0.0, accel_mm_s2);
    profile_add(p, (length_mm - speed_mm_s * ramp) / speed_mm_s, speed_mm_s, 0.0);
    profile_add(p, ramp, speed_mm_s, -accel_mm_s2);
}

double motion_profile_at(const motion_profile_t *p, double t_s, double *speed_mm_s)
{
    if (speed_mm_s != NULL) {
        *speed_mm_s = 0.0;
    }
    if (t_s <= 0.0) {
        if (speed_mm_s != NULL && p->n > 0) {
            *speed_mm_s = p->piece[0].v0;
        }
        return 0.0;
    }
    if (t_s >= p->duration_s) {
        return p->distance_mm;
    }
    double pos = 0.0;
    for (int i = 0; i < p->n; i++) {
        const motion_piece_t *pc = &p->piece[i];
        if (t_s <= pc->dur_s) {
            if (speed_mm_s != NULL) {
                *speed_mm_s = pc->v0 + pc->acc * t_s;
            }
            return fmin(p->distance_mm, pos + pc->v0 * t_s + 0.5 * pc->acc * t_s * t_s);
        }
        pos += pc->v0 * pc->dur_s + 0.5 * pc->acc * pc->dur_s * pc->dur_s;
        t_s -= pc->dur_s;
    }
    return p->distance_mm;
}

/* The profile up to tau, then a ramp down at decel (≤ 0: stop at once). */
static void profile_cut(motion_profile_t *p, double tau, double decel)
{
    tau = fmax(0.0, fmin(tau, p->duration_s));
    double speed;
    double pos = motion_profile_at(p, tau, &speed);
    motion_profile_t cut = {0};
    double left = tau;
    for (int i = 0; i < p->n && left > 0.0; i++) {
        profile_add(&cut, fmin(p->piece[i].dur_s, left), p->piece[i].v0, p->piece[i].acc);
        left -= p->piece[i].dur_s;
    }
    if (decel > 0.0 && speed > 0.0) {
        const double ramp = speed / decel;
        profile_add(&cut, ramp, speed, -decel);
        pos += speed * ramp / 2.0;
    }
    cut.distance_mm = pos;
    *p = cut;
}

/* --- Legs ----------------------------------------------------------------------------------- */

static double leg_progress(const motion_leg_t *leg, double t_s)
{
    return t_s > leg->t0_s ? motion_profile_at(&leg->profile, t_s - leg->t0_s, NULL) : 0.0;
}

/* Unsigned travel of one nip at progress u of the leg. */
static double leg_nip_mm(const motion_leg_t *leg, motion_nip_t nip, double u)
{
    const bool downstream = nip == motion_downstream_nip(leg->dir);
    if (leg->kind == MOTION_LEG_TENSION) {
        return downstream ? u : 0.0;
    }
    return downstream ? u * leg->lead + fmin(u, leg->early_mm) : u;
}

static void plan_add_leg(motion_plan_t *p, motion_leg_kind_t kind, motion_dir_t dir, double length_mm,
                         double speed_mm_s, double lead, double early_mm)
{
    motion_leg_t *leg = &p->leg[p->n_legs++];
    leg->kind = kind;
    leg->dir = dir;
    motion_trapezoid(&leg->profile, length_mm, speed_mm_s, p->accel_mm_s2);
    leg->t0_s = p->duration_s;
    leg->lead = lead;
    leg->early_mm = early_mm;
    p->duration_s += leg->profile.duration_s;
}

static void plan_begin(motion_plan_t *p, const rl_config_t *cfg, const motion_calib_t *cal)
{
    memset(p, 0, sizeof(*p));
    p->calib = *cal;
    p->accel_mm_s2 = cfg->accel_mm_s2;
}

static void plan_end(motion_plan_t *p)
{
    p->eta_ms = (uint32_t)llround(p->duration_s * 1000.0);
}

static bool calib_ok(const motion_calib_t *cal)
{
    return isfinite(cal->mm_per_step[0]) && cal->mm_per_step[0] > 0.0 && isfinite(cal->mm_per_step[1]) &&
           cal->mm_per_step[1] > 0.0 && isfinite(cal->trim) && cal->trim > 0.0;
}

/* --- Planning ------------------------------------------------------------------------------- */

double motion_clamp_speed(double speed_mm_s)
{
    return fmin(speed_mm_s, RL_LIMIT_MAX_SPEED_MM_S);
}

double motion_round_mm(const motion_calib_t *cal, double mm)
{
    const double step = cal->mm_per_step[MOTION_NIP_FIRST];
    const double stepped = round(mm / step) * step;
    return round(stepped * 1000.0) / 1000.0 + 0.0; /* + 0.0 turns -0.0 into 0.0 */
}

/* Plan a film move of mm (already checked) at a clamped speed. */
static void plan_film_move(const motion_t *m, const rl_config_t *cfg, const motion_calib_t *cal, double mm,
                           double speed_mm_s, bool raw, motion_plan_t *out)
{
    plan_begin(out, cfg, cal);
    mm = motion_round_mm(cal, mm);
    out->moved_mm = mm;
    const double lead = 1.0 + cfg->lead_pct / 100.0;
    motion_dir_t loaded[MOTION_NIP_COUNT] = {m->loaded[0], m->loaded[1]};

    /* One leg: the downstream nip leads, and starts pretension_mm early if its drive train is already
     * loaded in this direction, backlash_mm early if the direction changes. A raw move does neither. */
    struct run {
        motion_dir_t dir;
        double length;
    } legs[MOTION_MAX_LEGS];
    int n = 0;
    if (mm > 0.0 || (mm < 0.0 && raw)) {
        legs[n++] = (struct run){mm > 0.0 ? MOTION_FORWARD : MOTION_REVERSE, fabs(mm)};
    } else if (mm < 0.0) {
        const double overshoot = fmax(2.0 * cfg->backlash_mm, MOTION_MIN_OVERSHOOT_MM);
        legs[n++] = (struct run){MOTION_REVERSE, fabs(mm) + overshoot};
        legs[n++] = (struct run){MOTION_FORWARD, overshoot}; /* the forward finish */
    }
    for (int i = 0; i < n; i++) {
        const motion_dir_t dir = legs[i].dir;
        if (raw) {
            plan_add_leg(out, MOTION_LEG_MOVE, dir, legs[i].length, speed_mm_s, 1.0, 0.0);
        } else {
            const motion_nip_t down = motion_downstream_nip(dir);
            const double early = loaded[down] == dir ? cfg->pretension_mm : cfg->backlash_mm;
            plan_add_leg(out, MOTION_LEG_MOVE, dir, legs[i].length, speed_mm_s, lead, early);
        }
        loaded[0] = loaded[1] = dir;
    }
    plan_end(out);
}

motion_err_t motion_plan_move(const motion_t *m, const rl_config_t *cfg, const motion_calib_t *cal,
                              double mm, double speed_mm_s, bool raw, motion_plan_t *out)
{
    if (!isfinite(mm) || !isfinite(speed_mm_s) || speed_mm_s <= 0.0 || !calib_ok(cal)) {
        return MOTION_ERR_BAD_ARG;
    }
    if (fabs(mm) > RL_LIMIT_MAX_MOVE_MM || (raw && fabs(mm) > RL_LIMIT_RAW_MOVE_MM)) {
        return MOTION_ERR_LIMIT;
    }
    plan_film_move(m, cfg, cal, mm, motion_clamp_speed(speed_mm_s), raw, out);
    return MOTION_OK;
}

motion_err_t motion_plan_advance(const motion_t *m, const rl_config_t *cfg, const motion_calib_t *cal,
                                 long frames, motion_plan_t *out)
{
    if (frames < 1 || !calib_ok(cal)) {
        return MOTION_ERR_BAD_ARG;
    }
    if (!cfg->pitch_set) {
        return MOTION_ERR_NOT_CONFIGURED;
    }
    const double mm = (double)frames * cfg->pitch_mm;
    if (mm > RL_LIMIT_MAX_MOVE_MM) {
        return MOTION_ERR_LIMIT;
    }
    plan_film_move(m, cfg, cal, mm, motion_clamp_speed(cfg->cruise_mm_s), false, out);
    return MOTION_OK;
}

motion_err_t motion_plan_tension(const motion_t *m, const rl_config_t *cfg, const motion_calib_t *cal,
                                 double mm, motion_plan_t *out)
{
    (void)m;
    if (!isfinite(mm) || mm < 0.0 || !calib_ok(cal)) {
        return MOTION_ERR_BAD_ARG;
    }
    if (mm > RL_LIMIT_MAX_TENSION_MM) {
        return MOTION_ERR_LIMIT;
    }
    plan_begin(out, cfg, cal);
    if (mm > 0.0) {
        /* The downstream nip going forward (the second) turns forward by mm; the upstream holds. */
        plan_add_leg(out, MOTION_LEG_TENSION, MOTION_FORWARD, mm, motion_clamp_speed(cfg->cruise_mm_s), 1.0,
                     0.0);
    }
    plan_end(out);
    return MOTION_OK;
}

/* --- Running a plan ------------------------------------------------------------------------- */

void motion_plan_nip_mm(const motion_plan_t *p, double t_s, double nip_mm[MOTION_NIP_COUNT])
{
    nip_mm[0] = nip_mm[1] = 0.0;
    for (int i = 0; i < p->n_legs; i++) {
        const motion_leg_t *leg = &p->leg[i];
        const double u = leg_progress(leg, t_s);
        for (int nip = 0; nip < MOTION_NIP_COUNT; nip++) {
            nip_mm[nip] += (double)leg->dir * leg_nip_mm(leg, (motion_nip_t)nip, u);
        }
    }
}

void motion_plan_targets(const motion_plan_t *p, double t_s, int32_t steps[MOTION_NIP_COUNT])
{
    double mm[MOTION_NIP_COUNT];
    motion_plan_nip_mm(p, t_s, mm);
    steps[MOTION_NIP_FIRST] = (int32_t)llround(mm[0] / p->calib.mm_per_step[0]);
    steps[MOTION_NIP_SECOND] = (int32_t)llround(mm[1] * p->calib.trim / p->calib.mm_per_step[1]);
}

double motion_plan_net_mm(const motion_plan_t *p, double t_s)
{
    double net = 0.0;
    for (int i = 0; i < p->n_legs; i++) {
        if (p->leg[i].kind == MOTION_LEG_MOVE) {
            net += (double)p->leg[i].dir * leg_progress(&p->leg[i], t_s);
        }
    }
    return net;
}

void motion_plan_cut(motion_plan_t *p, double t_s, double decel_mm_s2)
{
    /* The leg running at t_s: the last one that has started (or the first, before the start). */
    int i = 0;
    while (i + 1 < p->n_legs && t_s >= p->leg[i + 1].t0_s) {
        i++;
    }
    if (p->n_legs == 0) {
        return;
    }
    motion_leg_t *leg = &p->leg[i];
    profile_cut(&leg->profile, t_s - leg->t0_s, decel_mm_s2);
    p->n_legs = i + 1;
    p->duration_s = leg->t0_s + leg->profile.duration_s;
}

void motion_commit(motion_t *m, const motion_plan_t *p, double t_s)
{
    for (int i = 0; i < p->n_legs; i++) {
        const motion_leg_t *leg = &p->leg[i];
        if (leg_progress(leg, t_s) <= 0.0) {
            continue;
        }
        if (leg->kind == MOTION_LEG_TENSION) {
            m->loaded[motion_downstream_nip(leg->dir)] = leg->dir;
        } else {
            m->loaded[0] = m->loaded[1] = leg->dir;
        }
    }
}
