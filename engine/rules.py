from __future__ import annotations

from functools import lru_cache

from .board import BOARD_MASK, SQUARE_BITS, BoardState, Color, opponent
from .move import Coord, Move


QUIET_DIRECTIONS: tuple[Coord, ...] = (
    (-1, -1),
    (-1, 0),
    (-1, 1),
    (0, -1),
    (0, 1),
    (1, -1),
    (1, 0),
    (1, 1),
)


def _quiet_table(start: Coord):
    """Map each possible pattern of occupied neighbors to ordered quiet moves."""
    r, c = start
    mask = 0
    choices = {0: ()}
    for dr, dc in QUIET_DIRECTIONS:
        row, col = r + dr, c + dc
        if 0 <= row < 6 and 0 <= col < 6:
            bit = SQUARE_BITS[row][col]
            mask |= bit
            move = Move(start, (row, col))
            # Build both cases for this neighbor, preserving direction order.
            blocked = {key | bit: moves for key, moves in choices.items()}
            choices = {key: moves + (move,) for key, moves in choices.items()}
            choices.update(blocked)
    return start, mask, choices


def _group_by_row(squares):
    """For each six-bit row, collect the entries of its occupied sources."""
    rows = []
    for offset in range(0, 36, 6):
        choices = [()]
        for entries in squares[offset:offset + 6]:
            choices += [previous + entries for previous in choices]
        rows.append(tuple(choices))
    return tuple(rows)


_QUIET_ROWS = _group_by_row([(_quiet_table(divmod(i, 6)),) for i in range(36)])

# Mask the edge columns before shifting so F1 never becomes adjacent to A2.
_CAN_MOVE_LEFT = BOARD_MASK ^ sum(row[0] for row in SQUARE_BITS)
_CAN_MOVE_RIGHT = BOARD_MASK ^ sum(row[5] for row in SQUARE_BITS)


def has_quiet_move(own: int, empty: int) -> bool:
    """Spread one column, then one row, to test all eight neighbors at once."""
    band = own | ((own & _CAN_MOVE_LEFT) >> 1) | ((own & _CAN_MOVE_RIGHT) << 1)
    return bool((band | (band >> 6) | (band << 6)) & empty)


def quiet_move_count(own: int, empty: int) -> int:
    """Count each direction separately: two pieces can reach the same square."""
    left = (own & _CAN_MOVE_LEFT) >> 1
    right = (own & _CAN_MOVE_RIGHT) << 1
    up = empty >> 6
    down = empty << 6
    return ((left & empty).bit_count() + (right & empty).bit_count()
            + (left & up).bit_count() + (own & up).bit_count() + (right & up).bit_count()
            + (left & down).bit_count() + (own & down).bit_count() + (right & down).bit_count())


INNER_LOOP: tuple[Coord, ...] = (
    (0, 1), (1, 1), (2, 1), (3, 1), (4, 1), (5, 1),
    (6, 0), (5, -1),
    (4, 0), (4, 1), (4, 2), (4, 3), (4, 4), (4, 5),
    (5, 6), (6, 5),
    (5, 4), (4, 4), (3, 4), (2, 4), (1, 4), (0, 4),
    (-1, 5), (0, 6),
    (1, 5), (1, 4), (1, 3), (1, 2), (1, 1), (1, 0),
    (0, -1), (-1, 0),
)

OUTER_LOOP: tuple[Coord, ...] = (
    (0, 2), (1, 2), (2, 2), (3, 2), (4, 2), (5, 2),
    (7, 0), (5, -2),
    (3, 0), (3, 1), (3, 2), (3, 3), (3, 4), (3, 5),
    (5, 7), (7, 5),
    (5, 3), (4, 3), (3, 3), (2, 3), (1, 3), (0, 3),
    (-2, 5), (0, 7),
    (2, 5), (2, 4), (2, 3), (2, 2), (2, 1), (2, 0),
    (0, -2), (-2, 0),
)

CAPTURE_LOOPS: tuple[tuple[Coord, ...], ...] = (INNER_LOOP, OUTER_LOOP)
RULE_CACHE_SIZE = 50_000


def in_bounds(coord: Coord) -> bool:
    row, col = coord
    return 0 <= row < 6 and 0 <= col < 6


def _build_capture_paths() -> dict[tuple[Coord, Coord], tuple[tuple[Coord, ...], ...]]:
    paths: dict[tuple[Coord, Coord], set[tuple[Coord, ...]]] = {}
    for loop in CAPTURE_LOOPS:
        starts = [coord for coord in loop if in_bounds(coord)]
        for start in starts:
            indices = [index for index, coord in enumerate(loop) if coord == start]
            for step in (1, -1):
                for start_index in indices:
                    index = start_index
                    passed_arc = False
                    blockers: list[Coord] = []
                    visited = 0
                    while visited < len(loop):
                        index = (index + step) % len(loop)
                        coord = loop[index]
                        visited += 1
                        if not in_bounds(coord):
                            passed_arc = True
                            continue
                        if coord == start:
                            continue
                        if passed_arc:
                            paths.setdefault((start, coord), set()).add(tuple(blockers))
                        blockers.append(coord)
    return {key: tuple(value) for key, value in paths.items()}


CAPTURE_PATHS: dict[tuple[Coord, Coord], tuple[tuple[Coord, ...], ...]] = _build_capture_paths()
CAPTURE_TARGETS: dict[Coord, tuple[Coord, ...]] = {
    start: tuple(sorted(end for source, end in CAPTURE_PATHS if source == start))
    for start in {source for source, _ in CAPTURE_PATHS}
}


# Each route stops at its first occupied square. A pre-arc blocker stops
# the ray too, but cannot be captured. The start becomes vacant in transit.
def _build_rays():
    """Combine the straight approach to the first arc into one blocker mask."""
    rays = [[] for _ in range(36)]
    for loop in CAPTURE_LOOPS:
        for index, start in enumerate(loop):
            if not in_bounds(start):
                continue
            for step in (-1, 1):
                arc = False
                blockers = 0
                ray = []
                for distance in range(1, len(loop)):
                    end = loop[(index + step * distance) % len(loop)]
                    if not in_bounds(end):
                        arc = True
                    elif end != start:
                        bit = SQUARE_BITS[end[0]][end[1]]
                        if arc:
                            ray.append((bit, Move(start, end, True)))
                        else:
                            blockers |= bit
                rays[6 * start[0] + start[1]].append((blockers, tuple(ray)))
    return tuple(tuple(group) for group in rays)


_CAPTURE_ROWS = _group_by_row(_build_rays())


def generate_legal_moves(board: BoardState, color: Color) -> list[Move]:
    if color == Color.BLACK:
        return list(_cached_legal_moves(board.black_bits, board.red_bits))
    if color == Color.RED:
        return list(_cached_legal_moves(board.red_bits, board.black_bits))
    return []


@lru_cache(maxsize=RULE_CACHE_SIZE)
def _cached_legal_moves(own: int, enemy: int) -> tuple[Move, ...]:
    """Visit pieces in row-major order, appending captures after quiet moves."""
    occupied = own | enemy
    captures = iter(_cached_legal_captures(own, enemy))
    capture = next(captures, None)
    moves: list[Move] = []
    for row in _QUIET_ROWS:
        for start, mask, choices in row[own & 63]:
            moves.extend(choices[occupied & mask])
            while capture and capture.start == start:
                moves.append(capture)
                capture = next(captures, None)
        own >>= 6
    return tuple(moves)


def legal_moves_cache_info():
    return _cached_legal_moves.cache_info()


def generate_legal_captures(board: BoardState, color: Color) -> list[Move]:
    if color == Color.BLACK:
        return list(_cached_legal_captures(board.black_bits, board.red_bits))
    if color == Color.RED:
        return list(_cached_legal_captures(board.red_bits, board.black_bits))
    return []


@lru_cache(maxsize=RULE_CACHE_SIZE)
def _cached_legal_captures(own: int, enemy: int) -> tuple[Move, ...]:
    occupied = own | enemy
    found = {}
    for row in _CAPTURE_ROWS:
        for blockers, ray in row[own & 63]:
            if blockers & occupied:
                continue
            for bit, move in ray:
                if bit & occupied:
                    if bit & enemy:
                        # Crossings can reach the same target via several arcs.
                        found[move.start, move.end] = move
                    break
        own >>= 6
    return tuple(found[key] for key in sorted(found)) if found else ()


def capture_cache_info():
    return _cached_legal_captures.cache_info()


def capture_cache_clear() -> None:
    _cached_legal_captures.cache_clear()


def legal_moves_cache_clear() -> None:
    _cached_legal_moves.cache_clear()


def clear_rule_caches() -> None:
    """Clear both bounded move caches between independent benchmark games."""
    legal_moves_cache_clear()
    capture_cache_clear()


def can_capture(board: BoardState, start: Coord, end: Coord) -> bool:
    moving = board.at(start)
    target = board.at(end)
    if moving not in (Color.BLACK, Color.RED) or target != opponent(moving):
        return False
    for blockers in CAPTURE_PATHS.get((start, end), ()):
        if all(board.at(coord) == Color.EMPTY for coord in blockers):
            return True
    return False


def find_capture_route(board: BoardState, start: Coord, end: Coord) -> tuple[Coord, ...] | None:
    """Return one clear loop route, including out-of-board arc control points."""
    moving = board.at(start)
    target = board.at(end)
    if moving not in (Color.BLACK, Color.RED) or target != opponent(moving):
        return None

    for loop in CAPTURE_LOOPS:
        for start_index in (index for index, coord in enumerate(loop) if coord == start):
            for step in (1, -1):
                index = start_index
                route: list[Coord] = [start]
                passed_arc = False
                visited = 0
                while visited < len(loop):
                    index = (index + step) % len(loop)
                    coord = loop[index]
                    route.append(coord)
                    visited += 1
                    if not in_bounds(coord):
                        passed_arc = True
                        continue
                    if coord == end:
                        if passed_arc:
                            return tuple(route)
                        break
                    if coord == start:
                        continue
                    if board.at(coord) != Color.EMPTY:
                        break
    return None


def _loop_path_clear(board: BoardState, loop: tuple[Coord, ...], start: Coord, end: Coord, step: int) -> bool:
    indices = [index for index, coord in enumerate(loop) if coord == start]
    for start_index in indices:
        index = start_index
        passed_arc = False
        visited = 0
        while visited < len(loop):
            index = (index + step) % len(loop)
            coord = loop[index]
            visited += 1
            if not in_bounds(coord):
                passed_arc = True
                continue
            if coord == end:
                if passed_arc:
                    return True
                break
            if coord == start:
                continue
            if board.at(coord) != Color.EMPTY:
                break
    return False
