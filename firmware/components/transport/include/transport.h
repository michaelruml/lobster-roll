/*
 * One interface for the link that carries the NDJSON protocol (protocol/SPEC.md §1): TinyUSB
 * CDC-ACM with the "Robolobster" descriptors in the product build, UART0 in the uart (QEMU) build.
 * Which one is compiled in follows CONFIG_ROBOLOBSTER_TRANSPORT_USB_CDC / _UART0.
 */
#pragma once

#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Bytes arrived from the host. Called from the transport task, never from an ISR. */
typedef void (*transport_rx_cb_t)(const uint8_t *data, size_t len, void *arg);

/* The host went away: DTR dropped or the USB bus suspended (CDC only; UART has no such signal).
 * The caller stops at once, without a ramp (SPEC §9). */
typedef void (*transport_disconnect_cb_t)(void *arg);

typedef struct {
    transport_rx_cb_t on_rx;
    transport_disconnect_cb_t on_disconnect; /* may be NULL */
    void *arg;
} transport_callbacks_t;

esp_err_t transport_init(const transport_callbacks_t *callbacks);

/* Send one complete line; `line` ends with '\n' and is at most 512 bytes. */
esp_err_t transport_write(const char *line, size_t len);

#ifdef __cplusplus
}
#endif
