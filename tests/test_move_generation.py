"""Compare optimized move generation to the independent loop traversal."""
import random
import unittest

from engine import BoardState, Color, Move, opponent
from engine.rules import QUIET_DIRECTIONS, can_capture, find_capture_route, in_bounds


class MoveGenerationTests(unittest.TestCase):
    def test_same_row_move_preserves_parent_and_shares_untouched_rows(self):
        board = BoardState.from_rows(["B....R"] + ["......"] * 5, Color.BLACK)
        child = board.apply(Move((0, 0), (0, 1)))
        self.assertEqual(child.to_rows()[0], ".B...R")
        self.assertEqual(board.to_rows()[0], "B....R")
        self.assertIs(child.cells[1], board.cells[1])
        self.assertEqual(child.count(Color.BLACK), 1)

    def test_move_order_and_capture_routes(self):
        rng = random.Random(20261214)
        for _ in range(4):
            board = BoardState.initial()
            for _ in range(80):
                for side in (Color.BLACK, Color.RED):
                    expected = []
                    targets = [(r, c) for r in range(6) for c in range(6)
                               if board.at((r, c)) == opponent(side)]
                    for r in range(6):
                        for c in range(6):
                            start = (r, c)
                            if board.at(start) != side:
                                continue
                            for dr, dc in QUIET_DIRECTIONS:
                                end = r + dr, c + dc
                                if in_bounds(end) and board.at(end) == Color.EMPTY:
                                    expected.append(Move(start, end))
                            for end in targets:
                                if can_capture(board, start, end):
                                    self.assertIsNotNone(find_capture_route(board, start, end))
                                    expected.append(Move(start, end, True))
                    self.assertEqual(board.legal_moves(side), expected)
                    self.assertEqual(board.legal_captures(side), [m for m in expected if m.is_capture])
                if board.outcome():
                    break
                board = board.apply(rng.choice(board.legal_captures() or board.legal_moves()))
