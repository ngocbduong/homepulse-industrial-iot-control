cmake_minimum_required(VERSION 3.20)
project(homepulse_device VERSION 0.4.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

option(HOMEPULSE_WARNINGS_AS_ERRORS "Treat compiler warnings as errors" ON)
option(HOMEPULSE_BUILD_MQTT_DEVICE "Build the device executable (needs libmosquitto)" ON)

function(homepulse_enable_warnings target)
  target_compile_options(${target} PRIVATE -Wall -Wextra -Wpedantic)
  if(HOMEPULSE_WARNINGS_AS_ERRORS)
    target_compile_options(${target} PRIVATE -Werror)
  endif()
endfunction()

# Three layers, each depending only on the one above it:
#   homepulse_core     the state machine, the boot guard and sensor arithmetic. Pure C++17: no I/O, no heap,
#                      no third-party code. Compiles unchanged for a microcontroller (see firmware/).
#   homepulse_runtime  messages and time (JSON in, JSON out). No network: it publishes through an interface.
#   homepulse_mqtt_device  the executable: libmosquitto, files, command line. The only part not unit-tested.
add_library(homepulse_core src/fsm.cpp src/boot_guard.cpp src/sht4x.cpp)
target_include_directories(homepulse_core PUBLIC include)
homepulse_enable_warnings(homepulse_core)

find_package(nlohmann_json 3.2.0 REQUIRED)
add_library(homepulse_runtime src/runtime.cpp)
target_link_libraries(homepulse_runtime PUBLIC homepulse_core nlohmann_json::nlohmann_json)
homepulse_enable_warnings(homepulse_runtime)

if(HOMEPULSE_BUILD_MQTT_DEVICE)
  find_package(PkgConfig REQUIRED)
  pkg_check_modules(MOSQUITTO REQUIRED IMPORTED_TARGET libmosquitto)
  find_package(Threads REQUIRED)
  add_executable(homepulse_mqtt_device src/mqtt_device.cpp)
  target_link_libraries(homepulse_mqtt_device PRIVATE homepulse_runtime PkgConfig::MOSQUITTO Threads::Threads)
  homepulse_enable_warnings(homepulse_mqtt_device)
endif()

include(CTest)
if(BUILD_TESTING)
  find_package(GTest REQUIRED)
  add_executable(homepulse_tests tests/fsm_tests.cpp tests/runtime_tests.cpp tests/sht4x_tests.cpp)
  target_link_libraries(homepulse_tests PRIVATE homepulse_runtime GTest::gtest_main)
  homepulse_enable_warnings(homepulse_tests)
  include(GoogleTest)
  gtest_discover_tests(homepulse_tests)   # CTest lists every case by name; nobody types a count by hand
endif()
