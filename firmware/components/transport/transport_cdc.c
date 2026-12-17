/*
 * Transport backend for the product build: TinyUSB CDC-ACM on the ESP32-S3's USB-OTG port (the
 * board's USB-C), with the Robolobster descriptors (SPEC §11): manufacturer "Lobster Holder",
 * product "Robolobster", serial = the eFuse MAC, VID/PID from CONFIG_ROBOLOBSTER_USB_VID/PID.
 *
 * DTR is the host's "port open": its drop, or a bus suspend or detach, is a disconnect (SPEC §9).
 */
#include "sdkconfig.h"

#if CONFIG_ROBOLOBSTER_TRANSPORT_USB_CDC

#include <stdbool.h>

#include "esp_check.h"
#include "freertos/FreeRTOS.h"
#include "freertos/stream_buffer.h"
#include "tinyusb.h"
#include "tinyusb_cdc_acm.h"
#include "tinyusb_default_config.h"
#include "transport.h"

#define RX_BUFFER_BYTES 2048
#define SEND_TRIES 10 /* × 10 ms waiting for room in the CDC FIFO before a line is dropped */

static const char *TAG = "transport_cdc";

static transport_config_t s_cfg;
static StreamBufferHandle_t s_rx;
static volatile bool s_open;
static volatile bool s_opened_once;

static const tusb_desc_device_t s_device = {
    .bLength = sizeof(tusb_desc_device_t),
    .bDescriptorType = TUSB_DESC_DEVICE,
    .bcdUSB = 0x0200,
    /* CDC uses an interface association descriptor: class MISC, subclass common, protocol IAD. */
    .bDeviceClass = TUSB_CLASS_MISC,
    .bDeviceSubClass = MISC_SUBCLASS_COMMON,
    .bDeviceProtocol = MISC_PROTOCOL_IAD,
    .bMaxPacketSize0 = CFG_TUD_ENDPOINT0_SIZE,
    .idVendor = CONFIG_ROBOLOBSTER_USB_VID,
    .idProduct = CONFIG_ROBOLOBSTER_USB_PID,
    .bcdDevice = 0x0100,
    .iManufacturer = 1,
    .iProduct = 2,
    .iSerialNumber = 3,
    .bNumConfigurations = 1,
};

/* Indexes as in s_device; 4 is the CDC interface name used by esp_tinyusb's configuration
 * descriptor. The serial is filled in at init. */
static const char *s_strings[] = {
    (const char[]){0x09, 0x04}, /* 0: English (0x0409) */
    "Lobster Holder",           /* 1: manufacturer */
    "Robolobster",              /* 2: product (PROTO_DEVICE_NAME) */
    NULL,                       /* 3: serial number */
    "Robolobster",              /* 4: CDC interface */
};

static void host_gone(void)
{
    if (s_cfg.on_disconnect != NULL) {
        s_cfg.on_disconnect(s_cfg.arg);
    }
}

static void on_cdc_rx(int itf, cdcacm_event_t *event)
{
    (void)event;
    uint8_t buf[CONFIG_TINYUSB_CDC_RX_BUFSIZE];
    size_t n = 0;
    if (tinyusb_cdcacm_read(itf, buf, sizeof(buf), &n) == ESP_OK && n > 0) {
        /* Never block the TinyUSB task. A full buffer drops bytes; the host's line then fails to
         * parse and gets an error reply (or none), and the keep-alive still protects the film. */
        xStreamBufferSend(s_rx, buf, n, 0);
    }
}

static void on_line_state(int itf, cdcacm_event_t *event)
{
    (void)itf;
    const bool dtr = event->line_state_changed_data.dtr;
    if (dtr) {
        s_open = true;
        s_opened_once = true;
    } else if (s_open) {
        s_open = false;
        host_gone();
    }
}

static void on_usb_event(tinyusb_event_t *event, void *arg)
{
    (void)arg;
    switch (event->id) {
    case TINYUSB_EVENT_SUSPENDED:
        host_gone(); /* the port stays open: after a resume the host goes on where it was */
        break;
    case TINYUSB_EVENT_DETACHED:
        s_open = false;
        host_gone();
        break;
    default:
        break;
    }
}

esp_err_t transport_backend_init(const transport_config_t *config)
{
    s_cfg = *config;
    s_strings[3] = config->serial;
    s_rx = xStreamBufferCreate(RX_BUFFER_BYTES, 1);
    ESP_RETURN_ON_FALSE(s_rx != NULL, ESP_ERR_NO_MEM, TAG, "rx buffer");

    tinyusb_config_t usb = TINYUSB_DEFAULT_CONFIG(on_usb_event, NULL);
    usb.task = (tinyusb_task_config_t)TINYUSB_TASK_CUSTOM(6144, config->priority, config->core);
    usb.descriptor.device = &s_device;
    usb.descriptor.string = s_strings;
    usb.descriptor.string_count = sizeof(s_strings) / sizeof(s_strings[0]);
    ESP_RETURN_ON_ERROR(tinyusb_driver_install(&usb), TAG, "tinyusb_driver_install");

    const tinyusb_config_cdcacm_t acm = {
        .cdc_port = TINYUSB_CDC_ACM_0,
        .callback_rx = on_cdc_rx,
        .callback_line_state_changed = on_line_state,
    };
    return tinyusb_cdcacm_init(&acm);
}

size_t transport_backend_read(uint8_t *buf, size_t size, TickType_t wait)
{
    return xStreamBufferReceive(s_rx, buf, size, wait);
}

bool transport_backend_open(void)
{
    return s_open;
}

bool transport_backend_opened_once(void)
{
    return s_opened_once;
}

bool transport_backend_send(const char *line, size_t len)
{
    /* Queue the line only once it fits whole, so a slow host never gets half a line. */
    for (int i = 0; tud_cdc_n_write_available(TINYUSB_CDC_ACM_0) < len; i++) {
        if (i >= SEND_TRIES || !s_open) {
            return false;
        }
        tinyusb_cdcacm_write_flush(TINYUSB_CDC_ACM_0, pdMS_TO_TICKS(10));
    }
    tinyusb_cdcacm_write_queue(TINYUSB_CDC_ACM_0, (const uint8_t *)line, len);
    tinyusb_cdcacm_write_flush(TINYUSB_CDC_ACM_0, 0); /* TinyUSB sends the rest as the host reads */
    return true;
}

#endif /* CONFIG_ROBOLOBSTER_TRANSPORT_USB_CDC */
