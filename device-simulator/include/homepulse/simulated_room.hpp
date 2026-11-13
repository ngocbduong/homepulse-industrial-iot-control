#pragma once

#include <chrono>

#include "homepulse/runtime.hpp"

namespace homepulse {

// The Probe of a device that has no hardware: a room that turns warm, and that somebody walks into,
// a set number of telemetry periods after the device started. Used by the simulator and by the
// tests; firmware has a Probe of its own that reads real pins.
class SimulatedRoom final : public Probe {
 public:
  // `warm_after` and `occupancy_after` are counted in reports: 4 means "from the fourth report".
  // An `occupancy_after` of 0 means somebody is there from the start.
  SimulatedRoom(const Kind kind, const std::chrono::milliseconds period, const int warm_after,
                const int occupancy_after) noexcept
      : kind_(kind), period_(period), warm_after_(warm_after), occupancy_after_(occupancy_after) {}

  Reading read(const State& state, const std::chrono::milliseconds uptime) override {
    const auto report = uptime / period_ + 1;  // the first report leaves at uptime zero
    Reading reading;
    reading.temperature_c = report < warm_after_ ? 26.0F : 29.2F;
    reading.humidity_pct = 62.0F;
    reading.power_w = expected_power_w(kind_, state);  // no current sensor: what it should draw
    reading.present = report >= occupancy_after_;
    return reading;
  }

 private:
  Kind kind_;
  std::chrono::milliseconds period_;
  int warm_after_;
  int occupancy_after_;
};

}  // namespace homepulse
