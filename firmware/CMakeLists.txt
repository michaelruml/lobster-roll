# Robolobster firmware: the ESP-IDF project for the ESP32-S3-Zero (target esp32s3).
#
# Two build profiles, each in its own build folder:
#   idf.py -B build-product -D SDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.product" build
#   idf.py -B build-uart    -D SDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.uart"    build
# See README.md.
cmake_minimum_required(VERSION 3.16)

# The firmware version, reported as `fw` in the `hello` reply (protocol/SPEC.md §3). SemVer,
# independent of the protocol version.
set(PROJECT_VER "0.1.0")

# Keep the generated sdkconfig inside the build folder, so the product and uart profiles never
# share (and overwrite) one sdkconfig at the project root.
set(SDKCONFIG "${CMAKE_BINARY_DIR}/sdkconfig")

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(robolobster)
