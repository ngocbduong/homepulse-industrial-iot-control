#pragma once

#include <array>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <limits>
#include <string>
#include <utility>

#include "homepulse/boot_guard.hpp"
#include "homepulse/fsm.hpp"

// Everything the device does with messages and time, with the hardware passed in.
//
// The runtime never opens a socket, never reads a clock and never touches a sensor: it is given the
// topic and payload of each message, the current time on each tick, an Outbox to publish through
// and a Probe to measure with. A test supplies all four, so the whole device behaviour runs in a
// unit test; the simulator supplies libmosquitto and a simulated room; firmware supplies the
// chip's MQTT client and its real sensors. This file is the same in all three.
namespace homepulse {

constexpr std::size_t kMaxPayloadBytes = 1024;  // nothing this device understands is larger
constexpr std::size_t kMaxCommandIdLength = 40;
constexpr std::int64_t kClockSkewMs = 2000;  // tolerated difference between hub and device clocks
constexpr std::size_t kAckCacheSize = 32;    // commands older than this have long expired
inline constexpr const char* kHeartbeatTopic = "homepulse/hub/heartbeat";

// Where messages go: libmosquitto in the simulator, esp-mqtt in firmware, a vector in tests.
class Outbox {
 public:
  Outbox() = default;
  Outbox(const Outbox&) = delete;
  Outbox& operator=(const Outbox&) = delete;
  virtual ~Outbox() = default;
  virtual void publish(const std::string& topic, const std::string& payload, bool retain) = 0;
};

// What a device knows about itself and its surroundings at one moment. A value the hardware cannot
// measure, or failed to measure, is kNoReading (NaN), never a made-up number: the fan treats a
// missing reading of itself as a fault, and on the wire it becomes null.
constexpr float kNoReading = std::numeric_limits<float>::quiet_NaN();

struct Reading {
  float temperature_c{kNoReading};
  float humidity_pct{kNoReading};
  float power_w{kNoReading};
  bool present{false};  // somebody is in the room (sensors only)
};

// Where measurements come from: a simulated room, the chip's sensors, or a script in tests.
class Probe {
 public:
  Probe() = default;
  Probe(const Probe&) = delete;
  Probe& operator=(const Probe&) = delete;
  virtual ~Probe() = default;
  // `state` is what the device is doing now; `uptime` is how long it has been running.
  virtual Reading read(const State& state, std::chrono::milliseconds uptime) = 0;
};

// One moment, seen through both clocks: monotonic for durations, wall time for timestamps and
// expiry. Before a device knows the real time, wall_ms is whatever its clock says (near zero).
struct Instant {
  std::chrono::steady_clock::time_point monotonic;
  std::int64_t wall_ms{0};
};

struct RuntimeConfig {
  std::string device_id;
  Kind kind{Kind::Fan};
  std::chrono::milliseconds telemetry_interval{2000};
  std::chrono::milliseconds hub_timeout{std::chrono::minutes(15)};
  std::chrono::milliseconds startup_time{300};  // how long the device stays in Starting
  std::chrono::milliseconds stable_after{std::chrono::seconds(kStableAfterS)};
};

// Answers already given, so a redelivered command gets the same answer without being applied twice.
// Fixed size: a flood of made-up command ids cannot grow this device's memory.
class AckCache {
 public:
  [[nodiscard]] const std::string* find(const std::string& id) const;
  void remember(const std::string& id, std::string acknowledgement);  // overwrites the oldest entry

 private:
  std::array<std::pair<std::string, std::string>, kAckCacheSize> entries_{};
  std::size_t next_{0};
};

class DeviceRuntime {
 public:
  // `boot_loop`: the boot guard decided this start completes a boot loop, so the device begins
  // locked out.
  DeviceRuntime(RuntimeConfig config, Outbox& outbox, Probe& probe, std::uint32_t boot_id,
                bool boot_loop, Instant now);

  void on_connected();  // announces "online"
  void on_message(const std::string& topic, const std::string& payload, Instant now);
  void tick(Instant now);  // telemetry cadence, end of Starting, hub watchdog, stability

  [[nodiscard]] std::string status_payload(bool online) const;  // also used as the Last Will
  [[nodiscard]] std::string topic(const char* leaf) const { return base_topic_ + "/" + leaf; }
  [[nodiscard]] const State& state() const noexcept { return state_; }

  // Called once, when this start has proved itself: the device has run for `stable_after` without
  // being locked out by the boot guard, or a person has released that lockout with "off". The
  // owner of the boot history then calls mark_stable() and stores it.
  std::function<void()> on_stable;

 private:
  void apply(const Event& event);
  void measure(Instant now);
  void report_stable();
  void handle_command(const std::string& payload, Instant now);
  void acknowledge(const std::string& command_id, bool accepted, const std::string& reason);
  void publish_telemetry(Instant now);

  RuntimeConfig config_;
  Outbox& outbox_;
  Probe& probe_;
  std::uint32_t boot_id_;
  std::string base_topic_;
  std::string commands_topic_;  // compared against every incoming message, so built once
  State state_{};
  Reading reading_{};
  AckCache acks_;
  std::uint64_t sequence_{0};
  bool hub_silent_{false};
  bool stable_{false};
  std::chrono::steady_clock::time_point booted_at_;
  std::chrono::steady_clock::time_point next_telemetry_;
  std::chrono::steady_clock::time_point last_hub_contact_;
  std::chrono::steady_clock::time_point starting_since_;
};

}  // namespace homepulse
