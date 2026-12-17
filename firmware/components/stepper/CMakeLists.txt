# stepper: the half-step sequencer for one ULN2003 channel. Pure C: it builds as an ESP-IDF
# component and as a plain static library for the host tests (test/host/).
if(ESP_PLATFORM)
    idf_component_register(SRCS "stepper.c" INCLUDE_DIRS "include")
else()
    add_library(stepper STATIC stepper.c)
    target_include_directories(stepper PUBLIC include)
endif()
