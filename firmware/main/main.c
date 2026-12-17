/*
 * Robolobster firmware entry point: the ESP-IDF glue around the pure-C protocol core
 * (components/protocol), the step executor (components/executor) and the transport.
 *
 * Boot order matters: the eight coil lines go low before anything else, so the motors are never
 * energised outside MOVING and STOPPING (protocol/SPEC.md §9).
 *
 * Who runs what:
 *   - The step timer (gptimer, interrupt level 3, every EXEC_TICK_US = 250 us) runs
 *     exec_isr_tick(): at most one half-step per nip per tick, coils written through rl_hal.
 *   - The motion task (core 1, near the top priority, every 2 ms) runs proto_tick() for the
 *     keep-alive and the time limit, reports the steps made and keeps about 20 ms of step targets
 *     queued for the timer. The step timer's interrupt is allocated on the same core.
 *   - The transport's receive task (core 0) hands the host's bytes to proto_rx(); the TinyUSB task
 *     reports a DTR drop or a bus suspend, which becomes proto_disconnect() (product build).
 * Every call into the protocol core happens under one mutex (protocol.h), with exec_sync() before
 * and exec_apply() after it: a request that turns the drive off (e-stop, fault, disconnect) has
 * all eight coil lines low before the mutex is released, well inside the 10 ms e-stop target.
 * The motion and transport tasks are on the task watchdog (2 s, panic and reboot, boot reason
 * "wdt"); the brown-out detector reboots with boot reason "brownout" (sdkconfig.defaults).
 */
#include <stdio.h>

#include "board_config.h"
#include "esp_app_desc.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_system.h"
#include "esp_task_wdt.h"
#include "esp_timer.h"
#include "executor.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "protocol.h"
#include "rl_config.h"
#include "rl_hal.h"
#include "transport.h"

#define MOTION_TASK_PERIOD_MS 2
#define MOTION_TASK_PRIO (configMAX_PRIORITIES - 2)
#define MOTION_TASK_CORE 1
#define LINK_TASK_PRIO (configMAX_PRIORITIES - 4) /* transport receive and TinyUSB tasks */
#define LINK_TASK_CORE 0

_Static_assert(CONFIG_FREERTOS_HZ >= 1000 / MOTION_TASK_PERIOD_MS,
               "the motion task needs a FreeRTOS tick of at most 2 ms (sdkconfig.defaults)");

static const char *TAG = "robolobster";

static proto_device_t s_dev;
static exec_t s_exec;
static SemaphoreHandle_t s_core;                               /* the protocol core lock */
static portMUX_TYPE s_step_mux = portMUX_INITIALIZER_UNLOCKED; /* the executor's queue, shared with the ISR */
static rl_config_t s_cfg;
static char s_serial[13];

/* --- The executor's hooks -------------------------------------------------------------------- */

static void step_lock(void *ctx)
{
    (void)ctx;
    portENTER_CRITICAL(&s_step_mux);
}

static void step_unlock(void *ctx)
{
    (void)ctx;
    portEXIT_CRITICAL(&s_step_mux);
}

static void write_coils(void *ctx, int nip, uint8_t pattern)
{
    (void)ctx;
    hal_coils_write(nip, pattern);
}

static bool on_step_timer(void *arg)
{
    (void)arg;
    portENTER_CRITICAL_ISR(&s_step_mux);
    exec_isr_tick(&s_exec);
    portEXIT_CRITICAL_ISR(&s_step_mux);
    return false;
}

/* --- The protocol core's hooks --------------------------------------------------------------- */

static void write_line(void *ctx, const char *line, size_t len)
{
    (void)ctx;
    transport_write(line, len); /* queues, never blocks; a full queue drops the line */
}

static void save_config(void *ctx, const rl_config_t *cfg)
{
    (void)ctx;
    if (rl_config_save(cfg) != ESP_OK) {
        ESP_LOGE(TAG, "settings could not be written to NVS");
    }
}

/* Every call into the core: lock, report the steps made, the call, follow the core, unlock. */
static int64_t core_enter(void)
{
    xSemaphoreTake(s_core, portMAX_DELAY);
    const int64_t now = esp_timer_get_time();
    exec_sync(&s_exec, &s_dev, now);
    return now;
}

static void core_leave(void)
{
    exec_apply(&s_exec, &s_dev);
    xSemaphoreGive(s_core);
}

static void on_host_bytes(const uint8_t *data, size_t len, void *arg)
{
    (void)arg;
    const int64_t now = core_enter();
    proto_rx(&s_dev, data, len, now);
    core_leave();
}

static void on_host_gone(void *arg)
{
    (void)arg;
    const int64_t now = core_enter();
    proto_disconnect(&s_dev, now);
    core_leave();
}

/* --- Tasks ----------------------------------------------------------------------------------- */

static void motion_task(void *arg)
{
    (void)arg;
    /* Created from this task, so the timer interrupt runs on this core too. */
    ESP_ERROR_CHECK(hal_step_timer_init(on_step_timer, NULL));
    ESP_ERROR_CHECK(hal_step_timer_start(EXEC_TICK_US));
    ESP_ERROR_CHECK(esp_task_wdt_add(NULL));
    TickType_t last = xTaskGetTickCount();
    for (;;) {
        vTaskDelayUntil(&last, pdMS_TO_TICKS(MOTION_TASK_PERIOD_MS));
        esp_task_wdt_reset();
        const int64_t now = core_enter();
        proto_tick(&s_dev, now);
        core_leave();
    }
}

/* SPEC §6 boot.reason. A crash (panic) restarts like a software restart. */
static proto_boot_reason_t boot_reason(void)
{
    switch (esp_reset_reason()) {
    case ESP_RST_TASK_WDT:
    case ESP_RST_INT_WDT:
    case ESP_RST_WDT:
        return PROTO_BOOT_WDT;
    case ESP_RST_BROWNOUT:
        return PROTO_BOOT_BROWNOUT;
    case ESP_RST_SW:
    case ESP_RST_PANIC:
        return PROTO_BOOT_SW;
    default:
        return PROTO_BOOT_POR;
    }
}

void app_main(void)
{
    /* Coils off first. */
    static const int gpios[HAL_NIP_COUNT][HAL_COILS_PER_NIP] = BOARD_NIP_GPIOS;
    ESP_ERROR_CHECK(hal_coils_init(gpios));
    const exec_io_t exec_io = {.write_coils = write_coils, .lock = step_lock, .unlock = step_unlock};
    const bool invert[MOTION_NIP_COUNT] = BOARD_NIP_DIR_INVERT;
    exec_init(&s_exec, &exec_io, invert);

    const proto_boot_reason_t reason = boot_reason();
    if (rl_config_load(&s_cfg) != ESP_OK) {
        ESP_LOGE(TAG, "settings could not be read from NVS; using the defaults");
        rl_config_defaults(&s_cfg);
    }

    uint8_t mac[6];
    ESP_ERROR_CHECK(esp_efuse_mac_get_default(mac));
    snprintf(s_serial, sizeof(s_serial), "%02X%02X%02X%02X%02X%02X", mac[0], mac[1], mac[2], mac[3], mac[4],
             mac[5]);

    ESP_LOGI(TAG, "%s fw %s, protocol %s, hw %s, serial %s", PROTO_DEVICE_NAME, esp_app_get_description()->version,
             PROTO_VERSION, CONFIG_ROBOLOBSTER_HW_REV, s_serial);
    if (!BOARD_PINMAP_VERIFIED) {
        ESP_LOGW(TAG, "pin map unverified (board_config.h): motion is refused with NOT_CONFIGURED");
    }
    ESP_LOGI(TAG, "calibrated: %s", s_cfg.calibrated ? "yes" : "no (built-in estimate)");

    /* The core starts under its lock, so host bytes arriving meanwhile wait for `boot` to go out. */
    s_core = xSemaphoreCreateMutex();
    configASSERT(s_core != NULL);
    xSemaphoreTake(s_core, portMAX_DELAY);
    const transport_config_t link = {
        .on_rx = on_host_bytes,
        .on_disconnect = on_host_gone,
        .serial = s_serial,
        .priority = LINK_TASK_PRIO,
        .core = LINK_TASK_CORE,
    };
    ESP_ERROR_CHECK(transport_init(&link));
    const proto_io_t io = {
        .fw = esp_app_get_description()->version,
        .hw = CONFIG_ROBOLOBSTER_HW_REV,
        .serial = s_serial,
        .pinmap_verified = BOARD_PINMAP_VERIFIED,
        .log_events = false,
        .write_line = write_line,
        .save_config = save_config,
    };
    proto_init(&s_dev, &io, &s_cfg, reason, esp_timer_get_time());
    exec_apply(&s_exec, &s_dev);
    xSemaphoreGive(s_core);

    xTaskCreatePinnedToCore(motion_task, "rl_motion", 6144, NULL, MOTION_TASK_PRIO, NULL, MOTION_TASK_CORE);
}
