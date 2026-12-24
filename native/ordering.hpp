#pragma once

#include "position.hpp"

#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdlib>
#include <limits>
#include <vector>

namespace surakarta {

struct Ordering {
    std::array<int, 2592> history{};
    std::array<int, 2592> opening{};
    std::array<std::array<Move, 2>, 64> killers{};
    std::vector<Move> recent;
    double scale = 1.0;
    long long killer_hits = 0;
    bool master = false;
    // Side-specific bounded history. Keep signed evidence private so the
    // cross-language history exposed to Python remains nonnegative.
    std::array<std::array<int, 1296>, 2> feedback{};

    int merit(const Position& p, Move move) const {
        return feedback[p.side - 1][move.id() / 2];
    }

    void learn(const Position& p, int slot, int bonus) {
        int& value = feedback[p.side - 1][slot];
        value += bonus - value * std::abs(bonus) / 4096;
    }

    void cutoff(Move move, int ply, int depth) {
        auto& value = history[move.id()];
        const long long updated = value + 1LL * depth * depth;
        value = static_cast<int>(std::min<long long>(updated, (std::numeric_limits<int>::max)()));
        if (!move.capture && static_cast<std::size_t>(ply) < killers.size()) {
            auto& pair = killers[ply];
            if (pair[0] != move) {
                pair[1] = pair[0];
                pair[0] = move;
            }
        }
    }

private:
    bool is_killer(Move move, int ply) const {
        return static_cast<std::size_t>(ply) < killers.size()
            && (killers[ply][0] == move || killers[ply][1] == move);
    }

    int cycle_penalty(Move move) const {
        // Reversals and three-move cycles take precedence over exact repeats.
        bool repeated = false;
        for (Move first : recent) {
            if (first == move) repeated = true;
            if (first.from != move.to) continue;
            if (first.to == move.from) return 3500;
            for (Move second : recent) {
                if (second.from == first.to && second.to == move.from) return 3500;
            }
        }
        return repeated ? 1500 : 0;
    }

    long long base_score(Move move, Move hint, int ply, bool quiescence) {
        static constexpr int capture_bonus[36] = {
            0, 0, 0, 0, 0, 0,
            0, 1, 2, 2, 1, 0,
            0, 2, 3, 3, 2, 0,
            0, 2, 3, 3, 2, 0,
            0, 1, 2, 2, 1, 0,
            0, 0, 0, 0, 0, 0,
        };
        // Python's (3 - abs(2.5 - coordinate)) * 18 on each axis.
        static constexpr int center[6] = {9, 27, 45, 45, 27, 9};
        long long score = history[move.id()];
        if (master) score = std::min(score, 1500LL);
        if (ply == 0 && !quiescence) score += opening[move.id()];
        if (move == hint) score += 1'000'000;
        if (is_killer(move, ply)) {
            score += 70'000;
            ++killer_hits;
        }
        if (!quiescence && !recent.empty()) score -= cycle_penalty(move);
        if (move.capture) return score + 80'000 + capture_bonus[move.to] * 50;
        return score + center[move.to / 6] + center[move.to % 6];
    }

    static int reply_score(const Position& p, Move move, double scale) {
        Position child = p.play(move);
        Bits targets = child.capture_targets();
        if (!targets) return move.capture && !child.has_moves() ? 1'000'000 : 0;
        // Python truncates the three terms separately for fractional scales.
        int penalty = static_cast<int>(popcount(targets) * 200 * scale);
        if (targets & (Bits{1} << move.to)) penalty += static_cast<int>(1500 * scale);
        return -penalty - static_cast<int>(120 * scale);
    }

    struct Candidate {
        long long score;
        std::size_t index;
        Move move;
        bool pending;

        bool operator<(const Candidate& other) const {
            return score == other.score ? index > other.index : score < other.score;
        }
    };
    std::array<std::vector<Candidate>, 64> heaps;

public:
    // Take a snapshot of history and killer bonuses before searching the
    // first child. A descendant can change both while this heap is in use.
    class Picker {
        Position position;
        double scale;
        std::vector<Candidate>& heap;

    public:
        Picker(Ordering& ordering, const Position& p, const std::vector<Move>& moves,
               Move hint, int ply, bool quiescence)
            : position(p), scale(ordering.scale), heap(ordering.heaps[ply]) {
            heap.clear();
            heap.reserve(moves.size());
            for (Move move : moves) {
                auto score = ordering.base_score(move, hint, ply, quiescence);
                if (ordering.master && !move.capture) score += ordering.merit(p, move);
                // Captures can win immediately. For a quiet move the base
                // score is an upper bound whenever penalties are nonnegative.
                const bool pending = !move.capture && scale >= 0;
                if (!pending) score += reply_score(p, move, scale);
                heap.push_back({score, heap.size(), move, pending});
            }
            std::make_heap(heap.begin(), heap.end());
        }

        bool next(Move& result) {
            while (!heap.empty()) {
                std::pop_heap(heap.begin(), heap.end());
                auto& top = heap.back();
                if (top.pending && scale != 0) {
                    const int adjustment = reply_score(position, top.move, scale);
                    if (adjustment != 0) {
                        top.score += adjustment;
                        top.pending = false;
                        std::push_heap(heap.begin(), heap.end());
                        continue;
                    }
                }
                result = top.move;
                heap.pop_back();
                return true;
            }
            return false;
        }
    };

    Picker picker(const Position& p, const std::vector<Move>& moves, Move hint,
                  int ply, bool quiescence = false) {
        return Picker(*this, p, moves, hint, ply, quiescence);
    }

    void order(const Position& p, std::vector<Move>& moves, Move hint,
               int ply, bool quiescence = false) {
        if (moves.size() <= 1) {
            if (!moves.empty() && is_killer(moves[0], ply)) ++killer_hits;
            return;
        }
        auto queue = picker(p, moves, hint, ply, quiescence);
        for (Move& move : moves) queue.next(move);
    }
};

}  // namespace surakarta
