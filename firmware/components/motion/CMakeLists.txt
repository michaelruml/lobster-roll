# motion: pure C, no ESP-IDF. It builds as an ESP-IDF component and, for the host unit tests
# (test/host/), as a plain CMake library.
if(ESP_PLATFORM)
    idf_component_register(SRCS "motion.c" INCLUDE_DIRS "include" REQUIRES config PRIV_REQUIRES safety)
else()
    add_library(motion STATIC motion.c)
    target_include_directories(motion PUBLIC include)
    target_link_libraries(motion PUBLIC config PRIVATE safety)
    if(NOT APPLE AND NOT WIN32)
        target_link_libraries(motion PUBLIC m)
    endif()
endif()
