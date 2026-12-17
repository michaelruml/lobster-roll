/* The calib block, version 2 (protocol/CALIB.md): encode and decode, as calib_block.py does. */
#include "rl_calib.h"

#include <math.h>
#include <string.h>

#include "rl_config.h"

#define U32_MAX_UNITS 4294967295.0
#define MAX_RAW 300 /* bytes a block of RL_CALIB_MAX_LEN characters can decode to */

static const char k_b64[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

uint32_t rl_calib_crc32(const uint8_t *data, size_t len)
{
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (int k = 0; k < 8; k++) {
            crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
        }
    }
    return crc ^ 0xFFFFFFFFu;
}

static void put_u32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

static uint32_t get_u32(const uint8_t *p)
{
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

/* Standard base64 with padding; `out` holds 4 * ceil(len / 3) + 1 bytes. */
static void b64_encode(const uint8_t *in, size_t len, char *out)
{
    size_t o = 0;
    for (size_t i = 0; i < len; i += 3) {
        const uint32_t n = (uint32_t)in[i] << 16 | (i + 1 < len ? (uint32_t)in[i + 1] << 8 : 0) |
                           (i + 2 < len ? in[i + 2] : 0);
        out[o++] = k_b64[n >> 18 & 63];
        out[o++] = k_b64[n >> 12 & 63];
        out[o++] = i + 1 < len ? k_b64[n >> 6 & 63] : '=';
        out[o++] = i + 2 < len ? k_b64[n & 63] : '=';
    }
    out[o] = '\0';
}

static int b64_value(char c)
{
    const char *hit = c != '\0' ? strchr(k_b64, c) : NULL;
    return hit != NULL ? (int)(hit - k_b64) : -1;
}

/* Decode `in` (one spelling only: encoding the bytes again must give `in`). -1 when it is not. */
static int b64_decode(const char *in, uint8_t *out, size_t size)
{
    const size_t len = strlen(in);
    if (len % 4 != 0 || len / 4 * 3 > size) {
        return -1;
    }
    size_t o = 0;
    for (size_t i = 0; i < len; i += 4) {
        const bool last = i + 4 == len;
        const int pad = (last && in[i + 3] == '=') + (last && in[i + 2] == '=');
        int v[4] = {0, 0, 0, 0};
        for (int k = 0; k < 4 - pad; k++) {
            v[k] = b64_value(in[i + k]);
            if (v[k] < 0) {
                return -1;
            }
        }
        const uint32_t n = (uint32_t)v[0] << 18 | (uint32_t)v[1] << 12 | (uint32_t)v[2] << 6 | (uint32_t)v[3];
        out[o++] = (uint8_t)(n >> 16);
        if (pad < 2) {
            out[o++] = (uint8_t)(n >> 8);
        }
        if (pad < 1) {
            out[o++] = (uint8_t)n;
        }
    }
    char again[MAX_RAW / 3 * 4 + 8];
    b64_encode(out, o, again);
    return strcmp(again, in) == 0 ? (int)o : -1;
}

void rl_calib_estimate(rl_calib_t *out)
{
    out->mm_per_step[0] = 1.0 / RL_CALIB_EST_HALF_STEPS_PER_MM;
    out->mm_per_step[1] = 1.0 / RL_CALIB_EST_HALF_STEPS_PER_MM;
    out->trim = 1.0;
    out->backlash_mm = 0.5;
}

/* `value` in units of 1e-9, above 0 and at most what a u32 holds; else the reason, as calib_block.py
 * gives it. */
static const char *fixed(double value, uint32_t *units, const char *too_small, const char *too_big)
{
    const double u = isfinite(value) ? round(value * 1e9) : 0.0;
    if (u <= 0.0) {
        return too_small;
    }
    if (u > U32_MAX_UNITS) {
        return too_big;
    }
    *units = (uint32_t)u;
    return NULL;
}

bool rl_calib_encode(const rl_calib_t *c, char *out, size_t size, const char **why)
{
    static const char *const mps_small = "film mm per step must be above 0";
    static const char *const mps_big = "film mm per step must be at most 4.294967295";
    uint32_t first = 0, second = 0, trim = 0;
    const char *reason = fixed(c->mm_per_step[0], &first, mps_small, mps_big);
    if (reason == NULL) {
        reason = fixed(c->mm_per_step[1], &second, mps_small, mps_big);
    }
    if (reason == NULL) {
        reason = fixed(c->trim, &trim, "trim must be above 0", "trim must be at most 4.294967295");
    }
    if (reason == NULL &&
        (!isfinite(c->backlash_mm) || c->backlash_mm < 0.0 || c->backlash_mm > RL_CALIB_MAX_BACKLASH_MM)) {
        reason = "backlash_mm must be 0 to 5";
    }
    if (reason == NULL && size < RL_CALIB_BLOCK_LEN + 1) {
        reason = "no room for the block";
    }
    if (why != NULL) {
        *why = reason;
    }
    if (reason != NULL) {
        return false;
    }
    uint8_t raw[RL_CALIB_BYTES] = {'L', 'R', RL_CALIB_VERSION, 0};
    put_u32(raw + 4, first);
    put_u32(raw + 8, second);
    put_u32(raw + 12, trim);
    put_u32(raw + 16, (uint32_t)round(c->backlash_mm * RL_CALIB_BACKLASH_SCALE));
    put_u32(raw + 20, rl_calib_crc32(raw, 20));
    b64_encode(raw, sizeof(raw), out);
    return true;
}

bool rl_calib_decode(const char *block, rl_calib_t *out, const char **why)
{
    uint8_t raw[MAX_RAW];
    const char *reason = NULL;
    const int n = b64_decode(block, raw, sizeof(raw));
    if (n < 0) {
        reason = "not base64";
    } else if (n < 3 || raw[0] != 'L' || raw[1] != 'R') {
        reason = "not a calibration block";
    } else if (raw[2] != RL_CALIB_VERSION) {
        reason = "not a version 2 calibration block";
    } else if (n != RL_CALIB_BYTES) {
        reason = "not 24 bytes";
    } else if (rl_calib_crc32(raw, 20) != get_u32(raw + 20)) {
        reason = "checksum does not match";
    } else if (raw[3] != 0) {
        reason = "reserved byte is not 0";
    } else if (get_u32(raw + 4) == 0 || get_u32(raw + 8) == 0) {
        reason = "film mm per step must be above 0";
    } else if (get_u32(raw + 12) == 0) {
        reason = "trim must be above 0";
    } else if (get_u32(raw + 16) > RL_CALIB_MAX_BACKLASH_MM * RL_CALIB_BACKLASH_SCALE) {
        reason = "backlash_mm must be 0 to 5";
    }
    if (why != NULL) {
        *why = reason;
    }
    if (reason != NULL) {
        return false;
    }
    out->mm_per_step[0] = get_u32(raw + 4) / RL_CALIB_MM_PER_STEP_SCALE;
    out->mm_per_step[1] = get_u32(raw + 8) / RL_CALIB_MM_PER_STEP_SCALE;
    out->trim = get_u32(raw + 12) / RL_CALIB_TRIM_SCALE;
    out->backlash_mm = get_u32(raw + 16) / RL_CALIB_BACKLASH_SCALE;
    return true;
}
