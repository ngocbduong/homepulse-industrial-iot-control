#pragma once

#include <cstdint>

namespace homepulse {

// A device that keeps restarting is broken in a way a restart cannot fix. After kBootLoopThreshold
// starts in a row, none of which stayed up for kStableAfterS seconds, it must stop trying and wait
// for a person (see Fault::BootLoop).
//
// The guard counts failed starts instead of comparing boot times, on purpose: a microcontroller has
// no real time when it gets power (no battery-backed clock, no network yet), but it can always
// count, and it can always measure how long it has been running.
constexpr std::uint32_t kBootLoopThreshold = 5;
constexpr std::int64_t kStableAfterS = 30;

// Survives power loss: 8 bytes in flash/NVS on a microcontroller, a small file in the simulator.
struct BootHistory {
  std::uint32_t boot_count{0};      // monotonic; sent to the hub as bootId
  std::uint32_t unstable_boots{0};  // starts since the device last proved stable
};

// Records one boot. Returns true when this boot completes a boot loop. Pure: no clock and no
// storage, so every case is a unit test. The caller stores `history` BEFORE doing anything that
// might crash, or the crash is not counted.
[[nodiscard]] bool register_boot(BootHistory& history) noexcept;

// The device has run for kStableAfterS seconds, or a person has released the lockout: the failed
// starts are forgotten, the counter is kept.
void mark_stable(BootHistory& history) noexcept;

}  // namespace homepulse
