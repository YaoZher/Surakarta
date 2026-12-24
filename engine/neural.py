"""Small integer residual evaluator, shared with native/evaluation.hpp.

Two passes share the same ReLU weights. Exchanging the two players only
negates the signed channels and the correction, including after rounding.
"""
from __future__ import annotations
from functools import lru_cache
import json
from pathlib import Path

from .board import BOARD_MASK, BoardState, opponent
from .eval_config import get_eval_weights
from .evaluate import evaluate
from .rules import quiet_move_count

MODEL_PATH = Path(__file__).with_name("data") / "value_net.json"
FEATURES = ("material", "mobility", "captures", "targets", "corners",
            "inner_diagonal", "center", "near_corner", "pieces", "all_moves",
            "all_captures", "quiet")
HIDDEN = 16
DIVISOR = 1024
CAP = 800
BASE = get_eval_weights("tuned_2026")


def orbit(a, b):
    return sum(1 << (6 * r + c) for r in range(6) for c in range(6)
               if sorted([min(r, 5-r), min(c, 5-c)]) == [a, b])


MASKS = tuple(orbit(*pair) for pair in ((0, 0), (1, 1), (2, 2), (0, 1)))


def features(board: BoardState, quiet: int):
    side = board.side_to_move
    other = opponent(side)
    own, enemy = board.bits(side), board.bits(other)
    vacant = BOARD_MASK ^ (own | enemy)
    a, b = board.legal_captures(side), board.legal_captures(other)
    ca, cb = len(a), len(b)
    ma, mb = quiet_move_count(own, vacant) + ca, quiet_move_count(enemy, vacant) + cb
    return (own.bit_count() - enemy.bit_count(), ma - mb, ca - cb,
            len({m.end for m in a}) - len({m.end for m in b}),
            *((own & mask).bit_count() - (enemy & mask).bit_count() for mask in MASKS),
            own.bit_count() + enemy.bit_count(), ma + mb, ca + cb, max(0, min(quiet, 40)))


def validate(net):
    if (not isinstance(net, dict) or net.get("format") != 1
            or net.get("features") != list(FEATURES) or net.get("divisor") != DIVISOR
            or net.get("cap") != CAP or net.get("base") != BASE.to_dict()):
        raise ValueError("Incompatible value network")
    w, b, v = (net.get(k) for k in ("w", "b", "v"))
    if (not isinstance(w, list) or len(w) != len(FEATURES) or
            not all(isinstance(row, list) and len(row) == HIDDEN
                    and all(type(x) is int and abs(x) <= 32767 for x in row)
                    for row in [*w, b, v])):
        raise ValueError("Invalid value network dimensions or parameters")
    # Even synthetic boards have at most 36 pieces, 8 quiet directions and
    # 4 capture rays per piece. Bound all intermediate signed-32-bit sums.
    limits = (36, 432, 144, 36, 4, 4, 4, 8, 36, 432, 144, 40)
    bound = sum(abs(v[j]) * (abs(b[j]) + sum(abs(row[j]) * lim for lim, row in zip(limits, w)))
                for j in range(HIDDEN))
    if bound >= 2**31:
        raise ValueError("Value network exceeds integer accumulator")
    return net


@lru_cache(maxsize=1)
def load_model():
    return validate(json.loads(MODEL_PATH.read_text(encoding="utf-8")))


def residual(x, net):
    w, b, v = net["w"], net["b"], net["v"]
    total = 0
    for j in range(HIDDEN):
        d = sum(x[i] * w[i][j] for i in range(8))
        u = b[j] + sum(x[i] * w[i][j] for i in range(8, 12))
        total += v[j] * (max(0, u + d) - max(0, u - d))
    amount = min(CAP, abs(total) // DIVISOR)
    return amount if total >= 0 else -amount


def evaluate_neural(board: BoardState, *, no_capture_plies=0, weights=BASE):
    if weights != BASE:
        raise ValueError("The residual model requires tuned_2026")
    return (evaluate(board, no_capture_plies=no_capture_plies, weights=weights)
            + residual(features(board, no_capture_plies), load_model()))
