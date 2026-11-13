#include "homepulse/fsm.hpp"

#include <cmath>

namespace homepulse {
namespace {

constexpr State kOff{Mode::Off, Fault::None, 0};

constexpr Decision keep(const State& state) noexcept { return {state, Reject::None}; }
constexpr Decision refuse(const State& state, const Reject why) noexcept { return {state, why}; }

// The first fault is the one a person needs to see, so a device that is already locked out keeps
// it. A lockout without a reason would be a lockout nobody can explain: it is ignored.
constexpr Decision lock_out(const State& state, const Fault fault) noexcept {
  if (state.mode == Mode::FaultLockout || fault == Fault::None) return keep(state);
  return {{Mode::FaultLockout, fault, 0}, Reject::None};
}

Decision on_measurement(const Kind kind, const State& state, const Event& event) noexcept {
  if (kind != Kind::Fan) return keep(state);  // only the fan has limits in this model
  // Every comparison with NaN is false, so a broken sensor would pass both limits below. A fan that
  // cannot measure itself cannot protect itself: that is a fault, not a normal reading.
  if (!std::isfinite(event.temperature_c) || !std::isfinite(event.power_w)) {
    return lock_out(state, Fault::SensorTimeout);
  }
  if (event.temperature_c >= kOverTemperatureC) return lock_out(state, Fault::OverTemperature);
  if (event.power_w > kOverCurrentW) return lock_out(state, Fault::OverCurrent);
  return keep(state);
}

Decision on_command(const Kind kind, const State& state, const Event& event) noexcept {
  // "off" is the ONLY way out of a lockout, for every kind of device: a sensor has nothing to
  // switch, but it can be locked out by the boot guard and a person must be able to release it.
  // Clearing a fault must be a deliberate act, so setLevel(0), which also switches off, does not.
  const bool locked = state.mode == Mode::FaultLockout;
  if (kind == Kind::Sensor && !(locked && event.type == EventType::CommandOff)) {
    return refuse(state, Reject::ReadOnly);
  }
  if (event.type == EventType::CommandOff) return keep(kOff);  // always honoured
  if (locked) return refuse(state, Reject::FaultLockout);

  if (event.type == EventType::CommandOn) {
    if (is_on(state))
      return keep(state);  // already on: asking again changes nothing (commands may repeat)
    return keep({Mode::Starting, Fault::None, kind == Kind::Fan ? 1 : 0});
  }

  // CommandSetLevel
  if (kind != Kind::Fan) return refuse(state, Reject::Unsupported);
  if (event.level < 0 || event.level > kMaxLevel) return refuse(state, Reject::LevelOutOfRange);
  if (event.level == 0) return keep(kOff);
  // A fan that is still starting keeps starting at the new speed; a running fan just changes speed.
  return keep({is_on(state) ? state.mode : Mode::Starting, Fault::None, event.level});
}

}  // namespace

Decision step(const Kind kind, const State& current, const Event& event) noexcept {
  switch (event.type) {
    case EventType::Measurement:
      return on_measurement(kind, current, event);
    case EventType::LockOut:
      return lock_out(current, event.fault);
    case EventType::StartupDone:
      // Arrives late if the user switched off in the meantime; then there is nothing to finish.
      if (current.mode == Mode::Starting) return keep({Mode::Running, Fault::None, current.level});
      return keep(current);
    case EventType::HubSilent:
      // A fan or a light left running is a comfort question for the person in the room.
      // A remotely switched socket feeds an unknown load nobody can see any more: switch it off.
      if (kind == Kind::SmartPlug && is_on(current)) return keep(kOff);
      return keep(current);
    case EventType::CommandOn:
    case EventType::CommandOff:
    case EventType::CommandSetLevel:
      return on_command(kind, current, event);
  }
  return refuse(current, Reject::Unsupported);
}

float expected_power_w(const Kind kind, const State& state) noexcept {
  if (!is_on(state)) return 0.0F;
  switch (kind) {
    case Kind::Fan:
      return 8.0F + 6.8F * static_cast<float>(state.level);
    case Kind::SmartPlug:
      return 60.0F;
    case Kind::Light:
      return 7.0F;
    case Kind::Sensor:
      return 0.0F;
  }
  return 0.0F;
}

const char* mode_name(const Mode mode) noexcept {
  switch (mode) {
    case Mode::Off:
      return "off";
    case Mode::Starting:
      return "starting";
    case Mode::Running:
      return "running";
    case Mode::FaultLockout:
      return "fault_lockout";
  }
  return "off";
}

const char* fault_name(const Fault fault) noexcept {
  switch (fault) {
    case Fault::None:
      return "none";
    case Fault::OverTemperature:
      return "over_temperature";
    case Fault::OverCurrent:
      return "over_current";
    case Fault::SensorTimeout:
      return "sensor_timeout";
    case Fault::BootLoop:
      return "boot_loop";
  }
  return "none";
}

const char* reject_reason(const Reject reject) noexcept {
  switch (reject) {
    case Reject::None:
      return "";
    case Reject::ReadOnly:
      return "sensor is read-only";
    case Reject::FaultLockout:
      return "fault lockout: send off before restarting";
    case Reject::LevelOutOfRange:
      return "level must be an integer from 0 to 3";
    case Reject::Unsupported:
      return "command not supported by this device";
  }
  return "";
}

}  // namespace homepulse
