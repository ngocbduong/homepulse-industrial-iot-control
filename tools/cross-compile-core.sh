#!/usr/bin/env bash
# Keeps a promise the README makes: homepulse_core compiles, unchanged, for bare-metal microcontrollers.
#
# Compiles the core for four ARM Cortex-M families with exceptions and RTTI switched off and warnings as errors,
# then checks that the objects need nothing from the C++ runtime: no heap, no exceptions, no iostream.
# Needs: gcc-arm-none-eabi libnewlib-arm-none-eabi libstdc++-arm-none-eabi-newlib   (Debian/Ubuntu package names)
set -euo pipefail
cd "$(dirname "$0")/../device-simulator"

CORE="fsm boot_guard sht4x"
FLAGS="-std=c++17 -Os -Wall -Wextra -Wpedantic -Werror -fno-exceptions -fno-rtti -ffunction-sections -fdata-sections -Iinclude"
# Allowed outside help: memory moves and the compiler's own arithmetic helpers (software floating point,
# integer division, switch tables). Anything else means the core has grown a dependency.
ALLOWED='^(memmove|memset|memcpy|__aeabi_[a-z0-9_]+|__gnu_thumb1_case_[a-z]+)$'
out="$(mktemp -d)"
failed=0

arm-none-eabi-g++ --version | head -1
while IFS='|' read -r name chips cpu; do
  objects=""
  for file in $CORE; do
    # shellcheck disable=SC2086
    arm-none-eabi-g++ $FLAGS $cpu -c "src/$file.cpp" -o "$out/$name-$file.o"
    objects="$objects $out/$name-$file.o"
  done
  # shellcheck disable=SC2086
  size="$(arm-none-eabi-size -t $objects | tail -1 | awk '{print "code+const=" $1 " B, data=" $2 " B, bss=" $3 " B"}')"
  # shellcheck disable=SC2086
  foreign="$(arm-none-eabi-nm -u $objects | awk '$1 == "U" {print $2}' | sort -u | grep -Ev "$ALLOWED" || true)"
  if [ -n "$foreign" ]; then
    echo "FAIL  $name ($chips): needs $(echo "$foreign" | tr '\n' ' ')"
    failed=1
  else
    echo "ok    $name ($chips): $size"
  fi
done <<'TARGETS'
cortex-m0plus|RP2040, STM32G0/C0|-mcpu=cortex-m0plus -mthumb
cortex-m3|STM32F1|-mcpu=cortex-m3 -mthumb
cortex-m4f|STM32F4/G4, nRF52840|-mcpu=cortex-m4 -mthumb -mfpu=fpv4-sp-d16 -mfloat-abi=hard
cortex-m33|nRF54L, STM32U5|-mcpu=cortex-m33 -mthumb -mfpu=fpv5-sp-d16 -mfloat-abi=hard
TARGETS
rm -rf "$out"
exit "$failed"
