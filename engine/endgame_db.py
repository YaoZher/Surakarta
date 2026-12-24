"""Exact two- to four-man Surakarta endings, normalized to the player on move.

Each signed byte is zero for a draw or +/-(distance + 1) for a win/loss.
Distance counts plies to the next capture or game end under optimal play:
the winning side minimizes it and the losing side maximizes it.
"""
from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
from math import comb
from pathlib import Path
from typing import TYPE_CHECKING
import zlib

from .board import BoardState, opponent
from .move import Move
from .zobrist import hash_board

if TYPE_CHECKING:
    from .search import SearchLimits


DATA = Path(__file__).parent / "data" / "endgame4.bin"
SCORE = 500_000
OFFSETS = (0, 0, 0, 1260, 44100)
SIZE = sum(comb(36, n) * ((1 << n) - 2) for n in range(2, 5))
DIGEST = "869f8302a2fa99d326b28769e6e1d6090cdfda1022df2aa199da262e46bff004"
MAX_DISTANCE = 8


def index(own: int, other: int) -> int:
    """Combinadic rank of occupied squares, then a nonmonochrome color mask."""
    bits = own | other
    rank = colors = size = 0
    while bits:
        bit = bits & -bits
        if bit & own:
            colors |= 1 << size
        size += 1
        rank += comb(bit.bit_length() - 1, size)
        bits ^= bit
    return OFFSETS[size] + rank * ((1 << size) - 2) + colors - 1


def decode(blob: bytes) -> memoryview:
    stream = zlib.decompressobj()
    raw = stream.decompress(blob, SIZE + 1)
    if not stream.eof or stream.unused_data or len(raw) != SIZE or sha256(raw).hexdigest() != DIGEST:
        raise ValueError("Invalid Surakarta endgame database")
    return memoryview(raw).cast("b")


@lru_cache(maxsize=1)
def _load() -> memoryview | None:
    try:
        return decode(DATA.read_bytes())
    except (OSError, ValueError, zlib.error):
        return None


def _entry(data, board):
    side = board.side_to_move
    return data[index(board.bits(side), board.bits(opponent(side)))]


def _effective(code, remaining):
    # A final quiet move that blocks all replies wins even on the last ply.
    # A capture resets the clock. A longer forced line is now drawable.
    return 0 if remaining is not None and abs(code) - 1 > remaining else code


def lookup(board: BoardState, limits: SearchLimits) -> tuple[Move, int] | None:
    """Return a legal outcome-preserving move or decline to guess.

    Full history excludes the current root. A capture makes every earlier
    position unreachable. With no prior double visit in the remaining suffix,
    a decisive line strictly decreases distance until capture or game end, so
    it cannot create a third occurrence. Draws can only end earlier.
    """
    if not board.black_bits or not board.red_bits or (board.black_bits | board.red_bits).bit_count() > 4:
        return None
    quiet, limit = limits.no_capture_plies, limits.no_capture_limit
    if quiet < 0 or limit < 0 or (limit and (limit < MAX_DISTANCE or quiet >= limit)):
        return None
    history = limits.full_history
    suffix = history[-quiet:] if quiet else ()
    if len(set(suffix)) != len(suffix) or history.count(hash_board(board)) >= 2:
        return None
    data = _load()
    if data is None:
        return None
    remaining = limit - quiet if limit else None
    code = _effective(_entry(data, board), remaining)
    for move in board.legal_moves():
        child = board.apply(move)
        if not child.bits(child.side_to_move):
            value = 2
        else:
            reply = _entry(data, child)
            if reply == 0:
                value = 0
            else:
                magnitude = 2 if move.is_capture else abs(reply) + 1
                value = magnitude if reply < 0 else -magnitude
        if _effective(value, remaining) != code:
            continue
        if code and not move.is_capture and history.count(hash_board(child)) >= 2:
            return None
        return move, (SCORE if code > 0 else -SCORE if code < 0 else 0)
    return None
