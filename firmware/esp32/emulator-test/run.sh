#!/usr/bin/env bash
# Runs the real firmware of the desk light in Espressif's chip emulator, against a real Mosquitto with this project's
# own configuration, and measures how fast it answers commands. No board needed. See test.py for what is checked.
#
# Needs an ESP-IDF shell with qemu-riscv32; the packages mosquitto, openssl, iproute2, dnsmasq-base and python3-paho-mqtt;
# and the right to create a network card (in Docker: --cap-add NET_ADMIN --device /dev/net/tun).
set -euo pipefail
cd "$(dirname "$0")/.."
work="$PWD/build/emulator-test"
mkdir -p "$work/certs"

# Certificates of its own: never those in main/certs, which may belong to a real device.
(
  cd "$work/certs"
  new_key() { openssl ecparam -name prime256v1 -genkey -noout -out "$1"; }
  issue() {  # <file name> <common name> [extension]
    new_key "$1.key"
    openssl req -new -key "$1.key" -subj "/CN=$2" |
      openssl x509 -req -CA ca.crt -CAkey ca.key -CAcreateserial -days 1 -sha256 -out "$1.crt" \
        -extfile <(echo "${3:-}") 2>/dev/null
  }
  new_key ca.key
  openssl req -x509 -new -key ca.key -sha256 -days 1 -subj "/CN=emulator test CA" -out ca.crt
  issue server emulator-host "subjectAltName=IP:10.0.2.2,DNS:localhost"
  issue client light-desk-01
  issue hub hub
)

idf.py -B "$work/firmware" \
  -D SDKCONFIG="$work/firmware/sdkconfig" \
  -D SDKCONFIG_DEFAULTS="sdkconfig.defaults;devices/light-desk-01.defaults;emulator-test/sdkconfig.defaults" \
  -D IDF_TARGET=esp32c3 -D HOMEPULSE_CERTS="$work/certs" build >"$work/build.log" 2>&1 ||
  { tail -40 "$work/build.log"; exit 1; }

exec /usr/bin/python3 emulator-test/test.py "$work"
