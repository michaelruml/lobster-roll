# protocol: pure C, no ESP-IDF. It builds as an ESP-IDF component (cJSON from ESP-IDF's `json`)
# and, for the host unit tests (test/host/), as a plain CMake library linked to a `cjson` target the
# including project provides.
if(ESP_PLATFORM)
    idf_component_register(SRCS "protocol.c" "proto_wire.c"
                           INCLUDE_DIRS "include"
                           REQUIRES motion safety config
                           PRIV_REQUIRES json)
else()
    add_library(protocol STATIC protocol.c proto_wire.c)
    target_include_directories(protocol PUBLIC include)
    target_link_libraries(protocol PUBLIC motion safety config PRIVATE cjson)
    if(NOT APPLE AND NOT WIN32)
        target_link_libraries(protocol PRIVATE m)
    endif()
endif()
