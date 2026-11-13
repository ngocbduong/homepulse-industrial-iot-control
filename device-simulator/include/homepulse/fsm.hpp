#pragma once

#include <cstdint>

// The device's safety logic as ONE pure function: step(kind, state, event) -> decision.
//
// No heap, no exceptions, no strings, no clock, no I/O. The same inputs always give the same
// output, so every rule is a one-line test, and this file compiles unchanged for a microcontroller.
// Text exists only at the edges (JSON in runtime.cpp); in here commands and faults are enums.
namespace homepulse {

enum class Kind : std::uint8_t { Fan, Light, SmartPlug, Sensor };
enum class Mode : std::uint8_t { Off, Starting, Running, FaultLockout };
// SensorTimeout: the device has no usable reading of itself (the value is missing or not a number).
enum class Fault : std::uint8_t { None, OverTemperature, OverCurrent, SensorTimeout, BootLoop };

enum class EventType : std::uint8_t {
  CommandOn,        // from the hub
  CommandOff,       // from the hub; the only way out of a fault lockout, for every kind of device
  CommandSetLevel,  // from the hub; uses Event::level
  StartupDone,      // from the device's own timer: Starting has lasted long enough
  Measurement,      // from the device's sensors; uses temperature_c and power_w (NaN = no reading)
  HubSilent,        // from the hub watchdog: nobody is supervising this device any more
  LockOut,          // from a guard outside the command path (boot loop); uses Event::fault
};

struct Event {
  EventType type;
  int level{0};
  float temperature_c{0.0F};
  float power_w{0.0F};
  Fault fault{Fault::None};
};

enum class Reject : std::uint8_t { None, ReadOnly, FaultLockout, LevelOutOfRange, Unsupported };

struct State {
  // A device that has just received power is Off, whatever it was doing before.
  Mode mode{Mode::Off};
  Fault fault{Fault::None};
  int level{0};
};

struct Decision {
  State next;
  Reject reject{Reject::None};
  [[nodiscard]] constexpr bool accepted() const noexcept { return reject == Reject::None; }
};

constexpr int kMaxLevel = 3;
constexpr float kOverTemperatureC = 60.0F;
constexpr float kOverCurrentW = 35.0F;

[[nodiscard]] Decision step(Kind kind, const State& current, const Event& event) noexcept;

[[nodiscard]] constexpr bool is_on(const State& state) noexcept {
  return state.mode == Mode::Starting || state.mode == Mode::Running;
}

[[nodiscard]] constexpr bool operator==(const State& a, const State& b) noexcept {
  return a.mode == b.mode && a.fault == b.fault && a.level == b.level;
}
[[nodiscard]] constexpr bool operator!=(const State& a, const State& b) noexcept {
  return !(a == b);
}

// What the device would draw in this state (the simulator has no real current sensor).
[[nodiscard]] float expected_power_w(Kind kind, const State& state) noexcept;

// Names used on the wire. They are part of the MQTT contract: change them and the hub stops
// understanding.
[[nodiscard]] const char* mode_name(Mode mode) noexcept;
[[nodiscard]] const char* fault_name(Fault fault) noexcept;
[[nodiscard]] const char* reject_reason(Reject reject) noexcept;

}  // namespace homepulse
