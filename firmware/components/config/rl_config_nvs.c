/* NVS storage of the settings: namespace "robolobster", one entry per key. Numbers are stored as
 * 8-byte blobs (NVS has no double type); a missing entry keeps the default. pitch_mm null is a
 * missing entry. The calib entry exists only once a measured block has been written, which is
 * what makes `calibrated` true. */
#include "rl_config.h"

#include <string.h>

#include "esp_check.h"
#include "nvs.h"
#include "nvs_flash.h"

static const char *TAG = "config";
static const char *NS = "robolobster";

static const rl_cfg_key_t k_numbers[] = {
    RL_CFG_PITCH_MM,   RL_CFG_CRUISE_MM_S,   RL_CFG_ACCEL_MM_S2,
    RL_CFG_BACKLASH_MM, RL_CFG_PRETENSION_MM, RL_CFG_LEAD_PCT,
};

static double *number_field(rl_config_t *cfg, rl_cfg_key_t key)
{
    switch (key) {
    case RL_CFG_PITCH_MM: return &cfg->pitch_mm;
    case RL_CFG_CRUISE_MM_S: return &cfg->cruise_mm_s;
    case RL_CFG_ACCEL_MM_S2: return &cfg->accel_mm_s2;
    case RL_CFG_BACKLASH_MM: return &cfg->backlash_mm;
    case RL_CFG_PRETENSION_MM: return &cfg->pretension_mm;
    case RL_CFG_LEAD_PCT: return &cfg->lead_pct;
    default: return NULL;
    }
}

static esp_err_t init_flash(void)
{
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_LOGW(TAG, "NVS partition unreadable (%s), erasing it", esp_err_to_name(err));
        ESP_RETURN_ON_ERROR(nvs_flash_erase(), TAG, "nvs_flash_erase");
        err = nvs_flash_init();
    }
    return err;
}

esp_err_t rl_config_load(rl_config_t *cfg)
{
    rl_config_defaults(cfg);
    ESP_RETURN_ON_ERROR(init_flash(), TAG, "nvs_flash_init");
    nvs_handle_t h;
    esp_err_t err = nvs_open(NS, NVS_READONLY, &h);
    if (err == ESP_ERR_NVS_NOT_FOUND) {
        return ESP_OK; /* nothing stored yet: a fresh flash */
    }
    ESP_RETURN_ON_ERROR(err, TAG, "nvs_open");

    for (size_t i = 0; i < sizeof(k_numbers) / sizeof(k_numbers[0]); i++) {
        const rl_cfg_key_t key = k_numbers[i];
        double value;
        size_t len = sizeof(value);
        if (nvs_get_blob(h, rl_cfg_key_name(key), &value, &len) == ESP_OK && len == sizeof(value) &&
            rl_cfg_number_ok(key, value)) {
            *number_field(cfg, key) = value;
            if (key == RL_CFG_PITCH_MM) {
                cfg->pitch_set = true;
            }
        }
    }
    size_t len = sizeof(cfg->calib);
    if (nvs_get_str(h, rl_cfg_key_name(RL_CFG_CALIB), cfg->calib, &len) == ESP_OK) {
        cfg->calibrated = true;
    } else {
        rl_config_t defaults;
        rl_config_defaults(&defaults);
        memcpy(cfg->calib, defaults.calib, sizeof(cfg->calib));
    }
    nvs_close(h);
    return ESP_OK;
}

esp_err_t rl_config_save(const rl_config_t *cfg)
{
    nvs_handle_t h;
    ESP_RETURN_ON_ERROR(nvs_open(NS, NVS_READWRITE, &h), TAG, "nvs_open");
    rl_config_t copy = *cfg;
    esp_err_t err = ESP_OK;
    for (size_t i = 0; i < sizeof(k_numbers) / sizeof(k_numbers[0]) && err == ESP_OK; i++) {
        const rl_cfg_key_t key = k_numbers[i];
        const char *name = rl_cfg_key_name(key);
        if (key == RL_CFG_PITCH_MM && !cfg->pitch_set) {
            esp_err_t e = nvs_erase_key(h, name);
            err = (e == ESP_ERR_NVS_NOT_FOUND) ? ESP_OK : e;
        } else {
            err = nvs_set_blob(h, name, number_field(&copy, key), sizeof(double));
        }
    }
    if (err == ESP_OK && cfg->calibrated) {
        err = nvs_set_str(h, rl_cfg_key_name(RL_CFG_CALIB), cfg->calib);
    }
    if (err == ESP_OK) {
        err = nvs_commit(h);
    }
    nvs_close(h);
    ESP_RETURN_ON_ERROR(err, TAG, "saving settings");
    return ESP_OK;
}
