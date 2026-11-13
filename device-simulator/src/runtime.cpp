#include "homepulse/runtime.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <nlohmann/json.hpp>
#include <optional>

namespace homepulse {
namespace {

using json = nlohmann::json;

// The edge between text and enums: the only place a command name is compared as a string.
std::optional<EventType> command_event(const std::string& name) {
  if (name == "on") return EventType::CommandOn;
  if (name == "off") return EventType::CommandOff;
  if (name == "setLevel") return EventType::CommandSetLevel;
  return std::nullopt;
}

// Measurements are floats inside the device; on the wire they are tenths, not 29.200000762939453.
// A value that was not measured is null, never a number somebody made up.
json measured(const float value) {
  if (!std::isfinite(value)) return nullptr;
  return std::round(static_cast<double>(value) * 10.0) / 10.0;
}

// An integer field, or nothing when it is missing, not an integer, or too large to hold. Reading it
// straight into an `int` would wrap silently: 4294967298 would arrive as 2.
std::optional<std::int64_t> integer_field(const json& message, const char* key) {
  const auto found = message.find(key);
  if (found == message.end()) return std::nullopt;
  if (found->is_number_unsigned()) {
    const auto value = found->get<std::uint64_t>();
    constexpr auto kLargest = static_cast<std::uint64_t>(std::numeric_limits<std::int64_t>::max());
    if (value > kLargest) return std::nullopt;
    return static_cast<std::int64_t>(value);
  }
  if (found->is_number_integer()) return found->get<std::int64_t>();
  return std::nullopt;
}

// The "state" object shared by telemetry and acknowledgements. `level` is passed in because a
// sensor reports presence there (a known wart of the v0.4 contract; see docs/mqtt-contract.md).
// powerW is the one measurement the contract requires as a number, so an unmeasured one is 0 and
// the `fault` field next to it says why.
json state_json(const State& state, const Reading& reading, const int level) {
  return {{"on", is_on(state)},
          {"level", level},
          {"temperatureC", measured(reading.temperature_c)},
          {"humidityPct", measured(reading.humidity_pct)},
          {"powerW", std::isfinite(reading.power_w) ? measured(reading.power_w) : json(0.0)},
          {"mode", mode_name(state.mode)},
          {"fault", fault_name(state.fault)}};
}

}  // namespace

const std::string* AckCache::find(const std::string& id) const {
  // Empty slots hold an empty id, and empty ids are rejected before they get here, so they never
  // match.
  const auto found = std::find_if(entries_.begin(), entries_.end(),
                                  [&id](const auto& entry) { return entry.first == id; });
  return found == entries_.end() ? nullptr : &found->second;
}

void AckCache::remember(const std::string& id, std::string acknowledgement) {
  entries_[next_] = {id, std::move(acknowledgement)};
  next_ = (next_ + 1) % entries_.size();
}

DeviceRuntime::DeviceRuntime(RuntimeConfig config, Outbox& outbox, Probe& probe,
                             const std::uint32_t boot_id, const bool boot_loop, const Instant now)
    : config_(std::move(config)),
      outbox_(outbox),
      probe_(probe),
      boot_id_(boot_id),
      base_topic_("homepulse/devices/" + config_.device_id),
      commands_topic_(base_topic_ + "/commands"),
      booted_at_(now.monotonic),
      next_telemetry_(now.monotonic),
      last_hub_contact_(now.monotonic),
      starting_since_(now.monotonic) {
  if (boot_loop) apply({EventType::LockOut, 0, 0.0F, 0.0F, Fault::BootLoop});
  measure(now);
}

std::string DeviceRuntime::status_payload(const bool online) const {
  return json{{"online", online}, {"bootId", boot_id_}}.dump();
}

void DeviceRuntime::on_connected() { outbox_.publish(topic("status"), status_payload(true), true); }

void DeviceRuntime::apply(const Event& event) { state_ = step(config_.kind, state_, event).next; }

void DeviceRuntime::measure(const Instant now) {
  const auto uptime =
      std::chrono::duration_cast<std::chrono::milliseconds>(now.monotonic - booted_at_);
  reading_ = probe_.read(state_, uptime);
}

void DeviceRuntime::report_stable() {
  stable_ = true;
  if (on_stable) on_stable();
}

void DeviceRuntime::publish_telemetry(const Instant now) {
  const int level = config_.kind == Kind::Sensor ? (reading_.present ? 1 : 0) : state_.level;
  const json payload = {
      {"deviceId", config_.device_id}, {"bootId", boot_id_},
      {"sequence", ++sequence_},       {"timestampMs", now.wall_ms},
      {"capability", "deviceState"},   {"state", state_json(state_, reading_, level)},
  };
  outbox_.publish(topic("telemetry"), payload.dump(), false);
}

void DeviceRuntime::acknowledge(const std::string& command_id, const bool accepted,
                                const std::string& reason) {
  const json answer = {
      {"commandId", command_id},
      {"accepted", accepted},
      {"reason", accepted ? json(nullptr) : json(reason)},
      {"state", state_json(state_, reading_, state_.level)},
  };
  std::string text = answer.dump();
  outbox_.publish(topic("ack"), text, false);
  acks_.remember(command_id, std::move(text));
}

void DeviceRuntime::handle_command(const std::string& payload, const Instant now) {
  // 1. Shape. Anything that is not a well-formed command is dropped: there is no id to answer to.
  const json message = json::parse(payload, nullptr, false);
  if (message.is_discarded() || !message.is_object() || !message.contains("id") ||
      !message["id"].is_string() || !message.contains("command") ||
      !message["command"].is_string()) {
    return;
  }
  const std::string command_id = message["id"].get<std::string>();
  if (command_id.empty() || command_id.size() > kMaxCommandIdLength) {
    return;  // never truncate an id
  }

  // 2. Seen before? Repeat the old answer and do NOT touch the state machine again.
  if (const std::string* previous = acks_.find(command_id)) {
    outbox_.publish(topic("ack"), *previous, false);
    return;
  }
  // 3. Too old? A command is a wish for now, not for whenever the network comes back.
  //    (After step 2 on purpose: a command already carried out must get its old ACK, not
  //    "expired".)
  //    The skew is taken off our own clock, not added to their number: a sender cannot choose
  //    our clock, so this side of the comparison cannot be made to overflow.
  const auto expires_at_ms = integer_field(message, "expires_at_ms");
  if (expires_at_ms.has_value() && now.wall_ms - kClockSkewMs > *expires_at_ms) {
    acknowledge(command_id, false, "expired");
    return;
  }
  // 4. Apply.
  const auto type = command_event(message["command"].get<std::string>());
  if (!type.has_value()) {
    acknowledge(command_id, false, "unknown command");
    return;
  }
  Event event{*type};
  if (*type == EventType::CommandSetLevel) {
    // A missing, non-integer or absurdly large level becomes one that is certainly out of range,
    // so the FSM refuses it. The range is checked BEFORE narrowing to int.
    const auto level = integer_field(message, "level");
    const bool usable = level.has_value() && *level >= 0 && *level <= kMaxLevel;
    event.level = usable ? static_cast<int>(*level) : -1;
  }
  const bool was_boot_loop = state_.fault == Fault::BootLoop;
  const Decision decision = step(config_.kind, state_, event);
  const bool begins_starting =
      decision.next.mode == Mode::Starting && state_.mode != Mode::Starting;
  state_ = decision.next;
  if (begins_starting) starting_since_ = now.monotonic;
  if (was_boot_loop && state_.fault == Fault::None) report_stable();  // a person has looked at it

  measure(now);  // the answer describes the device as it is after the command
  acknowledge(command_id, decision.accepted(), reject_reason(decision.reject));
  publish_telemetry(now);  // the hub sees the new state now, not at the next period
}

void DeviceRuntime::on_message(const std::string& topic_name, const std::string& payload,
                               const Instant now) {
  if (payload.empty() || payload.size() > kMaxPayloadBytes) return;
  if (topic_name == kHeartbeatTopic) {
    last_hub_contact_ = now.monotonic;
    hub_silent_ = false;
    return;
  }
  if (topic_name == commands_topic_) handle_command(payload, now);
}

void DeviceRuntime::tick(const Instant now) {
  if (state_.mode == Mode::Starting && now.monotonic - starting_since_ >= config_.startup_time) {
    apply({EventType::StartupDone});
    measure(now);
    publish_telemetry(now);
  }
  if (now.monotonic >= next_telemetry_) {
    // Keep the cadence, but after a stall (a blocked loop, a suspended host) send one report, not
    // one for every period that was missed.
    next_telemetry_ += config_.telemetry_interval;
    if (next_telemetry_ <= now.monotonic) {
      next_telemetry_ = now.monotonic + config_.telemetry_interval;
    }
    measure(now);
    apply({EventType::Measurement, 0, reading_.temperature_c, reading_.power_w});
    publish_telemetry(now);
  }
  if (!hub_silent_ && now.monotonic - last_hub_contact_ >= config_.hub_timeout) {
    hub_silent_ = true;  // act once; a later heartbeat re-arms the watchdog
    const State before = state_;
    apply({EventType::HubSilent});
    if (state_ != before) {
      measure(now);
      publish_telemetry(now);
    }
  }
  // A device the boot guard has locked out stays "unstable" however long it idles: only a person
  // releases it (see handle_command), so a restart finds it locked out again.
  if (!stable_ && state_.fault != Fault::BootLoop &&
      now.monotonic - booted_at_ >= config_.stable_after) {
    report_stable();
  }
}

}  // namespace homepulse
