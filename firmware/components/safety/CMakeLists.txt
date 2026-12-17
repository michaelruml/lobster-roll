# safety: pure C, no ESP-IDF. It builds as an ESP-IDF component and, for the host unit tests
# (test/host/), as a plain CMake library.
if(ESP_PLATFORM)
    idf_component_register(SRCS "safety.c" INCLUDE_DIRS "include" PRIV_REQUIRES config)
else()
    add_library(safety STATIC safety.c)
    target_include_directories(safety PUBLIC include)
    target_link_libraries(safety PRIVATE config)
    if(NOT APPLE AND NOT WIN32)
        target_link_libraries(safety PRIVATE m)
    endif()
endif()
