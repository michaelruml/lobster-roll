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
 * See protocol/SPEC.md §5.2-§5.4, §5.8, §8 and LH-AIO §5, §6.
 */
#pragma once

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

#ifdef __cplusplus
}
#endif
