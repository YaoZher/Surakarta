"""Paired ablation of adaptive depth and fitted weights against a fixed reference.

Example: python -B tools/strength_match.py --mode both --workers 4 --output output/match.json
Optional --reference points at the frozen engine/ directory, not at its parent.
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from statistics import mean, median
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.ai_match import (CURRENT, Player, describe_engine, generated_openings,
                            load_engine, notation, play, replay_game, write_report)
from tools.match_stats import summarize_pairs

MODES = ("dynamic", "tuned", "both")


class Contestant(Player):
    def __init__(self, package, profile, dynamic):
        super().__init__(package, profile, native=True)
        if dynamic:
            if not hasattr(self.searcher, "dynamic_depth"):
                raise ValueError("engine lacks dynamic depth")
            self.searcher.dynamic_depth = True
        self.clock = package.TotalClock(initial_ms=900000)

    def choose(self, options, quiet):
        side = self.board.side_to_move
        limits = argparse.Namespace(**vars(options))
        limits.time_ms = self.clock.budget_for_position(self.board, options.time_ms)
        if limits.time_ms <= 0 or not self.clock.start_turn(side):
            raise RuntimeError("match clock exhausted")
        move, metrics = super().choose(limits, quiet)
        self.clock.stop_turn(side)
        if self.clock.is_expired(side):
            raise RuntimeError("total clock overrun")
        stats = self.searcher.stats
        metrics["base_depth"] = metrics["target_depth"]
        metrics["target_depth"] = getattr(stats, "dynamic_target", 0) or metrics["target_depth"]
        if getattr(stats, "base_move", None) is not None:
            metrics["base_move"] = notation(stats.base_move)
            metrics["extension_reason"] = stats.extension_reason
            metrics["stopped"] = stats.dynamic_stop
        return move, metrics


def fixture(job):
    options, black, opening = job
    with load_engine(CURRENT, "candidate") as a, load_engine(options.reference, "reference") as b:
        players = {"current": Contestant(a, options.profile, options.mode != "tuned"),
                   "opponent": Contestant(b, "paper_2022", False)}
        return play(players, black, opening, options)


def summarize(games):
    pair = summarize_pairs(games)
    points = {"win": 1, "draw": .5, "loss": 0}
    values = [(points[a["result"]] + points[b["result"]]) / 2
              for a, b in zip(games[::2], games[1::2])
              if "unresolved" not in (a["result"], b["result"])]
    # Resample whole openings, not individual colour assignments.
    if len(values) >= 2:
        rng = Random(3417)
        boot = sorted(sum(rng.choices(values, k=len(values))) / len(values) for _ in range(10000))
        pair["bootstrap_95"] = [boot[249], boot[9749]]
    result = {"paired": pair, "results": dict(Counter(g["result"] for g in games))}
    for role in ("current", "opponent"):
        rows = [m for g in games for m in g["moves"] if m["player"] == role]
        times = sorted(r["elapsed_ms"] for r in rows)
        if not times:
            result[role] = {"moves": 0}
            continue
        result[role] = {
            "moves": len(rows), "mean_ms": round(mean(times), 3), "median_ms": median(times),
            "p95_ms": times[(95*len(times)-1)//100], "max_ms": max(times),
            "mean_depth": round(mean(m["depth"] for m in rows), 3),
            "extensions": sum(m["target_depth"] > m["base_depth"] for m in rows),
            "completed_extra": sum(m["depth"] > m["base_depth"] for m in rows),
            "changed": sum(m.get("base_move", m["move"]) != m["move"] for m in rows),
            "stops": dict(Counter(m.get("stopped", "") for m in rows)),
            "additional_plies": dict(Counter(str(max(0, m["depth"] - m["base_depth"])) for m in rows)),
            "timeouts": sum(m["timed_out"] for m in rows),
            "base_misses": sum(m["timed_out"] and m["depth"] < m["base_depth"] for m in rows),
        }
    return result


def describe(folder, profile, dynamic):
    info = describe_engine(folder, "version", {"profile": profile, "native": True, "lmr": False})
    with load_engine(folder, "values") as package:
        info["weights"] = asdict(package.eval_config.get_eval_weights(profile))
    return {**info, "dynamic": dynamic}


def verify(doc):
    config = doc["config"]
    opts = argparse.Namespace(**config)
    openings = generated_openings(opts.pairs, 8, opts.seed)
    jobs = [(black, line) for line in openings for black in ("current", "opponent")]
    games = doc["games"]
    if len(games) != len(jobs) or doc["indices"] != list(range(len(jobs))):
        raise ValueError("incomplete schedule")
    for g, (black, line) in zip(games, jobs):
        replay_game(g, black, line, opts)
    if doc["summary"] != summarize(games):
        raise ValueError("wrong summary")
    return doc["summary"]


def run(opts):
    opts.profile = "paper_2022" if opts.mode == "dynamic" else "tuned_2026"
    opts.endgame_bonus = True
    opts.depth = 7
    openings = generated_openings(opts.pairs, 8, opts.seed)
    jobs = [(opts, color, line) for line in openings for color in ("current", "opponent")]
    def engines():
        return {"current": describe(CURRENT, opts.profile, opts.mode != "tuned"),
                "opponent": describe(opts.reference, "paper_2022", False)}
    config = {k: v for k, v in vars(opts).items() if k not in ("output", "reference", "verify")}
    config.update(engines=engines(), total_ms=900000, opening_plies=8,
                  driver_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
                  referee_sha256=sha256(Path(sys.modules[play.__module__].__file__).read_bytes()).hexdigest())
    finished = {}
    with ProcessPoolExecutor(max_workers=opts.workers) as pool:
        pending = {pool.submit(fixture, job): i for i, job in enumerate(jobs)}
        for future in as_completed(pending):
            idx = pending[future]
            game = finished[idx] = future.result()
            print(f'{len(finished)}/{len(jobs)} #{idx+1} {game["result"]} {len(game["moves"])}', flush=True)
            if len(finished) % 4 == 0 or len(finished) == len(jobs):
                doc = {"config": config, "indices": sorted(finished),
                       "games": [finished[j] for j in sorted(finished)]}
                write_report(opts.output, json.dumps(doc, separators=(",", ":")) + "\n")
    if config["engines"] != engines():
        raise RuntimeError("engine changed during the run")
    doc["summary"] = summarize(doc["games"])
    verify(doc)
    write_report(opts.output, json.dumps(doc, separators=(",", ":")) + "\n")
    return doc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--mode", choices=MODES)
    mode.add_argument("--verify", type=Path)
    parser.add_argument("--reference", type=Path, default=CURRENT)
    parser.add_argument("--pairs", type=int, default=16)
    parser.add_argument("--seed", type=int, default=831740)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--time-ms", type=int, default=5000)
    parser.add_argument("--max-plies", type=int, default=240)
    parser.add_argument("--output", type=Path)
    opts = parser.parse_args()
    if opts.verify:
        summary = verify(json.loads(opts.verify.read_text(encoding="utf-8")))
    else:
        if not opts.output or opts.output.exists():
            parser.error("provide a new --output path")
        if not 1 <= opts.workers <= 32 or min(opts.time_ms, opts.max_plies) < 1:
            parser.error("invalid worker count, time or ply limit")
        summary = run(opts)["summary"]
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
