# The firmware compiles the SAME source files as the simulator and the unit tests: the state machine,
# the boot guard, the sensor arithmetic and the runtime. Only main.cpp is specific to the chip.
set(SHARED ${CMAKE_CURRENT_LIST_DIR}/../../../device-simulator)

# This device's identity, issued by tools/make-dev-certs.sh. Never committed; see certs/README.md.
if(NOT HOMEPULSE_CERTS)
  set(HOMEPULSE_CERTS certs)
endif()

idf_component_register(
  SRCS
    main.cpp
    ${SHARED}/src/fsm.cpp
    ${SHARED}/src/boot_guard.cpp
    ${SHARED}/src/sht4x.cpp
    ${SHARED}/src/runtime.cpp
  INCLUDE_DIRS ${SHARED}/include
  PRIV_REQUIRES mqtt tcp_transport lwip nvs_flash esp_wifi esp_eth esp_netif esp_event esp_timer driver
  EMBED_TXTFILES ${HOMEPULSE_CERTS}/ca.crt ${HOMEPULSE_CERTS}/client.crt ${HOMEPULSE_CERTS}/client.key)

# The shared sources are held to the same warning level here as on the PC.
target_compile_options(${COMPONENT_LIB} PRIVATE -Wall -Wextra -Werror)
