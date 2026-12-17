/*
 * Transport backend for the uart build: the protocol on UART0 (GPIO 43 TX, 44 RX), 8N1 at
 * CONFIG_ROBOLOBSTER_UART_BAUD, for QEMU (whose serial port is UART0) and a bench UART adapter.
 * The console is off in this build, so nothing else writes to UART0. UART has no DTR: the port
 * always counts as open, and only the keep-alive guards a lost host (SPEC §9).
 */
#include "sdkconfig.h"

#if CONFIG_ROBOLOBSTER_TRANSPORT_UART0

#include <stdbool.h>

#include "driver/uart.h"
#include "esp_check.h"
#include "soc/uart_pins.h"
#include "transport.h"

#define PORT UART_NUM_0
#define RX_BUFFER_BYTES 2048
#define TX_BUFFER_BYTES 2048

static const char *TAG = "transport_uart";

esp_err_t transport_backend_init(const transport_config_t *config)
{
    (void)config;
    const uart_config_t uart = {
        .baud_rate = CONFIG_ROBOLOBSTER_UART_BAUD,
        .data_bits = UART_DATA_8_BITS,
        .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };
    ESP_RETURN_ON_ERROR(uart_driver_install(PORT, RX_BUFFER_BYTES, TX_BUFFER_BYTES, 0, NULL, 0), TAG, "install");
    ESP_RETURN_ON_ERROR(uart_param_config(PORT, &uart), TAG, "param_config");
    return uart_set_pin(PORT, U0TXD_GPIO_NUM, U0RXD_GPIO_NUM, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE);
}

size_t transport_backend_read(uint8_t *buf, size_t size, TickType_t wait)
{
    /* Wait for the first byte only, then take whatever else has arrived: an e-stop must not sit in
     * the buffer waiting for more bytes. */
    int n = uart_read_bytes(PORT, buf, 1, wait);
    if (n <= 0) {
        return 0;
    }
    size_t more = 0;
    if (uart_get_buffered_data_len(PORT, &more) == ESP_OK && more > 0) {
        if (more > size - 1) {
            more = size - 1;
        }
        const int m = uart_read_bytes(PORT, buf + 1, more, 0);
        if (m > 0) {
            n += m;
        }
    }
    return (size_t)n;
}

bool transport_backend_open(void)
{
    return true;
}

bool transport_backend_opened_once(void)
{
    return true;
}

bool transport_backend_send(const char *line, size_t len)
{
    return uart_write_bytes(PORT, line, len) == (int)len;
}

#endif /* CONFIG_ROBOLOBSTER_TRANSPORT_UART0 */
