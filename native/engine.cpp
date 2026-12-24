// Small C interface used by engine/native.py. Python retains all input
// buffers for the duration of each call. No exceptions cross the ABI.
#include "search.hpp"

#ifdef _WIN32
#define API extern "C" __declspec(dllexport)
#else
#define API extern "C" __attribute__((visibility("default")))
#endif

using namespace surakarta;

#define STRING_VALUE(x) #x
#define STRINGIFY(x) STRING_VALUE(x)
API const char* sa_source_id() { return STRINGIFY(SA_SOURCE_ID); }

static bool valid(Position p) {
    return (p.side == 1 || p.side == 2) && !(p.black & p.red)
        && !((p.black | p.red) >> 36);
}

API int sa_version(int config_size, int stats_size) {
    return config_size == sizeof(Config) && stats_size == sizeof(Stats) ? 5 : 0;
}

// The probe is also used by the differential tests to check both colors,
// all capture paths, evaluation profiles and the exact persisted hash.
API int sa_probe(const Config* cfg, Bits black, Bits red, int side, int quiet,
                 int* moves, int capacity, int* score, Bits* hash) try {
    Position p{black, red, side};
    if (!cfg || !valid(p) || !moves || !score || !hash || capacity < 0) return -1;
    auto legal = p.moves();
    if (legal.size() > static_cast<std::size_t>(capacity)) return -1;
    *score = cfg->score(p, quiet);
    *hash = cfg->hash(p);
    std::transform(legal.begin(), legal.end(), moves, [](Move m) { return m.id(); });
    return static_cast<int>(legal.size());
} catch (...) { return -1; }

API Search* sa_create(const Config* cfg, const Bits* prior, int size) try {
    if (!cfg || size < 0 || (size && !prior) || cfg->capacity < 0
            || cfg->max_qdepth < 0 || cfg->max_qdepth > 32
            || !(cfg->scale >= 0 && cfg->scale <= 2)) return nullptr;
    return new Search(*cfg, prior, size);
} catch (...) { return nullptr; }

API void sa_destroy(Search* search) { delete search; }

API int sa_begin(Search* search, const int* history, const int* opening,
                 const int* recent, int count, double scale) try {
    if (!search || !history || !opening || count < 0 || (count && !recent)
            || !(scale >= 0 && scale <= 2)) return -1;
    search->stats = {};
    auto& order = search->ordering;
    order.counters = {};
    order.killer_hits = 0;
    order.killers = {};
    order.scale = scale;
    order.recent.clear();
    std::copy_n(history, order.history.size(), order.history.begin());
    std::copy_n(opening, order.opening.size(), order.opening.begin());
    for (int i = 0; i < count; ++i) {
        const int m = recent[i];
        if (m < 0 || m >= 2592) return -1;
        order.recent.push_back({m / 72, m / 2 % 36, (m & 1) != 0});
    }
    return 0;
} catch (...) { return -1; }

API int sa_root(Search* search, Bits black, Bits red, int side, int depth,
                int alpha, int beta, int quiet, double seconds, Cancel stop, Result* result) try {
    Position p{black, red, side};
    if (!search || !valid(p) || !result || depth < 1 || depth > 24
            || quiet < 0 || quiet > 1'000'000 || !(seconds <= 86400)) return -1;
    *result = search->run(p, depth, alpha, beta, quiet, seconds, stop);
    return 0;
} catch (const Timeout&) { return 1; }
catch (...) { return -1; }

API void sa_finish(Search* search, Stats* stats, int* history, int* killers) {
    const auto& order = search->ordering;
    *stats = search->stats;
    stats->killer_hits = order.killer_hits;
    std::copy(order.history.begin(), order.history.end(), history);
    for (const auto& pair : order.killers)
        for (Move move : pair) *killers++ = move.id();
}

API int sa_root_progress(const Search* search, int* out, int size) {
    if (!search || !out || size < 4) return -1;
    const auto& p = search->partial;
    out[0] = p.first;
    out[1] = p.first_upper;
    out[2] = p.candidate;
    out[3] = p.value;
    return 4;
}

// Optional diagnostics, independent of the version-5 configuration and stats.
// Counts span all iterations since the last sa_begin, including a timed-out one.
API int sa_search_counters(Search* search, long long* out, int capacity) {
    if (!search || !out || capacity < 8) return -1;
    const auto& c = search->ordering.counters;
    const long long data[] = {c.policy_nodes, c.policy_moves, c.policy_reorders, c.policy_root_nodes,
                              c.hint_hits, c.hint_cutoffs, c.extra_lmr, c.extra_researches};
    std::copy_n(data, 8, out);
    return 8;
}
