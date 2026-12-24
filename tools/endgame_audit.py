"""Audit small endings against exact win/draw/loss at a fresh root.

Run python -B tools/endgame_audit.py [--four] [--native] from the project root.
The default uses only Python and the repository engine. Nothing is written.
Every placement has at least one man per side. Black denotes the side to move.
Placements need not be reachable from the usual start. These are diagnostic
counts, not estimates of how frequently errors occur in real games.
"""
from __future__ import annotations

import argparse
from collections import Counter
from functools import lru_cache
from itertools import combinations
from pathlib import Path
import random
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import BoardState, Color
from engine.eval_config import get_eval_weights
from engine.evaluate import evaluate
from engine.search import Searcher, SearchLimits

WEIGHTS = get_eval_weights("paper_2022")
WDL = {-1: "loss", 0: "draw", 1: "win"}


def coordinate(i, symmetry):
    row, col = divmod(i, 6)
    if symmetry >= 4:
        col = 5 - col
    for _ in range(symmetry % 4):
        row, col = col, 5 - row
    return 1 << (row * 6 + col)


TRANSFORMS = [[coordinate(i, g) for i in range(36)] for g in range(8)]


@lru_cache(maxsize=None)
def images(bits):
    squares = [i for i in range(36) if (bits >> i) & 1]
    return tuple(sum(t[i] for i in squares) for t in TRANSFORMS)


def canonical(own, other):
    return min(zip(images(own), images(other)))


def placements(n):
    # Rotations and reflections preserve the tracks and movement rules.
    counts = Counter()
    for size in range(1, n):
        for own in combinations(range(36), size):
            black = sum(1 << i for i in own)
            remaining = [i for i in range(36) if i not in own]
            for other in combinations(remaining, n - size):
                counts[canonical(black, sum(1 << i for i in other))] += 1
    return counts


def board(key):
    own, other = key
    cells = "".join("B" if own >> i & 1 else "R" if other >> i & 1 else "."
                    for i in range(36))
    return BoardState.from_rows([cells[i:i + 6] for i in range(0, 36, 6)], Color.BLACK)


def child_key(position, move):
    child = position.apply(move)
    return canonical(child.red_bits, child.black_bits)


def solve(n, smaller):
    """After each capture the no-capture clock resets and old positions vanish.

    At 80 quiet plies all playable positions are drawn. Work backwards from
    that boundary, always adjudicating lack of legal moves first. A determined
    win/loss has a strategy of strictly decreasing discovery round until a
    capture or game end. It cannot require repeating a position. In unresolved
    draws either player can avoid a loss, and threefold repetition also draws.
    Only roots with empty history and a fresh no-capture clock are audited.
    """
    counts = placements(n)
    keys = list(counts)
    indices = {key: i for i, key in enumerate(keys)}
    quiet, captures, values = [], [], []
    for key in keys:
        position = board(key)
        moves = position.legal_moves()
        children = []
        best_capture = -1
        for move in moves:
            child = child_key(position, move)
            if move.is_capture:
                best_capture = max(best_capture, 1 if not child[0] else -smaller[child])
            else:
                children.append(indices[child])
        quiet.append(children)
        captures.append(best_capture)
        values.append(0 if moves else -1)
    last_change = 0
    for step in range(1, 81):
        updated = [max(fixed, -min((values[j] for j in edges), default=1))
                   for fixed, edges in zip(captures, quiet)]
        if values == updated:
            break
        values = updated
        last_change = step
    table = dict(zip(keys, values))
    print(f"{n} pieces: {sum(counts.values())} placements, {len(keys)} symmetry classes,"
          f" last change at {last_change} plies before quiet draw")
    print({WDL[v]: sum(counts[k] for k in keys if table[k] == v) for v in (1, 0, -1)})
    return table, counts


def static_check(table, counts):
    stats = Counter()
    ai = Searcher(eval_weights=WEIGHTS)
    for key, result in table.items():
        position = board(key)
        if position.legal_captures() or position.legal_captures(Color.RED):
            continue
        if key[0].bit_count() == 1 and ai._last_piece_trapped(position, 0, 80, ()):
            continue
        score = evaluate(position, weights=WEIGHTS)
        stats["positions"] += counts[key]
        if score * result < 0:
            stats["opposite sign"] += counts[key]
        if result == 0 and score:
            stats["nonzero on draw"] += counts[key]
    print("Static leaves with no captures for either color and no trapped last man", dict(stats))


def move_values(position, table, smaller):
    result = {}
    for move in position.legal_moves():
        child = child_key(position, move)
        lookup = smaller if move.is_capture else table
        result[move] = 1 if not child[0] else -lookup[child]
    return result


def search(position, depth, backend):
    ai = Searcher(eval_weights=WEIGHTS, backend=backend, paper_opening_ordering=True)
    limits = SearchLimits(max_depth=depth, endgame_bonus=False, time_ms=20000)
    result = ai.search(position, limits)
    if result.timed_out:
        raise RuntimeError(f"Depth {depth} timed out. Run again on a less busy machine.")
    return result


def sample_moves(table, smaller, backend, sample_size):
    pool = [k for k, v in table.items() if v >= 0]
    random.Random(20261224).shuffle(pool)
    errors = {d: 0 for d in (3, 5, 7, 9)}
    tested = 0
    for k in pool:
        position = board(k)
        outcomes = move_values(position, table, smaller)
        if not outcomes or min(outcomes.values()) == table[k]:
            continue
        if any(position.apply(m).winner() for m in outcomes):
            continue
        assert max(outcomes.values()) == table[k]
        for depth in errors:
            result = search(position, depth, backend)
            errors[depth] += outcomes[result.move] < table[k]
        tested += 1
        if tested >= sample_size:
            break
    print(f"{tested} winning/drawing symmetry classes with a worse alternative and no mate"
          f" in one, seed 20261224. Suboptimal moves by fixed depth: {errors}")


def notation(move):
    def square(s):
        return chr(65 + s[1]) + str(s[0] + 1)
    return square(move.start) + ("x" if move.is_capture else "-") + square(move.end)


def examples(table, smaller, backend):
    for rows in ("...... ...B.. ...... .B...R ...... ...R..",
                 "...R.. ...B.. ...... RB.... ...... ......",
                 "...... ...... RB..BR ...... ...... ......"):
        position = BoardState.from_rows(rows.split(), Color.BLACK)
        key = canonical(position.black_bits, position.red_bits)
        print(rows, "static", evaluate(position, weights=WEIGHTS), "exact", WDL[table[key]])
    for rows in ("B..B.. ...... ...... ..R... ...... .....R",
                 "R....R ..B... ...... R..... ...... ......"):
        position = BoardState.from_rows(rows.split(), Color.BLACK)
        outcomes = move_values(position, table, smaller)
        best = max(outcomes.values())
        print(rows, WDL[best], "optimal", [notation(m) for m, v in outcomes.items() if v == best])
        for d in (3, 5, 7, 9):
            result = search(position, d, backend)
            print(f"  depth {d}, reached {result.depth}, {notation(result.move)},"
                  f" score {result.score}, {WDL[outcomes[result.move]]}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--four", action="store_true", help="also solve four men and print examples")
    parser.add_argument("--native", action="store_true", help="use the compiled C++ search backend")
    parser.add_argument("--sample", type=int, default=0, help="test this many decision positions per size")
    args = parser.parse_args()
    backend = "native" if args.native else "python"
    two, _ = solve(2, {})
    three, counts = solve(3, two)
    static_check(three, counts)
    if args.sample > 0:
        sample_moves(three, two, backend, args.sample)
    if args.four:
        four, _ = solve(4, three)
        examples(four, three, backend)
        if args.sample > 0:
            sample_moves(four, three, backend, args.sample)


if __name__ == "__main__":
    main()
