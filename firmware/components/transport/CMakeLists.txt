# transport: carries protocol lines over TinyUSB CDC-ACM (product build) or UART0 (uart build,
# QEMU), chosen by CONFIG_ROBOLOBSTER_TRANSPORT_*. ESP-IDF only. Each backend file compiles to
# nothing unless its option is set; esp_tinyusb (idf_component.yml) is a dependency of both builds,
# because the component requirements cannot follow Kconfig, but only the product build uses it.
idf_component_register(SRCS "transport.c" "transport_cdc.c" "transport_uart.c"
                       INCLUDE_DIRS "include"
                       REQUIRES freertos
                       PRIV_REQUIRES esp_driver_uart espressif__esp_tinyusb)
