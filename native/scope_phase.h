#pragma once

#include <cmath>
#include <cstdint>

namespace scope_phase {
using Ticks = std::int64_t;
// 50 kSa/s with frequency specified to one nanohertz. Keep the period in
// sync with the Python reference and the MATLAB scope stream.
inline constexpr Ticks period = 50'000'000'000'000;

inline Ticks round_ticks(double fraction) {
    return static_cast<Ticks>(fraction * period + 0.5);
}

inline Ticks wrap_ticks(double cycles) {
    return round_ticks(cycles - std::floor(cycles)) % period;
}
}
