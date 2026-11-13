#include "homepulse/boot_guard.hpp"

#include <limits>

namespace homepulse {

bool register_boot(BootHistory& history) noexcept {
  constexpr auto kMost = std::numeric_limits<std::uint32_t>::max();
  // boot_count wraps (after four billion boots the hub sees a small bootId again); the count of
  // failed starts must not, or a device stuck in a loop would one day unlock itself.
  ++history.boot_count;
  if (history.unstable_boots < kMost) ++history.unstable_boots;
  return history.unstable_boots >= kBootLoopThreshold;
}

void mark_stable(BootHistory& history) noexcept { history.unstable_boots = 0; }

}  // namespace homepulse
