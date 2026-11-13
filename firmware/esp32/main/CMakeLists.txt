# The firmware compiles the SAME source files as the simulator and the unit tests: the state machine,
# the boot guard, the sensor arithmetic and the runtime. Only main.cpp is specific to the chip.
set(SHARED ${CMAKE_CURRENT_LIST_DIR}/../../../device-simulator)

idf_component_register(
  SRCS
    main.cpp
    ${SHARED}/src/fsm.cpp
    ${SHARED}/src/boot_guard.cpp
    ${SHARED}/src/sht4x.cpp
    ${SHARED}/src/runtime.cpp
  INCLUDE_DIRS ${SHARED}/include
  PRIV_REQUIRES mqtt nvs_flash esp_wifi esp_netif esp_event esp_timer driver
  # This device's identity, issued by tools/make-dev-certs.sh. Never committed; see certs/README.md.
  EMBED_TXTFILES certs/ca.crt certs/client.crt certs/client.key)

# The shared sources are held to the same warning level here as on the PC.
target_compile_options(${COMPONENT_LIB} PRIVATE -Wall -Wextra -Werror)
