#include "homepulse/sht4x.hpp"

namespace homepulse {

std::uint8_t sensirion_crc8(const std::uint8_t* bytes, const std::size_t count) noexcept {
  std::uint8_t crc = 0xFF;
  for (std::size_t index = 0; index < count; ++index) {
    crc = static_cast<std::uint8_t>(crc ^ bytes[index]);
    for (int bit = 0; bit < 8; ++bit) {
      const bool carry = (crc & 0x80U) != 0U;
      crc = static_cast<std::uint8_t>(crc << 1U);
      if (carry) crc = static_cast<std::uint8_t>(crc ^ 0x31U);
    }
  }
  return crc;
}

bool decode_sht4x(const std::array<std::uint8_t, kSht4xFrameBytes>& frame,
                  Climate& climate) noexcept {
  if (sensirion_crc8(&frame[0], 2) != frame[2] || sensirion_crc8(&frame[3], 2) != frame[5]) {
    return false;
  }
  const auto raw_temperature = static_cast<float>((frame[0] << 8U) | frame[1]);
  const auto raw_humidity = static_cast<float>((frame[3] << 8U) | frame[4]);
  // Datasheet, section "Conversion of signal output".
  climate.temperature_c = -45.0F + 175.0F * raw_temperature / 65535.0F;
  float humidity = -6.0F + 125.0F * raw_humidity / 65535.0F;
  // The formula runs a little past both ends by design; the datasheet says to crop it.
  if (humidity < 0.0F) humidity = 0.0F;
  if (humidity > 100.0F) humidity = 100.0F;
  climate.humidity_pct = humidity;
  return true;
}

}  // namespace homepulse
