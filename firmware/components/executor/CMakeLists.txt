# executor: runs the protocol core's active plan on the two steppers, a queue of per-tick targets
# filled by the motion task and drained by the step timer's ISR. Pure C: it builds as an ESP-IDF
# component and as a plain static library for the host tests (test/host/).
if(ESP_PLATFORM)
    idf_component_register(SRCS "executor.c"
                           INCLUDE_DIRS "include"
                           REQUIRES protocol motion stepper)
else()
    add_library(executor STATIC executor.c)
    target_include_directories(executor PUBLIC include)
    target_link_libraries(executor PUBLIC protocol motion stepper)
    if(NOT APPLE AND NOT WIN32)
        target_link_libraries(executor PRIVATE m)
    endif()
endif()
