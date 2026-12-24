"""Generate symmetric fixed-depth teacher labels from a frozen native engine.

Each row is [opening_id, own_bits, enemy_bits, quiet_plies, target]. Keep
opening_id intact across training/validation splits and all augmentation.
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, replace
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import random
import sys
from time import perf_counter

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.ai_match import CURRENT, generated_openings, load_engine, notation

SEED = 291703
GROUPS = 504
PLIES = 42
DEPTH = 5


def _bit(square, symmetry):
    row, col = divmod(square, 6)
    if symmetry >= 4:
        col = 5 - col
    for _ in range(symmetry % 4):
        row, col = col, 5 - row
    return 1 << (row * 6 + col)


TRANSFORMS = tuple(tuple(_bit(i, s) for i in range(36)) for s in range(8))


@lru_cache(maxsize=12000)
def images(bits):
    pieces = [i for i in range(36) if (bits >> i) & 1]
    return tuple(sum(mapping[i] for i in pieces) for mapping in TRANSFORMS)


def canonical(a, b):
    # Exclude even rotated/recolored matches with different quiet counters.
    return min((min(x, y), max(x, y)) for x, y in zip(images(a), images(b)))


def replay(engine, line):
    board = engine.BoardState.initial()
    quiet = 0
    seen = set()
    for word in line:
        seen.add((board.black_bits, board.red_bits, board.side_to_move))
        move = next(m for m in board.legal_moves() if notation(m) == word)
        board = board.apply(move)
        quiet = 0 if move.is_capture else quiet + 1
    return board, quiet, seen


def openings(engine, groups, seed):
    # Interleave 6..14 plies so modulo-based splits see similar phase mixes.
    count = (groups + 8) // 9
    choices = [iter(generated_openings(count + 12, plies, seed + plies - 6))
               for plies in range(6, 15)]
    seen = set()
    lines = []
    for index in range(groups):
        for line in choices[index % 9]:
            board, _, _ = replay(engine, line)
            key = canonical(board.black_bits, board.red_bits)
            if key not in seen:
                seen.add(key)
                lines.append(line)
                break
        else:
            raise ValueError("Insufficient distinct opening roots")
    return lines


def teacher(engine, board, quiet):
    # No shared transposition table, history or previous game move ordering.
    ai = engine.search.Searcher(
        eval_weights=engine.eval_config.get_eval_weights("tuned_2026"),
        backend="native", master=False, use_lmr=False, use_book=False,
        use_endgames=False, dynamic_depth=False, paper_opening_ordering=True,
        defensive_extension_limit=0, reply_capture_penalty_scale=1.0)
    limits = engine.search.SearchLimits(max_depth=DEPTH, endgame_bonus=False,
                                        time_ms=60000, no_capture_plies=quiet,
                                        move_count=board.ply // 2 + 1)
    result = ai.search(board, limits)
    if result.timed_out:
        raise RuntimeError("Timed-out samples cannot be used")
    if abs(result.score) < 500000 and (ai.active_backend != "native" or result.depth != DEPTH
                                       or ai.stats.lmr_reductions):
        raise RuntimeError("Unexpected teacher configuration")
    return result


def label(engine, board, quiet, direct=None):
    if (board.black_bits | board.red_bits).bit_count() <= 4 or board.outcome(no_capture_plies=quiet):
        return None
    side = board.side_to_move
    other = engine.opponent(side)
    reverse = replace(board, side_to_move=other)
    if reverse.outcome(no_capture_plies=quiet):
        return None
    first = direct if direct is not None else teacher(engine, board, quiet)
    if abs(first.score) >= 500000:
        return None
    second = teacher(engine, reverse, quiet)
    if abs(second.score) >= 500000:
        return None
    return [board.bits(side), board.bits(other), quiet, (first.score - second.score) / 2]


def branch(engine, board, main, rng):
    # Select a random sibling, preferring positions where quiescence normally
    # returns the stand-pat evaluation. Do not make the sibling the main line.
    moves = [m for m in board.legal_moves() if m != main]
    rng.shuffle(moves)
    for m in moves:
        child = board.apply(m)
        if not child.legal_captures() and not child.legal_captures(board.side_to_move):
            return m
    return moves[0] if moves else None


def collect(job):
    folder, index, line, seed, plies = job
    rng = random.Random(f"sample:{seed}:{index}")
    with load_engine(folder, "teacher") as engine:
        engine.native.library()
        board, quiet, seen = replay(engine, line)
        rows = []
        branch_at = rng.randrange(8)
        for j in range(plies):
            key = (board.black_bits, board.red_bits, board.side_to_move)
            if key in seen or board.outcome(no_capture_plies=quiet):
                break
            if (board.black_bits | board.red_bits).bit_count() <= 4:
                break
            seen.add(key)
            direct = teacher(engine, board, quiet)
            sample = label(engine, board, quiet, direct)
            if sample is not None:
                rows.append(([index, *sample], False))
            if j % 8 == branch_at:
                move = branch(engine, board, direct.move, rng)
                if move is not None:
                    extra = label(engine, board.apply(move), 0 if move.is_capture else quiet + 1)
                    if extra is not None:
                        rows.append(([index, *extra], True))
            board = board.apply(direct.move)
            quiet = 0 if direct.move.is_capture else quiet + 1
        return rows


def run_jobs(folder, lines, seed, plies, workers):
    start = perf_counter()
    jobs = [(folder, i, line, seed, plies) for i, line in enumerate(lines)]
    rows = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for i, group in enumerate(pool.map(collect, jobs), 1):
            rows.extend(group)
            if i % 36 == 0 or i == len(lines):
                print(f"{i}/{len(lines)} openings, {len(rows)} raw samples, {perf_counter()-start:.1f}s",
                      flush=True)
    return rows


def checksum(obj):
    encoded = json.dumps(obj, separators=(",", ":"), sort_keys=True).encode("ascii")
    return sha256(encoded).hexdigest()


def distinct(payload):
    seen = set()
    for row, extra in payload:
        group, own, enemy, quiet, target = row
        if not own or not enemy or own & enemy or (own | enemy).bit_length() > 36:
            raise ValueError("Invalid occupancy")
        if (own | enemy).bit_count() <= 4 or not 0 <= quiet < 80 or not abs(target) < 500000:
            raise ValueError("Invalid label or endgame")
        key = canonical(own, enemy)
        if key not in seen:
            seen.add(key)
            yield row, extra


def summarize(folder, lines, payload, seed, plies):
    rows = []
    branches = calm = 0
    counts = Counter()
    with load_engine(folder, "summary") as engine:
        source = engine.native.library().sa_source_id().decode("ascii")
        weights = asdict(engine.eval_config.get_eval_weights("tuned_2026"))
        for row, extra in distinct(payload):
            group, own, enemy, quiet, target = row
            if not 0 <= group < len(lines):
                raise ValueError("Unknown opening group")
            n = (own | enemy).bit_count()
            counts["5-10" if n <= 10 else "11-20" if n <= 20 else "21-24"] += 1
            cells = "".join("B" if own >> i & 1 else "R" if enemy >> i & 1 else "." for i in range(36))
            board = engine.BoardState.from_rows([cells[i:i + 6] for i in range(0, 36, 6)], engine.Color.BLACK)
            if not board.legal_captures() and not board.legal_captures(engine.Color.RED):
                calm += 1
            rows.append(row)
            branches += int(extra)
    metadata = {
        "seed": seed, "opening_seeds": list(range(seed, seed + 9)),
        "groups": len(lines), "represented_groups": len({r[0] for r in rows}),
        "opening_length_counts": dict(Counter(map(len, lines))),
        "opening_sha256": checksum(lines), "max_selfplay_plies": plies,
        "branch_policy": "one random sibling every eight plies, prefer no captures for either color",
        "deduplication": "global D4 rotations/reflections and color swap, ignoring quiet count",
        "split_unit": "opening_id including all sibling samples",
        "columns": ["opening_id", "own_bits", "enemy_bits", "quiet_plies", "teacher_score"],
        "label": "(own-to-move score - opponent-to-move score) / 2, both with fresh histories",
        "depth": DEPTH, "backend": "native", "profile": "tuned_2026", "weights": weights,
        "master": False, "use_lmr": False, "use_book": False, "use_endgames": False,
        "dynamic_depth": False, "endgame_bonus": False, "native_source_sha256": source,
        "search_sha256": sha256((folder / "search.py").read_bytes()).hexdigest(),
        "raw_rows": len(payload), "rows": len(rows), "removed_duplicates": len(payload) - len(rows),
        "branch_rows": branches, "no_captures_either_side": calm, "piece_counts": dict(counts),
        "rows_sha256": checksum(rows),
    }
    return {"metadata": metadata, "rows": rows}


def save(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as file:
        json.dump(report, file, separators=(",", ":"))
        file.write("\n")
    print(json.dumps(report["metadata"], indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, default=CURRENT, help="trusted frozen engine directory")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--groups", type=int, default=GROUPS)
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--plies", type=int, default=PLIES)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if not 1 <= args.workers <= 12 or not 1 <= args.groups <= 8000 or not 1 <= args.plies <= 160:
        parser.error("Expected 1-12 workers, 1-8000 groups and 1-160 plies")
    if args.output.exists():
        parser.error("Pick a new output file")
    folder = args.reference.resolve()
    with load_engine(folder, "openings") as engine:
        engine.native.library()
        lines = openings(engine, args.groups, args.seed)
    payload = run_jobs(folder, lines, args.seed, args.plies, args.workers)
    result = summarize(folder, lines, payload, args.seed, args.plies)
    save(args.output, result)


if __name__ == "__main__":
    main()
