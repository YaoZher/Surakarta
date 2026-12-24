"""Opt-in, paired games against DeepSeek. Use --verify FILE for a free offline replay."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from getpass import getpass
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import median
import sys
from threading import Event

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import engine
import engine.search
from engine.deepseek import DeepSeekError, DeepSeekPlayer, PRICES, PROMPT_VERSION
from engine.zobrist import hash_board
from tools.ai_match import (CURRENT, Player, describe_engine, generated_openings, notation,
                            play, replay_game, write_report)
from tools.match_stats import summarize_pairs

INTERRUPTIONS = {"budget", "auth", "config", "invalid_move", "invalid_response",
                 "network", "rate_limit", "cancelled"}


class Remote:
    def __init__(self, client, cancel):
        self.client, self.cancel = client, cancel
        self.board = engine.BoardState.initial()
        self.history = []
        self.moves = []

    def choose(self, options, quiet):
        return self.client.decide(self.board, quiet=quiet, history=self.history, cancel=self.cancel)

    def advance(self, move):
        self.history.append(hash_board(self.board))
        self.moves.append(notation(move))
        self.board = self.board.apply(move)


def fixture(client, cancel, options, black, opening):
    remote = Remote(client, cancel)
    local = Player(engine, "paper_2022", native=options.native)
    try:
        return play({"current": local, "opponent": remote}, black, opening, options)
    except DeepSeekError as exc:
        if exc.code in {"budget", "auth", "config"}:
            cancel.set()
        return {"black": black, "red": "opponent" if black == "current" else "current",
                "opening": opening, "result": "unresolved", "reason": exc.code,
                "prefix": remote.moves[len(opening):], "moves": []}


def summary(games):
    counts = Counter(g["result"] for g in games)
    result = {"local": dict(counts), "paired": summarize_pairs(games)}
    for role in ("current", "opponent"):
        samples = [row["elapsed_ms"] for g in games for row in g["moves"] if row["player"] == role]
        result[role] = {"moves": len(samples), "median_ms": median(samples) if samples else None}
    return result


def run(options, client):
    openings = generated_openings(options.pairs, 8, options.seed)
    jobs = [(color, line) for line in openings for color in ("current", "opponent")]
    desc = describe_engine(CURRENT, "local", {"profile": "paper_2022", "lmr": False,
                                              "native": options.native})
    config = {"depth": options.depth, "time_ms": options.time_ms, "endgame_bonus": True,
              "max_plies": options.max_plies, "pairs": options.pairs, "seed": options.seed,
              "opening_plies": 8, "current": desc, "opponent": client.model,
              "thinking": client.thinking, "prompt_version": PROMPT_VERSION,
              "budget_cny": client.budget_cny,
              "adapter_sha256": sha256((CURRENT / "deepseek.py").read_bytes()).hexdigest()}
    cancel = Event()
    finished = {}
    report = {"config": config}
    with ThreadPoolExecutor(max_workers=options.workers) as pool:
        pending = {pool.submit(fixture, client, cancel, options, *job): i
                   for i, job in enumerate(jobs)}
        try:
            for future in as_completed(pending):
                i = pending[future]
                game = finished[i] = future.result()
                games = [finished[j] for j in sorted(finished)]
                report.update(games=games, indices=sorted(finished), usage=client.usage())
                if len(games) == len(jobs):
                    report["summary"] = summary(games)
                write_report(options.output, json.dumps(report, indent=2) + "\n")
                print(f'{i+1}/{len(jobs)} local={game["result"]} {game["reason"]} '
                      f'plies={len(game["moves"])} CNY<~{client.spent_cny:.4f}', flush=True)
        except BaseException:
            cancel.set()
            raise
    return report


def verify(report):
    """Replay completed games and check both the declared pairing and the verdict."""
    config = report["config"]
    options = argparse.Namespace(**config)
    openings = generated_openings(options.pairs, options.opening_plies, options.seed)
    jobs = [(color, line) for line in openings for color in ("current", "opponent")]
    games = report["games"]
    if report["indices"] != list(range(len(jobs))) or len(games) != len(jobs):
        raise ValueError("incomplete report")
    for game, (black, opening) in zip(games, jobs):
        if "prefix" in game:
            red = "opponent" if black == "current" else "current"
            if (game["result"] != "unresolved" or game["black"] != black
                    or game["red"] != red or game["reason"] not in INTERRUPTIONS
                    or not isinstance(game["prefix"], list)
                    or len(game["prefix"]) >= options.max_plies
                    or tuple(game["opening"]) != opening or game["moves"]):
                raise ValueError("invalid interrupted game")
            board = engine.BoardState.initial()
            counts = Counter({(board.cells, board.side_to_move): 1})
            quiet = 0
            for token in [*opening, *game["prefix"]]:
                legal = {notation(m): m for m in board.legal_moves()}
                if token not in legal:
                    raise ValueError("invalid prefix")
                move = legal[token]
                board = board.apply(move)
                quiet = 0 if move.is_capture else quiet + 1
                key = (board.cells, board.side_to_move)
                counts[key] += 1
                if board.outcome(occurrences=counts[key], no_capture_plies=quiet):
                    raise ValueError("interruption after game ended")
            if (black if board.side_to_move == engine.Color.BLACK else red) != "opponent":
                raise ValueError("interruption on wrong turn")
        else:
            replay_game(game, black, opening, options)
    if summary(games) != report["summary"]:
        raise ValueError("inconsistent summary")
    return report["summary"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true", help="send chess positions and incur API charges")
    mode.add_argument("--verify", type=Path, help="replay a JSON report without calling DeepSeek")
    parser.add_argument("--ask-key", action="store_true", help="read a hidden API key from the terminal")
    parser.add_argument("--model", choices=tuple(PRICES), default="deepseek-flash")
    parser.add_argument("--thinking", action="store_true", help="low reasoning effort, 8192 output tokens")
    parser.add_argument("--budget-cny", default="2", help="estimated CNY ceiling for this invocation")
    parser.add_argument("--pairs", type=int, default=2)
    parser.add_argument("--seed", type=int, default=20261224)
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=1)
    parser.add_argument("--depth", type=int, choices=range(1, 13), default=5)
    parser.add_argument("--time-ms", type=int, default=5000)
    parser.add_argument("--max-plies", type=int, default=240)
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    try:
        if options.verify:
            result = verify(json.loads(options.verify.read_text(encoding="utf-8")))
        else:
            if not options.output or options.output.exists():
                parser.error("provide a new --output FILE")
            if min(options.max_plies, options.time_ms) < 1:
                parser.error("time and max plies must be positive")
            if options.ask_key and not sys.stdin.isatty():
                parser.error("--ask-key requires an interactive terminal")
            key = getpass("DeepSeek API key: ") if options.ask_key else os.getenv("DEEPSEEK_API_KEY", "")
            client = DeepSeekPlayer(key.strip(), model=options.model, budget_cny=options.budget_cny,
                                    thinking=options.thinking, timeout=120 if options.thinking else 30)
            report = run(options, client)
            result = verify(report)
        print(json.dumps(result, ensure_ascii=False))
        if result["local"].get("unresolved"):
            parser.exit(2, "Unresolved games were excluded from paired scoring.\n")
    except (OSError, DeepSeekError, ValueError, RuntimeError, KeyError, TypeError, IndexError) as error:
        parser.exit(1, f"Match failed: {error}\n")


if __name__ == "__main__":
    main()
