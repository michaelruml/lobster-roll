# safety: pure C, no ESP-IDF. It builds as an ESP-IDF component and, for the host unit tests
# (test/host/), as a plain CMake library. Header-only until its sources land (LOBSTER-ROLL-04).
if(ESP_PLATFORM)
    idf_component_register(INCLUDE_DIRS "include")
else()
    add_library(safety INTERFACE)
    target_include_directories(safety INTERFACE include)
endif()
