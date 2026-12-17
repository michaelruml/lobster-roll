# transport: carries protocol lines over TinyUSB CDC-ACM (product build) or UART0 (uart build,
# QEMU), chosen by CONFIG_ROBOLOBSTER_TRANSPORT_*. ESP-IDF only. Header-only until the ESP-IDF
# glue lands (LOBSTER-ROLL-04).
idf_component_register(INCLUDE_DIRS "include")
