#include <gtest/gtest.h>

#include <array>
#include <cstdint>

#include "homepulse/sht4x.hpp"

using namespace homepulse;

namespace {

// Builds the six bytes a sensor would send for two raw 16-bit values.
std::array<std::uint8_t, kSht4xFrameBytes> frame(const std::uint16_t temperature,
                                                 const std::uint16_t humidity) {
  std::array<std::uint8_t, kSht4xFrameBytes> bytes{static_cast<std::uint8_t>(temperature >> 8U),
                                                   static_cast<std::uint8_t>(temperature & 0xFFU),
                                                   0,
                                                   static_cast<std::uint8_t>(humidity >> 8U),
                                                   static_cast<std::uint8_t>(humidity & 0xFFU),
                                                   0};
  bytes[2] = sensirion_crc8(&bytes[0], 2);
  bytes[5] = sensirion_crc8(&bytes[3], 2);
  return bytes;
}

}  // namespace

TEST(Sht4x, ChecksumMatchesTheDatasheetExample) {
  const std::array<std::uint8_t, 2> example{0xBE, 0xEF};  // Sensirion's published test vector
  EXPECT_EQ(sensirion_crc8(example.data(), example.size()), 0x92);
}

TEST(Sht4x, RawValuesBecomeDegreesAndPercent) {
  Climate climate;
  // 26214 / 65535 is 0.4 of the range: -45 + 175 * 0.4 = 25.0 degrees, -6 + 125 * 0.4 = 44.0 %.
  ASSERT_TRUE(decode_sht4x(frame(26214, 26214), climate));
  EXPECT_NEAR(climate.temperature_c, 25.0F, 0.01F);
  EXPECT_NEAR(climate.humidity_pct, 44.0F, 0.01F);
}

TEST(Sht4x, TheEndsOfTheRangeAreTheDatasheetLimits) {
  Climate climate;
  ASSERT_TRUE(decode_sht4x(frame(0, 0), climate));
  EXPECT_FLOAT_EQ(climate.temperature_c, -45.0F);
  EXPECT_FLOAT_EQ(climate.humidity_pct, 0.0F);  // the formula says -6: cropped
  ASSERT_TRUE(decode_sht4x(frame(65535, 65535), climate));
  EXPECT_FLOAT_EQ(climate.temperature_c, 130.0F);
  EXPECT_FLOAT_EQ(climate.humidity_pct, 100.0F);  // the formula says 119: cropped
}

TEST(Sht4x, ACorruptedFrameIsRefusedAndChangesNothing) {
  Climate climate{21.5F, 40.0F};
  auto damaged = frame(26214, 26214);
  damaged[1] ^= 0x01U;  // one flipped bit in the temperature
  EXPECT_FALSE(decode_sht4x(damaged, climate));
  damaged = frame(26214, 26214);
  damaged[5] ^= 0x80U;  // one flipped bit in the humidity checksum
  EXPECT_FALSE(decode_sht4x(damaged, climate));
  EXPECT_FLOAT_EQ(climate.temperature_c, 21.5F);
  EXPECT_FLOAT_EQ(climate.humidity_pct, 40.0F);
}

TEST(Sht4x, ABusThatReadsAllZeroesOrAllOnesIsNotAReading) {
  Climate climate;
  // What a missing or stuck sensor looks like on the wire. Neither passes the checksum.
  EXPECT_FALSE(decode_sht4x({0, 0, 0, 0, 0, 0}, climate));
  EXPECT_FALSE(decode_sht4x({0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF}, climate));
}
