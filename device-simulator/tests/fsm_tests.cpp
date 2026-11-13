#include <gtest/gtest.h>

#include <limits>

#include "homepulse/boot_guard.hpp"
#include "homepulse/fsm.hpp"

using namespace homepulse;

namespace {

constexpr State kOff{};
constexpr State kRunning2{Mode::Running, Fault::None, 2};
constexpr State kLocked{Mode::FaultLockout, Fault::OverCurrent, 0};

Event on() { return {EventType::CommandOn}; }
Event off() { return {EventType::CommandOff}; }
Event set_level(const int level) { return {EventType::CommandSetLevel, level}; }
Event measured(const float temperature, const float power) {
  return {EventType::Measurement, 0, temperature, power};
}

}  // namespace

// ---- starting and running
// -------------------------------------------------------------------------------
TEST(Fsm, PowerOnStateIsOff) {
  EXPECT_EQ(State{}.mode, Mode::Off);
  EXPECT_FALSE(is_on(State{}));
}

TEST(Fsm, OnGoesThroughStartingBeforeRunning) {
  const auto starting = step(Kind::Fan, kOff, on());
  EXPECT_TRUE(starting.accepted());
  EXPECT_EQ(starting.next, (State{Mode::Starting, Fault::None, 1}));
  EXPECT_TRUE(is_on(starting.next));
  EXPECT_EQ(step(Kind::Fan, starting.next, {EventType::StartupDone}).next,
            (State{Mode::Running, Fault::None, 1}));
}

TEST(Fsm, LightAndPlugStartWithoutALevel) {
  EXPECT_EQ(step(Kind::Light, kOff, on()).next.level, 0);
  EXPECT_EQ(step(Kind::SmartPlug, kOff, on()).next.mode, Mode::Starting);
}

TEST(Fsm, OnWhileAlreadyOnChangesNothing) {
  EXPECT_EQ(step(Kind::Fan, kRunning2, on()).next,
            kRunning2);  // a repeated command must not reset the speed
}

TEST(Fsm, SetLevelStartsAStoppedFanAndRetunesARunningOne) {
  EXPECT_EQ(step(Kind::Fan, kOff, set_level(3)).next, (State{Mode::Starting, Fault::None, 3}));
  EXPECT_EQ(step(Kind::Fan, kRunning2, set_level(1)).next, (State{Mode::Running, Fault::None, 1}));
  const State starting{Mode::Starting, Fault::None, 1};
  EXPECT_EQ(step(Kind::Fan, starting, set_level(3)).next, (State{Mode::Starting, Fault::None, 3}));
}

TEST(Fsm, SetLevelZeroAndOffBothStopTheFan) {
  EXPECT_EQ(step(Kind::Fan, kRunning2, set_level(0)).next, kOff);
  EXPECT_EQ(step(Kind::Fan, kRunning2, off()).next, kOff);
}

TEST(Fsm, StartupDoneArrivingLateIsIgnored) {
  EXPECT_EQ(step(Kind::Fan, kOff, {EventType::StartupDone}).next, kOff);
  EXPECT_EQ(step(Kind::Fan, kLocked, {EventType::StartupDone}).next, kLocked);
}

// ---- refusals leave the state untouched
// -------------------------------------------------------------------
class OutOfRangeLevel : public testing::TestWithParam<int> {};

TEST_P(OutOfRangeLevel, IsRefusedAndTheFanKeepsItsSpeed) {
  const auto decision = step(Kind::Fan, kRunning2, set_level(GetParam()));
  EXPECT_EQ(decision.reject, Reject::LevelOutOfRange);
  EXPECT_EQ(decision.next, kRunning2);
}

INSTANTIATE_TEST_SUITE_P(Fsm, OutOfRangeLevel, testing::Values(-1, 4, 9, 255, -2147483647));

TEST(Fsm, OnlyAFanHasLevels) {
  EXPECT_EQ(step(Kind::Light, kOff, set_level(2)).reject, Reject::Unsupported);
  EXPECT_EQ(step(Kind::SmartPlug, kOff, set_level(1)).reject, Reject::Unsupported);
}

TEST(Fsm, SensorRefusesEveryCommand) {
  for (const Event& event : {on(), off(), set_level(1)}) {
    const auto decision = step(Kind::Sensor, kOff, event);
    EXPECT_EQ(decision.reject, Reject::ReadOnly);
    EXPECT_EQ(decision.next, kOff);
  }
}

// ---- faults
// ---------------------------------------------------------------------------------------------------
TEST(Fsm, OverTemperatureAndOverCurrentLockTheFanOut) {
  EXPECT_EQ(step(Kind::Fan, kRunning2, measured(60.0F, 20.0F)).next,
            (State{Mode::FaultLockout, Fault::OverTemperature, 0}));
  EXPECT_EQ(step(Kind::Fan, kRunning2, measured(25.0F, 35.1F)).next,
            (State{Mode::FaultLockout, Fault::OverCurrent, 0}));
  EXPECT_EQ(step(Kind::Fan, kRunning2, measured(59.9F, 35.0F)).next,
            kRunning2);  // at the limits: fine
}

TEST(Fsm, TemperatureFaultWinsWhenBothLimitsAreExceeded) {
  EXPECT_EQ(step(Kind::Fan, kRunning2, measured(70.0F, 99.0F)).next.fault, Fault::OverTemperature);
}

TEST(Fsm, MeasurementsOnlyLockOutAFan) {
  const State plug_on{Mode::Running, Fault::None, 0};
  EXPECT_EQ(step(Kind::SmartPlug, plug_on, measured(90.0F, 90.0F)).next, plug_on);
}

TEST(Fsm, TheFirstFaultIsKeptWhileLockedOut) {
  EXPECT_EQ(step(Kind::Fan, kLocked, measured(90.0F, 0.0F)).next, kLocked);
}

TEST(Fsm, AReadingThatIsNotANumberLocksTheFanOut) {
  const float nan = std::numeric_limits<float>::quiet_NaN();
  const float infinity = std::numeric_limits<float>::infinity();
  const State no_reading{Mode::FaultLockout, Fault::SensorTimeout, 0};
  EXPECT_EQ(step(Kind::Fan, kRunning2, measured(nan, 20.0F)).next, no_reading);
  EXPECT_EQ(step(Kind::Fan, kRunning2, measured(25.0F, nan)).next, no_reading);
  EXPECT_EQ(step(Kind::Fan, kRunning2, measured(-infinity, 20.0F)).next, no_reading);
  EXPECT_EQ(step(Kind::Fan, kLocked, measured(nan, nan)).next, kLocked);  // the first fault stays
  const State plug_on{Mode::Running, Fault::None, 0};
  EXPECT_EQ(step(Kind::SmartPlug, plug_on, measured(nan, nan)).next, plug_on);
}

TEST(Fsm, LockoutRefusesEverythingExceptOff) {
  EXPECT_EQ(step(Kind::Fan, kLocked, on()).reject, Reject::FaultLockout);
  EXPECT_EQ(step(Kind::Fan, kLocked, set_level(2)).reject, Reject::FaultLockout);
  // setLevel(0) also means "stop", but clearing a fault must be deliberate: only "off" does it.
  EXPECT_EQ(step(Kind::Fan, kLocked, set_level(0)).reject, Reject::FaultLockout);
  EXPECT_EQ(step(Kind::Fan, kLocked, on()).next, kLocked);
  EXPECT_EQ(step(Kind::Fan, kLocked, off()).next, kOff);
}

TEST(Fsm, ExternalLockOutCarriesItsFault) {
  const auto decision = step(Kind::Light, {Mode::Running, Fault::None, 0},
                             {EventType::LockOut, 0, 0.0F, 0.0F, Fault::BootLoop});
  EXPECT_EQ(decision.next, (State{Mode::FaultLockout, Fault::BootLoop, 0}));
}

TEST(Fsm, ExternalLockOutKeepsTheFirstFaultAndNeedsAReason) {
  const Event boot_loop{EventType::LockOut, 0, 0.0F, 0.0F, Fault::BootLoop};
  EXPECT_EQ(step(Kind::Fan, kLocked, boot_loop).next, kLocked);
  EXPECT_EQ(step(Kind::Fan, kRunning2, {EventType::LockOut}).next, kRunning2);
}

TEST(Fsm, ALockedOutSensorIsReleasedByOffAndStaysReadOnlyOtherwise) {
  const State locked{Mode::FaultLockout, Fault::BootLoop, 0};
  EXPECT_EQ(step(Kind::Sensor, locked, on()).reject, Reject::ReadOnly);
  EXPECT_EQ(step(Kind::Sensor, locked, set_level(0)).reject, Reject::ReadOnly);
  const auto released = step(Kind::Sensor, locked, off());
  EXPECT_TRUE(released.accepted());
  EXPECT_EQ(released.next, kOff);
}

// ---- nobody is supervising
// -------------------------------------------------------------------------------------
TEST(Fsm, HubSilenceSwitchesOffOnlyThePlug) {
  const State on_state{Mode::Running, Fault::None, 0};
  EXPECT_EQ(step(Kind::SmartPlug, on_state, {EventType::HubSilent}).next, kOff);
  EXPECT_EQ(step(Kind::Light, on_state, {EventType::HubSilent}).next, on_state);
  EXPECT_EQ(step(Kind::Fan, kRunning2, {EventType::HubSilent}).next, kRunning2);
  EXPECT_EQ(step(Kind::SmartPlug, kOff, {EventType::HubSilent}).next, kOff);
}

// ---- derived values and wire names
// ----------------------------------------------------------------------------
TEST(Fsm, ExpectedPowerFollowsKindAndLevel) {
  EXPECT_FLOAT_EQ(expected_power_w(Kind::Fan, kRunning2), 21.6F);
  EXPECT_FLOAT_EQ(expected_power_w(Kind::SmartPlug, {Mode::Running, Fault::None, 0}), 60.0F);
  EXPECT_FLOAT_EQ(expected_power_w(Kind::Fan, kOff), 0.0F);
  EXPECT_FLOAT_EQ(expected_power_w(Kind::Fan, kLocked), 0.0F);
}

TEST(Fsm, WireNamesMatchTheContract) {
  EXPECT_STREQ(mode_name(Mode::FaultLockout), "fault_lockout");
  EXPECT_STREQ(mode_name(Mode::Starting), "starting");
  EXPECT_STREQ(fault_name(Fault::BootLoop), "boot_loop");
  EXPECT_STREQ(fault_name(Fault::OverTemperature), "over_temperature");
}

// ---- boot guard ------------------------------------------------------------------------------
TEST(BootGuard, FiveStartsInARowAreALoopExactlyOnTheFifth) {
  BootHistory history;
  for (int boot = 0; boot < 4; ++boot) EXPECT_FALSE(register_boot(history));
  EXPECT_TRUE(register_boot(history));
  EXPECT_EQ(history.boot_count, 5U);
}

TEST(BootGuard, AStartThatProvedStableBeginsTheCountAgain) {
  BootHistory history;
  for (int boot = 0; boot < 50; ++boot) {
    EXPECT_FALSE(register_boot(history));
    if (boot % 4 == 3) mark_stable(history);  // every fourth start stays up long enough
  }
  EXPECT_EQ(history.boot_count, 50U);
}

TEST(BootGuard, ALoopStaysALoopUntilSomebodyMarksItStable) {
  BootHistory history;
  for (int boot = 0; boot < 5; ++boot) (void)register_boot(history);
  EXPECT_TRUE(register_boot(history));  // restarting does not get a device out of a lockout
  mark_stable(history);
  EXPECT_FALSE(register_boot(history));
  EXPECT_EQ(history.boot_count, 7U);  // the counter the hub sees is never reset
}

TEST(BootGuard, TheCountOfFailedStartsSaturatesInsteadOfWrapping) {
  BootHistory history{10, std::numeric_limits<std::uint32_t>::max()};
  EXPECT_TRUE(register_boot(history));
  EXPECT_EQ(history.unstable_boots, std::numeric_limits<std::uint32_t>::max());
}
