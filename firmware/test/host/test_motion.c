/*
 * Host unit tests for components/motion: the trapezoid, the speed clamp, the two-nip coordination
 * (lead, its swap with the direction, pre-tension), the forward finish of reverse moves, raw moves,
 * tension, advance, the caps, and cutting a plan short.
 *
 * Expected eta_ms and moved_mm values are the simulator's (lobster_roll/sim/robolobster.py) for the
 * same request at the default settings and the built-in calibration (102.2 half-steps per mm).
 */
#include <math.h>
#include <stdbool.h>
#include <stdlib.h>

#include "motion.h"
#include "unity.h"

static rl_config_t cfg;
static motion_calib_t cal;
static motion_t motion;
static motion_plan_t plan;

#define MM_TOL 1e-9

void setUp(void)
{
    rl_config_defaults(&cfg);
    motion_calib_default(&cal);
    motion_init(&motion);
}

void tearDown(void) {}

static double lead(void)
{
    return 1.0 + cfg.lead_pct / 100.0;
}

static void nip_mm_at(double t_s, double out[MOTION_NIP_COUNT])
{
    motion_plan_nip_mm(&plan, t_s, out);
}

/* Each nip's travel at the end of leg i. */
static void nip_mm_after_leg(int i, double out[MOTION_NIP_COUNT])
{
    nip_mm_at(plan.leg[i].t0_s + plan.leg[i].profile.duration_s, out);
}

static void move_ok(double mm, double speed, bool raw)
{
    TEST_ASSERT_EQUAL(MOTION_OK, motion_plan_move(&motion, &cfg, &cal, mm, speed, raw, &plan));
}

/* Run the plan to its end and remember the drive-train direction, as the firmware does on done. */
static void finish(void)
{
    motion_commit(&motion, &plan, plan.duration_s);
}

/* --- Profiles ------------------------------------------------------------------------------- */

static void test_trapezoid_reaches_cruise(void)
{
    motion_profile_t p;
    motion_trapezoid(&p, 38.0, 6.0, 20.0);
    TEST_ASSERT_EQUAL_INT(3, p.n);
    TEST_ASSERT_DOUBLE_WITHIN(1e-12, 0.3, p.piece[0].dur_s);
    TEST_ASSERT_DOUBLE_WITHIN(1e-12, 0.3, p.piece[2].dur_s);
    /* SPEC §5.2: two 0.3 s ramps plus 36.2 mm at 6 mm/s. */
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, 0.6 + 36.2 / 6.0, p.duration_s);
    double v;
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, 0.9, motion_profile_at(&p, 0.3, &v));
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, 6.0, v);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, 19.0, motion_profile_at(&p, p.duration_s / 2.0, &v));
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, 6.0, v);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, 38.0, motion_profile_at(&p, p.duration_s, &v));
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, 0.0, v);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, 38.0, motion_profile_at(&p, p.duration_s + 5.0, NULL));
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, 0.0, motion_profile_at(&p, -1.0, NULL));
}

static void test_trapezoid_short_move_is_a_triangle(void)
{
    motion_profile_t p;
    motion_trapezoid(&p, 0.3, 6.0, 20.0); /* 0.3 mm < 6² / 20 = 1.8 mm */
    TEST_ASSERT_EQUAL_INT(2, p.n);
    double v;
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, 0.15, motion_profile_at(&p, p.duration_s / 2.0, &v));
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, sqrt(20.0 * 0.3), v); /* the peak, below the cruise speed */
    TEST_ASSERT_TRUE(v < 6.0);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, 0.3, motion_profile_at(&p, p.duration_s, NULL));
}

static void test_trapezoid_is_monotonic(void)
{
    motion_profile_t p;
    motion_trapezoid(&p, 38.0, 6.0, 20.0);
    double last = 0.0;
    for (double t = 0.0; t <= p.duration_s + 0.01; t += 0.001) {
        const double x = motion_profile_at(&p, t, NULL);
        TEST_ASSERT_TRUE(x >= last);
        last = x;
    }
}

static void test_empty_profile(void)
{
    motion_profile_t p;
    motion_trapezoid(&p, 0.0, 6.0, 20.0);
    TEST_ASSERT_EQUAL_INT(0, p.n);
    TEST_ASSERT_DOUBLE_WITHIN(0.0, 0.0, p.duration_s);
    motion_trapezoid(&p, -3.0, 6.0, 20.0);
    TEST_ASSERT_EQUAL_INT(0, p.n);
}

/* --- Moves at the defaults: eta_ms and moved_mm (the simulator's values) ---------------------- */

static void test_forward_move_matches_simulator(void)
{
    move_ok(38.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_EQUAL_INT(1, plan.n_legs);
    TEST_ASSERT_EQUAL_UINT32(6634, plan.eta_ms);
    TEST_ASSERT_DOUBLE_WITHIN(MM_TOL, 38.004, plan.moved_mm); /* 3884 half-steps of the first nip */
    TEST_ASSERT_DOUBLE_WITHIN(MM_TOL, 38.004, motion_plan_net_mm(&plan, plan.duration_s));

    move_ok(10.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_EQUAL_UINT32(1967, plan.eta_ms);
    TEST_ASSERT_DOUBLE_WITHIN(MM_TOL, 10.0, plan.moved_mm);

    move_ok(0.3, cfg.cruise_mm_s, false);
    TEST_ASSERT_EQUAL_UINT32(246, plan.eta_ms);
    TEST_ASSERT_DOUBLE_WITHIN(MM_TOL, 0.303, plan.moved_mm);

    move_ok(1.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_EQUAL_UINT32(447, plan.eta_ms);
    TEST_ASSERT_DOUBLE_WITHIN(MM_TOL, 0.998, plan.moved_mm);

    move_ok(250.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_EQUAL_UINT32(41967, plan.eta_ms);
    TEST_ASSERT_DOUBLE_WITHIN(MM_TOL, 250.0, plan.moved_mm);
}

static void test_reverse_move_matches_simulator(void)
{
    move_ok(-38.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_EQUAL_INT(2, plan.n_legs);
    TEST_ASSERT_EQUAL_UINT32(7248, plan.eta_ms); /* includes the overshoot and the forward finish */
    TEST_ASSERT_DOUBLE_WITHIN(MM_TOL, -38.004, plan.moved_mm);
    TEST_ASSERT_DOUBLE_WITHIN(MM_TOL, -38.004, motion_plan_net_mm(&plan, plan.duration_s));

    move_ok(-10.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_EQUAL_UINT32(2581, plan.eta_ms);
    TEST_ASSERT_DOUBLE_WITHIN(MM_TOL, -10.0, plan.moved_mm);
}

static void test_zero_move_has_no_legs(void)
{
    move_ok(0.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_EQUAL_INT(0, plan.n_legs);
    TEST_ASSERT_EQUAL_UINT32(0, plan.eta_ms);
    TEST_ASSERT_DOUBLE_WITHIN(0.0, 0.0, plan.moved_mm);

    /* Under half a step rounds to 0, and never to -0.0. */
    move_ok(-0.001, cfg.cruise_mm_s, false);
    TEST_ASSERT_EQUAL_INT(0, plan.n_legs);
    TEST_ASSERT_FALSE(signbit(plan.moved_mm));
}

static void test_moved_mm_is_rounded_to_whole_steps_of_the_first_nip(void)
{
    cal.mm_per_step[MOTION_NIP_FIRST] = 0.01;
    move_ok(12.3456, cfg.cruise_mm_s, false);
    TEST_ASSERT_DOUBLE_WITHIN(MM_TOL, 12.35, plan.moved_mm);
    TEST_ASSERT_DOUBLE_WITHIN(MM_TOL, -12.35, motion_round_mm(&cal, -12.3456));
}

/* --- Speed clamp ---------------------------------------------------------------------------- */

static void test_speed_above_max_is_clamped(void)
{
    TEST_ASSERT_DOUBLE_WITHIN(0.0, RL_LIMIT_MAX_SPEED_MM_S, motion_clamp_speed(20.0));
    TEST_ASSERT_DOUBLE_WITHIN(0.0, 4.0, motion_clamp_speed(4.0));
    move_ok(38.0, 20.0, false);
    TEST_ASSERT_EQUAL_UINT32(4673, plan.eta_ms); /* at 9 mm/s, the simulator's value */
    double v;
    motion_profile_at(&plan.leg[0].profile, plan.leg[0].profile.duration_s / 2.0, &v);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, RL_LIMIT_MAX_SPEED_MM_S, v);
}

static void test_speed_and_mm_must_be_valid(void)
{
    TEST_ASSERT_EQUAL(MOTION_ERR_BAD_ARG, motion_plan_move(&motion, &cfg, &cal, 10.0, 0.0, false, &plan));
    TEST_ASSERT_EQUAL(MOTION_ERR_BAD_ARG, motion_plan_move(&motion, &cfg, &cal, 10.0, -1.0, false, &plan));
    TEST_ASSERT_EQUAL(MOTION_ERR_BAD_ARG, motion_plan_move(&motion, &cfg, &cal, 10.0, NAN, false, &plan));
    TEST_ASSERT_EQUAL(MOTION_ERR_BAD_ARG, motion_plan_move(&motion, &cfg, &cal, NAN, 6.0, false, &plan));
    TEST_ASSERT_EQUAL(MOTION_ERR_BAD_ARG, motion_plan_move(&motion, &cfg, &cal, INFINITY, 6.0, false, &plan));
}

static void test_a_bad_calibration_is_refused(void)
{
    cal.mm_per_step[MOTION_NIP_SECOND] = 0.0;
    TEST_ASSERT_EQUAL(MOTION_ERR_BAD_ARG, motion_plan_move(&motion, &cfg, &cal, 10.0, 6.0, false, &plan));
    motion_calib_default(&cal);
    cal.trim = -1.0;
    TEST_ASSERT_EQUAL(MOTION_ERR_BAD_ARG, motion_plan_tension(&motion, &cfg, &cal, 0.1, &plan));
}

/* At the defaults the downstream nip's early take-up never drives either nip past max_speed_mm_s
 * (est.), even after a change of direction, where it takes up backlash_mm. */
static void test_nip_speeds_stay_within_the_limit_at_the_defaults(void)
{
    move_ok(-38.0, cfg.cruise_mm_s, false); /* reverse leg and forward finish, both after a reversal */
    const double dt = 1e-4;
    double a[MOTION_NIP_COUNT], b[MOTION_NIP_COUNT];
    for (double t = 0.0; t < plan.duration_s; t += dt) {
        nip_mm_at(t, a);
        nip_mm_at(t + dt, b);
        for (int nip = 0; nip < MOTION_NIP_COUNT; nip++) {
            TEST_ASSERT_TRUE(fabs(b[nip] - a[nip]) / dt <= RL_LIMIT_MAX_SPEED_MM_S + 0.01);
        }
    }
}

/* --- Caps ----------------------------------------------------------------------------------- */

static void test_move_cap(void)
{
    move_ok(RL_LIMIT_MAX_MOVE_MM, cfg.cruise_mm_s, false);
    move_ok(-RL_LIMIT_MAX_MOVE_MM, cfg.cruise_mm_s, false); /* the overshoot is not counted */
    TEST_ASSERT_DOUBLE_WITHIN(MM_TOL, 251.0, plan.leg[0].profile.distance_mm);
    TEST_ASSERT_EQUAL(MOTION_ERR_LIMIT, motion_plan_move(&motion, &cfg, &cal, 250.1, 6.0, false, &plan));
    TEST_ASSERT_EQUAL(MOTION_ERR_LIMIT, motion_plan_move(&motion, &cfg, &cal, -251.0, 6.0, false, &plan));
    /* BAD_ARG comes before LIMIT (SPEC §7). */
    TEST_ASSERT_EQUAL(MOTION_ERR_BAD_ARG, motion_plan_move(&motion, &cfg, &cal, 300.0, 0.0, false, &plan));
}

static void test_raw_move_cap(void)
{
    move_ok(RL_LIMIT_RAW_MOVE_MM, cfg.cruise_mm_s, true);
    move_ok(-RL_LIMIT_RAW_MOVE_MM, cfg.cruise_mm_s, true);
    TEST_ASSERT_EQUAL(MOTION_ERR_LIMIT, motion_plan_move(&motion, &cfg, &cal, 10.01, 6.0, true, &plan));
    TEST_ASSERT_EQUAL(MOTION_ERR_LIMIT, motion_plan_move(&motion, &cfg, &cal, -10.5, 6.0, true, &plan));
    /* whatever max_move_mm says: the same distance without raw is fine */
    move_ok(-10.5, cfg.cruise_mm_s, false);
}

/* --- Lead and its swap with the direction --------------------------------------------------- */

static void test_forward_move_second_nip_leads(void)
{
    move_ok(38.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_EQUAL(MOTION_NIP_SECOND, motion_downstream_nip(plan.leg[0].dir));
    double mm[MOTION_NIP_COUNT];
    nip_mm_at(plan.duration_s, mm);
    TEST_ASSERT_DOUBLE_WITHIN(MM_TOL, 38.004, mm[MOTION_NIP_FIRST]);
    TEST_ASSERT_DOUBLE_WITHIN(MM_TOL, 38.004 * 1.003 + cfg.pretension_mm, mm[MOTION_NIP_SECOND]);

    /* Mid-move, past the early take-up, the second nip is ahead by the lead and the pre-tension. */
    nip_mm_at(3.0, mm);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, mm[MOTION_NIP_FIRST] * lead() + cfg.pretension_mm, mm[MOTION_NIP_SECOND]);
}

static void test_lead_pct_is_configurable(void)
{
    cfg.lead_pct = 1.5;
    move_ok(20.0, cfg.cruise_mm_s, false);
    double mm[MOTION_NIP_COUNT];
    nip_mm_at(plan.duration_s, mm);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, plan.moved_mm * 1.015 + cfg.pretension_mm, mm[MOTION_NIP_SECOND]);

    cfg.lead_pct = 0.0;
    move_ok(20.0, cfg.cruise_mm_s, false);
    nip_mm_at(plan.duration_s, mm);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, plan.moved_mm + cfg.pretension_mm, mm[MOTION_NIP_SECOND]);
}

static void test_lead_swaps_on_reverse_and_back_on_the_forward_finish(void)
{
    move_ok(-38.0, cfg.cruise_mm_s, false);
    const double overshoot = 1.0; /* max(2 × 0.5, 1) */
    const double reverse = 38.004 + overshoot;

    /* Leg 1, reverse: the first (left) nip pulls and leads. */
    TEST_ASSERT_EQUAL(MOTION_REVERSE, plan.leg[0].dir);
    TEST_ASSERT_EQUAL(MOTION_NIP_FIRST, motion_downstream_nip(plan.leg[0].dir));
    double mm[MOTION_NIP_COUNT];
    nip_mm_after_leg(0, mm);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, -(reverse * lead() + cfg.backlash_mm), mm[MOTION_NIP_FIRST]);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, -reverse, mm[MOTION_NIP_SECOND]);

    /* Leg 2, the forward finish: the second (right) nip pulls and leads again. */
    TEST_ASSERT_EQUAL(MOTION_FORWARD, plan.leg[1].dir);
    TEST_ASSERT_EQUAL(MOTION_NIP_SECOND, motion_downstream_nip(plan.leg[1].dir));
    TEST_ASSERT_DOUBLE_WITHIN(1e-12, overshoot, plan.leg[1].profile.distance_mm);
    double end[MOTION_NIP_COUNT];
    nip_mm_at(plan.duration_s, end);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, overshoot, end[MOTION_NIP_FIRST] - mm[MOTION_NIP_FIRST]);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, overshoot * lead() + cfg.backlash_mm,
                              end[MOTION_NIP_SECOND] - mm[MOTION_NIP_SECOND]);
}

/* --- Pre-tension ---------------------------------------------------------------------------- */

static void test_pretension_when_the_direction_is_unchanged(void)
{
    /* After boot the device assumes the film was fed forward: a forward move keeps the direction. */
    move_ok(10.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_DOUBLE_WITHIN(0.0, cfg.pretension_mm, plan.leg[0].early_mm);
    finish();
    move_ok(10.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_DOUBLE_WITHIN(0.0, cfg.pretension_mm, plan.leg[0].early_mm);

    /* The early mm is taken up at the start: after it, the downstream nip is pretension_mm ahead. */
    double mm[MOTION_NIP_COUNT];
    const double t = 1.0; /* 0.3 s ramp then cruise: well past the first 0.1 mm */
    nip_mm_at(t, mm);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, mm[MOTION_NIP_FIRST] * lead() + cfg.pretension_mm, mm[MOTION_NIP_SECOND]);

    cfg.pretension_mm = 0.25;
    move_ok(10.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_DOUBLE_WITHIN(0.0, 0.25, plan.leg[0].early_mm);
}

static void test_pretension_is_backlash_after_a_change_of_direction(void)
{
    move_ok(-5.0, cfg.cruise_mm_s, true); /* leaves the drive train loaded in reverse */
    finish();
    TEST_ASSERT_EQUAL(MOTION_REVERSE, motion.loaded[MOTION_NIP_FIRST]);
    TEST_ASSERT_EQUAL(MOTION_REVERSE, motion.loaded[MOTION_NIP_SECOND]);

    cfg.backlash_mm = 0.7;
    move_ok(10.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_DOUBLE_WITHIN(0.0, 0.7, plan.leg[0].early_mm);
    double mm[MOTION_NIP_COUNT];
    nip_mm_at(plan.duration_s, mm);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, 10.0 * lead() + 0.7, mm[MOTION_NIP_SECOND]);
}

static void test_reverse_after_forward_takes_up_backlash(void)
{
    move_ok(-10.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_DOUBLE_WITHIN(0.0, cfg.backlash_mm, plan.leg[0].early_mm); /* forward → reverse */
    TEST_ASSERT_DOUBLE_WITHIN(0.0, cfg.backlash_mm, plan.leg[1].early_mm); /* reverse → forward */
}

/* --- Forward finish ------------------------------------------------------------------------- */

static void test_forward_finish_is_twice_the_backlash(void)
{
    cfg.backlash_mm = 0.8;
    move_ok(-20.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_EQUAL_INT(2, plan.n_legs);
    TEST_ASSERT_DOUBLE_WITHIN(1e-12, 21.6, plan.leg[0].profile.distance_mm);
    TEST_ASSERT_DOUBLE_WITHIN(1e-12, 1.6, plan.leg[1].profile.distance_mm);
    TEST_ASSERT_DOUBLE_WITHIN(MM_TOL, -20.0, plan.moved_mm);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, -20.0, motion_plan_net_mm(&plan, plan.duration_s));
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, -21.6, motion_plan_net_mm(&plan, plan.leg[1].t0_s));
}

static void test_forward_finish_is_at_least_1_mm(void)
{
    cfg.backlash_mm = 0.3; /* 2 × 0.3 = 0.6 < 1 */
    move_ok(-20.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_DOUBLE_WITHIN(1e-12, 21.0, plan.leg[0].profile.distance_mm);
    TEST_ASSERT_DOUBLE_WITHIN(1e-12, 1.0, plan.leg[1].profile.distance_mm);

    cfg.backlash_mm = 0.0;
    move_ok(-20.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_DOUBLE_WITHIN(1e-12, 1.0, plan.leg[1].profile.distance_mm);
}

static void test_forward_moves_have_no_overshoot(void)
{
    move_ok(20.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_EQUAL_INT(1, plan.n_legs);
    TEST_ASSERT_DOUBLE_WITHIN(MM_TOL, 20.0, plan.leg[0].profile.distance_mm);
}

static void test_a_reverse_move_ends_loaded_forward(void)
{
    move_ok(-10.0, cfg.cruise_mm_s, false);
    finish();
    TEST_ASSERT_EQUAL(MOTION_FORWARD, motion.loaded[MOTION_NIP_FIRST]);
    TEST_ASSERT_EQUAL(MOTION_FORWARD, motion.loaded[MOTION_NIP_SECOND]);
    move_ok(10.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_DOUBLE_WITHIN(0.0, cfg.pretension_mm, plan.leg[0].early_mm);
}

/* --- Raw moves ------------------------------------------------------------------------------ */

static void test_raw_move_has_no_overshoot_lead_or_pretension(void)
{
    move_ok(-5.0, cfg.cruise_mm_s, true);
    TEST_ASSERT_EQUAL_INT(1, plan.n_legs);
    TEST_ASSERT_EQUAL(MOTION_REVERSE, plan.leg[0].dir);
    TEST_ASSERT_EQUAL_UINT32(1133, plan.eta_ms); /* the simulator's value */
    TEST_ASSERT_DOUBLE_WITHIN(MM_TOL, -5.0, plan.moved_mm);
    double mm[MOTION_NIP_COUNT];
    nip_mm_at(plan.duration_s, mm);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, -5.0, mm[MOTION_NIP_FIRST]);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, -5.0, mm[MOTION_NIP_SECOND]);

    move_ok(5.0, cfg.cruise_mm_s, true);
    nip_mm_at(plan.duration_s, mm);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, 5.0, mm[MOTION_NIP_SECOND]);
}

static void test_raw_move_stores_nothing(void)
{
    const rl_config_t before = cfg;
    move_ok(-5.0, cfg.cruise_mm_s, true);
    finish();
    TEST_ASSERT_EQUAL_MEMORY(&before, &cfg, sizeof(cfg));
}

static void test_normal_reverse_after_a_raw_move(void)
{
    move_ok(-5.0, cfg.cruise_mm_s, true);
    finish();
    move_ok(-10.0, cfg.cruise_mm_s, false);
    /* The overshoot and the forward finish are back. */
    TEST_ASSERT_EQUAL_INT(2, plan.n_legs);
    TEST_ASSERT_DOUBLE_WITHIN(1e-12, 11.0, plan.leg[0].profile.distance_mm);
    TEST_ASSERT_DOUBLE_WITHIN(1e-12, 1.0, plan.leg[1].profile.distance_mm);
    TEST_ASSERT_EQUAL_UINT32(2581, plan.eta_ms);
    /* The raw move left the drive train loaded in reverse: same direction, so pretension_mm; the
     * forward finish changes direction, so backlash_mm. The lead is back on both legs. */
    TEST_ASSERT_DOUBLE_WITHIN(0.0, cfg.pretension_mm, plan.leg[0].early_mm);
    TEST_ASSERT_DOUBLE_WITHIN(0.0, cfg.backlash_mm, plan.leg[1].early_mm);
    TEST_ASSERT_DOUBLE_WITHIN(1e-12, lead(), plan.leg[0].lead);
    TEST_ASSERT_DOUBLE_WITHIN(1e-12, lead(), plan.leg[1].lead);
}

static void test_normal_forward_after_a_raw_forward_move(void)
{
    move_ok(-10.0, cfg.cruise_mm_s, false);
    finish();
    move_ok(3.0, cfg.cruise_mm_s, true);
    finish();
    move_ok(10.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_DOUBLE_WITHIN(0.0, cfg.pretension_mm, plan.leg[0].early_mm);
    TEST_ASSERT_DOUBLE_WITHIN(1e-12, lead(), plan.leg[0].lead);
}

/* --- Tension -------------------------------------------------------------------------------- */

static void test_tension_turns_the_downstream_nip_only(void)
{
    TEST_ASSERT_EQUAL(MOTION_OK, motion_plan_tension(&motion, &cfg, &cal, cfg.pretension_mm, &plan));
    TEST_ASSERT_EQUAL_INT(1, plan.n_legs);
    TEST_ASSERT_EQUAL(MOTION_LEG_TENSION, plan.leg[0].kind);
    TEST_ASSERT_EQUAL_UINT32(141, plan.eta_ms); /* the simulator's value */
    TEST_ASSERT_DOUBLE_WITHIN(0.0, 0.0, plan.moved_mm);
    TEST_ASSERT_DOUBLE_WITHIN(0.0, 0.0, motion_plan_net_mm(&plan, plan.duration_s));
    double mm[MOTION_NIP_COUNT];
    nip_mm_at(plan.duration_s, mm);
    TEST_ASSERT_DOUBLE_WITHIN(0.0, 0.0, mm[MOTION_NIP_FIRST]);
    TEST_ASSERT_DOUBLE_WITHIN(1e-12, 0.1, mm[MOTION_NIP_SECOND]);

    TEST_ASSERT_EQUAL(MOTION_OK, motion_plan_tension(&motion, &cfg, &cal, RL_LIMIT_MAX_TENSION_MM, &plan));
    TEST_ASSERT_EQUAL_UINT32(633, plan.eta_ms);
}

static void test_tension_cap(void)
{
    TEST_ASSERT_EQUAL(MOTION_ERR_LIMIT, motion_plan_tension(&motion, &cfg, &cal, 2.01, &plan));
    TEST_ASSERT_EQUAL(MOTION_ERR_BAD_ARG, motion_plan_tension(&motion, &cfg, &cal, -0.1, &plan));
    TEST_ASSERT_EQUAL(MOTION_ERR_BAD_ARG, motion_plan_tension(&motion, &cfg, &cal, NAN, &plan));
    /* pretension_mm 0 as the default distance: nothing to do, done at once */
    TEST_ASSERT_EQUAL(MOTION_OK, motion_plan_tension(&motion, &cfg, &cal, 0.0, &plan));
    TEST_ASSERT_EQUAL_INT(0, plan.n_legs);
    TEST_ASSERT_EQUAL_UINT32(0, plan.eta_ms);
}

static void test_tension_loads_only_the_downstream_nip(void)
{
    move_ok(-5.0, cfg.cruise_mm_s, true);
    finish();
    TEST_ASSERT_EQUAL(MOTION_OK, motion_plan_tension(&motion, &cfg, &cal, 0.5, &plan));
    finish();
    TEST_ASSERT_EQUAL(MOTION_REVERSE, motion.loaded[MOTION_NIP_FIRST]);
    TEST_ASSERT_EQUAL(MOTION_FORWARD, motion.loaded[MOTION_NIP_SECOND]);
    /* A forward move now: its downstream (second) nip is already loaded forward. */
    move_ok(10.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_DOUBLE_WITHIN(0.0, cfg.pretension_mm, plan.leg[0].early_mm);
}

/* --- Advance -------------------------------------------------------------------------------- */

static void test_advance_needs_a_pitch(void)
{
    TEST_ASSERT_EQUAL(MOTION_ERR_NOT_CONFIGURED, motion_plan_advance(&motion, &cfg, &cal, 1, &plan));
    TEST_ASSERT_EQUAL(MOTION_ERR_BAD_ARG, motion_plan_advance(&motion, &cfg, &cal, 0, &plan));
}

static void test_advance_moves_frames_times_pitch(void)
{
    cfg.pitch_set = true;
    cfg.pitch_mm = 38.0;
    TEST_ASSERT_EQUAL(MOTION_OK, motion_plan_advance(&motion, &cfg, &cal, 1, &plan));
    TEST_ASSERT_EQUAL_UINT32(6634, plan.eta_ms); /* the same as move 38 */
    TEST_ASSERT_DOUBLE_WITHIN(MM_TOL, 38.004, plan.moved_mm);
    TEST_ASSERT_EQUAL_INT(1, plan.n_legs);
    TEST_ASSERT_DOUBLE_WITHIN(0.0, cfg.pretension_mm, plan.leg[0].early_mm);

    TEST_ASSERT_EQUAL(MOTION_OK, motion_plan_advance(&motion, &cfg, &cal, 6, &plan)); /* 228 mm */
    TEST_ASSERT_DOUBLE_WITHIN(0.01, 228.0, plan.moved_mm);
    TEST_ASSERT_EQUAL(MOTION_ERR_LIMIT, motion_plan_advance(&motion, &cfg, &cal, 7, &plan)); /* 266 mm */
}

static void test_advance_runs_at_the_cruise_speed(void)
{
    cfg.pitch_set = true;
    cfg.pitch_mm = 38.0;
    cfg.cruise_mm_s = 3.0;
    TEST_ASSERT_EQUAL(MOTION_OK, motion_plan_advance(&motion, &cfg, &cal, 1, &plan));
    double v;
    motion_profile_at(&plan.leg[0].profile, plan.leg[0].profile.duration_s / 2.0, &v);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, 3.0, v);
}

/* --- Step targets --------------------------------------------------------------------------- */

static void test_step_targets_use_each_nips_calibration_and_the_trim(void)
{
    cfg.lead_pct = 0.0;
    cfg.pretension_mm = 0.0;
    cal.mm_per_step[MOTION_NIP_FIRST] = 0.01;
    cal.mm_per_step[MOTION_NIP_SECOND] = 0.008;
    cal.trim = 1.01;
    move_ok(10.0, cfg.cruise_mm_s, false);
    int32_t steps[MOTION_NIP_COUNT];
    motion_plan_targets(&plan, plan.duration_s, steps);
    TEST_ASSERT_EQUAL_INT32(1000, steps[MOTION_NIP_FIRST]);
    TEST_ASSERT_EQUAL_INT32(1263, steps[MOTION_NIP_SECOND]); /* 10 × 1.01 / 0.008 = 1262.5 → 1263 */
    motion_plan_targets(&plan, 0.0, steps);
    TEST_ASSERT_EQUAL_INT32(0, steps[MOTION_NIP_FIRST]);
    TEST_ASSERT_EQUAL_INT32(0, steps[MOTION_NIP_SECOND]);
}

static void test_step_targets_at_the_defaults(void)
{
    move_ok(38.0, cfg.cruise_mm_s, false);
    int32_t steps[MOTION_NIP_COUNT];
    motion_plan_targets(&plan, plan.duration_s, steps);
    TEST_ASSERT_EQUAL_INT32(3884, steps[MOTION_NIP_FIRST]);
    TEST_ASSERT_EQUAL_INT32((int32_t)llround((38.004 * 1.003 + 0.1) * 102.2), steps[MOTION_NIP_SECOND]);

    /* A reverse move ends with each nip's net steps; the first nip at -moved_mm. */
    move_ok(-38.0, cfg.cruise_mm_s, false);
    motion_plan_targets(&plan, plan.duration_s, steps);
    double mm[MOTION_NIP_COUNT];
    nip_mm_at(plan.duration_s, mm);
    TEST_ASSERT_EQUAL_INT32((int32_t)llround(mm[0] * 102.2), steps[MOTION_NIP_FIRST]);
    TEST_ASSERT_EQUAL_INT32((int32_t)llround(mm[1] * 102.2), steps[MOTION_NIP_SECOND]);
}

static void test_step_targets_change_by_at_most_one_step_per_half_ms(void)
{
    /* At ≤ 9 mm/s (about 920 half-steps/s) a nip never needs two half-steps within 0.5 ms, so a
     * step timer ticking at 2 kHz or faster never falls behind its targets. */
    move_ok(-38.0, cfg.cruise_mm_s, false);
    int32_t prev[MOTION_NIP_COUNT] = {0, 0}, now[MOTION_NIP_COUNT];
    for (double t = 0.0005; t <= plan.duration_s + 0.001; t += 0.0005) {
        motion_plan_targets(&plan, t, now);
        for (int nip = 0; nip < MOTION_NIP_COUNT; nip++) {
            TEST_ASSERT_TRUE(labs((long)(now[nip] - prev[nip])) <= 1);
        }
        prev[0] = now[0];
        prev[1] = now[1];
    }
}

/* --- Cutting a plan short ------------------------------------------------------------------- */

static void test_ramped_stop(void)
{
    move_ok(38.0, cfg.cruise_mm_s, false);
    const double at = motion_plan_net_mm(&plan, 3.0);
    motion_plan_cut(&plan, 3.0, cfg.accel_mm_s2);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, 3.3, plan.duration_s); /* 6 mm/s down at 20 mm/s²: 0.3 s */
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, at + 0.9, motion_plan_net_mm(&plan, plan.duration_s));
    TEST_ASSERT_EQUAL_UINT32(6634, plan.eta_ms); /* the reply's values stay */
    TEST_ASSERT_DOUBLE_WITHIN(MM_TOL, 38.004, plan.moved_mm);
}

static void test_immediate_stop_drops_the_forward_finish(void)
{
    move_ok(-38.0, cfg.cruise_mm_s, false);
    motion_plan_cut(&plan, 2.0, 0.0);
    TEST_ASSERT_EQUAL_INT(1, plan.n_legs);
    TEST_ASSERT_DOUBLE_WITHIN(1e-9, 2.0, plan.duration_s);
    finish();
    /* Stopped mid-reverse: the next forward move takes up backlash_mm. */
    TEST_ASSERT_EQUAL(MOTION_REVERSE, motion.loaded[MOTION_NIP_FIRST]);
    move_ok(5.0, cfg.cruise_mm_s, false);
    TEST_ASSERT_DOUBLE_WITHIN(0.0, cfg.backlash_mm, plan.leg[0].early_mm);
}

static void test_stop_during_the_forward_finish(void)
{
    move_ok(-10.0, cfg.cruise_mm_s, false);
    const double t = plan.leg[1].t0_s + 0.1;
    motion_plan_cut(&plan, t, cfg.accel_mm_s2);
    TEST_ASSERT_EQUAL_INT(2, plan.n_legs);
    TEST_ASSERT_TRUE(plan.duration_s > t);
    finish();
    TEST_ASSERT_EQUAL(MOTION_FORWARD, motion.loaded[MOTION_NIP_FIRST]);
}

static void test_stop_before_the_start_commits_nothing(void)
{
    move_ok(-10.0, cfg.cruise_mm_s, false);
    motion_plan_cut(&plan, 0.0, 0.0);
    TEST_ASSERT_DOUBLE_WITHIN(0.0, 0.0, plan.duration_s);
    finish();
    TEST_ASSERT_EQUAL(MOTION_FORWARD, motion.loaded[MOTION_NIP_FIRST]);
    TEST_ASSERT_EQUAL(MOTION_FORWARD, motion.loaded[MOTION_NIP_SECOND]);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_trapezoid_reaches_cruise);
    RUN_TEST(test_trapezoid_short_move_is_a_triangle);
    RUN_TEST(test_trapezoid_is_monotonic);
    RUN_TEST(test_empty_profile);
    RUN_TEST(test_forward_move_matches_simulator);
    RUN_TEST(test_reverse_move_matches_simulator);
    RUN_TEST(test_zero_move_has_no_legs);
    RUN_TEST(test_moved_mm_is_rounded_to_whole_steps_of_the_first_nip);
    RUN_TEST(test_speed_above_max_is_clamped);
    RUN_TEST(test_speed_and_mm_must_be_valid);
    RUN_TEST(test_a_bad_calibration_is_refused);
    RUN_TEST(test_nip_speeds_stay_within_the_limit_at_the_defaults);
    RUN_TEST(test_move_cap);
    RUN_TEST(test_raw_move_cap);
    RUN_TEST(test_forward_move_second_nip_leads);
    RUN_TEST(test_lead_pct_is_configurable);
    RUN_TEST(test_lead_swaps_on_reverse_and_back_on_the_forward_finish);
    RUN_TEST(test_pretension_when_the_direction_is_unchanged);
    RUN_TEST(test_pretension_is_backlash_after_a_change_of_direction);
    RUN_TEST(test_reverse_after_forward_takes_up_backlash);
    RUN_TEST(test_forward_finish_is_twice_the_backlash);
    RUN_TEST(test_forward_finish_is_at_least_1_mm);
    RUN_TEST(test_forward_moves_have_no_overshoot);
    RUN_TEST(test_a_reverse_move_ends_loaded_forward);
    RUN_TEST(test_raw_move_has_no_overshoot_lead_or_pretension);
    RUN_TEST(test_raw_move_stores_nothing);
    RUN_TEST(test_normal_reverse_after_a_raw_move);
    RUN_TEST(test_normal_forward_after_a_raw_forward_move);
    RUN_TEST(test_tension_turns_the_downstream_nip_only);
    RUN_TEST(test_tension_cap);
    RUN_TEST(test_tension_loads_only_the_downstream_nip);
    RUN_TEST(test_advance_needs_a_pitch);
    RUN_TEST(test_advance_moves_frames_times_pitch);
    RUN_TEST(test_advance_runs_at_the_cruise_speed);
    RUN_TEST(test_step_targets_use_each_nips_calibration_and_the_trim);
    RUN_TEST(test_step_targets_at_the_defaults);
    RUN_TEST(test_step_targets_change_by_at_most_one_step_per_half_ms);
    RUN_TEST(test_ramped_stop);
    RUN_TEST(test_immediate_stop_drops_the_forward_finish);
    RUN_TEST(test_stop_during_the_forward_finish);
    RUN_TEST(test_stop_before_the_start_commits_nothing);
    return UNITY_END();
}
