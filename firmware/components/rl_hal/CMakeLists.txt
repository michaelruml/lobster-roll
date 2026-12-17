# rl_hal: the GPIO and step-timer interface the rest of the firmware drives the coils through.
# Named rl_hal, not hal: ESP-IDF has its own component called hal, and a project component of the
# same name would replace it. ESP-IDF only; host tests use their own fake behind include/rl_hal.h.
idf_component_register(SRCS "rl_hal_esp32.c"
                       INCLUDE_DIRS "include"
                       PRIV_REQUIRES esp_driver_gpio esp_driver_gptimer)
