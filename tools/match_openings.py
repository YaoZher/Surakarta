"""Generate paired-match starting positions with the current referee's rules."""
from __future__ import annotations

from random import Random

from engine import BoardState, Color, Move


def notation(move: Move) -> str:
    return "".join(f"{chr(65 + col)}{row + 1}" for row, col in (move.start, move.end))


def generated_openings(count: int, plies: int, seed: int) -> tuple[tuple[str, ...], ...]:
    """Sample nonrepeating lines ending with equal material, one per mirror pair."""
    if not 1 <= count <= 1000:
        raise ValueError("generated opening count must be between 1 and 1000")
    if not 1 <= plies <= 32:
        raise ValueError("opening length must be between 1 and 32 plies")

    rng = Random(str(seed))
    openings = []
    seen = set()
    # Very short lines can exhaust all available positions.
    for _ in range(max(128, count * 32)):
        board = BoardState.initial()
        visited = {(board.cells, board.side_to_move)}
        moves = []
        for _ in range(plies):
            # Use the stable random() stream and ignore move generator ordering.
            legal = sorted(board.legal_moves(), key=lambda m: (m.start, m.end))
            move = legal[int(rng.random() * len(legal))]
            board = board.apply(move)
            position = board.cells, board.side_to_move
            # Reject any repetition. Even 32 quiet plies cannot trigger the 80-ply draw.
            if position in visited or board.is_terminal():
                break
            visited.add(position)
            moves.append(notation(move))
        else:
            if board.count(Color.BLACK) != board.count(Color.RED):
                continue
            # Fixed length implies a common side to move. Only left-right
            # reflection preserves both the initial colors and their turn.
            key = min(board.cells, tuple(row[::-1] for row in board.cells))
            if key in seen:
                continue
            seen.add(key)
            openings.append(tuple(moves))
            if len(openings) == count:
                return tuple(openings)
    raise ValueError(
        f"found only {len(openings)} of {count} distinct equal-material openings "
        f"at {plies} plies. Request fewer openings or a longer line."
    )
