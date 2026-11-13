#pragma once

#include <array>
#include <cstddef>
#include <cstdint>

// The arithmetic of a Sensirion SHT4x temperature and humidity sensor, without the bus.
//
// The sensor answers a measurement command with six bytes: two of temperature, a checksum, two of
// humidity, a checksum. Firmware fetches the bytes over I2C; turning them into numbers is pure, so
// it lives here and is unit-tested on a PC against the datasheet's own examples.
namespace homepulse {

constexpr std::uint8_t kSht4xAddress = 0x44;
constexpr std::uint8_t kSht4xMeasureHighPrecision = 0xFD;  // the answer is ready within 10 ms
constexpr std::size_t kSht4xFrameBytes = 6;

struct Climate {
  float temperature_c{0.0F};
  float humidity_pct{0.0F};
};

// CRC-8 as Sensirion defines it: polynomial 0x31, start value 0xFF, no reflection, no final XOR.
[[nodiscard]] std::uint8_t sensirion_crc8(const std::uint8_t* bytes, std::size_t count) noexcept;

// Returns false, and leaves `climate` alone, when either checksum is wrong: a corrupted frame must
// become "no reading", never a plausible wrong number.
[[nodiscard]] bool decode_sht4x(const std::array<std::uint8_t, kSht4xFrameBytes>& frame,
                                Climate& climate) noexcept;

}  // namespace homepulse
