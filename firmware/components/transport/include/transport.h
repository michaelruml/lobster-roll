/*
 * One interface for the link that carries the NDJSON protocol (protocol/SPEC.md §1): TinyUSB
 * CDC-ACM with the "Robolobster" descriptors in the product build, UART0 in the uart (QEMU) build.
 * Which one is compiled in follows CONFIG_ROBOLOBSTER_TRANSPORT_USB_CDC / _UART0.
 *
 * Two tasks, both on the task watchdog (SPEC §9): the receive task hands the host's bytes to
 * on_rx as they arrive; the send task writes the queued lines out. transport_write() only queues,
 * so the protocol core can call it under its lock without ever waiting on the host.
 *
 * Lines written before a host first opens the port (the `boot` event, SPEC §6) wait for it; later,
 * while no host has the port open (DTR low), lines are dropped. UART0 always counts as open.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"
#include "freertos/FreeRTOS.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Bytes arrived from the host. Called from the receive task, never from an ISR. */
typedef void (*transport_rx_cb_t)(const uint8_t *data, size_t len, void *arg);

/* The host went away: DTR dropped or the USB bus suspended (CDC only; UART has no such signal).
 * The caller stops at once, without a ramp (SPEC §9). Called from the TinyUSB task. */
typedef void (*transport_disconnect_cb_t)(void *arg);

typedef struct {
    transport_rx_cb_t on_rx;
    transport_disconnect_cb_t on_disconnect; /* may be NULL */
    void *arg;
    const char *serial;   /* the USB serial number string (12 hex digits of the eFuse MAC) */
    UBaseType_t priority; /* of the receive task; the send task runs just below it */
    BaseType_t core;      /* core of both tasks (and of the TinyUSB task) */
} transport_config_t;

esp_err_t transport_init(const transport_config_t *config);

/* Queue one complete line for the host; `line` ends with '\n' and is at most 512 bytes. Never
 * blocks. ESP_ERR_NO_MEM if the queue is full (the line is dropped). */
esp_err_t transport_write(const char *line, size_t len);

/* Lines dropped so far: queue full, or no host had the port open. */
uint32_t transport_dropped(void);

/* --- Backend, one per build (transport_cdc.c, transport_uart.c); used by transport.c only ---- */

esp_err_t transport_backend_init(const transport_config_t *config);
/* Wait up to `wait` for bytes from the host; return how many were read into buf (0 on timeout). */
size_t transport_backend_read(uint8_t *buf, size_t size, TickType_t wait);
/* Whether a host has the port open now, and whether one ever has since boot. */
bool transport_backend_open(void);
bool transport_backend_opened_once(void);
/* Send one whole line; false if it could not go out in time (the line is dropped, never split). */
bool transport_backend_send(const char *line, size_t len);

#ifdef __cplusplus
}
#endif
