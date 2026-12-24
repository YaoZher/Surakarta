#pragma once

#include "position.hpp"
#include <algorithm>

// Keep the library's baseline ISA. Only the NNUE kernels can use AVX2;
// all other platforms run the same integer expressions below.
#if (defined(__GNUC__) || defined(__clang__)) && !defined(_MSC_VER) \
    && (defined(__x86_64__) || defined(__i386__)) && !defined(SURAKARTA_PORTABLE_NNUE)
#define SA_NNUE_X86 1
#include <immintrin.h>
#define SA_NNUE_INLINE inline __attribute__((always_inline))
#else
#define SA_NNUE_X86 0
#define SA_NNUE_INLINE inline
#endif

namespace surakarta {

#if SA_NNUE_X86
inline bool nnue_simd() {
    static const bool fast = __builtin_cpu_supports("avx2") && __builtin_cpu_supports("popcnt");
    return fast;
}
#endif

// Supplied by Python for each neural search session. All features are from
// the side-to-move perspective. Swapping the sides negates only the first
// eight inputs, so the residual is antisymmetric even with nonzero biases.
struct ResidualNet {
    int w[12][16], b[16], v[16];

    static std::array<int, 12> features(const Position& p, int quiet, int material, int mobility,
                                      int captures, int targets, int total_pieces,
                                      int total_mobility, int total_captures) {
        constexpr Bits corners = (1ULL << 0) | (1ULL << 5) | (1ULL << 30) | (1ULL << 35);
        constexpr Bits inner = (1ULL << 7) | (1ULL << 10) | (1ULL << 25) | (1ULL << 28);
        constexpr Bits center = (1ULL << 14) | (1ULL << 15) | (1ULL << 20) | (1ULL << 21);
        constexpr Bits rim = (1ULL << 1) | (1ULL << 4) | (1ULL << 6) | (1ULL << 11)
                           | (1ULL << 24) | (1ULL << 29) | (1ULL << 31) | (1ULL << 34);
        const auto delta = [&](Bits mask) {
            return popcount(p.own() & mask) - popcount(p.enemy() & mask);
        };
        return {material, mobility, captures, targets, delta(corners),
                delta(inner), delta(center), delta(rim), total_pieces,
                total_mobility, total_captures, std::clamp(quiet, 0, 40)};
    }

    int correction(const std::array<int, 12>& x) const {
        // Input-major weights keep the 16 independent neurons contiguous.
        int d[16]{}, u[16];
        std::copy_n(b, 16, u);
        for (int i = 0; i < 8; ++i)
            for (int j = 0; j < 16; ++j) d[j] += x[i] * w[i][j];
        for (int i = 8; i < 12; ++i)
            for (int j = 0; j < 16; ++j) u[j] += x[i] * w[i][j];
        int sum = 0;
        for (int j = 0; j < 16; ++j)
            sum += v[j] * (std::max(0, u[j] + d[j]) - std::max(0, u[j] - d[j]));
        return std::clamp(sum / 1024, -800, 800);  // C++ truncates toward zero
    }
};

struct Accumulator {
    int own[64], enemy[64];
};

// Count undirected edges once, towards increasing square indices. Mask
// the starting file so that horizontal and diagonal rays never wrap.
struct Adjacent {
    int straight, diagonal;
    static constexpr Bits left = position_detail::first_file, right = left << 5;

    static SA_NNUE_INLINE Adjacent count(Bits pieces) {
        return {popcount((pieces & ~right) & (pieces >> 1)) + popcount(pieces & (pieces >> 6)),
                popcount((pieces & ~left) & (pieces >> 5))
                    + popcount((pieces & ~right) & (pieces >> 7))};
    }

    // Each occupied neighbor removes a quiet destination. A same-color
    // pair blocks both directions and a contact blocks one per color.
    SA_NNUE_INLINE int quiet_moves(Bits pieces, int size, int contacts) const {
        constexpr Bits horizontal = 63ULL | (63ULL << 30);
        constexpr Bits edges = horizontal | left | right;
        constexpr Bits corners = horizontal & (left | right);
        const int degree = 8 * size - 3 * popcount(pieces & edges) - 2 * popcount(pieces & corners);
        return degree - 2 * (straight + diagonal) - contacts;
    }
};

struct Nnue {
    int psq[72][64], w[16][64], b[64], v[64];

    // Model validation bounds weights by 32767, and even the largest
    // move count is <= 36 * 12. Neither half can exceed signed int16.
    static int pair(int lo, int hi) {
        return static_cast<std::uint16_t>(lo) + hi * 65536;
    }

    // Once per private session, fold the six additive inputs into the two
    // rows for each square. Material and the four occupancy differences
    // change sign across perspectives, but total material never does.
    // The four regions are disjoint, so each new row is bounded by
    // 4 * 32767. Even a full board fits easily in the int32 accumulators.
    void fold_piece_features() {
        for (int sq = 0; sq < 36; ++sq) {
            const Position single{Bits{1} << sq, 0, 1};
            const auto x = ResidualNet::features(single, 0, 1, 0, 0, 0, 1, 0, 0);
            for (int j = 0; j < 64; ++j) {
                int delta = w[0][j];
                for (int i = 4; i < 8; ++i) delta += x[i] * w[i][j];
                psq[sq][j] += w[8][j] + delta;
                psq[36 + sq][j] += w[8][j] - delta;
            }
        }
#if SA_NNUE_X86
        // The five rows used here have already been folded into psq.
        // Only network weights and raw features are packed. Hidden sums
        // stay signed 32-bit and output products stay signed 64-bit.
        if (nnue_simd()) {
            for (int j = 0; j < 64; ++j) {
                w[0][j] = pair(w[1][j], w[2][j]);
                w[4][j] = pair(w[3][j], w[12][j]);
                w[5][j] = pair(w[9][j], w[10][j]);
                w[6][j] = pair(w[11][j], w[14][j]);
                w[7][j] = pair(w[13][j], w[15][j]);
            }
        }
#endif
    }

    void refresh(const Position& p, Accumulator& root) const {
        std::copy_n(b, 64, root.own);
        std::copy_n(b, 64, root.enemy);
        for (int side : {0, 36}) {
            Bits bits = side ? p.enemy() : p.own();
            for (; bits; bits &= bits - 1) {
                const int sq = first_square(bits);
                for (int j = 0; j < 64; ++j) {
                    root.own[j] += psq[side + sq][j];
                    root.enemy[j] += psq[36 - side + sq][j];
                }
            }
        }
    }

    // Sibling moves never mutate the parent's vectors. Changing turns
    // exchanges the two perspectives, including for captures and re-searches.
    SA_NNUE_INLINE void update(const Accumulator& parent, Move move, Accumulator& child) const {
        const auto& from = psq[move.from];
        const auto& to = psq[move.to];
        const auto& other_from = psq[36 + move.from];
        const auto& other_to = psq[36 + move.to];
        for (int j = 0; j < 64; ++j) {
            child.own[j] = parent.enemy[j] - other_from[j] + other_to[j]
                         - (move.capture ? to[j] : 0);
            child.enemy[j] = parent.own[j] - from[j] + to[j]
                           - (move.capture ? other_to[j] : 0);
        }
    }

#if SA_NNUE_X86
    __attribute__((target("avx2")))
    static __m256i load(const int* row) {
        return _mm256_loadu_si256(reinterpret_cast<const __m256i*>(row));
    }

    __attribute__((target("avx2")))
    int correction_x86(const Accumulator& acc, int mobility, int captures,
                       int targets, int moves, int hits, int quiet,
                       Adjacent difference, Adjacent contacts) const {
        const auto d1 = _mm256_set1_epi32(pair(mobility, captures));
        const auto d2 = _mm256_set1_epi32(pair(targets, difference.straight));
        const auto u1 = _mm256_set1_epi32(pair(moves, hits));
        const auto u2 = _mm256_set1_epi32(pair(quiet, contacts.straight));
        const auto diagonal_a = _mm256_set1_epi32(pair(difference.diagonal, contacts.diagonal));
        const auto diagonal_b = _mm256_set1_epi32(pair(-difference.diagonal, contacts.diagonal));
        const auto zero = _mm256_setzero_si256();
        auto sums = zero;
        for (int j = 0; j < 64; j += 8) {
            const auto d = _mm256_add_epi32(_mm256_madd_epi16(d1, load(w[0] + j)),
                                            _mm256_madd_epi16(d2, load(w[4] + j)));
            const auto u = _mm256_add_epi32(_mm256_madd_epi16(u1, load(w[5] + j)),
                                            _mm256_madd_epi16(u2, load(w[6] + j)));
            const auto a = _mm256_add_epi32(load(acc.own + j), _mm256_madd_epi16(diagonal_a, load(w[7] + j)));
            const auto b = _mm256_add_epi32(load(acc.enemy + j), _mm256_madd_epi16(diagonal_b, load(w[7] + j)));
            const auto first = _mm256_max_epi32(zero, _mm256_add_epi32(a, _mm256_add_epi32(u, d)));
            const auto second = _mm256_max_epi32(zero, _mm256_add_epi32(b, _mm256_sub_epi32(u, d)));
            const auto diff = _mm256_sub_epi32(first, second);
            const auto weights = load(v + j);
            // Signed 32 x 32 -> 64, handling the even and odd lanes separately.
            sums = _mm256_add_epi64(sums, _mm256_mul_epi32(diff, weights));
            sums = _mm256_add_epi64(sums, _mm256_mul_epi32(
                _mm256_srli_epi64(diff, 32), _mm256_srli_epi64(weights, 32)));
        }
        std::int64_t lanes[4];
        _mm256_storeu_si256(reinterpret_cast<__m256i*>(lanes), sums);
        const auto sum = lanes[0] + lanes[1] + lanes[2] + lanes[3];
        return static_cast<int>(std::clamp<std::int64_t>(sum / 1024, -1600, 1600));
    }

    __attribute__((target("avx2")))
    void advance_x86(const Accumulator& parent, Move move, Accumulator& __restrict__ child) const {
        update(parent, move, child);
    }
#endif

    void advance(const Accumulator& parent, Move move, Accumulator& child) const {
#if SA_NNUE_X86
        if (nnue_simd()) return advance_x86(parent, move, child);
#endif
        update(parent, move, child);
    }

    SA_NNUE_INLINE int correction(const Accumulator& acc, int mobility, int captures,
                                  int targets, int moves, int hits, int quiet,
                                  Adjacent difference, Adjacent contacts) const {
        std::int64_t sum = 0;
        for (int j = 0; j < 64; ++j) {
            const int d = mobility * w[1][j] + captures * w[2][j] + targets * w[3][j]
                        + difference.straight * w[12][j] + difference.diagonal * w[13][j];
            const int u = moves * w[9][j] + hits * w[10][j] + quiet * w[11][j]
                        + contacts.straight * w[14][j] + contacts.diagonal * w[15][j];
            const int a = std::max(0, acc.own[j] + u + d);
            const int b = std::max(0, acc.enemy[j] + u - d);
            sum += std::int64_t{v[j]} * (a - b);
        }
        return static_cast<int>(std::clamp<std::int64_t>(sum / 1024, -1600, 1600));
    }
};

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

    template<bool Neural, bool Incremental = false, bool Packed = false>
    SA_NNUE_INLINE int score(const Position& p, int quiet, const ResidualNet& net,
                             bool& can_capture, const Nnue* nnue = nullptr,
                             const Accumulator* layer = nullptr) const {
        const int own = popcount(p.own()), enemy = popcount(p.enemy());
        const int material = own - enemy;
        int value = material * piece;
        int mobility_delta = 0, total_quiet = 0;
        Adjacent difference{}, contacts{};
        if constexpr (Incremental) {
            const Adjacent a = Adjacent::count(p.own()), b = Adjacent::count(p.enemy());
            const Adjacent both = Adjacent::count(p.black | p.red);
            difference = {a.straight - b.straight, a.diagonal - b.diagonal};
            contacts = {both.straight - a.straight - b.straight,
                        both.diagonal - a.diagonal - b.diagonal};
            const int mixed = contacts.straight + contacts.diagonal;
            const int own_quiet = a.quiet_moves(p.own(), own, mixed);
            const int enemy_quiet = b.quiet_moves(p.enemy(), enemy, mixed);
            mobility_delta = own_quiet - enemy_quiet;
            total_quiet = own_quiet + enemy_quiet;
        } else {
            can_capture = true; // Preserve ordinary move generation for other evaluators.
            const int own_quiet = p.quiet_count(), enemy_quiet = p.flipped().quiet_count();
            mobility_delta = own_quiet - enemy_quiet;
            total_quiet = own_quiet + enemy_quiet;
        }
        int captures = 0, targets = 0, total_captures = 0;
        for (int sign : {1, -1}) {
            Bits sources = sign == 1 ? p.own() : p.enemy();
            const Bits other = sign == 1 ? p.enemy() : p.own();
            Bits threatened = 0, safe = 0;
            for (; sources; sources &= sources - 1) {
                int from = first_square(sources);
                value += sign * squares[from];
                Bits hits = position_detail::targets(from, p.black | p.red, other);
                const int count = popcount(hits);
                captures += sign * count;
                if constexpr (Neural) total_captures += count;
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
            if constexpr (Incremental)
                if (sign == 1) can_capture = threatened != 0;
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
#if SA_NNUE_X86
        if constexpr (Packed) {
            value += nnue->correction_x86(*layer, mobility_delta, captures, targets,
                total_quiet + total_captures, total_captures, std::min(40, boost),
                difference, contacts);
        } else
#endif
        if constexpr (Incremental) {
            value += nnue->correction(*layer, mobility_delta, captures, targets,
                total_quiet + total_captures, total_captures, std::min(40, boost),
                difference, contacts);
        } else if constexpr (Neural) {
            const auto x = ResidualNet::features(p, quiet, material, mobility_delta, captures,
                targets, own + enemy, total_quiet + total_captures, total_captures);
            value += net.correction(x);
        }
        return value;
    }
};

struct Config {
    Evaluation eval;
    int quiet_limit, max_qdepth, capacity, search_flags;
    double scale;
    Bits keys[73];
    ResidualNet net;
    Nnue nnue;

    bool use_lmr() const noexcept { return search_flags & 1; }
    bool master() const noexcept { return search_flags & 2; }
    bool use_nnue() const noexcept { return search_flags & 8; }
#if SA_NNUE_X86
    __attribute__((target("avx2,popcnt")))
    int nnue_score_x86(const Position& p, int quiet, const Accumulator& layer, bool& can_capture) const {
        return eval.score<true, true, true>(p, quiet, net, can_capture, &nnue, &layer);
    }
#endif
    int score(const Position& p, int quiet, const Accumulator* layer, bool& can_capture) const {
        if (use_nnue()) {
#if SA_NNUE_X86
            if (nnue_simd()) return nnue_score_x86(p, quiet, *layer, can_capture);
#endif
            return eval.score<true, true>(p, quiet, net, can_capture, &nnue, layer);
        }
        return (search_flags & 4) ? eval.score<true>(p, quiet, net, can_capture)
                                  : eval.score<false>(p, quiet, net, can_capture);
    }

    // sa_probe receives a raw immutable config and has no incremental path.
    int score(const Position& p, int quiet) const {
        bool unused;
        if (!use_nnue()) return score(p, quiet, nullptr, unused);
        Config copy = *this;
        copy.nnue.fold_piece_features();
        Accumulator root;
        copy.nnue.refresh(p, root);
        return copy.score(p, quiet, &root, unused);
    }

    Bits hash(const Position& p) const {
        Bits result = p.side == 1 ? 0 : keys[72];
        for (Bits b = p.black; b; b &= b - 1) result ^= keys[first_square(b)];
        for (Bits b = p.red; b; b &= b - 1) result ^= keys[36 + first_square(b)];
        return result;
    }

    Bits child_hash(Bits parent, int side, Move move) const {
        const int offset = side == 1 ? 0 : 36;
        const Bits moved = parent ^ keys[72] ^ keys[offset + move.from] ^ keys[offset + move.to];
        return move.capture ? moved ^ keys[36 - offset + move.to] : moved;
    }
};

}  // namespace surakarta

#undef SA_NNUE_INLINE
#undef SA_NNUE_X86
