/* Wire helpers: number text, UTF-8, the calib block. */
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "protocol.h"
#include "rl_calib.h"

const char *proto_fmt_number(double value, char *buf, size_t size)
{
    if (!isfinite(value)) {
        snprintf(buf, size, "null"); /* never sent: every number the device writes is finite */
        return buf;
    }
    value += 0.0; /* -0.0 -> 0.0 */
    if (value == trunc(value) && fabs(value) < 1e16) {
        snprintf(buf, size, "%.1f", value);
        return buf;
    }
    for (int precision = 1; precision <= 17; precision++) {
        snprintf(buf, size, "%.*g", precision, value);
        if (strtod(buf, NULL) == value) {
            break;
        }
    }
    return buf;
}

bool proto_utf8_valid(const char *s, size_t len)
{
    const unsigned char *p = (const unsigned char *)s;
    size_t i = 0;
    while (i < len) {
        const unsigned char c = p[i];
        size_t n;
        uint32_t cp;
        if (c < 0x80) {
            i++;
            continue;
        } else if ((c & 0xE0) == 0xC0) {
            n = 1;
            cp = c & 0x1F;
        } else if ((c & 0xF0) == 0xE0) {
            n = 2;
            cp = c & 0x0F;
        } else if ((c & 0xF8) == 0xF0) {
            n = 3;
            cp = c & 0x07;
        } else {
            return false;
        }
        if (i + n >= len) { /* the continuation bytes run past the end */
            return false;
        }
        for (size_t k = 1; k <= n; k++) {
            if ((p[i + k] & 0xC0) != 0x80) {
                return false;
            }
            cp = (cp << 6) | (p[i + k] & 0x3F);
        }
        static const uint32_t min_cp[4] = {0, 0x80, 0x800, 0x10000};
        if (cp < min_cp[n] || cp > 0x10FFFF || (cp >= 0xD800 && cp <= 0xDFFF)) {
            return false;
        }
        i += n + 1;
    }
    return true;
}

size_t proto_utf8_chars(const char *s)
{
    size_t n = 0;
    for (const unsigned char *p = (const unsigned char *)s; *p != '\0'; p++) {
        n += (*p & 0xC0) != 0x80;
    }
    return n;
}

bool proto_calib_parse(const char *block, motion_calib_t *out, double *backlash_mm, const char **why)
{
    rl_calib_t calib;
    if (!rl_calib_decode(block, &calib, why)) {
        return false;
    }
    out->mm_per_step[MOTION_NIP_FIRST] = calib.mm_per_step[0];
    out->mm_per_step[MOTION_NIP_SECOND] = calib.mm_per_step[1];
    out->trim = calib.trim;
    if (backlash_mm != NULL) {
        *backlash_mm = calib.backlash_mm;
    }
    return true;
}
