"""Play a colour-paired match against the frozen tuned + dynamic engine.

python -B tools/master_match.py --reference ../control2/engine --workers 10 --output output/master.json
python -B tools/master_match.py --verify output/master.json
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from hashlib import sha256
import json
from pathlib import Path
from statistics import mean, median
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.ai_match import CURRENT, generated_openings, load_engine, play, replay_game, write_report
from tools.strength_match import Contestant, describe, summarize


def schedule(opts):
    """Balance book-eligible and later starts without consulting either book."""
    if opts.suite == "initial":
        return ((),)
    half = opts.pairs // 2
    one = min(8, max(1, half // 3))
    return (generated_openings(one, 1, opts.seed)
            + generated_openings(half - one, 2, opts.seed + 1)
            + generated_openings(opts.pairs - half, 8, opts.seed + 2))


def jobs(opts):
    return [(color, line) for line in schedule(opts) for color in ("current", "opponent")]


class Entrant(Contestant):
    def __init__(self, package, variant):
        super().__init__(package, "tuned_2026", True)
        if variant != "control":
            if not hasattr(self.searcher, "master"):
                raise ValueError("Missing enhanced search")
            self.searcher.master = variant in ("all", "search")
            self.searcher.use_book = variant in ("all", "books")
            self.searcher.use_endgames = variant in ("all", "books")

    def choose(self, options, quiet):
        move, row = super().choose(options, quiet)
        source = getattr(self.searcher.stats, "source", "search")
        if source == "search" and row["depth"] == 1 and row["score"] == self.package.search.WIN_SCORE - 1:
            source = "immediate"
        row.update(source=source, cutoffs=self.searcher.stats.cutoffs,
                   tt_hits=self.searcher.stats.tt_hits)
        if source == "search" and self.searcher.active_backend != "native":
            raise RuntimeError("A player fell back to Python")
        return move, row


def fixture(options, black, opening):
    with load_engine(CURRENT, "new") as a, load_engine(options.reference, "control") as b:
        players = {"current": Entrant(a, options.variant), "opponent": Entrant(b, "control")}
        return play(players, black, opening, options)


def analyze(games):
    report = summarize(games)
    report["groups"] = {}
    for name, early in (("early", True), ("later", False)):
        subset = [g for g in games if (len(g["opening"]) < 8) == early]
        if subset:
            s = summarize(subset)
            report["groups"][name] = {"results": s["results"], "paired": s["paired"]}
    for side in ("current", "opponent"):
        moves = [r for g in games for r in g["moves"] if r["player"] == side]
        searches = [r for r in moves if r["source"] == "search"]
        if not moves:
            continue
        report[side].update(
            sources=dict(Counter(r["source"] for r in moves)),
            total_ms=round(sum(r["elapsed_ms"] for r in moves), 3),
            lmr_reductions=sum(r["lmr_reductions"] for r in moves),
            full_research=sum(r["lmr_researches"] for r in moves),
            book_games=sum(any(r["source"] == "book" and r["player"] == side
                               for r in g["moves"]) for g in games),
            endgame_games=sum(any(r["source"] == "endgame" and r["player"] == side
                                  for r in g["moves"]) for g in games))
        if searches:
            report[side].update(
                search_mean_ms=round(mean(r["elapsed_ms"] for r in searches), 3),
                search_median_ms=median(r["elapsed_ms"] for r in searches),
                search_depth=round(mean(r["depth"] for r in searches), 4),
                search_nodes=round(mean(r["nodes"] + r["qnodes"] for r in searches), 1))
    return report


def verify(doc):
    opts = argparse.Namespace(**doc["config"])
    games = doc["games"]
    plan = jobs(opts)
    if len(games) != len(plan) or doc["indices"] != list(range(len(plan))):
        raise ValueError("Incomplete schedule")
    for game, (black, opening) in zip(games, plan):
        replay_game(game, black, opening, opts)
        for r in game["moves"]:
            if r["source"] not in ("book", "endgame", "immediate", "search"):
                raise ValueError("Unknown move source")
            if r["source"] in ("book", "endgame") and (
                    r["player"] != "current" or r["depth"] or r["nodes"] or opts.variant == "search"):
                raise ValueError("Invalid database hit")
            if not 0 < r["effective_ms"] <= opts.time_ms or r["elapsed_ms"] < 0:
                raise ValueError("Invalid time control")
    if doc["summary"] != analyze(games):
        raise ValueError("Invalid summary")
    return doc["summary"]


def engines(opts):
    new = describe(CURRENT, "tuned_2026", True)
    ref = describe(opts.reference, "tuned_2026", True)
    if new["weights"] != ref["weights"]:
        raise ValueError("The two engines must use identical fitted weights")
    new.update(master=opts.variant != "books", databases=opts.variant != "search")
    if new["databases"]:
        files = [p for p in (CURRENT / "data").glob("*") if p.is_file()]
        if len(files) < 2:
            raise ValueError("Build the opening and endgame databases before playing")
        new["data"] = {p.name: sha256(p.read_bytes()).hexdigest() for p in files}
    ref.update(master=False, databases=False)
    return {"current": new, "opponent": ref}


def run(opts):
    # Standard uses the unmodified depth policy of the previous release.
    # Saturate raises both ceilings so the same short clock limits each search.
    opts.depth = 20 if opts.saturate else 7
    opts.endgame_bonus = True
    plan = jobs(opts)
    config = {k: v for k, v in vars(opts).items() if k not in ("output", "reference", "verify")}
    config.update(engines=engines(opts), total_ms=900000,
                  code={p.name: sha256(p.read_bytes()).hexdigest()
                        for p in (Path(__file__), Path(sys.modules[play.__module__].__file__),
                                  Path(sys.modules[Contestant.__module__].__file__))})
    finished = {}
    with ProcessPoolExecutor(max_workers=opts.workers) as pool:
        pending = {pool.submit(fixture, opts, color, line): i
                   for i, (color, line) in enumerate(plan)}
        for future in as_completed(pending):
            i = pending[future]
            g = finished[i] = future.result()
            print(f'{len(finished)}/{len(plan)} #{i+1} {g["result"]} {len(g["moves"])}', flush=True)
            if len(finished) % 4 == 0 or len(finished) == len(plan):
                doc = {"config": config, "indices": sorted(finished),
                       "games": [finished[j] for j in sorted(finished)]}
                write_report(opts.output, json.dumps(doc, separators=(",", ":")) + "\n")
    if config["engines"] != engines(opts):
        raise RuntimeError("Engine or databases changed during match")
    doc["summary"] = analyze(doc["games"])
    verify(doc)
    write_report(opts.output, json.dumps(doc, separators=(",", ":")) + "\n")
    return doc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", type=Path)
    parser.add_argument("--reference", type=Path, default=CURRENT)
    parser.add_argument("--variant", choices=("all", "search", "books"), default="all")
    parser.add_argument("--suite", choices=("mixed", "initial"), default="mixed")
    parser.add_argument("--pairs", type=int, default=48)
    parser.add_argument("--seed", type=int, default=732611)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--time-ms", type=int, default=5000)
    parser.add_argument("--max-plies", type=int, default=240)
    parser.add_argument("--saturate", action="store_true")
    parser.add_argument("--output", type=Path)
    opts = parser.parse_args()
    if opts.verify:
        summary = verify(json.loads(opts.verify.read_text(encoding="utf-8")))
    else:
        if opts.suite == "initial":
            opts.pairs = 1
        elif not 4 <= opts.pairs <= 128:
            parser.error("mixed schedule needs 4 to 128 pairs")
        if not opts.output or opts.output.exists():
            parser.error("provide a new --output path")
        if not 1 <= opts.workers <= 32 or min(opts.time_ms, opts.max_plies) < 1:
            parser.error("invalid worker count, time or move limit")
        summary = run(opts)["summary"]
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
