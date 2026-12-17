/* The transport's two tasks and its send queue, common to the CDC and UART backends. */
#include "transport.h"

#include <stdbool.h>

#include "esp_check.h"
#include "esp_task_wdt.h"
#include "freertos/message_buffer.h"
#include "freertos/task.h"

#define TX_LINE_MAX 512
#define TX_QUEUE_BYTES 4096       /* about eight full lines, many more short ones */
#define RX_CHUNK 128
#define WAIT_TICKS pdMS_TO_TICKS(100) /* the longest a task blocks before feeding the watchdog */

static const char *TAG = "transport";

static transport_config_t s_cfg;
static MessageBufferHandle_t s_tx;
static volatile uint32_t s_dropped;

esp_err_t transport_write(const char *line, size_t len)
{
    if (s_tx == NULL || len == 0 || len > TX_LINE_MAX) {
        return ESP_ERR_INVALID_STATE;
    }
    if (xMessageBufferSend(s_tx, line, len, 0) != len) {
        s_dropped++;
        return ESP_ERR_NO_MEM;
    }
    return ESP_OK;
}

uint32_t transport_dropped(void)
{
    return s_dropped;
}

static void rx_task(void *arg)
{
    (void)arg;
    ESP_ERROR_CHECK(esp_task_wdt_add(NULL));
    uint8_t buf[RX_CHUNK];
    for (;;) {
        const size_t n = transport_backend_read(buf, sizeof(buf), WAIT_TICKS);
        esp_task_wdt_reset();
        if (n > 0) {
            s_cfg.on_rx(buf, n, s_cfg.arg);
        }
    }
}

static void tx_task(void *arg)
{
    (void)arg;
    ESP_ERROR_CHECK(esp_task_wdt_add(NULL));
    static char line[TX_LINE_MAX];
    for (;;) {
        const size_t len = xMessageBufferReceive(s_tx, line, sizeof(line), WAIT_TICKS);
        esp_task_wdt_reset();
        if (len == 0) {
            continue;
        }
        /* Before the first host opens the port, hold the line (the boot event) until one does. */
        while (!transport_backend_opened_once()) {
            vTaskDelay(pdMS_TO_TICKS(10));
            esp_task_wdt_reset();
        }
        if (!transport_backend_open() || !transport_backend_send(line, len)) {
            s_dropped++;
        }
    }
}

esp_err_t transport_init(const transport_config_t *config)
{
    ESP_RETURN_ON_FALSE(config != NULL && config->on_rx != NULL, ESP_ERR_INVALID_ARG, TAG, "callbacks");
    s_cfg = *config;
    s_tx = xMessageBufferCreate(TX_QUEUE_BYTES);
    ESP_RETURN_ON_FALSE(s_tx != NULL, ESP_ERR_NO_MEM, TAG, "send queue");
    ESP_RETURN_ON_ERROR(transport_backend_init(&s_cfg), TAG, "backend");
    ESP_RETURN_ON_FALSE(xTaskCreatePinnedToCore(rx_task, "rl_rx", 6144, NULL, s_cfg.priority, NULL, s_cfg.core) == pdPASS,
                        ESP_ERR_NO_MEM, TAG, "rx task");
    ESP_RETURN_ON_FALSE(xTaskCreatePinnedToCore(tx_task, "rl_tx", 3072, NULL, s_cfg.priority - 1, NULL, s_cfg.core) ==
                            pdPASS,
                        ESP_ERR_NO_MEM, TAG, "tx task");
    return ESP_OK;
}
