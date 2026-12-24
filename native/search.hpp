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

// Local to a single root window. Only publish a challenger after its
// complete PV search returns inside the window, never after a null-window
// probe, a fail-high or an interruption in a subtree.
struct RootProgress {
    int first = -1, first_upper = 0, candidate = -1, value = 0;
    void observe(int searched, int id, int score, int alpha, int beta) {
        if (!searched) {
            first = id;
            first_upper = std::max(score, alpha);
        } else if (score > alpha && score < beta) {
            candidate = id;
            value = score;
        }
    }
};

// One independent session per Searcher. Python owns iterative deepening,
// aspiration retries, the deadline and the last fully completed result.
class Search {
    using Clock = std::chrono::steady_clock;
    Config cfg;
    Table table;
    std::unordered_map<Bits, int> prior;
    std::array<Bits, 64> prior_mask{};
    bool repeated = false;
    Clock::time_point deadline;
    Cancel cancelled = nullptr;

    // Only cache the static term. Repetition, terminal and escape checks
    // remain path-sensitive and must run before this lookup.
    // sa_root accepts at most 1,000,000 quiet plies. Keep the extra hint
    // alongside that counter without growing the 65,536-entry cache.
    struct Leaf {
        Bits own, enemy;
        int score;
        unsigned quiet : 31;
        unsigned can_capture : 1;
    };
    std::vector<Leaf> leaves;
    // 24 regular plies + 32 capture plies + one draw-boundary extension.
    // The root occupies slot zero. Returning to a parent only changes ply.
    std::vector<Accumulator> layers;
    // Independent storage at each ply keeps parent iterators valid during
    // recursion. A retry clears its own slots before the first use.
    std::array<std::vector<Move>, 58> moves;
    std::array<Path, 25> paths;

    void advance(int ply, Move move) {
        if (cfg.use_nnue()) cfg.nnue.advance(layers[ply], move, layers[ply + 1]);
    }

    int evaluate(const Position& p, int quiet, int ply, bool& can_capture) {
        const Accumulator* layer = cfg.use_nnue() ? &layers[ply] : nullptr;
        if (!cfg.master()) return cfg.score(p, quiet, layer, can_capture);
        const Bits own = p.own(), enemy = p.enemy();
        const Bits key = own * 0x9e3779b97f4a7c15ULL ^ enemy * 0xbf58476d1ce4e5b9ULL;
        Leaf& entry = leaves[key >> 48];
        const auto count = static_cast<unsigned>(quiet);
        if (entry.own != own || entry.enemy != enemy || entry.quiet != count) {
            int score = cfg.score(p, quiet, layer, can_capture);
            entry = {own, enemy, score, count, can_capture};
        }
        can_capture = entry.can_capture;
        return entry.score;
    }

    void check() const {
        const auto n = stats.nodes + stats.qnodes;
        if ((n & 63) == 0 && (Clock::now() >= deadline ||
                ((n & 255) == 0 && cancelled && cancelled()))) throw Timeout{};
    }

    int previous(Bits code, const Path& path) const {
        // Most nodes never occurred in the played game. A missing bit
        // excludes a match. Every positive still requires an exact lookup.
        int n = 0;
        if (prior_mask[(code >> 6) & 63] & (Bits{1} << (code & 63))) {
            auto it = prior.find(code);
            if (it != prior.end()) n = it->second;
        }
        for (auto ancestor : path) n += code == ancestor;
        return n;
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
                if (move.capture) advance(ply, move);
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
        bool can_capture;
        const int stand = evaluate(p, quiet, ply, can_capture);
        if (stand >= beta) return beta;
        alpha = std::max(alpha, stand);
        // NNUE features already counted all captures. An empty set cannot
        // change the window and need not be regenerated by a second scan.
        if (!can_capture || qdepth >= cfg.max_qdepth) return alpha;
        auto& captures = moves[ply];
        p.generate(false, captures);
        ordering.order(p, captures, {}, ply, true);
        for (Move move : captures) {
            advance(ply, move);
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
                   bool unique, int visits, int ply) {
        if (repeated || visits > 1 || !unique
                || (cfg.quiet_limit > 0 && quiet + depth >= cfg.quiet_limit)) return false;
        // With no repeated ancestor, a third occurrence needs two cycles
        // (at least eight quiet plies). Protect the final draw-boundary ply too.
        if (cfg.master() && ((depth > 4 && quiet + depth >= 8)
                || (cfg.quiet_limit > 0 && quiet + depth + 1 >= cfg.quiet_limit))) return false;
        int a = popcount(p.black), b = popcount(p.red);
        bool unused;
        return std::min(a, b) > 2 && a + b > 6 && !p.flipped().has_captures()
            && evaluate(p, quiet, ply, unused) + (cfg.master() ? 0 : 100) <= alpha;
    }

    int negamax(const Position& p, int depth, int alpha, int beta, int ply, int quiet,
                const Path& path, Bits code, bool unique, Move* root = nullptr) {
        check();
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
        if (ply < 3 || depth > 3 || visits > 1 || !unique) key.ancestors = path;
        const int original = alpha;
        const bool master = cfg.master();
        bool reduce = (cfg.use_lmr() || master) && ply >= 2 && depth >= 3 && depth <= (master ? 6 : 4)
            && beta == alpha + 1 && std::abs(alpha) < win / 2;
        Move hint;
        const auto* entry = table.find(key, stats);
        if (entry) {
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
        Path& extended = paths[ply];
        extended.assign(path.begin(), path.end());
        extended.push_back(code);
        // A quiet extension is unique only if the prefix was unique and
        // this position has never occurred in either history. Captures
        // discard the entire prefix, just as they do for draw checks.
        const bool extended_unique = unique && visits == 1 && (!root || !prior.count(code));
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
                if (!picker) {
                    p.generate(true, moves[ply]);
                    picker.emplace(ordering, p, moves[ply], hint, ply, false, depth);
                }
                if (!picker->next(move)) break;
                if (first_hint && move == hint) continue;
            }
            Position child = p.play(move);
            const Bits child_code = cfg.child_hash(code, p.side, move);
            advance(ply, move);
            const int next = move.capture ? 0 : quiet + 1;
            const Path& ancestors = move.capture ? empty : extended;
            const bool child_unique = move.capture || extended_unique;
            auto search_child = [&](int child_depth, int low, int high) {
                return -negamax(child, child_depth, low, high, ply + 1, next,
                                ancestors, child_code, child_unique);
            };
            int score;
            if (!searched) {
                score = search_child(depth - 1, -beta, -alpha);
            } else {
                ++stats.pvs_searches;
                if (reduce && searched == 3)
                    reduce = allow_lmr(p, depth, alpha, quiet, unique, visits, ply);
                if (reduce && searched >= 3 && !move.capture && move != hint
                        && (master ? ordering.merit(p, move) <= 0 : !ordering.history[move.id()])
                        && move != ordering.killers[ply][0]
                        && move != ordering.killers[ply][1] && !child.has_captures()
                        && !child.flipped().has_captures()) {
                    int probe = search_child(depth - 2, -alpha - 1, -alpha);
                    if (probe <= alpha) {
                        ++stats.lmr_skips;
                        best = alpha;
                        ++searched;
                        continue;
                    }
                    ++stats.lmr_researches;
                }
                score = search_child(depth - 1, -alpha - 1, -alpha);
                if (alpha < score && score < beta)
                    score = search_child(depth - 1, -beta, -score);
            }
            if (root) partial.observe(searched, move.id(), score, alpha, beta);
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
        table.store(std::move(key), {depth, best, flag, chosen}, stats, entry != nullptr);
        if (root) *root = chosen;
        return best;
    }

public:
    RootProgress partial;
    Stats stats;
    Ordering ordering;

    Search(const Config& config, const Bits* history, int count)
        : cfg(config), table(cfg.capacity) {
        ordering.master = cfg.master();
        // Bit 16 turns off only the policy for same-binary search comparisons.
        ordering.policy_enabled = cfg.master() && cfg.use_nnue() && !(cfg.search_flags & 16);
        if (cfg.master()) leaves.resize(65536);
        if (cfg.use_nnue()) {
            cfg.nnue.fold_piece_features();
            layers.resize(58);
        }
        for (int i = 0; i < count; ++i) {
            const auto code = history[i];
            prior_mask[(code >> 6) & 63] |= Bits{1} << (code & 63);
            if (++prior[code] > 1) repeated = true;
        }
    }

    Result run(const Position& p, int depth, int alpha, int beta, int quiet,
               double seconds, Cancel stop) {
        partial = {};
        deadline = Clock::now() + std::chrono::duration_cast<Clock::duration>(
            std::chrono::duration<double>(seconds));
        cancelled = stop;
        if (seconds <= 0 || (stop && stop())) throw Timeout{};
        if (cfg.use_nnue()) cfg.nnue.refresh(p, layers[0]);
        Move move;
        int score = negamax(p, depth, alpha, beta, 0, quiet, {}, cfg.hash(p), true, &move);
        return {score, move.id()};
    }
};

}  // namespace surakarta
