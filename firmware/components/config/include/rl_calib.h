/*
 * The calib block, version 2 (protocol/CALIB.md): 24 bytes of fixed-point fields and a CRC-32, sent
 * and stored as 32 characters of base64. The same format as lobster_roll/calibration/calib_block.py;
 * both are tested against protocol/examples/calib/vectors.ndjson.
 *
 * Pure C, no ESP-IDF.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define RL_CALIB_VERSION 2
#define RL_CALIB_BYTES 24     /* magic, version, reserved, four u32 fields, CRC-32 */
#define RL_CALIB_BLOCK_LEN 32 /* characters of base64 */
#define RL_CALIB_MM_PER_STEP_SCALE 1e9 /* film mm per step in units of 1e-9 mm */
#define RL_CALIB_TRIM_SCALE 1e9        /* the trim in units of 1e-9 */
#define RL_CALIB_BACKLASH_SCALE 1e6    /* backlash_mm in units of 1e-6 mm */
#define RL_CALIB_MAX_BACKLASH_MM 5.0   /* the range of the backlash_mm setting */

/* What the block holds: film mm per drive step of the first and the second section, the trim (a
 * factor on the second section's steps on top of its own mm per step) and the backlash in mm. */
typedef struct {
    double mm_per_step[2];
    double trim;
    double backlash_mm;
} rl_calib_t;

/* The built-in estimate before it is encoded: 1/RL_CALIB_EST_HALF_STEPS_PER_MM at both sections,
 * trim 1, backlash 0.5 mm (the backlash_mm default). */
void rl_calib_estimate(rl_calib_t *out);

/* Encode `c` into `out` (at least RL_CALIB_BLOCK_LEN + 1 bytes). False, with a reason, when a value
 * cannot be held (the same reasons as the decoder). */
bool rl_calib_encode(const rl_calib_t *c, char *out, size_t size, const char **why);

/* Decode a block. False, with the reason a device gives after "calib block not readable: ", when it
 * cannot be read; `out` is then unchanged. The values are exactly units / scale. */
bool rl_calib_decode(const char *block, rl_calib_t *out, const char **why);

/* CRC-32 (IEEE 802.3, as zlib's crc32). */
uint32_t rl_calib_crc32(const uint8_t *data, size_t len);

#ifdef __cplusplus
}
#endif
