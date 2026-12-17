/*
 * Robolobster firmware entry point.
 *
 * Boot order matters: the eight coil lines go low before anything else, so the motors are never
 * energised outside MOVING and STOPPING (protocol/SPEC.md §9). The protocol, motion and transport
 * tasks are started here by the ESP-IDF glue (LOBSTER-ROLL-04, task 4).
 */
#include "board_config.h"
#include "esp_app_desc.h"
#include "esp_log.h"
#include "rl_hal.h"
#include "protocol.h"
#include "rl_config.h"

static const char *TAG = "robolobster";

void app_main(void)
{
    static const int gpios[HAL_NIP_COUNT][HAL_COILS_PER_NIP] = BOARD_NIP_GPIOS;
    ESP_ERROR_CHECK(hal_coils_init(gpios));

    static rl_config_t cfg;
    if (rl_config_load(&cfg) != ESP_OK) {
        ESP_LOGE(TAG, "settings could not be read from NVS; using the defaults");
        rl_config_defaults(&cfg);
    }

    ESP_LOGI(TAG, "%s fw %s, protocol %s, hw %s", PROTO_DEVICE_NAME, esp_app_get_description()->version,
             PROTO_VERSION, CONFIG_ROBOLOBSTER_HW_REV);
    if (!BOARD_PINMAP_VERIFIED) {
        ESP_LOGW(TAG, "pin map unverified (board_config.h): motion is refused with NOT_CONFIGURED");
    }
    ESP_LOGI(TAG, "calibrated: %s", cfg.calibrated ? "yes" : "no (built-in estimate)");
}
