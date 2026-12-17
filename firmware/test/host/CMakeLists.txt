# Host unit tests for the pure-C firmware components: motion, safety, protocol (also replayed
# against the golden NDJSON files in protocol/examples/v1.0/), the calib block (against the golden
# vectors in protocol/examples/calib/) and the step executor; and for the
# Wokwi custom chip in wokwi/chips/, against a fake Chips API (wokwi_fake/).
# They build with the host's own C compiler, no ESP-IDF target needed:
#
#   cmake -S test/host -B build-host && cmake --build build-host && ctest --test-dir build-host --output-on-failure
#
# Unity comes from the ESP-IDF checkout ($IDF_PATH/components/unity/unity) when IDF_PATH is set,
# otherwise it is fetched from GitHub at the same release.
cmake_minimum_required(VERSION 3.16)
project(robolobster_host_tests C)

set(CMAKE_C_STANDARD 17)
set(CMAKE_C_STANDARD_REQUIRED ON)
add_compile_options(-Wall -Wextra -Werror)

set(FIRMWARE_DIR ${CMAKE_CURRENT_LIST_DIR}/../..)

# Unity
if(DEFINED ENV{IDF_PATH} AND EXISTS "$ENV{IDF_PATH}/components/unity/unity/src/unity.c")
    set(UNITY_SRC "$ENV{IDF_PATH}/components/unity/unity/src")
else()
    include(FetchContent)
    FetchContent_Declare(unity
        GIT_REPOSITORY https://github.com/ThrowTheSwitch/Unity.git
        GIT_TAG v2.6.1
        SOURCE_SUBDIR no-cmake) # fetch only: the unity target below builds unity.c itself
    FetchContent_MakeAvailable(unity)
    set(UNITY_SRC "${unity_SOURCE_DIR}/src")
endif()
add_library(unity STATIC ${UNITY_SRC}/unity.c)
target_include_directories(unity PUBLIC ${UNITY_SRC})
target_compile_definitions(unity PUBLIC UNITY_INCLUDE_DOUBLE UNITY_DOUBLE_PRECISION=1e-12)
target_compile_options(unity PRIVATE -Wno-error)

# cJSON, as ESP-IDF ships it (components/json), or fetched at the same release.
if(DEFINED ENV{IDF_PATH} AND EXISTS "$ENV{IDF_PATH}/components/json/cJSON/cJSON.c")
    set(CJSON_SRC "$ENV{IDF_PATH}/components/json/cJSON")
else()
    include(FetchContent)
    FetchContent_Declare(cjson
        GIT_REPOSITORY https://github.com/DaveGamble/cJSON.git
        GIT_TAG v1.7.19
        SOURCE_SUBDIR no-cmake) # fetch only: the cjson target below builds cJSON.c itself
    FetchContent_MakeAvailable(cjson)
    set(CJSON_SRC "${cjson_SOURCE_DIR}")
endif()
add_library(cjson STATIC ${CJSON_SRC}/cJSON.c)
target_include_directories(cjson PUBLIC ${CJSON_SRC})
target_compile_options(cjson PRIVATE -Wno-error)

# The pure-C components, as plain static libraries (their CMakeLists.txt checks ESP_PLATFORM).
add_subdirectory(${FIRMWARE_DIR}/components/config config)
add_subdirectory(${FIRMWARE_DIR}/components/stepper stepper)
add_subdirectory(${FIRMWARE_DIR}/components/safety safety)
add_subdirectory(${FIRMWARE_DIR}/components/motion motion)
add_subdirectory(${FIRMWARE_DIR}/components/protocol protocol)
add_subdirectory(${FIRMWARE_DIR}/components/executor executor)

# The firmware version the hello reply reports: PROJECT_VER from the firmware's CMakeLists.txt.
file(STRINGS ${FIRMWARE_DIR}/CMakeLists.txt _project_ver REGEX "^set\\(PROJECT_VER ")
string(REGEX REPLACE ".*\"([^\"]+)\".*" "\\1" RL_FW_VERSION "${_project_ver}")
if(NOT RL_FW_VERSION)
    message(FATAL_ERROR "PROJECT_VER not found in ${FIRMWARE_DIR}/CMakeLists.txt")
endif()

# A fake host, clock and step executor around the protocol core, shared by the protocol tests.
add_library(device_fixture STATIC device_fixture.c)
target_include_directories(device_fixture PUBLIC ${CMAKE_CURRENT_LIST_DIR})
target_link_libraries(device_fixture PUBLIC protocol unity cjson)
target_compile_definitions(device_fixture PUBLIC RL_FW_VERSION="${RL_FW_VERSION}"
    GOLDEN_DIR="${FIRMWARE_DIR}/../protocol/examples/v1.0")

enable_testing()

function(host_test name)
    add_executable(${name} ${name}.c)
    target_link_libraries(${name} PRIVATE unity ${ARGN})
    add_test(NAME ${name} COMMAND ${name})
endfunction()

host_test(test_motion motion config)
host_test(test_safety safety config)
host_test(test_protocol device_fixture)
host_test(test_golden device_fixture)
host_test(test_executor executor)
host_test(test_calib config cjson)
target_compile_definitions(test_calib PRIVATE
    CALIB_VECTORS="${FIRMWARE_DIR}/../protocol/examples/calib/vectors.ndjson")
host_test(test_uln2003_chip stepper)
target_include_directories(test_uln2003_chip PRIVATE ${CMAKE_CURRENT_LIST_DIR}/wokwi_fake)
