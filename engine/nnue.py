"""Integer evaluator with two incrementally updated piece-square accumulators."""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path

from .board import BoardState, opponent
from .evaluate import evaluate
from . import neural
from .neural import BASE


MODEL_PATH = Path(__file__).with_name("data") / "nnue.json"
HIDDEN = 64
DIVISOR = 1024
CAP = 1600
FEATURES = neural.FEATURES + ("orthogonal_pairs", "diagonal_pairs",
                              "orthogonal_contacts", "diagonal_contacts")
_LEFT = sum(1 << (6 * r) for r in range(6))
_RIGHT = _LEFT << 5


def _pairs(bits: int) -> tuple[int, int]:
    # Count right, down and the two downward diagonals once per square.
    # Mask the starting column to prevent horizontal wrap across ranks.
    east = bits & ~_RIGHT
    west = bits & ~_LEFT
    return ((east & (bits >> 1)).bit_count() + (bits & (bits >> 6)).bit_count(),
            (east & (bits >> 7)).bit_count() + (west & (bits >> 5)).bit_count())


def features(board: BoardState, quiet: int):
    side = board.side_to_move
    own, enemy = board.bits(side), board.bits(opponent(side))
    a, b = _pairs(own)
    c, d = _pairs(enemy)
    both, diagonal = _pairs(own | enemy)
    return (*neural.features(board, quiet), a - c, b - d, both - a - c, diagonal - b - d)


def _validate(net, version, names, width):
    if (not isinstance(net, dict) or type(net.get("format")) is not int or net["format"] != version
            or net.get("features") != list(names) or net.get("base") != BASE.to_dict()
            or net.get("cap") != CAP or net.get("divisor") != DIVISOR):
        raise ValueError("Incompatible NNUE model")
    psq, w, b, v = (net.get(name) for name in ("psq", "w", "b", "v"))
    # At most 36 occupied squares. Even 36*12 legal actions and 36*4
    # captures per side fit comfortably in signed 32-bit activations with
    # these parameter bounds. The native output dot product uses int64.
    if (not isinstance(psq, list) or len(psq) != 72
            or not isinstance(w, list) or len(w) != len(names)
            or not all(isinstance(row, list) and len(row) == width and
                       all(type(n) is int and abs(n) <= 32767 for n in row)
                       for row in (*psq, *w, b, v))):
        raise ValueError("Invalid NNUE dimensions or integer parameters")
    return net


def validate(net):
    return _validate(net, 2, FEATURES, HIDDEN)


def expand_legacy(model):
    """Embed a 32-unit evaluator unchanged. New inputs and units start inactive."""
    _validate(model, 1, neural.FEATURES, 32)

    def widen(row):
        return row + [0] * (HIDDEN - 32)

    return validate(dict(format=2, features=list(FEATURES), base=BASE.to_dict(),
                         cap=CAP, divisor=DIVISOR,
                         psq=[widen(row) for row in model["psq"]],
                         w=[widen(row) for row in model["w"]] + [[0] * HIDDEN for _ in range(4)],
                         b=widen(model["b"]), v=widen(model["v"])))


@lru_cache(maxsize=1)
def load_model():
    return validate(json.loads(MODEL_PATH.read_text(encoding="utf-8")))


def _refresh(own_bits, enemy_bits, net):
    first = net["b"].copy()
    second = first.copy()
    for bits, a, b in ((own_bits, first, second), (enemy_bits, second, first)):
        while bits:
            k = (bits & -bits).bit_length() - 1
            bits &= bits - 1
            own, other = net["psq"][k], net["psq"][36 + k]
            for j in range(HIDDEN):
                a[j] += own[j]
                b[j] += other[j]
    return first, second


def _output(pair, x, net):
    if len(x) != len(FEATURES):
        raise ValueError("Expected 16 NNUE features")
    first, second = pair
    signed = [0] * HIDDEN
    shared = [0] * HIDDEN
    for i, (coefficient, row) in enumerate(zip(x, net["w"])):
        if coefficient:
            dest = signed if i < 8 or i in (12, 13) else shared
            for j, weight in enumerate(row):
                dest[j] += coefficient * weight
    total = sum(v * (max(0, a + u + d) - max(0, b + u - d))
                for v, a, b, u, d in zip(net["v"], first, second, shared, signed))
    amount = min(CAP, abs(total) // DIVISOR)
    return amount if total >= 0 else -amount


def residual(own_bits, enemy_bits, x, net):
    """Independent full refresh for direct evaluations and parity checks."""
    return _output(_refresh(own_bits, enemy_bits, net), x, net)


def evaluate_nnue(board: BoardState, *, no_capture_plies=0, weights=BASE):
    if weights != BASE:
        raise ValueError("NNUE requires tuned_2026")
    side = board.side_to_move
    return (evaluate(board, no_capture_plies=no_capture_plies, weights=weights)
            + residual(board.bits(side), board.bits(opponent(side)),
                       features(board, no_capture_plies), load_model()))


class Accumulators:
    """One pair per ply. A sibling overwrites only its own layer."""

    def __init__(self, board):
        self.net = load_model()
        side = board.side_to_move
        self.layers = [_refresh(board.bits(side), board.bits(opponent(side)), self.net)]

    def advance(self, ply, move):
        source = move.start[0] * 6 + move.start[1]
        dest = move.end[0] * 6 + move.end[1]
        rows = self.net["psq"]
        a, b = self.layers[ply]
        source_a, source_b = rows[source], rows[36 + source]
        dest_a, dest_b = rows[dest], rows[36 + dest]
        child_a = [x - y + z for x, y, z in zip(a, source_a, dest_a)]
        child_b = [x - y + z for x, y, z in zip(b, source_b, dest_b)]
        if move.is_capture:
            for j in range(HIDDEN):
                child_a[j] -= dest_b[j]
                child_b[j] -= dest_a[j]
        pair = child_b, child_a  # switch to the child player's perspective
        if len(self.layers) == ply + 1:
            self.layers.append(pair)
        else:
            self.layers[ply + 1] = pair

    def score(self, board, quiet, ply):
        return (evaluate(board, no_capture_plies=quiet, weights=BASE)
                + _output(self.layers[ply], features(board, quiet), self.net))
