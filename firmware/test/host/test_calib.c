/*
 * The calib block, version 2 (components/config/calib.c, protocol/CALIB.md), against the golden
 * vectors in protocol/examples/calib/vectors.ndjson that lobster_roll/calibration/calib_block.py is
 * tested against too: every readable block decodes to exactly its values and they encode back to
 * exactly the block; every refused block gives the vector's reason.
 */
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cJSON.h"
#include "rl_calib.h"
#include "rl_config.h"
#include "unity.h"

#define MAX_VECTORS 64

static cJSON *vectors[MAX_VECTORS];
static int n_vectors;

void setUp(void) {}
void tearDown(void) {}

static void load_vectors(void)
{
    FILE *file = fopen(CALIB_VECTORS, "r");
    TEST_ASSERT_NOT_NULL_MESSAGE(file, CALIB_VECTORS);
    char line[1024];
    n_vectors = 0;
    while (fgets(line, sizeof(line), file) != NULL) {
        if (line[0] == '\n' || line[0] == '\0') {
            continue;
        }
        TEST_ASSERT_TRUE(n_vectors < MAX_VECTORS);
        vectors[n_vectors] = cJSON_Parse(line);
        TEST_ASSERT_NOT_NULL_MESSAGE(vectors[n_vectors], line);
        n_vectors++;
    }
    fclose(file);
}

static const char *str(const cJSON *v, const char *key)
{
    const cJSON *item = cJSON_GetObjectItemCaseSensitive(v, key);
    return cJSON_IsString(item) ? item->valuestring : NULL;
}

static double num(const cJSON *v, const char *key)
{
    return cJSON_GetObjectItemCaseSensitive(v, key)->valuedouble;
}

static void test_the_vectors_cover_both_kinds(void)
{
    int readable = 0, refused = 0;
    for (int i = 0; i < n_vectors; i++) {
        TEST_ASSERT_NOT_NULL(str(vectors[i], "name"));
        TEST_ASSERT_NOT_NULL(str(vectors[i], "block"));
        if (str(vectors[i], "why") != NULL) {
            refused++;
        } else {
            readable++;
        }
    }
    TEST_ASSERT_TRUE(readable >= 5);
    TEST_ASSERT_TRUE(refused >= 10);
}

static void test_readable_blocks_decode_to_their_values_and_encode_back(void)
{
    for (int i = 0; i < n_vectors; i++) {
        const cJSON *v = vectors[i];
        if (str(v, "why") != NULL) {
            continue;
        }
        const char *name = str(v, "name");
        const cJSON *mps = cJSON_GetObjectItemCaseSensitive(v, "mm_per_step");
        rl_calib_t c;
        const char *why = "unset";
        TEST_ASSERT_TRUE_MESSAGE(rl_calib_decode(str(v, "block"), &c, &why), name);
        TEST_ASSERT_NULL_MESSAGE(why, name);
        /* exactly: the decoder gives units / scale, the nearest double to the vector's decimal */
        TEST_ASSERT_TRUE_MESSAGE(c.mm_per_step[0] == cJSON_GetArrayItem(mps, 0)->valuedouble, name);
        TEST_ASSERT_TRUE_MESSAGE(c.mm_per_step[1] == cJSON_GetArrayItem(mps, 1)->valuedouble, name);
        TEST_ASSERT_TRUE_MESSAGE(c.trim == num(v, "trim"), name);
        TEST_ASSERT_TRUE_MESSAGE(c.backlash_mm == num(v, "backlash_mm"), name);

        rl_calib_t from = {
            .mm_per_step = {cJSON_GetArrayItem(mps, 0)->valuedouble, cJSON_GetArrayItem(mps, 1)->valuedouble},
            .trim = num(v, "trim"),
            .backlash_mm = num(v, "backlash_mm"),
        };
        char block[RL_CALIB_BLOCK_LEN + 1];
        TEST_ASSERT_TRUE_MESSAGE(rl_calib_encode(&from, block, sizeof(block), &why), name);
        TEST_ASSERT_EQUAL_STRING_MESSAGE(str(v, "block"), block, name);
    }
}

static void test_refused_blocks_give_the_vectors_reason(void)
{
    for (int i = 0; i < n_vectors; i++) {
        const cJSON *v = vectors[i];
        if (str(v, "why") == NULL) {
            continue;
        }
        rl_calib_t c = {.mm_per_step = {1.0, 2.0}, .trim = 3.0, .backlash_mm = 4.0};
        const char *why = NULL;
        TEST_ASSERT_FALSE_MESSAGE(rl_calib_decode(str(v, "block"), &c, &why), str(v, "name"));
        TEST_ASSERT_EQUAL_STRING_MESSAGE(str(v, "why"), why, str(v, "name"));
        TEST_ASSERT_EQUAL_DOUBLE(2.0, c.mm_per_step[1]); /* unchanged */
    }
}

static void test_the_estimate_is_the_first_vector_and_the_default_setting(void)
{
    rl_calib_t est;
    rl_calib_estimate(&est);
    char block[RL_CALIB_BLOCK_LEN + 1];
    TEST_ASSERT_TRUE(rl_calib_encode(&est, block, sizeof(block), NULL));
    TEST_ASSERT_EQUAL_STRING(str(vectors[0], "block"), block);
    rl_config_t cfg;
    rl_config_defaults(&cfg);
    TEST_ASSERT_EQUAL_STRING(block, cfg.calib);
    TEST_ASSERT_FALSE(cfg.calibrated);
    TEST_ASSERT_EQUAL_DOUBLE(cfg.backlash_mm, est.backlash_mm);
}

static void test_encode_refuses_what_the_block_cannot_hold(void)
{
    static const struct {
        rl_calib_t c;
        const char *why;
    } cases[] = {
        {{{0.0, 0.01}, 1.0, 0.5}, "film mm per step must be above 0"},
        {{{0.01, -0.01}, 1.0, 0.5}, "film mm per step must be above 0"},
        {{{0.01, 4e-10}, 1.0, 0.5}, "film mm per step must be above 0"}, /* rounds to 0 units */
        {{{NAN, 0.01}, 1.0, 0.5}, "film mm per step must be above 0"},
        {{{4.3, 0.01}, 1.0, 0.5}, "film mm per step must be at most 4.294967295"},
        {{{0.01, 0.01}, 0.0, 0.5}, "trim must be above 0"},
        {{{0.01, 0.01}, 5.0, 0.5}, "trim must be at most 4.294967295"},
        {{{0.01, 0.01}, 1.0, -0.1}, "backlash_mm must be 0 to 5"},
        {{{0.01, 0.01}, 1.0, 5.1}, "backlash_mm must be 0 to 5"},
        {{{0.01, 0.01}, 1.0, INFINITY}, "backlash_mm must be 0 to 5"},
    };
    char block[RL_CALIB_BLOCK_LEN + 1];
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        const char *why = NULL;
        TEST_ASSERT_FALSE(rl_calib_encode(&cases[i].c, block, sizeof(block), &why));
        TEST_ASSERT_EQUAL_STRING(cases[i].why, why);
    }
    const rl_calib_t ok = {{0.01, 0.01}, 1.0, 0.5};
    const char *why = NULL;
    TEST_ASSERT_FALSE(rl_calib_encode(&ok, block, RL_CALIB_BLOCK_LEN, &why)); /* no room for the '\0' */
    TEST_ASSERT_NOT_NULL(why);
}

static void test_crc32_is_zlibs(void)
{
    TEST_ASSERT_EQUAL_HEX32(0xCBF43926u, rl_calib_crc32((const uint8_t *)"123456789", 9)); /* the check value */
    TEST_ASSERT_EQUAL_HEX32(0x00000000u, rl_calib_crc32(NULL, 0));
}

static void test_every_single_bit_change_is_refused(void)
{
    /* Any one bit changed in the stored bytes is refused (the reason CALIB.md gives the CRC). */
    const char *good = str(vectors[2], "block");
    rl_calib_t c;
    TEST_ASSERT_TRUE(rl_calib_decode(good, &c, NULL));
    for (size_t pos = 0; pos < strlen(good); pos++) {
        for (int bit = 0; bit < 6; bit++) {
            static const char alphabet[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
            char bad[RL_CALIB_BLOCK_LEN + 1];
            strcpy(bad, good);
            const int value = (int)(strchr(alphabet, good[pos]) - alphabet);
            bad[pos] = alphabet[value ^ (1 << bit)];
            TEST_ASSERT_FALSE_MESSAGE(rl_calib_decode(bad, &c, NULL), bad);
        }
    }
}

int main(void)
{
    UNITY_BEGIN();
    load_vectors();
    RUN_TEST(test_the_vectors_cover_both_kinds);
    RUN_TEST(test_readable_blocks_decode_to_their_values_and_encode_back);
    RUN_TEST(test_refused_blocks_give_the_vectors_reason);
    RUN_TEST(test_the_estimate_is_the_first_vector_and_the_default_setting);
    RUN_TEST(test_encode_refuses_what_the_block_cannot_hold);
    RUN_TEST(test_crc32_is_zlibs);
    RUN_TEST(test_every_single_bit_change_is_refused);
    for (int i = 0; i < n_vectors; i++) {
        cJSON_Delete(vectors[i]);
    }
    return UNITY_END();
}
