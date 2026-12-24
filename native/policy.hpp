#pragma once
#include "position.hpp"

#include <algorithm>
#include <array>
#include <cstdint>

// Local move ordering only. Logits are natural logarithms scaled by 256.
namespace surakarta::policy {

struct Context {
    Position position;
    Bits attacked, targets;
    explicit Context(const Position& p) noexcept :
        position(p), attacked(p.flipped().capture_targets()), targets(p.capture_targets()) {}
};

struct Geometry {
    int edge, lane;
    Bits orthogonal;
};

inline constexpr auto geometry = [] {
    std::array<Geometry, 36> result{};
    for (int s = 0; s < 36; ++s) {
        const int r = s / 6, c = s % 6;
        const int a = std::min(r, 5 - r), b = std::min(c, 5 - c);
        Bits mask = 0;
        if (c > 0) mask |= Bits{1} << (s - 1);
        if (c < 5) mask |= Bits{1} << (s + 1);
        if (r > 0) mask |= Bits{1} << (s - 6);
        if (r < 5) mask |= Bits{1} << (s + 6);
        result[s] = {std::min(a,b), std::max(a,b), mask};
    }
    return result;
}();

using Features = std::array<int, 32>;
inline Features features(const Context& ctx, Move m, Bits* replies = nullptr) noexcept {
    const auto& p = ctx.position;
    const auto child = p.play(m);
    const Bits ours = p.own(), theirs = p.enemy();
    const Bits own = child.enemy(), enemy = child.own();
    const Bits attacked = child.capture_targets(), targets = child.flipped().capture_targets();
    if (replies) *replies = attacked;
    const Bits a = Bits{1} << m.from, b = Bits{1} << m.to;
    const auto& src = geometry[m.from];
    const auto& dst = geometry[m.to];
    const Bits near_a = position_detail::squares[m.from].neighbors;
    const Bits near_b = position_detail::squares[m.to].neighbors;
    const int dr = m.from / 6 - m.to / 6, dc = m.from % 6 - m.to % 6;
    return {
        m.capture, src.edge, src.lane, dst.edge, dst.lane,
        src.lane == 0, dst.lane == 0, src.edge == 1 && src.lane == 1,
        dst.edge == 1 && dst.lane == 1, dr == dc || dr == -dc,
        popcount(near_a & ours), popcount(near_a & theirs),
        popcount(near_b & own), popcount(near_b & enemy),
        popcount(dst.orthogonal & own), popcount(dst.orthogonal & enemy),
        (ctx.attacked & a) != 0,
        position_detail::targets(m.from, ours | theirs, theirs) != 0,
        m.capture && position_detail::targets(m.to, ours | theirs, ours) != 0,
        (attacked & b) != 0, popcount(position_detail::targets(m.to, own | enemy, enemy)),
        popcount(attacked & ~ctx.attacked & ~b), popcount(ctx.attacked & ~attacked & ~a),
        popcount(targets & ~ctx.targets), popcount(ctx.targets & ~targets & ~b),
        popcount(attacked), popcount(targets), popcount(ours), popcount(theirs),
        popcount(ctx.attacked), popcount(ctx.targets), attacked == 0
    };
}

// Internal arithmetic is integer. The exporter verifies accumulator bounds.
inline constexpr int weights[32][16] = {
    {-55, 269, 7436, 704, 2348, 7135, 4186, 2023, -2448, -12959, 549, -4554, -8127, 997, -10902, -9284},
    {1352, 1161, 265, 1556, -365, -1580, -2605, 706, -4053, 646, 4331, -329, 873, -1148, 540, 138},
    {2669, 2164, -126, 914, -933, -956, -31, -38, 486, 2940, 5, -368, -2138, -3703, 172, -1992},
    {-1464, -1160, -290, -252, 1170, -212, -85, 1131, -2083, -360, 1243, -2807, 1175, 1326, -844, 217},
    {-1803, 1511, -752, 215, -1058, 2506, 3916, -3385, 573, -602, -7, -2059, 3062, 272, 139, 3185},
    {-686, 5119, 2, 2031, -2364, -1467, -5147, 7059, 3901, -1932, -717, 891, -5191, -4018, 1665, 6503},
    {-7930, -1981, -977, 1083, 143, 3334, 6635, -3631, 1754, 282, 1584, 3343, 7467, 2040, -1280, 3251},
    {-1999, 3533, 524, 246, 728, -1966, -255, 3629, -539, -203, 453, 221, 750, -1839, -1589, 664},
    {-7554, -330, 317, -2536, 6351, 923, -10659, -5902, 3437, -120, 2835, -1194, 2787, -2210, -1139, -5109},
    {872, -339, -67, -214, 375, 1311, 6, 1054, 441, 94, -940, 424, 629, -745, 851, 151},
    {44, 0, 73, -114, -46, 42, -140, 422, 501, -597, -266, -487, -618, 842, 892, 155},
    {-104, -769, -90, 224, -371, -34, 81, 71, 829, -238, -487, 313, 462, 619, -319, 394},
    {-326, 216, -43, -176, 125, 109, 297, 644, 191, -1221, -527, -303, 176, 25, 784, 746},
    {-94, 181, 432, -200, 19, -158, -245, 544, -309, 170, -151, -481, -191, -938, -105, 282},
    {903, -318, 480, -206, -1738, 277, 37, -1810, -744, 245, -763, 1271, -258, 261, 343, 1317},
    {991, 765, -523, 164, -1308, -448, 230, 1174, -778, 696, 486, -956, 14, 1255, 174, -681},
    {-936, -2909, -302, 513, -138, -4574, 2338, 2318, -2270, 1564, 385, -3008, -13, 281, 606, -1024},
    {3024, 3208, 2085, -5602, -2325, 845, 79, 158, 3973, -1438, 2039, -1861, -348, -2643, 7447, -1336},
    {1020, -7856, 555, -5889, 2221, -6460, -3535, -2755, -3000, -5732, -2682, -1734, 2115, 1929, -895, 2024},
    {-3613, 442, 1232, -1307, -661, -2725, 4186, -1638, -2593, 965, -702, -160, 4243, -1927, -578, 511},
    {-953, 2043, -637, -3638, 2407, 35, -747, 908, -716, 2330, 740, -3158, 4094, 1016, -3072, -736},
    {110, -1907, -248, -4157, 2680, 481, -2611, -827, -1313, -674, -4638, 1840, -3197, 439, 1962, -1701},
    {-1936, -5067, 60, 3020, -3038, -3448, 3873, -2667, 1877, -38, -726, -5650, 227, 787, -860, 484},
    {540, -1705, 276, -3443, -701, 745, 579, -1418, 495, -1590, 1089, -828, -358, 706, -252, -1363},
    {-2162, 133, -1099, -81, 78, -4656, -1556, 1055, -572, 864, -1046, -17, -1784, 551, -785, 970},
    {-628, 339, 370, -844, 840, 325, -504, -489, -690, -617, -502, 585, 499, 75, 297, 361},
    {251, -602, -1021, -822, -872, -921, 12, -1262, 592, -867, 185, -675, -803, 637, 660, 720},
    {-859, -284, -1995, 394, -628, 469, 824, -73, -769, -1326, -507, -78, -198, -190, 423, -1168},
    {584, 994, 492, -389, -144, -341, -241, 349, 698, 202, 982, 267, 39, -381, -572, -142},
    {741, 242, 134, 578, 361, -1714, -171, 734, 58, -268, 365, -873, -605, 577, -121, -890},
    {600, 851, 998, 270, 669, -1191, -83, 1148, -209, 364, -359, -1047, -515, -632, 269, -436},
    {2688, 1804, 887, 647, 402, 654, -602, 245, -319, 839, 1926, -1235, 1, 4967, 1613, -635}
};
inline constexpr int bias[16] = {2685, -12815, 7890, 2579, 10796, 2583, -7451, -352, 1421, 9835, -5175, 11668, -1293, 8328, -1775, 8215};
inline constexpr int readout[16] = {2074, -2604, 3269, -2551, 2104, 1821, 2355, 1739, 2732, 2418, 1694, -1880, -2409, 1862, -2584, 2478};

inline int score(const Features& x) noexcept {
    int h[16];
    for (int j = 0; j < 16; ++j) h[j] = bias[j];
    for (int i = 0; i < 32; ++i) {
        if (x[i] == 0) continue;
        for (int j = 0; j < 16; ++j) h[j] += x[i] * weights[i][j];
    }
    std::int64_t y = 0;
    for (int j = 0; j < 16; ++j)
        y += static_cast<std::int64_t>(std::max(h[j], 0)) * readout[j];
    return static_cast<int>((y + (y < 0 ? -16384 : 16384)) / 32768);
}

inline int logit(const Context& ctx, Move move, Bits* replies = nullptr) noexcept {
    return score(features(ctx, move, replies));
}

} // namespace surakarta::policy
