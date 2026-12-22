"""Compare two trusted local search engines on identical fixed positions."""
from __future__ import annotations

import argparse
import gc
from pathlib import Path
from statistics import median
import sys
from time import perf_counter

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.ai_match import CURRENT, Player, load_engine, notation


# Rows, side to move, own move count. The last position exercises a small
# endgame at the same depth as the rest; automatic extra plies are disabled.
POSITIONS = {
    "opening": ("BBBBBB BBBBBB ...... ...... RRRRRR RRRRRR", "BLACK", 1),
    "middle": ("BBB..B .BBB.. .BB... R...R. RRR..R .R.RRR", "RED", 13),
    "ply10": ("BBB.BB B.BB.B B.RB.B ...... .RRR.R RRRRRR", "BLACK", 6),
    "ply21": ("BBB.BB B....B BBB... ...R.R .R...R RRRRR.", "RED", 11),
    "ply33": ("B.B..B ...... ...... .....R .R.... R.RB..", "RED", 17),
    "endgame": ("..B... ...... ...RB. .R..B. R..... ......", "BLACK", 20),
}


def sample(path, position, depth, time_ms, *, lmr=False, native=False):
    # A fresh package resets rule caches as well as the player's search tables.
    # Import and cleanup happen outside the timed interval.
    gc.collect()
    with load_engine(path, "sample") as engine:
        rows, side, turn = position
        board = engine.BoardState.from_rows(rows.split(), getattr(engine.Color, side))
        ai = Player(engine, "paper_2022", lmr=lmr, native=native).searcher
        limits = engine.search.SearchLimits(max_depth=depth, time_ms=time_ms,
                                            move_count=turn, endgame_bonus=False)
        start = perf_counter()
        result = ai.search(board, limits)
        elapsed = 1000 * (perf_counter() - start)
        if result.move not in board.legal_moves():
            raise ValueError(f"Illegal move returned by {path}")
        return elapsed, result.depth, result.nodes, notation(result.move), result.score


def benchmark(baseline, depth, time_ms, repeats, timed=False, allow_node_changes=False,
              lmr=False, native=False):
    totals = [0.0, 0.0]
    print("position   baseline/current   ms     depth     nodes")
    for name, position in POSITIONS.items():
        samples = [[], []]
        for iteration in range(repeats):
            for index in ((0, 1) if iteration % 2 == 0 else (1, 0)):
                path = (baseline, CURRENT)[index]
                row = sample(path, position, depth, time_ms, lmr=lmr and index == 1,
                             native=native and index == 1)
                if not timed and row[1] != depth:
                    raise ValueError(f"{name} did not finish depth {depth}, try a larger --time-ms")
                samples[index].append(row)
        if not timed:
            reference = samples[0][0]
            for group in samples:
                for row in group:
                    if row[3:] != reference[3:]:
                        raise ValueError(f"{name} differs in move or score: {samples}")
                    if not allow_node_changes and row[2] != reference[2]:
                        raise ValueError(f"{name} differs in node count: {samples}")
        a, b = [[median(row[i] for row in group) for i in range(3)] for group in samples]
        totals[0] += a[0]
        totals[1] += b[0]
        print(f"{name:10} {a[0]:8.1f}/{b[0]:7.1f}   {a[1]:g}/{b[1]:g}   {a[2]:7g}/{b[2]:g}")
    if not timed:
        print(f"Sum of median times {totals[0]:.1f}/{totals[1]:.1f} ms, {totals[0]/totals[1]:.2f}x")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path, help="trusted local engine directory")
    parser.add_argument("--depth", type=int, default=4)
    parser.add_argument("--time-ms", type=int, default=30_000)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--timed", action="store_true", help="compare depths under a time budget")
    parser.add_argument("--lmr", action="store_true", help="enable LMR for the current engine only")
    parser.add_argument("--native", action="store_true", help="require C++ for the current engine only")
    parser.add_argument("--allow-node-changes", action="store_true",
                        help="allow different node counts while checking depth, move and score")
    args = parser.parse_args()
    if min(args.depth, args.time_ms, args.repeats) < 1:
        parser.error("depth, time-ms and repeats must be positive")
    try:
        benchmark(args.baseline, args.depth, args.time_ms, args.repeats,
                  args.timed, args.allow_node_changes, args.lmr, args.native)
    except (OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
