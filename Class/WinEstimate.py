"""Calibrated, local W/D/L estimates. Never call the playing engine or its clock."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
import math
from pathlib import Path

from engine import BoardState, Color, opponent
from engine.endgame_db import lookup
from engine.eval_config import get_eval_weights
from engine.evaluate import evaluate, safe_target_count
from engine.search import SearchLimits
from engine.zobrist import hash_board


FEATURES = ("bias", "material", "abs_material", "score", "abs_score", "mobility",
            "safe", "enemy_safe", "captures", "attacked", "progress", "late",
            "late_material", "late_score", "quiet", "repeat", "one_ply", "abs_one_ply")
WEIGHTS = get_eval_weights("tuned_2026")
MODEL = Path(__file__).with_name("win_model.json")


@dataclass(frozen=True, slots=True)
class Estimate:
    black: float
    draw: float
    red: float
    source: str


def certain(winner, source):
    return Estimate(float(winner == Color.BLACK), float(winner is None),
                    float(winner == Color.RED), source)


def sample(board, history, quiet, limit):
    """Return either a rule-based result or a fixed-length side-to-move feature vector."""
    side = board.side_to_move
    enemy = opponent(side)
    repetitions = history.count(hash_board(board))
    end = board.outcome(occurrences=1 + repetitions, no_capture_plies=quiet, no_capture_limit=limit)
    if end is not None:
        return certain(end.winner, "terminal")
    own = board.count(side)
    other = board.count(enemy)
    moves = board.legal_moves()
    children = [(m, board.apply(m)) for m in moves]
    if any(child.winner() == side for _, child in children):
        return certain(side, "forced")
    if own + other <= 4:
        hit = lookup(board, SearchLimits(full_history=tuple(history), no_capture_plies=quiet,
                                         no_capture_limit=limit))
        if hit:
            score = hit[1]
            return certain(side if score > 0 else enemy if score < 0 else None, "endgame")

    replies = board.legal_moves(enemy)
    attacks = [m for m in moves if m.is_capture]
    threats = [m for m in replies if m.is_capture]
    static = evaluate(board, weights=WEIGHTS, no_capture_plies=quiet,
                      my_moves=moves, enemy_moves=replies) / 1500
    delta = own - other
    advance = (24 - own - other) / 20
    late = max(0, 12 - own - other) / 8
    q = min(1.0, quiet / limit) if limit else 0.0

    def after(move, child):
        n = 0 if move.is_capture else quiet + 1
        if (limit and n >= limit) or (not move.is_capture and history.count(hash_board(child)) >= 2):
            return 0
        return -evaluate(child, weights=WEIGHTS, no_capture_plies=n)

    best = max(after(m, c) for m, c in children) / 1500
    return (1., delta, abs(delta), static, abs(static), (len(moves) - len(replies)) / 10,
            safe_target_count(board, side, attacks), safe_target_count(board, enemy, threats),
            len(attacks), len(threats), advance, late, delta * advance, static * advance,
            q * 4, int(bool(repetitions)), best, abs(best))


@lru_cache(maxsize=1)
def model():
    obj = json.loads(MODEL.read_text(encoding="utf-8"))
    rows = obj["coefficients"]
    if (tuple(obj["features"]) != FEATURES or len(rows) != 3
            or not all(len(row) == len(FEATURES) and all(map(math.isfinite, row)) for row in rows)):
        raise ValueError("Invalid probability model")
    return rows


def predict(vector, rows):
    logits = [sum(w * x for w, x in zip(row, vector)) for row in rows]
    top = max(logits)
    values = [math.exp(z - top) for z in logits]
    total = sum(values)
    # Reserve 100% for adjudication, immediate wins and solved endings.
    return tuple(.01 + .97 * x / total for x in values)


def estimate(board: BoardState, *, history=(), quiet=0, limit=80) -> Estimate:
    """History excludes the current position. No external service or mutable AI state."""
    value = sample(board, tuple(history), quiet, limit)
    if isinstance(value, Estimate):
        return value
    own, draw, other = predict(value, model())
    if board.side_to_move == Color.RED:
        own, other = other, own
    return Estimate(own, draw, other, "estimate")
