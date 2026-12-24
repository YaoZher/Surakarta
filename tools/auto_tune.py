"""Fit a bounded linear evaluation to symmetric fixed-depth native self-play scores.

Example: python -B tools/auto_tune.py --workers 6 --output output/tuning.json
Add --export-module output/fitted.py for a data-only candidate module.
This is a teacher fit, not a win-rate measurement. Keep match samples independent.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, replace
from hashlib import sha256
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import BoardState, opponent
from engine.eval_config import get_eval_weights
from engine.evaluate import evaluate, INNER_RING, OUTER_RING, CENTER
from engine.native import NativeError, library
from engine.search import Searcher, SearchLimits
from engine.zobrist import hash_board
from tools.match_openings import generated_openings, notation


BASE = get_eval_weights("paper_2022")


def features(board):
    """Coefficients of the actual, identifiable deltas in evaluate()."""
    own = board.side_to_move
    enemy = opponent(own)
    moves = board.legal_moves(own)
    other = board.legal_moves(enemy)
    mine = [m for m in moves if m.is_capture]
    theirs = [m for m in other if m.is_capture]

    def control(squares):
        return sum((board.at(s) == own) - (board.at(s) == enemy) for s in squares)

    return (board.count(own) - board.count(enemy), len(moves) - len(other),
            len(mine) - len(theirs), len({m.end for m in mine}) - len({m.end for m in theirs}),
            control(INNER_RING), control(OUTER_RING), control(CENTER))


def teacher(board, quiet, depth):
    ai = Searcher(backend="native", eval_weights=BASE, use_lmr=False,
                  paper_opening_ordering=True, defensive_extension_limit=0,
                  reply_capture_penalty_scale=1.0)
    limits = SearchLimits(max_depth=depth, time_ms=60000, endgame_bonus=False,
                          no_capture_plies=quiet, move_count=board.ply // 2 + 1)
    result = ai.search(board, limits)
    if result.timed_out:
        raise RuntimeError("Teacher timed out; refusing a partial-depth label")
    return result


def collect(job):
    """One trajectory per opening. Record the paired score from both turns."""
    opening, depth, plies = job
    library()
    board = BoardState.initial()
    history = []
    quiet = 0
    rows = []
    for token in opening:
        move = next(m for m in board.legal_moves() if notation(m) == token)
        history.append(hash_board(board))
        board = board.apply(move)
        quiet = 0 if move.is_capture else quiet + 1
    for _ in range(plies):
        if min(board.black_bits.bit_count(), board.red_bits.bit_count()) <= 3:
            break
        code = hash_board(board)
        if code in history or board.outcome(no_capture_plies=quiet):
            break
        # Both search roots use fresh histories. The trajectory itself stops on
        # the first repetition. Training never interprets repetition as a loss.
        direct = teacher(board, quiet, depth)
        flipped = replace(board, side_to_move=opponent(board.side_to_move))
        if abs(direct.score) < 500000 and not flipped.is_terminal():
            reverse = teacher(flipped, quiet, depth)
            if abs(reverse.score) < 500000:
                x = features(board)
                baseline = evaluate(board, no_capture_plies=quiet, weights=BASE)
                label = (direct.score - reverse.score) / 2
                rows.append((x, baseline, label))
        history.append(code)
        board = board.apply(direct.move)
        quiet = 0 if direct.move.is_capture else quiet + 1
    return rows


def trajectories(openings, depth, plies, workers):
    jobs = [(line, depth, plies) for line in openings]
    if workers == 1:
        return list(map(collect, jobs))
    with ProcessPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(collect, jobs))


# Keep the hand-crafted square table, endgame, time-dependent terms and disabled
# trials fixed. A capture always threatens its target, so those two weights
# cannot be identified separately. Both mean pairs share one effective axis.
NAMES = ("piece", "mobility", "capture", "target", "inner", "outer", "center")
BOUNDS = ((1000, 1480), (2, 25), (50, 290), (120, 550), (0, 100), (0, 100), (0, 135))
SCALES = (100, 7, 60, 100, 25, 25, 40)
HUBER = 450.0
PENALTIES = (0.0005, 0.002, 0.008, 0.032)


def coefficients(w):
    return (w.piece_value, w.mobility, (w.capture_opportunity + w.enemy_capture_threat) // 2,
            (w.target_diversity + w.enemy_target_threat) // 2
            + (w.own_piece_under_threat + w.enemy_piece_under_threat) // 2,
            w.inner_ring_control, w.outer_ring_control, w.center_control)


ORIGIN = coefficients(BASE)


def build_weights(values):
    if len(values) != len(BOUNDS) or any(type(v) is not int or not lo <= v <= hi
                                         for v, (lo, hi) in zip(values, BOUNDS)):
        raise ValueError("Invalid evaluation coefficients")
    piece, mobility, capture, target, inner, outer, center = values
    dc = capture - ORIGIN[2]
    dt = target - ORIGIN[3]
    a, b = dt // 2, dt - dt // 2
    return replace(BASE, piece_value=piece, mobility=mobility,
                   capture_opportunity=BASE.capture_opportunity + dc,
                   enemy_capture_threat=BASE.enemy_capture_threat + dc,
                   target_diversity=BASE.target_diversity + a,
                   enemy_target_threat=BASE.enemy_target_threat + a,
                   own_piece_under_threat=BASE.own_piece_under_threat + b,
                   enemy_piece_under_threat=BASE.enemy_piece_under_threat + b,
                   inner_ring_control=inner, outer_ring_control=outer, center_control=center)


def errors(rows, values):
    delta = [v - base for v, base in zip(values, ORIGIN)]
    return [score + sum(c * change for c, change in zip(x, delta)) - target
            for x, score, target in rows]


def metrics(rows, values):
    if not rows:
        raise ValueError("No usable positions")
    residuals = [abs(x) for x in errors(rows, values)]
    cost = sum(r * r / 2 if r <= HUBER else HUBER * (r - HUBER / 2) for r in residuals)
    return {"positions": len(rows), "mae": round(sum(residuals) / len(rows), 4),
            "huber": round(cost / len(rows), 4)}


def fit(rows, penalty):
    """Huber IRLS, ridge centered at the original weights, box constraints."""
    if not rows or penalty <= 0:
        raise ValueError("Need training data and positive regularization")
    values = list(ORIGIN)
    residuals = errors(rows, values)
    columns = [[x[i] for x, _, _ in rows] for i in range(len(ORIGIN))]
    for _ in range(32):
        weights = [min(1.0, HUBER / max(1.0, abs(r))) for r in residuals]
        largest = 0.0
        for i, column in enumerate(columns):
            ridge = len(rows) * penalty * (HUBER / SCALES[i]) ** 2
            gradient = sum(w * c * r for w, c, r in zip(weights, column, residuals))
            gradient += ridge * (values[i] - ORIGIN[i])
            curvature = ridge + sum(w * c * c for w, c in zip(weights, column))
            low, high = BOUNDS[i]
            new = max(low, min(high, values[i] - gradient / curvature))
            diff = new - values[i]
            largest = max(largest, abs(diff))
            values[i] = new
            residuals = [r + c * diff for r, c in zip(residuals, column)]
        if largest < 1e-5:
            break
    return tuple(round(v) for v in values)


def digest(data):
    return sha256(json.dumps(data, separators=(",", ":"), sort_keys=True).encode("ascii")).hexdigest()


def report(games, openings, seed, depth, plies):
    if len(games) != len(openings) or len(games) < 5:
        raise ValueError("Need at least five matching games and openings")
    train = [sample for i, game in enumerate(games) if i % 5 != 4 for sample in game]
    valid = [sample for i, game in enumerate(games) if i % 5 == 4 for sample in game]
    trials = []
    for penalty in PENALTIES:
        values = fit(train, penalty)
        trials.append({"penalty": penalty, "values": values,
                       "train": metrics(train, values), "validation": metrics(valid, values)})
    best = min(trials, key=lambda row: row["validation"]["huber"])
    return {"seed": seed, "profile": "paper_2022", "backend": "native",
            "source": "paired-turn fixed-depth search on self-play trajectories",
            "depth": depth, "max_plies_after_opening": plies, "opening_plies": len(openings[0]),
            "openings": len(openings), "opening_sha256": digest(openings),
            "data_sha256": digest(games), "validation_split": "every fifth opening, 1-based",
            "train_openings": len(games) - len(games) // 5, "validation_openings": len(games) // 5,
            "features": NAMES, "bounds": BOUNDS, "scales": SCALES, "huber_threshold": HUBER,
            "baseline": {"values": ORIGIN, "train": metrics(train, ORIGIN),
                         "validation": metrics(valid, ORIGIN)},
            "trials": trials, "selected": best, "weights": asdict(build_weights(best["values"]))}


def module_text(weights):
    """Export only engine-defined keys and built-in integer literals."""
    names = tuple(asdict(BASE))
    if set(weights) != set(names) or any(type(weights[k]) is not int for k in names):
        raise ValueError("Expected the complete integer EvalWeights dictionary")
    fields = "".join(f"    {name!r}: {weights[name]},\n" for name in names)
    return "FITTED = {\n" + fields + "}\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=271828)
    parser.add_argument("--openings", type=int, default=160)
    parser.add_argument("--opening-plies", type=int, default=8)
    parser.add_argument("--depth", type=int, default=5)
    parser.add_argument("--plies", type=int, default=32, help="maximum teacher moves per line")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--output", type=Path, required=True, help="new JSON file")
    parser.add_argument("--export-module", type=Path, help="new data-only Python module")
    args = parser.parse_args(argv)
    if args.output.exists():
        parser.error("pick a new --output path")
    if args.export_module is not None:
        if args.export_module.exists() or args.export_module.resolve() == args.output.resolve():
            parser.error("pick a new --export-module path distinct from --output")
    if not 5 <= args.openings <= 1000 or not 1 <= args.opening_plies <= 32:
        parser.error("expected 5 to 1000 openings, each 1 to 32 plies")
    if not 1 <= args.depth <= 12 or args.plies < 1 or not 1 <= args.workers <= 61:
        parser.error("expected depth 1 to 12, positive plies, 1 to 61 workers")
    try:
        library()
        lines = generated_openings(args.openings, args.opening_plies, args.seed)
        games = trajectories(lines, args.depth, args.plies, args.workers)
        result = report(games, lines, args.seed, args.depth, args.plies)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as out:
            json.dump(result, out, indent=2)
            out.write("\n")
        if args.export_module is not None:
            args.export_module.parent.mkdir(parents=True, exist_ok=True)
            with args.export_module.open("x", encoding="ascii", newline="\n") as out:
                out.write(module_text(result["weights"]))
    except NativeError as exc:
        parser.error(f"Build the native engine first with tools/build_native.py ({exc})")
    except (ValueError, RuntimeError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps({"output": str(args.output), "baseline": result["baseline"],
                      "selected": result["selected"]}, indent=2))


if __name__ == "__main__":
    main()
