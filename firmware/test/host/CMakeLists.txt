# Host unit tests for the pure-C firmware components (motion, and later protocol and safety).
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

# The pure-C components, as plain static libraries (their CMakeLists.txt checks ESP_PLATFORM).
add_subdirectory(${FIRMWARE_DIR}/components/config config)
add_subdirectory(${FIRMWARE_DIR}/components/stepper stepper)
add_subdirectory(${FIRMWARE_DIR}/components/motion motion)

enable_testing()

function(host_test name)
    add_executable(${name} ${name}.c)
    target_link_libraries(${name} PRIVATE unity ${ARGN})
    add_test(NAME ${name} COMMAND ${name})
endfunction()

host_test(test_motion motion config)
