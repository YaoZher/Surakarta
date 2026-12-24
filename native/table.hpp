#pragma once

#include "position.hpp"
#include <algorithm>
#include <deque>
#include <unordered_map>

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

class Table {
    using Map = std::unordered_map<Key, Entry, KeyHash>;
    Map entries;
    // Node references survive a rehash. Only erase after dropping the pointer.
    std::deque<const Map::value_type*> oldest;
    std::size_t limit;
public:
    explicit Table(int capacity) : limit(capacity) {
        entries.reserve(std::min<std::size_t>(capacity, 4096));
    }

    const Entry* find(const Key& key, Stats& stats) const {
        if (!limit) return nullptr;
        if (key.ply) ++stats.tt_probes;
        auto it = entries.find(key);
        return it == entries.end() ? nullptr : &it->second;
    }

    void store(Key key, Entry entry, Stats& stats) {
        ++stats.tt_stores;
        if (!limit) {
            ++stats.tt_rejected;
            return;
        }
        // The new node is not yet in the FIFO, so a full table still
        // chooses a victim among exactly the same eight old entries.
        auto [it, inserted] = entries.try_emplace(std::move(key), entry);
        if (!inserted) {
            if (it->second.depth > entry.depth) {
                ++stats.tt_rejected;
                return;
            }
            it->second = entry;
            ++stats.tt_replacements;
            return;
        }
        if (entries.size() > limit) {
            auto victim = std::min_element(oldest.begin(), oldest.begin() + std::min<std::size_t>(8, limit),
                [](auto a, auto b) { return a->second.depth < b->second.depth; });
            auto node = entries.find((*victim)->first);
            oldest.erase(victim);
            entries.erase(node);
            ++stats.tt_replacements;
        }
        oldest.push_back(&*it);
    }
};

}  // namespace surakarta
