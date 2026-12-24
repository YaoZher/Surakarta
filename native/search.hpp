#pragma once

#include "evaluation.hpp"
#include "ordering.hpp"
#include "table.hpp"
#include <chrono>
#include <cmath>
#include <optional>
#include <utility>

namespace surakarta {

constexpr int win = 1'000'000;
constexpr int infinity = 10'000'000;
using Path = std::vector<Bits>;
using Cancel = int (*)();
struct Timeout {};
struct Result { int score, move; };

// One independent session per Searcher. Python owns iterative deepening,
// aspiration retries, the deadline and the last fully completed result.
class Search {
    using Clock = std::chrono::steady_clock;
    Config cfg;
    Table table;
    std::unordered_map<Bits, int> prior;
    bool repeated = false;
    Clock::time_point deadline;
    Cancel cancelled = nullptr;

    // Only cache the static term. Repetition, terminal and escape checks
    // remain path-sensitive and must run before this lookup.
    struct Leaf { Bits own, enemy; int quiet, score; };
    std::vector<Leaf> leaves;

    int evaluate(const Position& p, int quiet) {
        if (!cfg.master()) return cfg.eval.score(p, quiet);
        const Bits own = p.own(), enemy = p.enemy();
        const Bits key = own * 0x9e3779b97f4a7c15ULL ^ enemy * 0xbf58476d1ce4e5b9ULL;
        Leaf& entry = leaves[key >> 48];
        if (entry.own != own || entry.enemy != enemy || entry.quiet != quiet)
            entry = {own, enemy, quiet, cfg.eval.score(p, quiet)};
        return entry.score;
    }

    void check() const {
        const auto n = stats.nodes + stats.qnodes;
        if ((n & 63) == 0 && (Clock::now() >= deadline ||
                ((n & 255) == 0 && cancelled && cancelled()))) throw Timeout{};
    }

    int previous(Bits code, const Path& path) const {
        auto it = prior.find(code);
        return (it == prior.end() ? 0 : it->second)
            + static_cast<int>(std::count(path.begin(), path.end(), code));
    }

    bool unique(const Path& path) const {
        for (auto it = path.begin(); it != path.end(); ++it) {
            if (prior.count(*it) || std::find(path.begin(), it, *it) != it) return false;
        }
        return true;
    }

    bool trapped(const Position& p, int quiet, const Path& path, bool after_capture) const {
        for (Move move : p.moves()) {
            Position child = p.play(move);
            if (!child.has_captures()) return false;
            if (!move.capture) {
                if (cfg.quiet_limit > 0 && quiet + 1 >= cfg.quiet_limit) return false;
                if (!after_capture && previous(cfg.hash(child), path) >= 2) return false;
            }
        }
        return true;
    }

    int quiescence(const Position& p, int alpha, int beta, int ply, int qdepth,
                   int quiet, const Path& path) {
        check();
        ++stats.qnodes;
        // Only captures extend this search. The regular search checked its
        // first node. After a capture no quiet ancestor can recur.
        if (qdepth && (!p.own() || !p.has_moves())) return -win + ply;
        if (cfg.quiet_limit > 0 && quiet + 1 == cfg.quiet_limit && qdepth <= cfg.max_qdepth) {
            // No stand-pat at the draw boundary. A quiet lockout wins first.
            // Resolve one forced ply even at the normal quiescence cap.
            for (Move move : p.moves()) {
                const Position child = p.play(move);
                int score = move.capture
                    ? -quiescence(child, -beta, -alpha, ply + 1, qdepth + 1, 0, {})
                    : (child.has_moves() ? 0 : win - ply - 1);
                if (score >= beta) return beta;
                alpha = std::max(alpha, score);
            }
            return alpha;
        }
        if (popcount(p.own()) == 1 && trapped(p, quiet, path, qdepth != 0))
            return -win + ply + 2;
        const int stand = evaluate(p, quiet);
        if (stand >= beta) return beta;
        alpha = std::max(alpha, stand);
        if (qdepth >= cfg.max_qdepth) return alpha;
        for (Move move : ordering.ordered(p, p.captures(), {}, ply, true)) {
            int score = -quiescence(p.play(move), -beta, -alpha, ply + 1, qdepth + 1, 0, {});
            if (score >= beta) {
                ++stats.threat_extensions;
                return beta;
            }
            alpha = std::max(alpha, score);
        }
        return alpha;
    }

    bool allow_lmr(const Position& p, int depth, int alpha, int quiet,
                   const Path& path, int visits) {
        if (repeated || visits > 1 || !unique(path)
                || (cfg.quiet_limit > 0 && quiet + depth >= cfg.quiet_limit)) return false;
        // With no repeated ancestor, a third occurrence needs two cycles
        // (at least eight quiet plies). Protect the final draw-boundary ply too.
        if (cfg.master() && ((depth > 4 && quiet + depth >= 8)
                || (cfg.quiet_limit > 0 && quiet + depth + 1 >= cfg.quiet_limit))) return false;
        int a = popcount(p.black), b = popcount(p.red);
        return std::min(a, b) > 2 && a + b > 6 && !p.flipped().has_captures()
            && evaluate(p, quiet) + (cfg.master() ? 0 : 100) <= alpha;
    }

    int negamax(const Position& p, int depth, int alpha, int beta, int ply, int quiet,
                const Path& path, Move* root = nullptr) {
        check();
        const Bits code = cfg.hash(p);
        int visits = 1;
        if (!root) {
            ++stats.nodes;
            if (!p.own() || !p.has_moves()) return -win + ply;
            visits += previous(code, path);
            if (visits >= 3 || (cfg.quiet_limit > 0 && quiet >= cfg.quiet_limit)) return 0;
            if (!depth) return quiescence(p, alpha, beta, ply, 0, quiet, path);
        }
        // A single past visit needs at least five more quiet plies to
        // reach threefold. Retain real ancestors for all draw checks.
        Key key{p, ply, quiet, {}};
        if (ply < 3 || depth > 3 || visits > 1 || !unique(path)) key.ancestors = path;
        const int original = alpha;
        const bool master = cfg.master();
        bool reduce = (cfg.use_lmr() || master) && ply >= 2 && depth >= 3 && depth <= (master ? 6 : 4)
            && beta == alpha + 1 && std::abs(alpha) < win / 2;
        Move hint;
        if (auto entry = table.find(key, stats)) {
            hint = entry->best;
            if (!root && entry->depth == depth && entry->bound != Bound::MoveOnly) {
                ++stats.tt_hits;
                if (entry->bound == Bound::Exact) return entry->score;
                if (entry->bound == Bound::Lower) alpha = std::max(alpha, entry->score);
                if (entry->bound == Bound::Upper) beta = std::min(beta, entry->score);
                if (alpha >= beta) return entry->score;
            }
        }

        const auto skips = stats.lmr_skips;
        Path extended(path);
        extended.push_back(code);
        const Path empty;
        int best = -infinity, searched = 0;
        Move chosen, move;
        // A TT hint is legal by exact board identity. Try it before generating
        // and sorting siblings, including when the score is only a hint.
        const bool first_hint = master && hint.from >= 0;
        std::optional<Ordering::Picker> picker;
        std::array<int, 24> failed;
        int failures = 0;
        while (true) {
            if (!searched && first_hint) {
                move = hint;
            } else {
                if (!picker) picker.emplace(ordering, p, p.moves(), hint, ply, false);
                if (!picker->next(move)) break;
                if (first_hint && move == hint) continue;
            }
            Position child = p.play(move);
            const int next = move.capture ? 0 : quiet + 1;
            const Path& ancestors = move.capture ? empty : extended;
            int score;
            if (!searched) {
                score = -negamax(child, depth - 1, -beta, -alpha, ply + 1, next, ancestors);
            } else {
                ++stats.pvs_searches;
                if (reduce && searched == 3)
                    reduce = allow_lmr(p, depth, alpha, quiet, path, visits);
                if (reduce && searched >= 3 && !move.capture && move != hint
                        && (master ? ordering.merit(p, move) <= 0 : !ordering.history[move.id()])
                        && move != ordering.killers[ply][0]
                        && move != ordering.killers[ply][1] && !child.has_captures()
                        && !child.flipped().has_captures()) {
                    int probe = -negamax(child, depth - 2, -alpha - 1, -alpha, ply + 1, next, ancestors);
                    if (probe <= alpha) {
                        ++stats.lmr_skips;
                        best = alpha;
                        ++searched;
                        continue;
                    }
                    ++stats.lmr_researches;
                }
                score = -negamax(child, depth - 1, -alpha - 1, -alpha, ply + 1, next, ancestors);
                if (alpha < score && score < beta)
                    score = -negamax(child, depth - 1, -beta, -score, ply + 1, next, ancestors);
            }
            if (score > best) {
                best = score;
                chosen = move;
            }
            alpha = std::max(alpha, score);
            if (alpha >= beta) {
                ++stats.cutoffs;
                if (master && !root && !move.capture) {
                    const int bonus = std::min(1024, 12 * depth * depth);
                    ordering.learn(p, move.id() / 2, bonus);
                    for (int i = 0; i < failures; ++i) ordering.learn(p, failed[i], -bonus / 2);
                }
                if (!root) ordering.cutoff(move, ply, depth);
                break;
            }
            if (master && !move.capture && failures < 24) failed[failures++] = move.id() / 2;
            ++searched;
        }
        Bound flag = Bound::Exact;
        if (best <= original) flag = Bound::Upper;
        else if (best >= beta) flag = Bound::Lower;
        if (stats.lmr_skips != skips) flag = Bound::MoveOnly;
        table.store(std::move(key), {depth, best, flag, chosen}, stats);
        if (root) *root = chosen;
        return best;
    }

public:
    Stats stats;
    Ordering ordering;

    Search(const Config& config, const Bits* history, int count)
        : cfg(config), table(cfg.capacity) {
        ordering.master = cfg.master();
        if (cfg.master()) leaves.resize(65536);
        for (int i = 0; i < count; ++i)
            if (++prior[history[i]] > 1) repeated = true;
    }

    Result run(const Position& p, int depth, int alpha, int beta, int quiet,
               double seconds, Cancel stop) {
        deadline = Clock::now() + std::chrono::duration_cast<Clock::duration>(
            std::chrono::duration<double>(seconds));
        cancelled = stop;
        if (seconds <= 0 || (stop && stop())) throw Timeout{};
        Move move;
        int score = negamax(p, depth, alpha, beta, 0, quiet, {}, &move);
        return {score, move.id()};
    }
};

}  // namespace surakarta
