from __future__ import annotations

from dataclasses import replace
from functools import lru_cache

from .board import BOARD_MASK, BoardState, Color, opponent
from .eval_config import DEFAULT_EVAL_WEIGHTS, EvalWeights
from .move import Move
from .rules import in_bounds, quiet_move_count

WIN_SCORE = 1_000_000

POSITION_VALUES = (
    (20, 30, 45, 45, 30, 20),
    (30, 70, 55, 55, 70, 30),
    (45, 55, 90, 90, 55, 45),
    (45, 55, 90, 90, 55, 45),
    (30, 70, 55, 55, 70, 30),
    (20, 30, 45, 45, 30, 20),
)

# Li Dongxuan, Hu Wei, Wang Jingwen (2022), journal p.124, section 2.2.1.
# The article does not specify how material and this table were scaled.
# The factor 2 and the 50% trial blend are our parameters, not paper claims.
PAPER_POSITION_VALUES = (
    (5, 20, 20, 20, 20, 5),
    (20, 30, 50, 50, 30, 20),
    (20, 50, 40, 40, 50, 20),
    (20, 50, 40, 40, 50, 20),
    (20, 30, 50, 50, 30, 20),
    (5, 20, 20, 20, 20, 5),
)


@lru_cache(maxsize=101)
def blended_position_values(blend: int) -> tuple[tuple[int, ...], ...]:
    blend = max(0, min(100, int(blend)))
    if blend == 0:
        return POSITION_VALUES
    return tuple(tuple((old * (100 - blend) + 2 * new * blend) // 100
                       for old, new in zip(old_row, new_row))
                 for old_row, new_row in zip(POSITION_VALUES, PAPER_POSITION_VALUES))

INNER_RING = {(row, col) for row in (1, 4) for col in range(6)} | {
    (row, col) for col in (1, 4) for row in range(6)
}
OUTER_RING = {(row, col) for row in (2, 3) for col in range(6)} | {
    (row, col) for col in (2, 3) for row in range(6)
}
CENTER = {(2, 2), (2, 3), (3, 2), (3, 3)}


@lru_cache(maxsize=32)
def _position_rows(blend: int, inner: int, outer: int, center: int) -> tuple[tuple[int, ...], ...]:
    """Position and control points for the 64 possible six-bit rows per side."""
    tables = []
    for r, values in enumerate(blended_position_values(blend)):
        totals = [0]
        for c, value in enumerate(values):
            if (r, c) in INNER_RING:
                value += inner
            if (r, c) in OUTER_RING:
                value += outer
            if (r, c) in CENTER:
                value += center
            # Setting bit c adds this square to every subset of columns 0..c-1.
            totals += [before + value for before in totals]
        tables.append(tuple(totals))
    return tuple(tables)


def terminal_score(
    board: BoardState, ply: int = 0, *, occurrences: int = 1,
    no_capture_plies: int = 0, no_capture_limit: int = 80,
) -> int | None:
    result = board.outcome(occurrences=occurrences, no_capture_plies=no_capture_plies,
                           no_capture_limit=no_capture_limit)
    if result is None:
        return None
    if result.winner is None:
        return 0
    return WIN_SCORE - ply if result.winner == board.side_to_move else -WIN_SCORE + ply


def safe_target_count(board: BoardState, color: Color, captures: list[Move]) -> int:
    """Count targets with a legal capture that cannot be recaptured on its landing square."""
    if not captures:
        return 0
    if board.side_to_move != color:
        board = replace(board, side_to_move=color)
    safe = set()
    for move in captures:
        if move.end in safe:
            continue
        # Vacating a different source can open a different reply to the same target.
        if not any(reply.end == move.end for reply in board.apply(move).legal_captures()):
            safe.add(move.end)
    return len(safe)


def evaluate(
    board: BoardState,
    perspective: Color | None = None,
    *,
    repeated: bool = False,
    no_capture_plies: int = 0,
    my_moves: list[Move] | None = None,
    enemy_moves: list[Move] | None = None,
    weights: EvalWeights = DEFAULT_EVAL_WEIGHTS,
) -> int:
    """Return a zero-sum score from ``color``'s point of view.

    Search uses negamax, so swapping the two colors and the side to move must
    negate the evaluation.  The original implementation used separate
    positive and negative coefficients for mirrored features (for example,
    own capture opportunities versus enemy capture threats).  That made the
    leaf score depend on the absolute color and introduced a measurable
    first-player/second-player bias.  Mirrored features are now represented
    as signed differences with the mean of their legacy coefficients.
    """
    color = board.side_to_move if perspective is None else perspective
    enemy = opponent(color)
    attack_boost = min(max(no_capture_plies, 0), 80)
    position_rows = _position_rows(weights.paper_position_blend, weights.inner_ring_control,
                                   weights.outer_ring_control, weights.center_control)

    capture_weight = (weights.capture_opportunity + weights.enemy_capture_threat) // 2
    capture_attack_weight = (
        weights.capture_attack_boost + weights.enemy_capture_attack_boost
    ) // 2
    target_weight = (weights.target_diversity + weights.enemy_target_threat) // 2
    threatened_piece_weight = (
        weights.own_piece_under_threat + weights.enemy_piece_under_threat
    ) // 2

    own_bits, enemy_bits = board.bits(color), board.bits(enemy)
    own_count, enemy_count = own_bits.bit_count(), enemy_bits.bit_count()
    material = own_count - enemy_count
    score = material * weights.piece_value

    empty = BOARD_MASK ^ (own_bits | enemy_bits)
    if my_moves is None:
        my_captures = board.legal_captures(color)
        my_mobility = quiet_move_count(own_bits, empty) + len(my_captures)
    else:
        my_captures = [move for move in my_moves if move.is_capture]
        my_mobility = len(my_moves)
    if enemy_moves is None:
        enemy_captures = board.legal_captures(enemy)
        enemy_mobility = quiet_move_count(enemy_bits, empty) + len(enemy_captures)
    else:
        enemy_captures = [move for move in enemy_moves if move.is_capture]
        enemy_mobility = len(enemy_moves)
    mobility_delta = my_mobility - enemy_mobility
    score += mobility_delta * weights.mobility
    capture_delta = len(my_captures) - len(enemy_captures)
    score += capture_delta * (capture_weight + attack_boost * capture_attack_weight)

    my_targets = {move.end for move in my_captures}
    enemy_targets = {move.end for move in enemy_captures}
    target_delta = len(my_targets) - len(enemy_targets)
    score += target_delta * (target_weight + attack_boost * weights.target_attack_boost)

    # Legal captures always target the opposing side. Preserve the occupancy
    # check for callers that supply their own move lists.
    threatened_delta = target_delta
    if my_moves is not None or enemy_moves is not None:
        threatened_delta = (
            sum(1 for sq in my_targets if in_bounds(sq) and board.at(sq) == enemy)
            - sum(1 for sq in enemy_targets if in_bounds(sq) and board.at(sq) == color)
        )
    score += threatened_delta * threatened_piece_weight
    if weights.safe_target:
        score += weights.safe_target * (
            safe_target_count(board, color, my_captures)
            - safe_target_count(board, enemy, enemy_captures)
        )
    for row in position_rows:
        score += row[own_bits & 63] - row[enemy_bits & 63]
        own_bits >>= 6
        enemy_bits >>= 6

    if own_count <= 3 or enemy_count <= 3:
        score += material * weights.endgame_material
        score += capture_delta * weights.endgame_capture_delta
    if no_capture_plies >= 40:
        score += mobility_delta * weights.long_no_capture_mobility
        score += target_delta * weights.long_no_capture_target

    # A repeated position is a draw condition, not an advantage for the side
    # to move.  Search handles repetition as a dedicated terminal condition;
    # omitting an asymmetric leaf penalty keeps this function zero-sum.

    return score
