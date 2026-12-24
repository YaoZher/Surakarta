#pragma once

#include "position.hpp"
#include <algorithm>
#include <memory>
#include <unordered_map>
#include <utility>

namespace surakarta {

struct Stats {
    long long nodes{}, tt_probes{}, tt_hits{}, cutoffs{}, qnodes{};
    long long tt_stores{}, tt_replacements{}, tt_rejected{}, pvs_searches{};
    long long killer_hits{}, threat_extensions{}, lmr_skips{}, lmr_researches{};
};

enum class Bound { Exact, Lower, Upper, MoveOnly };
struct Entry {
    int depth, score;
    Bound bound;
    Move best;
};

struct Key {
    Position pos;
    int ply, quiet;
    std::vector<Bits> ancestors;

    bool operator==(const Key& b) const {
        return pos.black == b.pos.black && pos.red == b.pos.red && pos.side == b.pos.side
            && ply == b.ply && quiet == b.quiet && ancestors == b.ancestors;
    }
};

struct KeyHash {
    std::size_t operator()(const Key& k) const {
        Bits h = k.pos.black * 0x9e3779b97f4a7c15ULL + k.pos.red;
        h ^= Bits(k.pos.side) << 62;
        h ^= Bits(k.ply) << 48;
        h ^= Bits(k.quiet) << 32;
        for (Bits code : k.ancestors) h = (h ^ code) * 0x9e3779b97f4a7c15ULL;
        return static_cast<std::size_t>(h ^ (h >> 32));
    }
};

// Store the full key in each slot. Bucket collisions still require an
// exact board, side, quiet count, root distance and ancestor match.
class Table {
    struct Slot {
        Key key;
        Entry entry;
        unsigned next = 0, bucket = 0;
    };
    static constexpr unsigned page_size = 512;
    static constexpr unsigned missing = ~0u;
    const unsigned limit;
    std::vector<std::unique_ptr<Slot[]>> pages;
    std::vector<unsigned> heads;
    std::vector<unsigned> fifo;
    unsigned oldest = 0;

    Slot& at(unsigned index) {
        return pages[index / page_size][index % page_size];
    }

    unsigned bucket(const Key& key) const {
        Bits hash = KeyHash{}(key);
        return static_cast<unsigned>((hash * 0x9e3779b97f4a7c15ULL) >> 32) & (heads.size() - 1);
    }

    Slot* lookup(const Key& key, unsigned head) {
        for (unsigned i = heads[head]; i != missing; i = at(i).next)
            if (at(i).key == key) return &at(i);
        return nullptr;
    }

    unsigned take_slot(Stats& stats) {
        if (fifo.size() < limit) {
            const auto i = static_cast<unsigned>(fifo.size());
            if (i % page_size == 0) pages.push_back(std::make_unique<Slot[]>(page_size));
            fifo.push_back(i);
            return i;
        }
        // Keep precisely the original replacement rule: shallowest of
        // the eight oldest entries, breaking ties in insertion order.
        unsigned pick = oldest, i = oldest;
        for (unsigned j = 1; j < std::min(8u, limit); ++j) {
            if (++i == limit) i = 0;
            if (at(fifo[i]).entry.depth < at(fifo[pick]).entry.depth) pick = i;
        }
        const unsigned index = fifo[pick];
        while (pick != oldest) {
            unsigned prev = pick ? pick - 1 : limit - 1;
            fifo[pick] = fifo[prev];
            pick = prev;
        }
        fifo[oldest] = index;
        if (++oldest == limit) oldest = 0;
        auto& victim = at(index);
        unsigned* link = &heads[victim.bucket];
        while (*link != index) link = &at(*link).next;
        *link = victim.next;
        ++stats.tt_replacements;
        return index;
    }

public:
    explicit Table(int capacity) : limit(capacity) {
        unsigned size = 1;
        while (size < limit && size < (1u << 18)) size *= 2;
        heads.assign(size, missing);
        fifo.reserve(std::min(32768u, limit));
    }

    const Entry* find(const Key& key, Stats& stats) {
        if (!limit) return nullptr;
        if (key.ply) ++stats.tt_probes;
        Slot* slot = lookup(key, bucket(key));
        return slot ? &slot->entry : nullptr;
    }

    void store(Key key, Entry entry, Stats& stats, bool existed) {
        ++stats.tt_stores;
        if (!limit) {
            ++stats.tt_rejected;
            return;
        }
        const auto head = bucket(key);
        // A miss cannot turn into a hit below this node: every descendant
        // has a different ply. An earlier hit may have been evicted.
        if (existed) {
            if (auto* slot = lookup(key, head)) {
                if (slot->entry.depth > entry.depth) {
                    ++stats.tt_rejected;
                    return;
                }
                slot->entry = entry;
                ++stats.tt_replacements;
                return;
            }
        }
        const unsigned index = take_slot(stats);
        at(index) = {std::move(key), entry, heads[head], head};
        heads[head] = index;
    }
};

}  // namespace surakarta
