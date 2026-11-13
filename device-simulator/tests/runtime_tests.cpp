// The device's behaviour with messages and time, with no broker and no real clock.
#include <gtest/gtest.h>

#include <chrono>
#include <cstdint>
#include <limits>
#include <nlohmann/json.hpp>
#include <optional>
#include <string>
#include <vector>

#include "homepulse/runtime.hpp"
#include "homepulse/simulated_room.hpp"

using namespace homepulse;
using json = nlohmann::json;
using std::chrono::milliseconds;
using std::chrono::seconds;

namespace {

struct Sent {
  std::string topic;
  json payload;
  bool retain;
};

class RecordingOutbox final : public Outbox {
 public:
  void publish(const std::string& topic, const std::string& payload, const bool retain) override {
    sent.push_back({topic, json::parse(payload), retain});
  }

  [[nodiscard]] std::vector<json> on(const std::string& leaf) const {
    std::vector<json> matching;
    for (const auto& message : sent) {
      if (message.topic.size() >= leaf.size() &&
          message.topic.compare(message.topic.size() - leaf.size(), leaf.size(), leaf) == 0) {
        matching.push_back(message.payload);
      }
    }
    return matching;
  }

  std::vector<Sent> sent;
};

// The simulated room, unless a test says exactly what the hardware reads.
class BenchProbe final : public Probe {
 public:
  explicit BenchProbe(const Kind kind) : room_(kind, milliseconds(2000), 4, 6) {}
  Reading read(const State& state, const milliseconds uptime) override {
    return forced.has_value() ? *forced : room_.read(state, uptime);
  }
  std::optional<Reading> forced;

 private:
  SimulatedRoom room_;
};

// A device under test with a clock the test moves by hand.
class Bench {
  // The clock comes first: members are constructed in declaration order, and `runtime` asks for the
  // time.
  std::chrono::steady_clock::time_point start_{};
  milliseconds elapsed_{0};

 public:
  explicit Bench(const Kind kind, const bool boot_loop = false, const std::string& id = "dev-01")
      : probe(kind), runtime(config(kind, id), outbox, probe, 7, boot_loop, now()), id_(id) {}

  static RuntimeConfig config(const Kind kind, const std::string& id) {
    RuntimeConfig c;
    c.device_id = id;
    c.kind = kind;
    c.hub_timeout = seconds(900);
    return c;
  }

  [[nodiscard]] Instant now() const {
    return {start_ + elapsed_, 1'800'000'000'000 + elapsed_.count()};
  }

  void advance(const milliseconds by) {
    elapsed_ += by;
    runtime.tick(now());
  }

  void command(const json& body) {
    runtime.on_message("homepulse/devices/" + id_ + "/commands", body.dump(), now());
  }
  void raw(const std::string& payload) {
    runtime.on_message("homepulse/devices/" + id_ + "/commands", payload, now());
  }
  void heartbeat() { runtime.on_message(kHeartbeatTopic, "1", now()); }
  [[nodiscard]] json last_ack() const { return outbox.on("/ack").back(); }

  RecordingOutbox outbox;
  BenchProbe probe;
  DeviceRuntime runtime;

 private:
  std::string id_;
};

json cmd(const std::string& id, const std::string& name) { return {{"id", id}, {"command", name}}; }
json level_cmd(const std::string& id, const int level) {
  return {{"id", id}, {"command", "setLevel"}, {"level", level}};
}

}  // namespace

// ---- commands and answers
// ---------------------------------------------------------------------------------------
TEST(Runtime, AcceptedCommandIsAnsweredAndFollowedByTelemetry) {
  Bench fan(Kind::Fan);
  fan.command(level_cmd("c1", 2));
  const json ack = fan.last_ack();
  EXPECT_EQ(ack["commandId"], "c1");
  EXPECT_TRUE(ack["accepted"]);
  EXPECT_TRUE(ack["reason"].is_null());
  EXPECT_EQ(ack["state"]["mode"], "starting");
  EXPECT_EQ(ack["state"]["level"], 2);
  EXPECT_EQ(fan.outbox.sent.back().topic,
            "homepulse/devices/dev-01/telemetry");  // new state is pushed at once
}

TEST(Runtime, StartingBecomesRunningAfterTheStartupTime) {
  Bench fan(Kind::Fan);
  fan.command(cmd("c1", "on"));
  EXPECT_EQ(fan.runtime.state().mode, Mode::Starting);
  fan.advance(milliseconds(299));
  EXPECT_EQ(fan.runtime.state().mode, Mode::Starting);
  fan.advance(milliseconds(1));
  EXPECT_EQ(fan.runtime.state().mode, Mode::Running);
  EXPECT_EQ(fan.outbox.on("/telemetry").back()["state"]["mode"], "running");
}

TEST(Runtime, RedeliveredCommandGetsTheSameAnswerAndIsAppliedOnce) {
  Bench fan(Kind::Fan);
  fan.command(level_cmd("c1", 3));
  const json first = fan.last_ack();
  fan.command(level_cmd("c2", 1));          // the user changes their mind
  fan.command(level_cmd("c1", 3));          // ...then the broker redelivers the first command
  EXPECT_EQ(fan.last_ack(), first);         // same answer as before
  EXPECT_EQ(fan.runtime.state().level, 1);  // and the newer command still stands
}

TEST(Runtime, ExpiredCommandIsRefusedAndChangesNothing) {
  Bench plug(Kind::SmartPlug);
  json late = cmd("c1", "on");
  late["expires_at_ms"] = plug.now().wall_ms - kClockSkewMs - 1;
  plug.command(late);
  EXPECT_FALSE(plug.last_ack()["accepted"]);
  EXPECT_EQ(plug.last_ack()["reason"], "expired");
  EXPECT_EQ(plug.runtime.state().mode, Mode::Off);
}

TEST(Runtime, CommandWithinTheClockSkewIsStillAccepted) {
  Bench plug(Kind::SmartPlug);
  json nearly = cmd("c1", "on");
  nearly["expires_at_ms"] = plug.now().wall_ms - kClockSkewMs + 1;
  plug.command(nearly);
  EXPECT_TRUE(plug.last_ack()["accepted"]);
}

TEST(Runtime, CommandAlreadyCarriedOutKeepsItsAckEvenAfterItExpires) {
  Bench plug(Kind::SmartPlug);
  json command = cmd("c1", "on");
  command["expires_at_ms"] = plug.now().wall_ms + 30'000;
  plug.command(command);
  plug.advance(seconds(60));  // the hub's retry arrives long after the expiry time
  plug.command(command);
  EXPECT_TRUE(plug.last_ack()["accepted"]);  // not "expired": it WAS done
}

TEST(Runtime, OutOfRangeAndMissingLevelsAreRefusedWithAReason) {
  Bench fan(Kind::Fan);
  fan.command(level_cmd("c1", 9));
  EXPECT_FALSE(fan.last_ack()["accepted"]);
  EXPECT_EQ(fan.last_ack()["reason"], "level must be an integer from 0 to 3");
  fan.command(cmd("c2", "setLevel"));  // no level at all
  EXPECT_FALSE(fan.last_ack()["accepted"]);
  fan.command({{"id", "c3"}, {"command", "setLevel"}, {"level", "fast"}});
  EXPECT_FALSE(fan.last_ack()["accepted"]);
  EXPECT_EQ(fan.runtime.state().mode, Mode::Off);
}

TEST(Runtime, ALevelTooLargeForAnIntIsRefusedNotWrapped) {
  Bench fan(Kind::Fan);
  // As a 32-bit int these would read 2 and -1.
  fan.command({{"id", "c1"}, {"command", "setLevel"}, {"level", 4294967298LL}});
  EXPECT_FALSE(fan.last_ack()["accepted"]);
  fan.command({{"id", "c2"}, {"command", "setLevel"}, {"level", 18446744073709551615ULL}});
  EXPECT_FALSE(fan.last_ack()["accepted"]);
  fan.command({{"id", "c3"}, {"command", "setLevel"}, {"level", 2.0}});
  EXPECT_FALSE(fan.last_ack()["accepted"]);
  EXPECT_EQ(fan.runtime.state().mode, Mode::Off);
}

TEST(Runtime, AnExpiryAtTheEndOfTimeIsSimplyNotExpired) {
  Bench plug(Kind::SmartPlug);
  json far = cmd("c1", "on");
  far["expires_at_ms"] = std::numeric_limits<std::int64_t>::max();
  plug.command(far);
  EXPECT_TRUE(plug.last_ack()["accepted"]);
  json further = cmd("c2", "off");
  further["expires_at_ms"] = 18446744073709551615ULL;
  plug.command(further);
  EXPECT_TRUE(plug.last_ack()["accepted"]);
}

TEST(Runtime, UnknownCommandNameIsRefused) {
  Bench fan(Kind::Fan);
  fan.command(cmd("c1", "selfDestruct"));
  EXPECT_FALSE(fan.last_ack()["accepted"]);
  EXPECT_EQ(fan.last_ack()["reason"], "unknown command");
}

TEST(Runtime, MalformedMessagesAreDroppedWithoutAnAnswer) {
  Bench fan(Kind::Fan);
  fan.raw("not json");
  fan.raw("[1,2,3]");
  fan.raw(R"({"command":"on"})");          // no id
  fan.raw(R"({"id":7,"command":"on"})");   // id of the wrong type
  fan.raw(R"({"id":"","command":"on"})");  // empty id
  fan.raw(json{{"id", std::string(kMaxCommandIdLength + 1, 'x')}, {"command", "on"}}.dump());
  fan.raw(
      json{{"id", "big"}, {"command", "on"}, {"pad", std::string(kMaxPayloadBytes, 'x')}}.dump());
  EXPECT_TRUE(fan.outbox.on("/ack").empty());
  EXPECT_EQ(fan.runtime.state().mode, Mode::Off);
}

TEST(Runtime, MessagesOnOtherTopicsAreIgnored) {
  Bench fan(Kind::Fan);
  fan.runtime.on_message("homepulse/devices/another-device/commands", cmd("c1", "on").dump(),
                         fan.now());
  EXPECT_TRUE(fan.outbox.on("/ack").empty());
}

TEST(Runtime, AckCacheForgetsOnlyTheOldestAnswers) {
  Bench fan(Kind::Fan);
  for (std::size_t n = 0; n <= kAckCacheSize; ++n)
    fan.command(level_cmd("c" + std::to_string(n), 1));
  const std::size_t answers = fan.outbox.on("/ack").size();
  fan.command(level_cmd("c1", 3));  // still remembered: answered from the cache
  EXPECT_EQ(fan.outbox.on("/ack").size(), answers + 1);
  EXPECT_EQ(fan.runtime.state().level, 1);
  fan.command(level_cmd("c0", 3));  // the oldest one was overwritten: it is treated as new
  EXPECT_EQ(fan.runtime.state().level, 3);
}

// ---- telemetry
// ----------------------------------------------------------------------------------------------------
TEST(Runtime, TelemetryCarriesTheContractFieldsAndCountsUp) {
  Bench fan(Kind::Fan);
  fan.advance(milliseconds(0));
  fan.advance(seconds(2));
  const auto reports = fan.outbox.on("/telemetry");
  ASSERT_EQ(reports.size(), 2U);
  EXPECT_EQ(reports[0]["deviceId"], "dev-01");
  EXPECT_EQ(reports[0]["bootId"], 7);
  EXPECT_EQ(reports[0]["sequence"], 1);
  EXPECT_EQ(reports[1]["sequence"], 2);
  EXPECT_EQ(reports[0]["capability"], "deviceState");
  for (const char* key :
       {"on", "level", "temperatureC", "humidityPct", "powerW", "mode", "fault"}) {
    EXPECT_TRUE(reports[0]["state"].contains(key)) << key;
  }
}

TEST(Runtime, AStallSendsOneReportNotOneForEveryMissedPeriod) {
  Bench fan(Kind::Fan);
  fan.advance(milliseconds(0));
  fan.advance(seconds(60));  // thirty periods went by unobserved
  fan.advance(milliseconds(100));
  fan.advance(milliseconds(100));
  EXPECT_EQ(fan.outbox.on("/telemetry").size(), 2U);
  fan.advance(seconds(2));  // and the cadence carries on from there
  EXPECT_EQ(fan.outbox.on("/telemetry").size(), 3U);
}

TEST(Runtime, SensorReportsPresenceInLevelFromTheConfiguredTick) {
  Bench sensor(Kind::Sensor);
  for (int tick = 0; tick < 7; ++tick)
    sensor.advance(tick == 0 ? milliseconds(0) : milliseconds(2000));
  const auto reports = sensor.outbox.on("/telemetry");
  EXPECT_EQ(reports[4]["state"]["level"], 0);  // fifth report: nobody yet
  EXPECT_EQ(reports[5]["state"]["level"], 1);  // sixth report: someone is there
  EXPECT_EQ(reports[2]["state"]["temperatureC"], 26.0);
  EXPECT_FLOAT_EQ(reports[3]["state"]["temperatureC"].get<float>(), 29.2F);
}

TEST(Runtime, AFanThatCannotMeasureItselfLocksOutAndReportsNullNotANumber) {
  Bench fan(Kind::Fan);
  fan.command(level_cmd("c1", 2));
  fan.advance(seconds(1));
  ASSERT_EQ(fan.runtime.state().mode, Mode::Running);

  fan.probe.forced = Reading{};  // every sensor has gone quiet
  fan.advance(seconds(2));
  EXPECT_EQ(fan.runtime.state(), (State{Mode::FaultLockout, Fault::SensorTimeout, 0}));
  const json state = fan.outbox.on("/telemetry").back()["state"];
  EXPECT_TRUE(state["temperatureC"].is_null());
  EXPECT_TRUE(state["humidityPct"].is_null());
  EXPECT_EQ(state["powerW"], 0.0);  // the contract wants a number here; `fault` says why it is 0
  EXPECT_EQ(state["fault"], "sensor_timeout");
}

TEST(Runtime, ASensorWithoutAReadingKeepsReportingAndDoesNotLockOut) {
  Bench sensor(Kind::Sensor);
  sensor.probe.forced = Reading{};
  sensor.advance(seconds(2));
  EXPECT_EQ(sensor.runtime.state(), State{});
  EXPECT_TRUE(sensor.outbox.on("/telemetry").back()["state"]["temperatureC"].is_null());
}

TEST(Runtime, StatusIsAnnouncedRetainedAndTheWillSaysOffline) {
  Bench fan(Kind::Fan);
  fan.runtime.on_connected();
  EXPECT_EQ(fan.outbox.sent.back().topic, "homepulse/devices/dev-01/status");
  EXPECT_TRUE(fan.outbox.sent.back().retain);
  EXPECT_EQ(fan.outbox.sent.back().payload, (json{{"online", true}, {"bootId", 7}}));
  EXPECT_EQ(json::parse(fan.runtime.status_payload(false)),
            (json{{"online", false}, {"bootId", 7}}));
}

// ---- the hub goes silent
// --------------------------------------------------------------------------------------------
TEST(Runtime, PlugSwitchesItselfOffOnceWhenTheHubStaysSilent) {
  Bench plug(Kind::SmartPlug);
  plug.command(cmd("c1", "on"));
  plug.advance(seconds(899));
  EXPECT_TRUE(is_on(plug.runtime.state()));
  plug.advance(seconds(1));
  EXPECT_EQ(plug.runtime.state().mode, Mode::Off);
  EXPECT_EQ(plug.outbox.on("/telemetry").back()["state"]["on"], false);

  plug.command(cmd("c2", "on"));  // a person switches it on again locally
  plug.advance(seconds(900));
  EXPECT_TRUE(is_on(plug.runtime.state()));  // the watchdog fired once; it does not keep fighting
}

TEST(Runtime, HeartbeatsKeepThePlugOnAndReArmTheWatchdog) {
  Bench plug(Kind::SmartPlug);
  plug.command(cmd("c1", "on"));
  for (int minute = 0; minute < 30; ++minute) {
    plug.advance(seconds(60));
    plug.heartbeat();
  }
  EXPECT_TRUE(is_on(plug.runtime.state()));
  plug.advance(seconds(900));  // then the hub really goes away
  EXPECT_EQ(plug.runtime.state().mode, Mode::Off);
}

TEST(Runtime, FanKeepsRunningWhenTheHubIsSilent) {
  Bench fan(Kind::Fan);
  fan.command(level_cmd("c1", 2));
  fan.advance(seconds(3600));
  EXPECT_EQ(fan.runtime.state(), (State{Mode::Running, Fault::None, 2}));
}

// ---- boot loop
// --------------------------------------------------------------------------------------------------------
TEST(Runtime, BootLoopStartsLockedOutAndOnlyOffClearsIt) {
  Bench fan(Kind::Fan, /*boot_loop=*/true);
  int cleared = 0;
  fan.runtime.on_stable = [&cleared] { ++cleared; };
  EXPECT_EQ(fan.runtime.state(), (State{Mode::FaultLockout, Fault::BootLoop, 0}));

  fan.command(cmd("c1", "on"));
  EXPECT_FALSE(fan.last_ack()["accepted"]);
  EXPECT_EQ(fan.last_ack()["state"]["fault"], "boot_loop");
  EXPECT_EQ(cleared, 0);

  fan.command(cmd("c2", "off"));
  EXPECT_TRUE(fan.last_ack()["accepted"]);
  EXPECT_EQ(fan.runtime.state().mode, Mode::Off);
  EXPECT_EQ(cleared, 1);  // the boot history owner is told exactly once

  fan.command(cmd("c3", "off"));
  EXPECT_EQ(cleared, 1);
}

TEST(Runtime, ASensorLockedOutByTheBootGuardIsReleasedByOff) {
  Bench sensor(Kind::Sensor, /*boot_loop=*/true);
  int cleared = 0;
  sensor.runtime.on_stable = [&cleared] { ++cleared; };
  sensor.command(cmd("c1", "on"));
  EXPECT_EQ(sensor.last_ack()["reason"], "sensor is read-only");
  sensor.command(cmd("c2", "off"));
  EXPECT_TRUE(sensor.last_ack()["accepted"]);
  EXPECT_EQ(sensor.runtime.state(), State{});
  EXPECT_EQ(cleared, 1);
}

TEST(Runtime, AStartIsReportedStableOnceAfterItHasRunLongEnough) {
  Bench fan(Kind::Fan);
  int stable = 0;
  fan.runtime.on_stable = [&stable] { ++stable; };
  fan.advance(seconds(29));
  EXPECT_EQ(stable, 0);
  fan.advance(seconds(1));
  EXPECT_EQ(stable, 1);
  fan.advance(seconds(600));
  EXPECT_EQ(stable, 1);
}

TEST(Runtime, ADeviceLockedOutByTheBootGuardNeverBecomesStableByWaiting) {
  Bench fan(Kind::Fan, /*boot_loop=*/true);
  int stable = 0;
  fan.runtime.on_stable = [&stable] { ++stable; };
  fan.advance(seconds(3600));
  EXPECT_EQ(stable, 0);  // so the next restart finds it locked out again
  fan.command(cmd("c1", "off"));
  EXPECT_EQ(stable, 1);
  fan.advance(seconds(3600));
  EXPECT_EQ(stable, 1);
}
