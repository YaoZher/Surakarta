"""Compare generated moves with cell-by-cell checks and the animation routes."""
from itertools import permutations, product
import unittest

from engine import BoardState, Color, Move, opponent
from engine.rules import (QUIET_DIRECTIONS, can_capture, find_capture_route, has_quiet_move,
                          in_bounds, quiet_move_count)


SQUARES = tuple(product(range(6), repeat=2))


def reference_moves(board, side):
    targets = [sq for sq in SQUARES if board.at(sq) == opponent(side)]
    for start in SQUARES:
        if board.at(start) != side:
            continue
        r, c = start
        for dr, dc in QUIET_DIRECTIONS:
            end = r + dr, c + dc
            if in_bounds(end) and board.at(end) == Color.EMPTY:
                yield Move(start, end)
        for end in targets:
            if find_capture_route(board, start, end):
                yield Move(start, end, True)


class BitboardMoveTests(unittest.TestCase):
    def test_cached_move_lists_are_isolated_and_relative_to_the_requested_side(self):
        board = BoardState.from_rows(["......", ".BRB.."] + ["......"] * 4, Color.BLACK)
        flipped = BoardState.from_rows(["......", ".RBR.."] + ["......"] * 4, Color.RED)
        expected = list(reference_moves(board, Color.BLACK))
        board.legal_moves().clear()
        board.legal_captures().clear()
        self.assertEqual(board.legal_moves(), expected)
        self.assertEqual(flipped.legal_moves(), expected)
        self.assertEqual(flipped.legal_captures(), [m for m in expected if m.is_capture])
        self.assertEqual(board.legal_moves(Color.RED), list(reference_moves(board, Color.RED)))
        self.assertEqual(board.legal_moves(Color.EMPTY), [])
        self.assertEqual(board.legal_captures(Color.EMPTY), [])

    def test_bit_shifts_respect_all_board_edges_and_count_shared_destinations(self):
        for start, end in permutations(SQUARES, 2):
            own = 1 << (start[0] * 6 + start[1])
            empty = 1 << (end[0] * 6 + end[1])
            adjacent = (end[0] - start[0], end[1] - start[1]) in QUIET_DIRECTIONS
            self.assertEqual(has_quiet_move(own, empty), adjacent)
            self.assertEqual(quiet_move_count(own, empty), int(adjacent))
        self.assertEqual(quiet_move_count(0b101, 0b010), 2)

    def test_every_two_piece_layout(self):
        # Several routes may pass through a crossing or reach the same target.
        # A legal capture must appear exactly once, after the quiet moves.
        for start, target in permutations(SQUARES, 2):
            r, c = start
            rows = [list("......") for _ in range(6)]
            rows[r][c] = "B"
            rows[target[0]][target[1]] = "R"
            board = BoardState.from_rows(["".join(row) for row in rows], Color.BLACK)
            captures = [Move(start, target, True)] if can_capture(board, start, target) else []
            self.assertEqual(board.legal_captures(), captures, (start, target))
            self.assertEqual(board.legal_moves(), list(reference_moves(board, Color.BLACK)), (start, target))

    def test_crossing_is_vacant_in_transit_but_cannot_skip_a_blocker(self):
        move = Move((1, 1), (1, 2), True)
        # The black piece on the right blocks the long way around. The only
        # legal route loops through the top left arc and revisits the start.
        board = BoardState.from_rows(["......", ".BRB.."] + ["......"] * 4, Color.BLACK)
        route = find_capture_route(board, move.start, move.end)
        self.assertIsNotNone(route)
        self.assertIn(move.start, route[1:-1])
        self.assertIn(move, board.legal_captures())
        for first, second in ((".B....", ".BRB.."), (".R....", ".BRB.."),
                              ("......", "BBRB.."), ("......", "RBRB..")):
            blocked = BoardState.from_rows([first, second] + ["......"] * 4, Color.BLACK)
            self.assertIsNone(find_capture_route(blocked, move.start, move.end))
            self.assertNotIn(move, blocked.legal_captures())
            self.assertNotIn(move, blocked.legal_moves())

    def test_order_on_dense_boards_and_each_successor(self):
        dense = BoardState.from_rows(
            ["BR.B.R", "R.BR.B", ".BR.BR", "R.B.BR", "BR.RB.", "R.BR.B"], Color.RED)
        for parent in (BoardState.initial(), dense):
            for board in [parent] + [parent.apply(move) for move in parent.legal_moves()]:
                for side in (Color.BLACK, Color.RED):
                    expected = list(reference_moves(board, side))
                    self.assertEqual(board.legal_moves(side), expected)
                    self.assertEqual(board.legal_captures(side), [m for m in expected if m.is_capture])
