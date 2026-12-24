#pragma once

#include "position.hpp"
#include <algorithm>

namespace surakarta {

// Coefficients, blended square values and the game hash keys all come from
// the Python engine. This keeps tunable profiles and saved histories shared.
struct Evaluation {
    int piece, mobility, capture, capture_boost, target, target_boost;
    int end_material, end_capture, late_mobility, late_target, safe_target;
    int squares[36];

    static bool recapturable(Bits occupied, Bits defenders, Bits dest) {
        // Generate replies in their actual direction. A crossing can revisit
        // the source, so reversing the capture path is not equivalent.
        for (; defenders; defenders &= defenders - 1)
            if (position_detail::targets(first_square(defenders), occupied, dest)) return true;
        return false;
    }

    int score(const Position& p, int quiet) const {
        const int own = popcount(p.own()), enemy = popcount(p.enemy());
        const int material = own - enemy;
        int value = material * piece;
        int mobility_delta = p.quiet_count() - p.flipped().quiet_count();
        int captures = 0, targets = 0;
        for (int sign : {1, -1}) {
            Bits sources = sign == 1 ? p.own() : p.enemy();
            const Bits other = sign == 1 ? p.enemy() : p.own();
            Bits threatened = 0, safe = 0;
            for (; sources; sources &= sources - 1) {
                int from = first_square(sources);
                value += sign * squares[from];
                Bits hits = position_detail::targets(from, p.black | p.red, other);
                captures += sign * popcount(hits);
                threatened |= hits;
                if (safe_target && hits) {
                    // The destination remains occupied, now by the capturer.
                    const Bits occupied = (p.black | p.red) & ~(Bits{1} << from);
                    for (Bits pending = hits & ~safe; pending; pending &= pending - 1) {
                        const Bits dest = pending & -pending;
                        if (!recapturable(occupied, other & ~dest, dest)) safe |= dest;
                    }
                }
            }
            targets += sign * popcount(threatened);
            if (safe_target) value += sign * safe_target * popcount(safe);
        }
        mobility_delta += captures;
        const int boost = std::clamp(quiet, 0, 80);
        value += mobility_delta * mobility + captures * (capture + boost * capture_boost)
            + targets * (target + boost * target_boost);
        if (own <= 3 || enemy <= 3)
            value += material * end_material + captures * end_capture;
        if (quiet >= 40)
            value += mobility_delta * late_mobility + targets * late_target;
        return value;
    }
};

struct Config {
    Evaluation eval;
    int quiet_limit, max_qdepth, capacity, search_flags;
    double scale;
    Bits keys[73];

    bool use_lmr() const noexcept { return search_flags & 1; }
    bool master() const noexcept { return search_flags & 2; }

    Bits hash(const Position& p) const {
        Bits result = p.side == 1 ? 0 : keys[72];
        for (Bits b = p.black; b; b &= b - 1) result ^= keys[first_square(b)];
        for (Bits b = p.red; b; b &= b - 1) result ^= keys[36 + first_square(b)];
        return result;
    }
};

}  // namespace surakarta
