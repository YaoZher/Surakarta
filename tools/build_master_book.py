"""Build the bundled opening repertoire by fixed-depth native searches, never match samples."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from tools.ai_match import load_engine, notation, write_report


def mirror(line):
    return tuple(word.translate(str.maketrans("ABCDEF", "FEDCBA")) for word in line)


def replay(engine, line):
    board = engine.BoardState.initial()
    history, quiet = [], 0
    for token in line:
        move = next(m for m in board.legal_moves() if notation(m) == token)
        history.append(engine.zobrist.hash_board(board))
        board = board.apply(move)
        quiet = 0 if move.is_capture else quiet + 1
    return board, tuple(history), quiet


def analyze(engine, job):
    line, depth = job
    board, history, quiet = replay(engine, line)
    if engine.zobrist.hash_board(board) in history or board.is_terminal():
        return line, None
    searcher = engine.search.Searcher(
        eval_weights=engine.eval_config.get_eval_weights("tuned_2026"),
        backend="native", paper_opening_ordering=True, use_lmr=False,
        defensive_extension_limit=0, reply_capture_penalty_scale=1.0,
    )
    limits = engine.search.SearchLimits(
        max_depth=depth, time_ms=600_000, move_count=len(line) // 2 + 1,
        endgame_bonus=False, no_capture_plies=quiet, full_history=history,
    )
    result = searcher.search(board, limits)
    if (searcher.active_backend != "native" or result.timed_out or result.depth != depth
            or result.move not in board.legal_moves()):
        raise RuntimeError(f"Unverified search at {line}: {result!r}")
    if engine.zobrist.hash_board(board.apply(result.move)) in history:
        return line, None
    return line, (notation(result.move), result.score, depth, result.nodes)


def build(engine, workers, cache=None):
    native = engine.native.library()
    metadata = {
        "profile": "tuned_2026", "weights": asdict(engine.eval_config.get_eval_weights("tuned_2026")),
        "native_source": native.sa_source_id().decode("ascii"),
        "search_sha256": sha256(Path(engine.search.__file__).read_bytes()).hexdigest(),
        "backend": "native", "lmr": False, "dynamic_depth": False, "endgame_bonus": False,
        "paper_opening_ordering": True, "no_capture_limit": 80, "symmetry": "left-right",
        "score": "raw negamax, side to move", "plan": "all prefixes 0-2, replies to book moves, main lines",
    }
    saved, selected = {}, {}
    if cache and cache.exists():
        lines = cache.read_text(encoding="utf-8").splitlines()
        if json.loads(lines[0]) != metadata:
            raise ValueError("Checkpoint engine differs. Use a new cache.")
        for raw in lines[1:]:
            line, depth, record = json.loads(raw)
            saved[tuple(line), depth] = record
    elif cache:
        cache.parent.mkdir(exist_ok=True, parents=True)
        cache.write_text(json.dumps(metadata) + "\n", encoding="utf-8")

    def all_children(lines):
        for line in sorted(lines):
            board, _, _ = replay(engine, line)
            for move in board.legal_moves():
                child = line + (notation(move),)
                yield min(child, mirror(child))

    def best_children(lines):
        return {line + (selected[line][0],) for line in lines if line in selected}

    def stage(pool, jobs):
        print(f"Analyzing {len(jobs)} prefixes at ply {len(next(iter(jobs)))}", flush=True)
        pending = sorted((line, depth) for line, depth in jobs.items() if (line, depth) not in saved)
        for i, (line, value) in enumerate(pool.map(lambda job: analyze(engine, job), pending), 1):
            depth = jobs[line]
            saved[line, depth] = value
            if cache:
                with cache.open("a", encoding="utf-8") as out:
                    out.write(json.dumps((line, depth, value)) + "\n")
            if i % 32 == 0:
                print(f"  {i}/{len(pending)}", flush=True)
        for line, depth in jobs.items():
            record = saved[line, depth]
            if record is not None:
                selected[line] = record

    with ThreadPoolExecutor(max_workers=workers) as pool:
        stage(pool, {(): 10})
        first = set(all_children({()}))
        stage(pool, dict.fromkeys(first, 9))
        second = set(all_children(first))
        # Black can follow its choice against every red reply. Red can respond to every first move.
        black = set(all_children({min(line, mirror(line)) for line in best_children({()})}))
        red = best_children(first)
        focus = black | red
        stage(pool, {line: 9 if line in focus else 8 for line in second})
        third = set(all_children(red))
        black = best_children(black)
        focus = best_children(focus)
        stage(pool, {line: 9 if line in focus else 8 for line in third | focus})
        fourth = set(all_children(black))
        focus = best_children(focus)
        stage(pool, {line: 9 if line in focus else 8 for line in fourth | focus})
        for _ in range(2):
            focus = best_children(focus)
            if focus:
                stage(pool, dict.fromkeys(focus, 9))

    entries = [[" ".join(line), *selected[line]] for line in sorted(selected, key=lambda x: (len(x), x))]
    metadata["entries_sha256"] = sha256(json.dumps(entries, separators=(",", ":")).encode()).hexdigest()
    metadata["positions_by_ply"] = [
        sum(1 if not line else 2 for line in selected if len(line) == ply) for ply in range(7)
    ]
    return {"format": 1, "metadata": metadata, "entries": entries}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", type=Path, default=ROOT / "engine",
                        help="trusted engine directory with matching C++ library")
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    parser.add_argument("--cache", type=Path, help="optional local build checkpoint")
    parser.add_argument("--output", type=Path, default=ROOT / "engine/data/openings.json")
    options = parser.parse_args()
    with load_engine(options.engine.resolve(), "book") as engine:
        report = build(engine, options.workers, options.cache)
    from engine.master_book import validate
    validate(report)
    content = ('{\n  "format": 1,\n  "metadata": ' + json.dumps(report["metadata"], sort_keys=True)
               + ',\n  "entries": [\n    ' + ',\n    '.join(map(json.dumps, report["entries"])) + '\n  ]\n}\n')
    write_report(options.output, content)
    print("Positions at each ply:", report["metadata"]["positions_by_ply"])


if __name__ == "__main__":
    main()
