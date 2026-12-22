#pragma once

#include <array>
#include <cstdint>
#include <vector>

#if defined(_MSC_VER) && defined(_M_X64)
#include <intrin.h>
#endif

namespace surakarta {

using Bits = std::uint64_t;

inline int popcount(Bits bits) noexcept {
#if defined(__GNUC__) || defined(__clang__)
    return __builtin_popcountll(bits);
#else
    // Only the low 36 bits are used. Avoid requiring a CPU with POPCNT.
    int count = 0;
    for (; bits; bits &= bits - 1) ++count;
    return count;
#endif
}

// Index of the lowest set bit. The caller must supply a nonzero mask.
inline int first_square(Bits bits) noexcept {
#if defined(__GNUC__) || defined(__clang__)
    return __builtin_ctzll(bits);
#elif defined(_MSC_VER) && defined(_M_X64)
    unsigned long index;
    _BitScanForward64(&index, bits);
    return static_cast<int>(index);
#else
    int index = 0;
    while (!(bits & 1)) {
        bits >>= 1;
        ++index;
    }
    return index;
#endif
}

struct Move {
    int from = -1;
    int to = -1;
    bool capture = false;

    int id() const noexcept { return (from * 36 + to) * 2 + capture; }
    bool operator==(Move m) const noexcept {
        return from == m.from && to == m.to && capture == m.capture;
    }
    bool operator!=(Move m) const noexcept { return !(*this == m); }
};

namespace position_detail {

// Bit 0 is A1, bit 35 is F6. Each pair of out-of-board arc points
// in engine/rules.py becomes the boundary between two six-square lanes.
constexpr int loops[2][24] = {
    { 1,  7, 13, 19, 25, 31,   24, 25, 26, 27, 28, 29,
     34, 28, 22, 16, 10,  4,   11, 10,  9,  8,  7,  6},
    { 2,  8, 14, 20, 26, 32,   18, 19, 20, 21, 22, 23,
     33, 27, 21, 15,  9,  3,   17, 16, 15, 14, 13, 12},
};

struct Ray {
    Bits before_arc = 0;
    int length = 0;
    std::uint8_t after_arc[23]{};
};

struct Square {
    Bits neighbors = 0;
    int count = 0;
    Ray rays[4]{};  // At most two crossing lanes, two directions each.
};

inline const auto squares = [] {
    std::array<Square, 36> result{};
    for (int i = 0; i < 36; ++i) {
        for (int r = i / 6 - 1; r <= i / 6 + 1; ++r) {
            for (int c = i % 6 - 1; c <= i % 6 + 1; ++c) {
                if (r >= 0 && r < 6 && c >= 0 && c < 6 && r * 6 + c != i)
                    result[i].neighbors |= Bits{1} << (r * 6 + c);
            }
        }
    }
    for (const auto& loop : loops) {
        for (int i = 0; i < 24; ++i) {
            auto& square = result[loop[i]];
            for (int step : {-1, 1}) {
                Ray& ray = square.rays[square.count++];
                const int straight = step < 0 ? i % 6 : 5 - i % 6;
                for (int d = 1; d < 24; ++d) {
                    int target = loop[(i + step * d + 24) % 24];
                    if (target == loop[i]) continue;  // Vacated in transit.
                    if (d <= straight) ray.before_arc |= Bits{1} << target;
                    else ray.after_arc[ray.length++] = static_cast<std::uint8_t>(target);
                }
            }
        }
    }
    return result;
}();

// The first occupied square stops each ray. A mask deduplicates targets
// reachable along several routes from this particular source.
inline Bits targets(int from, Bits occupied, Bits enemy) noexcept {
    const auto& square = squares[from];
    Bits result = 0;
    for (int i = 0; i < square.count; ++i) {
        const auto& ray = square.rays[i];
        if (ray.before_arc & occupied) continue;
        for (int j = 0; j < ray.length; ++j) {
            Bits bit = Bits{1} << ray.after_arc[j];
            if (occupied & bit) {
                result |= bit & enemy;
                break;
            }
        }
    }
    return result;
}

}  // namespace position_detail

struct Position {
    Bits black = 0, red = 0;
    int side = 1;

    Bits own() const noexcept { return side == 1 ? black : red; }
    Bits enemy() const noexcept { return side == 1 ? red : black; }
    Position flipped() const noexcept { return {black, red, 3 - side}; }

    // The search calls this only with a legal move from the current position.
    Position play(Move move) const noexcept {
        const Bits dest = Bits{1} << move.to;
        const Bits moving = own() ^ (Bits{1} << move.from) ^ dest;
        const Bits other = enemy() & ~dest;
        return side == 1 ? Position{moving, other, 2} : Position{other, moving, 1};
    }

    int quiet_count() const noexcept {
        const Bits empty = ~(black | red);
        int count = 0;
        for (Bits bits = own(); bits; bits &= bits - 1)
            count += popcount(position_detail::squares[first_square(bits)].neighbors & empty);
        return count;
    }

    Bits capture_targets() const noexcept {
        Bits targets = 0;
        for (Bits bits = own(); bits; bits &= bits - 1)
            targets |= position_detail::targets(first_square(bits), black | red, enemy());
        return targets;
    }

    bool has_captures() const noexcept {
        for (Bits bits = own(); bits; bits &= bits - 1)
            if (position_detail::targets(first_square(bits), black | red, enemy())) return true;
        return false;
    }

    bool has_moves() const noexcept {
        for (Bits bits = own(); bits; bits &= bits - 1)
            if (position_detail::squares[first_square(bits)].neighbors & ~(black | red)) return true;
        return has_captures();
    }

    std::vector<Move> moves() const { return generate(true); }
    std::vector<Move> captures() const { return generate(false); }

private:
    std::vector<Move> generate(bool include_quiet) const {
        const Bits occupied = black | red;
        std::vector<Move> result;
        if (include_quiet) result.reserve(40);
        // Python orders sources row-major, then quiet moves before captures
        // for that source, with destinations row-major within each group.
        for (Bits bits = own(); bits; bits &= bits - 1) {
            const int from = first_square(bits);
            if (include_quiet) {
                Bits quiet = position_detail::squares[from].neighbors & ~occupied;
                for (; quiet; quiet &= quiet - 1)
                    result.push_back({from, first_square(quiet), false});
            }
            Bits hits = position_detail::targets(from, occupied, enemy());
            for (; hits; hits &= hits - 1)
                result.push_back({from, first_square(hits), true});
        }
        return result;
    }
};

}  // namespace surakarta
