"""Generate local NNUE game-result labels with resumable, bounded self-play.

python -B tools/nnue_selfplay.py --seed 590001 --seconds 240 --workers 18 --depth 5 --output output/sp1.json
python -B tools/nnue_selfplay.py --verify output/sp1.json
"""
from __future__ import annotations

import argparse
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from hashlib import sha256
import json
import math
from pathlib import Path
from random import Random
import sys
from time import perf_counter

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import engine
from engine import BoardState, Color, endgame_db, native, nnue, opponent, search
from tools.ai_match import Player, play, replay_game, write_report
from tools.match_checkpoint import checkpoint, save_game, saved_games
from tools.match_openings import generated_openings, notation
from tools.net_samples import canonical, replay


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def checksum(value):
    return sha256(json.dumps(value, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def openings(seed):
    """Stable stream of distinct, equal-material roots, including D4 deduplication."""
    rng = Random(f"nnue-selfplay:{seed}")
    seen = set()
    while True:
        line, = generated_openings(1, rng.randint(6, 14), rng.getrandbits(64))
        board, _, _ = replay(engine, line)
        key = canonical(board.black_bits, board.red_bits)
        if key not in seen:
            seen.add(key)
            yield line


def options(depth):
    # Even 22 captures separated by 79 quiet plies cannot exhaust this limit.
    return argparse.Namespace(depth=depth, time_ms=60000, endgame_bonus=False, max_plies=2000)


def initialize(path, expected):
    # One import and one native library handle per worker. Sessions and both
    # players' ordering histories belong only to the current game.
    nnue.MODEL_PATH = path
    nnue.load_model.cache_clear()
    nnue.load_model()
    if digest(path) != expected:
        raise ValueError("NNUE file changed since the start of self-play")
    native.library()
    if endgame_db._load() is None:
        raise ValueError("The four-piece endgame database is missing or invalid")


class LocalPlayer(Player):
    def __init__(self):
        super().__init__(engine, "tuned_2026", native=True)
        self.searcher.nnue = True
        self.searcher.master = True
        self.searcher.use_endgames = True
        self.searcher.use_book = False
        self.searcher.dynamic_depth = False

    def choose(self, opts, quiet):
        move, row = super().choose(opts, quiet)
        row["source"] = self.searcher.stats.source
        if row["timed_out"] or (row["source"] == "search" and
                (row["depth"] != opts.depth or self.searcher.active_backend != "native")):
            raise RuntimeError("Incomplete native fixed-depth search")
        return move, {k: row[k] for k in ("depth", "source", "score", "nodes")}


def game(line, depth):
    return play({"current": LocalPlayer(), "opponent": LocalPlayer()}, "current", line, options(depth))


def labels(index, record, line, depth):
    """Re-adjudicate every move from the initial board, then derive labels."""
    game = replay_game(record, "current", line, options(depth))
    if game["result"] == "unresolved":
        return []
    black_result = {"win": 1, "draw": 0.5, "loss": 0}[game["result"]]
    board, quiet, _ = replay(engine, line)
    rows = []
    for row in game["moves"]:
        source = row["source"]
        score = row["score"]
        count = (board.black_bits | board.red_bits).bit_count()
        if (source not in ("search", "immediate", "endgame") or type(score) is not int
                or (source == "search" and row["depth"] != depth)
                or (source == "immediate" and (row["depth"] != 1 or score != 999999))
                or (source == "endgame" and (count > 4 or row["depth"] != 0))):
            raise ValueError("Inconsistent NNUE move metadata")
        side = board.side_to_move
        move = next(m for m in board.legal_moves() if notation(m) == row["move"])
        child = board.apply(move)
        if source == "immediate" and child.winner() != side:
            raise ValueError("Invalid immediate win")
        if source == "search" and count > 4 and abs(score) < 500000 and child.winner() != side:
            value = black_result if side == Color.BLACK else 1 - black_result
            rows.append([index, board.bits(side), board.bits(opponent(side)), quiet, value])
        board = child
        quiet = 0 if move.is_capture else quiet + 1
    return rows


def verify(document):
    meta, games = document["metadata"], document["games"]
    if meta["games_sha256"] != checksum(games):
        raise ValueError("Game checksum mismatch")
    lines = openings(meta["seed"])
    rows = []
    completed = 0
    for i, entry in enumerate(games):
        if entry["opening_id"] != i:
            raise ValueError("Opening schedule mismatch")
        rows.extend(labels(i, entry["game"], next(lines), meta["depth"]))
        completed += entry["game"]["result"] != "unresolved"
    if (not completed or meta["games"] != completed or meta["unresolved"] != len(games) - completed
            or rows != document["rows"] or len(rows) != meta["rows"]
            or checksum(rows) != meta["rows_sha256"]):
        raise ValueError("Self-play rows do not match the games")
    return meta


def run(opts):
    model = opts.model.resolve()
    output = opts.output.resolve()
    db_path = output.with_suffix(".checkpoint.sqlite")
    if len({model, output, db_path}) != 3 or output == nnue.MODEL_PATH.resolve():
        raise ValueError("Model, output and checkpoint must be distinct")
    if output.exists() and not db_path.exists():
        raise ValueError("Refusing to replace an unrelated output file")
    nnue.validate(json.loads(model.read_text(encoding="utf-8")))
    root = Path(search.__file__).parent
    plan = dict(format=1, model_sha256=digest(model), seed=opts.seed, depth=opts.depth,
                seconds=opts.seconds, native_sha256=digest(native.LIBRARY),
                endgame_sha256=digest(endgame_db.DATA), driver_sha256=digest(Path(__file__)),
                engine_sha256=checksum({p.name: digest(p) for p in root.glob("*.py")}),
                columns=["opening_id", "own_bits", "enemy_bits", "quiet_plies", "result"],
                backend="native", master=True, nnue=True, use_book=False, use_endgames=True,
                dynamic_depth=False, endgame_bonus=False, opening_plies=[6, 14])
    done = {}
    elapsed = 0.0
    stream = openings(opts.seed)
    lines = []

    def line(index):
        while len(lines) <= index:
            lines.append(next(stream))
        return lines[index]

    with checkpoint(db_path, plan) as db:
        for saved in saved_games(db, sys.maxsize):
            i = saved["opening_id"]
            if i in done or i < 0:
                raise ValueError("Duplicate or invalid saved opening")
            labels(i, saved["game"], line(i), opts.depth)
            done[i] = saved["game"]
            elapsed = max(elapsed, saved["elapsed"])
        start = perf_counter()
        deadline = start + max(0, opts.seconds - elapsed)
        cursor = 0
        # Persist completed games in finish order; fill gaps after interruption.
        last_saved = max(done, default=-1)
        with ProcessPoolExecutor(max_workers=opts.workers, initializer=initialize,
                                 initargs=(model, plan["model_sha256"])) as pool:
            pending = {}
            while True:
                while len(pending) < opts.workers:
                    while cursor in done:
                        cursor += 1
                    if (pending or done) and cursor > last_saved and perf_counter() >= deadline:
                        break
                    pending[pool.submit(game, line(cursor), opts.depth)] = cursor
                    cursor += 1
                if not pending:
                    break
                ready, _ = wait(pending, return_when=FIRST_COMPLETED)
                for fut in ready:
                    i = pending.pop(fut)
                    result = fut.result()
                    labels(i, result, line(i), opts.depth)
                    seconds = elapsed + perf_counter() - start
                    save_game(db, len(done), dict(opening_id=i, game=result, elapsed=seconds))
                    done[i] = result
                    if len(done) < 4 or len(done) % 10 == 0:
                        print(f"{len(done)} games, {seconds:.1f}s", file=sys.stderr, flush=True)
    games = [{"opening_id": i, "game": done[i]} for i in range(len(done))]
    rows = [row for i in range(len(done)) for row in labels(i, done[i], lines[i], opts.depth)]
    completed = sum(g["result"] != "unresolved" for g in done.values())
    if not completed or digest(model) != plan["model_sha256"]:
        raise ValueError("No resolved games or model changed during run")
    plan.update(games=completed, unresolved=len(done) - completed, rows=len(rows),
                rows_sha256=checksum(rows), games_sha256=checksum(games))
    document = dict(metadata=plan, rows=rows, games=games)
    # Ordered serialization is byte-identical after SQLite checkpoint recovery.
    write_report(output, json.dumps(document, separators=(",", ":"), sort_keys=True) + "\n")
    return plan


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model", type=Path, default=nnue.MODEL_PATH)
    p.add_argument("--seed", type=int, default=590001)
    p.add_argument("--seconds", type=float, default=240)
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--depth", type=int, default=5)
    action = p.add_mutually_exclusive_group(required=True)
    action.add_argument("--output", type=Path)
    action.add_argument("--verify", type=Path)
    opts = p.parse_args()
    if not (math.isfinite(opts.seconds) and opts.seconds >= 0 and
            1 <= opts.workers <= 60 and 1 <= opts.depth <= 12):
        p.error("Use nonnegative seconds, 1–60 workers, and depth 1–12")
    if opts.verify:
        info = verify(json.loads(opts.verify.read_text(encoding="utf-8")))
    else:
        info = run(opts)
    print(json.dumps(info, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
