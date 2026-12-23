"""Offline paired matches. Example: python -B tools/ai_match.py --opponent ../old/engine

Openings use A-F for columns and 1-6 for rows from the top. The referee is
always the current checkout. Each trusted engine runs in-process under its
own package name with fresh caches per game. Time limits are soft; use a
generous budget at low depth for repeatability on machines of different speed.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
import gc
from hashlib import sha256
from importlib import import_module, util
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import NamedTemporaryFile
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
from engine import BoardState, Color, Move
from tools.match_checkpoint import checkpoint, save_game, saved_games
from tools.match_openings import generated_openings, notation
from tools.match_stats import summarize_pairs
from tools.match_summary import render_summary

OPENINGS = ((), ("A2B3", "C5D4"), ("D2C3", "E5D4", "C3C4", "C6C4", "E2E3", "E6E5"))
CURRENT = ROOT / "engine"


@contextmanager
def load_engine(path: Path, role: str):
    """Keep relative imports, move caches and hash tables separate."""
    name = f"_surakarta_match_{role}"
    spec = util.spec_from_file_location(name, path / "__init__.py")
    package = util.module_from_spec(spec)
    sys.modules[name] = package
    try:
        spec.loader.exec_module(package)
        import_module(name + ".search")
        yield package
    finally:
        for key in tuple(sys.modules):
            if key == name or key.startswith(name + "."):
                del sys.modules[key]


def schedule(options):
    count = getattr(options, "pairs", None)
    seed = getattr(options, "seed", None)
    plies = getattr(options, "opening_plies", None)
    if count is None:
        if seed is not None or plies is not None:
            raise ValueError("--seed and --opening-plies require --pairs")
        lines = OPENINGS[:options.openings]
        info = {"mode": "fixed"}
    else:
        seed = 0 if seed is None else seed
        plies = 8 if plies is None else plies
        lines = generated_openings(count, plies, seed)
        info = {"mode": "generated", "seed": seed, "opening_plies": plies}
    encoded = json.dumps(lines, separators=(",", ":")).encode("ascii")
    return lines, {**info, "pairs": len(lines), "openings_sha256": sha256(encoded).hexdigest()}


class Player:
    def __init__(self, package, profile, *, lmr=False, native=False):
        self.package = package
        self.board = package.BoardState.initial()
        self.history = []
        self.searcher = package.search.Searcher(
            eval_weights=package.eval_config.get_eval_weights(profile),
            paper_opening_ordering=True, defensive_extension_limit=0,
            reply_capture_penalty_scale=1.0,
        )
        # Baselines predating LMR have no such constructor argument.
        if hasattr(self.searcher, "use_lmr"):
            self.searcher.use_lmr = lmr
        elif lmr:
            raise ValueError("This engine does not support LMR")
        if native:
            if not hasattr(self.searcher, "backend"):
                raise ValueError("This engine does not support native search")
            # Fail explicitly if a benchmark cannot use the requested library.
            self.searcher.backend = "native"
            package.native.library()

    def advance(self, move):
        self.history.append(self.package.zobrist.hash_board(self.board))
        self.board = self.board.apply(self.package.Move(move.start, move.end, move.is_capture))

    def choose(self, options, quiet):
        limits_type = self.package.search.SearchLimits
        overrides = {}
        if not getattr(options, "endgame_bonus", True):
            if not hasattr(limits_type, "endgame_bonus"):
                raise ValueError("This engine cannot disable endgame bonuses")
            overrides["endgame_bonus"] = False
        limits = limits_type(
            max_depth=options.depth, time_ms=options.time_ms, move_count=self.board.ply // 2 + 1,
            full_history=tuple(self.history), recent_hashes=tuple(self.history[-8:]),
            no_capture_plies=quiet, no_capture_limit=80, **overrides,
        )
        start = perf_counter()
        result = self.searcher.search(self.board, limits)
        elapsed = (perf_counter() - start) * 1000
        return result.move, {
            "elapsed_ms": round(elapsed, 3), "depth": self.searcher.stats.completed_depth,
            "nodes": result.nodes, "timed_out": result.timed_out,
            "qnodes": getattr(self.searcher.stats, "qnodes", 0), "score": result.score,
            "target_depth": limits.target_depth(self.board) if hasattr(limits, "target_depth") else None,
            "effective_ms": (limits.effective_time_ms(self.board)
                             if hasattr(limits, "effective_time_ms") else None),
            "lmr_reductions": getattr(self.searcher.stats, "lmr_reductions", 0),
            "lmr_researches": getattr(self.searcher.stats, "lmr_researches", 0),
        }


def play(players, black, opening, options, *, replay=None):
    """Use the same legal moves and terminal rules for live play and saved games."""
    roles = {Color.BLACK: black, Color.RED: "opponent" if black == "current" else "current"}
    board = BoardState.initial()
    counts = Counter({(board.cells, board.side_to_move): 1})
    quiet = 0
    moves = []
    game = {"black": black, "red": roles[Color.RED], "opening": opening, "moves": moves}
    while len(moves) < options.max_plies:
        legal = board.legal_moves()
        if board.ply < len(opening):
            token = opening[board.ply]
            move = next((m for m in legal if notation(m) == token), None)
            if move is None:
                raise ValueError(f"illegal opening move {token} at ply {board.ply + 1}")
        elif replay is not None:
            if len(moves) >= len(replay):
                raise ValueError("record ends before the game is finished")
            row = replay[len(moves)]
            move = next((m for m in legal if notation(m) == row["move"]), None)
            if move is None or row["player"] != roles[board.side_to_move]:
                raise ValueError(f"invalid move or player at ply {board.ply + 1}")
            moves.append(row)
        else:
            role = roles[board.side_to_move]
            raw, metrics = players[role].choose(options, quiet)
            move = Move(raw.start, raw.end, raw.is_capture) if raw is not None else None
            if move not in legal:
                raise ValueError(f"illegal move {raw!r} by {role} at ply {board.ply + 1} "
                                 f"(black={black}, opening={opening})")
            moves.append({"player": role, "move": notation(move), **metrics})

        for player in players.values():
            player.advance(move)
        board = board.apply(move)
        quiet = 0 if move.is_capture else quiet + 1
        key = board.cells, board.side_to_move
        counts[key] += 1
        outcome = board.outcome(occurrences=counts[key], no_capture_plies=quiet)
        if outcome is not None:
            result = {None: "draw", "current": "win", "opponent": "loss"}[roles.get(outcome.winner)]
            return {**game, "result": result, "reason": outcome.reason}
    return {**game, "result": "unresolved", "reason": "ply_limit"}


def replay_game(game, black, opening, options):
    """Reject a wrong pairing, missing moves, moves after the end or a wrong verdict."""
    try:
        if not isinstance(game["moves"], list):
            raise ValueError("invalid move list")
        expected = play({}, black, opening, options, replay=game["moves"])
        if {**game, "opening": tuple(game["opening"])} != expected:
            raise ValueError("record does not match the schedule or referee verdict")
    except (TypeError, KeyError) as error:
        raise ValueError("invalid game record") from error
    return expected


def engine_hash(path):
    digest = sha256()
    for file in sorted(path.glob("*.py")):
        digest.update(file.name.encode("utf-8") + b"\0" + file.read_bytes() + b"\0")
    return digest.hexdigest()


def player_settings(options, role):
    prefix = "" if role == "current" else "opponent_"
    return {
        "profile": getattr(options, prefix + "profile"),
        "lmr": getattr(options, prefix + "lmr", False),
        "native": getattr(options, prefix + "native", False),
    }


def describe_engine(path, role, settings):
    """Validate both configurations before the first game, including strict C++ loading."""
    info = {
        "profile": settings["profile"], "engine_sha256": engine_hash(path),
        "search_sha256": sha256((path / "search.py").read_bytes()).hexdigest(),
        "backend": "native" if settings["native"] else "python", "lmr": settings["lmr"],
    }
    with load_engine(path, role) as package:
        Player(package, **settings)
        if settings["native"]:
            lib = package.native
            info["native_source_sha256"] = lib.library().sa_source_id().decode("ascii")
            info["native_library_sha256"] = sha256(lib.LIBRARY.read_bytes()).hexdigest()
    return info


def check_build(path, package, info):
    if engine_hash(path) != info["engine_sha256"]:
        raise ValueError(f"Python engine changed during match at {path}")
    if info["backend"] == "native":
        digest = sha256(package.native.LIBRARY.read_bytes()).hexdigest()
        if digest != info["native_library_sha256"]:
            raise ValueError(f"C++ library changed during match at {path}")


def run(options, *, progress=None):
    openings, plan = schedule(options)
    paths = {"current": CURRENT, "opponent": options.opponent}
    settings = {role: player_settings(options, role) for role in paths}
    engines = {role: describe_engine(path, role, settings[role]) for role, path in paths.items()}
    config = {
        "referee_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "schedule": plan, "endgame_bonus": getattr(options, "endgame_bonus", True),
        "depth": options.depth, "time_ms": options.time_ms, "max_plies": options.max_plies,
    }
    games = []
    fixtures = [(black, line) for line in openings for black in ("current", "opponent")]
    with checkpoint(getattr(options, "checkpoint", None), {**config, **engines}) as db:
        for index, game in enumerate(saved_games(db, len(fixtures))):
            black, opening = fixtures[index]
            games.append(replay_game(game, black, opening, options))
        if games and progress:
            progress(len(games), len(fixtures), True)
        for index in range(len(games), len(fixtures)):
            black, opening = fixtures[index]
            with load_engine(CURRENT, "current") as a, load_engine(options.opponent, "opponent") as b:
                players = {"current": Player(a, **settings["current"]),
                           "opponent": Player(b, **settings["opponent"])}
                game = play(players, black, opening, options)
                for role, path in paths.items():
                    check_build(path, players[role].package, engines[role])
            save_game(db, index, game)
            games.append(game)
            if progress:
                progress(len(games), len(fixtures), False)
            # Dynamic module objects and their large move caches form cycles.
            # Collect between games, outside either player's timed search.
            del players, a, b
            gc.collect()

    results = Counter(game["result"] for game in games)
    report = {
        **config,
        "paired": summarize_pairs(games),
        "current_results": {key: results[key] for key in ("win", "draw", "loss", "unresolved")},
        "games": games,
    }
    for role, info in engines.items():
        samples = [m for game in games for m in game["moves"] if m["player"] == role]
        total = len(samples)
        report[role] = {
            **info,
            "lmr_reductions": sum(m["lmr_reductions"] for m in samples),
            "lmr_researches": sum(m["lmr_researches"] for m in samples),
            "moves": total, "nodes": sum(m["nodes"] for m in samples),
            "qnodes": sum(m["qnodes"] for m in samples),
            "timeouts": sum(m["timed_out"] for m in samples),
            "mean_depth": round(sum(m["depth"] for m in samples) / total, 3) if total else None,
            "mean_ms": round(sum(m["elapsed_ms"] for m in samples) / total, 3) if total else None,
        }
    return report


def show_progress(done, total, restored):
    action = "Restored" if restored else "Completed"
    print(f"{action} {done}/{total} games", file=sys.stderr, flush=True)


def write_report(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    output = NamedTemporaryFile(dir=path.parent, suffix=".pending", mode="w", encoding="utf-8",
                                newline="\n", delete=False)
    pending = Path(output.name)
    try:
        with output:
            output.write(text)
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--opponent", type=Path, default=CURRENT, help="trusted engine package directory")
    parser.add_argument("--profile", default="paper_2022")
    parser.add_argument("--lmr", action="store_true", help="enable LMR for the current player only")
    parser.add_argument("--native", action="store_true", help="require C++ for the current player only")
    parser.add_argument("--opponent-profile", help="default: same as --profile")
    parser.add_argument("--opponent-native", action="store_true", help="require C++ for the opponent")
    parser.add_argument("--opponent-lmr", action="store_true", help="enable LMR for the opponent")
    parser.add_argument("--depth", type=int, default=2, help="base depth, before engine endgame bonuses")
    parser.add_argument("--no-endgame-bonus", dest="endgame_bonus", action="store_false",
                        help="use the same target depth in all phases for both players")
    parser.add_argument("--time-ms", type=int, default=50, help="budget per search")
    parser.add_argument("--max-plies", type=int, default=120, help="AI moves per game after opening")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--openings", type=int, choices=range(1, len(OPENINGS) + 1),
                       default=len(OPENINGS), help="number of built-in openings (default: all)")
    group.add_argument("--pairs", type=int, help="generate 1–1000 distinct openings, two games each")
    parser.add_argument("--seed", type=int, help="opening seed for --pairs (default: 0)")
    parser.add_argument("--opening-plies", type=int, help="moves per generated opening (default: 8)")
    parser.add_argument("--output", type=Path, help="UTF-8 JSON file, defaults to stdout")
    parser.add_argument("--markdown", type=Path, help="also save a Chinese Markdown summary")
    parser.add_argument("--checkpoint", type=Path, help="save or resume games in a local SQLite file")
    options = parser.parse_args()
    if min(options.depth, options.time_ms, options.max_plies) < 1:
        parser.error("depth, time-ms and max-plies must be positive")
    options.opponent_profile = options.opponent_profile or options.profile
    try:
        outputs = [p.resolve() for p in (options.output, options.markdown, options.checkpoint) if p]
        if len(set(outputs)) != len(outputs):
            parser.error("--output, --markdown and --checkpoint require distinct paths")
        report = run(options, progress=show_progress if options.checkpoint or options.pairs else None)
        if options.output:
            write_report(options.output, json.dumps(report, indent=2) + "\n")
            del report["games"]
        if options.markdown:
            write_report(options.markdown, render_summary(report))
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as error:
        parser.exit(1, json.dumps({"error": str(error)}) + "\n")
    except KeyboardInterrupt:
        parser.exit(130, "Match interrupted.\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
