from __future__ import annotations

import random
from functools import lru_cache

from .board import BoardState, Color

_RNG = random.Random(20260709)
_PIECE_KEYS = {
    Color.BLACK: [[_RNG.getrandbits(64) for _ in range(6)] for _ in range(6)],
    Color.RED: [[_RNG.getrandbits(64) for _ in range(6)] for _ in range(6)],
}
_SIDE_KEY = _RNG.getrandbits(64)


@lru_cache(maxsize=6 * 3**6)
def _row_key(row: int, cells: tuple[Color, ...]) -> int:
    """Only 3**6 arrangements per row. A move changes at most two rows."""
    key = 0
    for col, piece in enumerate(cells):
        if piece in (Color.BLACK, Color.RED):
            key ^= _PIECE_KEYS[piece][row][col]
    return key


def hash_board(board: BoardState) -> int:
    key = _SIDE_KEY if board.side_to_move == Color.RED else 0
    for row, cells in enumerate(board.cells):
        key ^= _row_key(row, cells)
    return key
