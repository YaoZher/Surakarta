"""Compare native search on identical positions with databases and adaptive depth off."""
from __future__ import annotations
import argparse
from collections import Counter
from pathlib import Path
from statistics import median
import json
import sys
from time import perf_counter

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.ai_match import CURRENT, generated_openings, load_engine, notation, write_report
from tools.build_master_book import replay
from tools.strength_match import describe


def trial(package, line, enhanced, depth):
    board, history, quiet = replay(package, line)
    ai = package.search.Searcher(backend="native", paper_opening_ordering=True,
                                 defensive_extension_limit=0, reply_capture_penalty_scale=1.0,
                                 eval_weights=package.eval_config.get_eval_weights("tuned_2026"))
    if enhanced:
        ai.master = True
    limits = package.search.SearchLimits(max_depth=depth, endgame_bonus=False, time_ms=60000,
                                         full_history=history, no_capture_plies=quiet,
                                         move_count=board.ply // 2 + 1)
    start = perf_counter()
    result = ai.search(board, limits)
    ms = round((perf_counter() - start) * 1000, 3)
    if (result.timed_out or ai.active_backend != "native" or result.depth != depth
            or result.move not in board.legal_moves()):
        raise RuntimeError("Benchmark needs legal, fully completed native searches")
    return {"move": notation(result.move), "score": result.score, "ms": ms, "nodes": result.nodes,
            "qnodes": ai.stats.qnodes, "reductions": ai.stats.lmr_reductions,
            "research": ai.stats.lmr_researches}


def summary(rows):
    values = {}
    for role in ("new", "old"):
        s = Counter()
        for r in rows:
            for k in ("nodes", "qnodes", "reductions", "research"):
                s[k] += r[role][k]
        values[role] = dict(s, ms=round(sum(r[role]["ms"] for r in rows), 3))
    return {**values, "positions": len(rows),
            "same_score": sum(r["new"]["score"] == r["old"]["score"] for r in rows),
            "same_move": sum(r["new"]["move"] == r["old"]["move"] for r in rows),
            "median_time_ratio": median(r["new"]["ms"] / r["old"]["ms"] for r in rows)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, default=CURRENT)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--seed", type=int, default=67549)
    parser.add_argument("--depth", type=int, default=7, choices=range(2, 11))
    parser.add_argument("--count", type=int, default=48, help="positions per phase")
    opts = parser.parse_args()
    if opts.output.exists():
        parser.error("Provide a new output path")
    config = {k: getattr(opts, k) for k in ("seed", "depth", "count")}
    config["new"] = describe(CURRENT, "tuned_2026", False)
    config["new"]["master"] = True
    config["old"] = describe(opts.reference, "tuned_2026", False)
    if config["new"]["weights"] != config["old"]["weights"]:
        raise ValueError("Mismatched weights")
    rows = []
    with load_engine(CURRENT, "new") as a, load_engine(opts.reference, "control") as b:
        a.native.library()
        b.native.library()
        for offset, plies in enumerate((8, 18)):
            for line in generated_openings(opts.count, plies, opts.seed + offset):
                row = {"line": line}
                turns = [("new", a), ("old", b)]
                if len(rows) % 2:
                    turns.reverse()
                for key, engine in turns:
                    row[key] = trial(engine, line, key == "new", opts.depth)
                rows.append(row)
    doc = dict(config=config, rows=rows, summary=summary(rows))
    write_report(opts.output, json.dumps(doc, indent=2) + "\n")
    print(json.dumps(doc["summary"], indent=2))


if __name__ == "__main__":
    main()
