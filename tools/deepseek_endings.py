"""Compare WDL preservation on a balanced test of fresh 2 vs 2 positions."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from getpass import getpass
import json
import os
from pathlib import Path
import random
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.deepseek import DeepSeekError, DeepSeekPlayer, PRICES
from tools.ai_match import write_report
from tools.endgame_audit import board, move_values, notation, search, solve, WDL


def cases():
    two, _ = solve(2, {})
    three, _ = solve(3, two)
    four, _ = solve(4, three)
    rng = random.Random(20261228)
    for value in (1, 0):
        pool = [k for k, v in four.items() if v == value and k[0].bit_count() == 2]
        rng.shuffle(pool)
        found = 0
        for key in pool:
            position = board(key)
            grades = move_values(position, four, three)
            if min(grades.values()) == value or any(position.apply(m).winner() for m in grades):
                continue
            assert max(grades.values()) == value
            yield position, grades
            found += 1
            if found == 8:
                break


def grade(item, *, player, native):
    position, grades = item
    best = max(grades.values())
    local = search(position, 9, "native" if native else "python")
    row = {"board": position.to_rows(), "best": WDL[best],
           "outcomes": {notation(m): WDL[v] for m, v in grades.items()},
           "local": notation(local.move), "local_ms": round(local.elapsed_ms, 2)}
    if player is not None:
        try:
            move, usage = player.decide(position)
            row.update(remote=notation(move), usage=usage)
        except DeepSeekError as err:
            row["error"] = err.code
    return row


def run(suite, player, native, workers):
    with ThreadPoolExecutor(max_workers=workers) as pool:
        rows = list(pool.map(partial(grade, player=player, native=native), suite))
    report = {"positions": rows, "seed": 20261228, "local_depth": 9,
              "model": player.model if player else None, "thinking": bool(player),
              "usage": player.usage() if player else {}}
    for role in ("local", "remote"):
        tried = [r for r in rows if role in r]
        report[role] = {"valid": len(tried),
                        "preserved": sum(r["outcomes"][r[role]] == r["best"] for r in tried)}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", choices=tuple(PRICES), help="paid reasoning API, disabled by default")
    parser.add_argument("--budget-cny", default="2")
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=1)
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    opts = parser.parse_args()
    if opts.output.exists():
        parser.error("pick a new --output path")
    player = None
    if opts.live:
        key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        if not key and sys.stdin.isatty():
            key = getpass("DeepSeek API key: ").strip()
        player = DeepSeekPlayer(key, model=opts.live, budget_cny=opts.budget_cny,
                                thinking=True, timeout=120)
    report = run(list(cases()), player, opts.native, opts.workers)
    write_report(opts.output, json.dumps(report, indent=2) + "\n")
    print(report["local"], report["remote"], report["usage"])


if __name__ == "__main__":
    main()
