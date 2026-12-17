idf_component_register(SRCS "main.c"
                       INCLUDE_DIRS "."
                       REQUIRES rl_hal stepper motion protocol safety transport config executor
                       PRIV_REQUIRES esp_app_format esp_timer)
