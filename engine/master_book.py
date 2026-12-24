"""Verified, history-specific standard opening prefixes and their horizontal reflections."""
from __future__ import annotations

from dataclasses import asdict
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path

from .board import BoardState
from .eval_config import get_eval_weights
from .move import Move
from .zobrist import hash_board


BOOK_PATH = Path(__file__).with_name("data") / "openings.json"
MAX_PREFIX = 6
_REFLECT = str.maketrans("ABCDEF", "FEDCBA")


def _token(move: Move) -> str:
    return "".join(chr(65 + c) + str(r + 1) for r, c in (move.start, move.end))


def _key(board, history, quiet):
    # Pygame recreates BoardState from its cells after each move, resetting board.ply.
    return board.black_bits, board.red_bits, board.side_to_move, history, quiet


def validate(payload):
    """Reconstruct every prefix under the current rules, including its reflected line."""
    metadata, entries = payload["metadata"], payload["entries"]
    if (payload["format"] != 1 or metadata["profile"] != "tuned_2026"
            or metadata["weights"] != asdict(get_eval_weights("tuned_2026"))
            or metadata["no_capture_limit"] != 80 or metadata["backend"] != "native"
            or metadata["symmetry"] != "left-right" or not isinstance(entries, list)
            or metadata["entries_sha256"] != sha256(
                json.dumps(entries, separators=(",", ":")).encode()).hexdigest()):
        raise ValueError("Incompatible opening book")

    # Entries are ordered from the root outwards. Requiring every parent prevents
    # disconnected or fabricated prefixes from being treated as reachable positions.
    parents, index = {}, {}
    counts = [0] * (MAX_PREFIX + 1)
    for prefix, token, score, depth, nodes in entries:
        line = tuple(prefix.split())
        if (len(line) > MAX_PREFIX or type(score) is not int or abs(score) > 1_000_000
                or type(depth) is not int or not 8 <= depth <= 10
                or type(nodes) is not int or nodes < 1):
            raise ValueError("Invalid opening analysis")
        for reflected in (False, True) if line else (False,):
            path = tuple(t.translate(_REFLECT) for t in line) if reflected else line
            if path:
                previous, history, quiet, moves = parents[path[:-1]]
                advance = moves[path[-1]]
                board = previous.apply(advance)
                quiet = 0 if advance.is_capture else quiet + 1
                history = history + (hash_board(previous),)
            else:
                board, history, quiet = BoardState.initial(), (), 0
            choices = {_token(move): move for move in board.legal_moves()}
            chosen = choices.get(token.translate(_REFLECT) if reflected else token)
            key = _key(board, history, quiet)
            if (key in index or chosen is None or hash_board(board) in history
                    or hash_board(board.apply(chosen)) in history or board.is_terminal()):
                raise ValueError("Duplicate, repeated, terminal or illegal opening")
            parents[path] = board, history, quiet, choices
            index[key] = chosen, score
            counts[len(line)] += 1
    if counts[:3] != [1, 16, 256] or counts != metadata["positions_by_ply"]:
        raise ValueError("Incomplete opening coverage")
    return index


@lru_cache(maxsize=1)
def _load():
    try:
        return validate(json.loads(BOOK_PATH.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        # A missing, stale or damaged optional resource must not cause a fallback move.
        return {}


def lookup(board: BoardState, limits) -> tuple[Move, int] | None:
    """Return the stored side-to-move score and legal move only for an exact prefix."""
    history = tuple(limits.full_history)
    if (len(history) > MAX_PREFIX or board.ply not in (0, len(history))
            or limits.no_capture_limit != 80 or len(set(history)) != len(history)
            or hash_board(board) in history):
        return None
    return _load().get(_key(board, history, limits.no_capture_plies))
