"""Board masks must stay consistent with the cells used by rooms and records."""
from dataclasses import replace
import random
import unittest

from engine import BoardState, Color, Move


class BitboardTests(unittest.TestCase):
    def assert_consistent(self, board):
        cells = [piece for row in board.cells for piece in row]
        self.assertEqual(board.black_bits & board.red_bits, 0)
        for color in Color:
            expected = sum(1 << i for i, piece in enumerate(cells) if piece == color)
            self.assertEqual(board.bits(color), expected)
            self.assertEqual(board.count(color), cells.count(color))

    def test_coordinates_and_replacement(self):
        board = BoardState.from_rows(["B....."] + ["......"] * 4 + [".....R"], Color.BLACK)
        self.assertEqual((board.black_bits, board.red_bits), (1, 1 << 35))
        self.assert_consistent(board)
        replaced = replace(board, cells=BoardState.initial().cells, side_to_move=Color.RED)
        self.assert_consistent(replaced)
        self.assertEqual(replaced.black_bits, 0xfff)
        self.assertEqual(replaced.red_bits, 0xfff << 24)
        self.assert_consistent(replace(replaced, ply=99))
        self.assert_consistent(BoardState.from_rows(["......"] * 6, Color.RED))

    def test_incremental_updates_match_independent_reconstruction(self):
        rng = random.Random(1218)
        for _ in range(5):
            board = BoardState.initial()
            for _ in range(100):
                if board.is_terminal():
                    break
                move = rng.choice(board.legal_captures() or board.legal_moves())
                child = board.apply(move)
                self.assert_consistent(child)
                self.assert_consistent(board)
                rebuilt = BoardState(child.cells, child.side_to_move, child.ply)
                self.assertEqual(rebuilt, child)
                self.assertEqual(hash(rebuilt), hash(child))
                self.assertEqual(child.at(move.start), Color.EMPTY)
                self.assertEqual(child.at(move.end), board.side_to_move)
                self.assertEqual(child.ply, board.ply + 1)
                board = child

    def test_invalid_squares_or_occupants_do_not_mutate_masks(self):
        board = BoardState.initial()
        for move in (Move((1, 0), (2, -1)), Move((1, 6), (2, 0))):
            with self.assertRaises(IndexError):
                board.apply(move)
        for move in (Move((1, 0), (1, 1)), Move((1, 0), (2, 0), True), Move((4, 0), (3, 0))):
            with self.assertRaises(ValueError):
                board.apply(move)
        self.assert_consistent(board)
