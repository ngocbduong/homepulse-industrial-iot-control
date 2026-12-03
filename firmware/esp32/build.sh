#!/usr/bin/env bash
# Builds the firmware of every device in devices/targets.txt for its own chip, inside an ESP-IDF
# environment (the espressif/idf Docker image, or a shell after ". export.sh").
#   ./build.sh                 all devices
#   ./build.sh plug-demo-01    one device
# Each device gets its own build folder and its own sdkconfig, so they never mix.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f main/certs/client.key ]; then
  echo "main/certs is empty: creating THROWAWAY certificates so that the build can link."
  echo "They let the firmware compile; no broker will accept them. See main/certs/README.md."
  bash ./make-throwaway-certs.sh
fi

only="${1:-}"
grep -v '^#' devices/targets.txt | while read -r device chip; do
  [ -z "$device" ] && continue
  [ -n "$only" ] && [ "$only" != "$device" ] && continue
  echo "=== $device -> $chip"
  idf.py -B "build/$device" \
    -D SDKCONFIG="build/$device/sdkconfig" \
    -D SDKCONFIG_DEFAULTS="sdkconfig.defaults;devices/$device.defaults" \
    -D IDF_TARGET="$chip" \
    build
  idf.py -B "build/$device" size | grep -E "Total image size|Flash Code|DIRAM|Used Flash|Total sizes" || true
done
