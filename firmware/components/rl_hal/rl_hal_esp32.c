#include "rl_hal.h"

#include "driver/gpio.h"
#include "driver/gptimer.h"
#include "esp_attr.h"
#include "esp_check.h"

static const char *TAG = "hal";

static int s_gpios[HAL_NIP_COUNT][HAL_COILS_PER_NIP];
static gptimer_handle_t s_timer;
static hal_step_cb_t s_cb;
static void *s_cb_arg;
static bool s_timer_running;

esp_err_t hal_coils_init(const int gpios[HAL_NIP_COUNT][HAL_COILS_PER_NIP])
{
    uint64_t mask = 0;
    for (int nip = 0; nip < HAL_NIP_COUNT; nip++) {
        for (int coil = 0; coil < HAL_COILS_PER_NIP; coil++) {
            s_gpios[nip][coil] = gpios[nip][coil];
            mask |= 1ULL << gpios[nip][coil];
        }
    }
    /* Set the output latches low before enabling the outputs, so no coil is energised for even a
     * moment at boot. */
    hal_coils_all_off();
    const gpio_config_t cfg = {
        .pin_bit_mask = mask,
        .mode = GPIO_MODE_OUTPUT,
        .pull_up_en = GPIO_PULLUP_DISABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_DISABLE,
    };
    ESP_RETURN_ON_ERROR(gpio_config(&cfg), TAG, "gpio_config");
    hal_coils_all_off();
    return ESP_OK;
}

void IRAM_ATTR hal_coils_write(int nip, uint8_t pattern)
{
    for (int coil = 0; coil < HAL_COILS_PER_NIP; coil++) {
        gpio_set_level(s_gpios[nip][coil], (pattern >> coil) & 1U);
    }
}

void IRAM_ATTR hal_coils_all_off(void)
{
    for (int nip = 0; nip < HAL_NIP_COUNT; nip++) {
        hal_coils_write(nip, 0);
    }
}

static bool IRAM_ATTR on_alarm(gptimer_handle_t timer, const gptimer_alarm_event_data_t *edata, void *arg)
{
    (void)timer;
    (void)edata;
    (void)arg;
    return s_cb ? s_cb(s_cb_arg) : false;
}

esp_err_t hal_step_timer_init(hal_step_cb_t cb, void *arg)
{
    s_cb = cb;
    s_cb_arg = arg;
    const gptimer_config_t cfg = {
        .clk_src = GPTIMER_CLK_SRC_DEFAULT,
        .direction = GPTIMER_COUNT_UP,
        .resolution_hz = 1000000, /* 1 us ticks */
        .intr_priority = 3,       /* above the default level 1 */
    };
    ESP_RETURN_ON_ERROR(gptimer_new_timer(&cfg, &s_timer), TAG, "gptimer_new_timer");
    const gptimer_event_callbacks_t cbs = {.on_alarm = on_alarm};
    ESP_RETURN_ON_ERROR(gptimer_register_event_callbacks(s_timer, &cbs, NULL), TAG, "callbacks");
    return gptimer_enable(s_timer);
}

esp_err_t hal_step_timer_start(uint32_t period_us)
{
    if (s_timer_running) {
        ESP_RETURN_ON_ERROR(gptimer_stop(s_timer), TAG, "gptimer_stop");
        s_timer_running = false;
    }
    const gptimer_alarm_config_t alarm = {
        .alarm_count = period_us,
        .reload_count = 0,
        .flags.auto_reload_on_alarm = true,
    };
    ESP_RETURN_ON_ERROR(gptimer_set_raw_count(s_timer, 0), TAG, "set_raw_count");
    ESP_RETURN_ON_ERROR(gptimer_set_alarm_action(s_timer, &alarm), TAG, "set_alarm_action");
    ESP_RETURN_ON_ERROR(gptimer_start(s_timer), TAG, "gptimer_start");
    s_timer_running = true;
    return ESP_OK;
}

esp_err_t hal_step_timer_stop(void)
{
    if (!s_timer_running) {
        return ESP_OK;
    }
    s_timer_running = false;
    return gptimer_stop(s_timer);
}
