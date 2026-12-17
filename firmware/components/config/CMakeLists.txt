# config: the film-level settings (protocol/SPEC.md §5.10) and their NVS storage.
# rl_config.c (defaults, keys, ranges) and calib.c (the calib block, protocol/CALIB.md) are pure C
# and also build on the host for the tests; rl_config_nvs.c (load and save) is ESP-IDF only.
if(ESP_PLATFORM)
    idf_component_register(SRCS "rl_config.c" "calib.c" "rl_config_nvs.c"
                           INCLUDE_DIRS "include"
                           PRIV_REQUIRES nvs_flash)
else()
    add_library(config STATIC rl_config.c calib.c)
    target_include_directories(config PUBLIC include)
    if(NOT APPLE AND NOT WIN32)
        target_link_libraries(config PRIVATE m)
    endif()
endif()
