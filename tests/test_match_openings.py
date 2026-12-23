"""Seeded openings must be replayable under the same referee used by matches."""
import random
import unittest
from unittest.mock import patch

from engine import BoardState, Color
from tools.match_openings import generated_openings, notation


class GeneratedOpeningTests(unittest.TestCase):
    def test_seed_preserves_prefix_and_ignores_move_order(self):
        before = random.getstate()
        lines = generated_openings(8, 8, 42)
        self.assertEqual(random.getstate(), before)
        self.assertIsInstance(lines, tuple)
        self.assertEqual(lines[0], ("B2C3", "B5B4", "C3B3", "A5A4",
                                    "B3B2", "E5F4", "D2E3", "A6A5"))
        self.assertNotEqual(lines, generated_openings(8, 8, 43))
        original = BoardState.legal_moves
        with patch.object(BoardState, "legal_moves", lambda b: original(b)[::-1]):
            self.assertEqual(lines[:4], generated_openings(4, 8, 42))

    def test_replay_legal_balanced_nonrepeating_positions(self):
        for count, plies in ((8, 1), (32, 8), (16, 32)):
            with self.subTest(plies=plies):
                lines = generated_openings(count, plies, -1)
                self.assertEqual(len(lines), count)
                finals = set()
                for line in lines:
                    self.assertEqual(len(line), plies)
                    board = BoardState.initial()
                    visited = {(board.cells, board.side_to_move)}
                    for token in line:
                        legal = {notation(move): move for move in board.legal_moves()}
                        self.assertIn(token, legal)
                        board = board.apply(legal[token])
                        self.assertIsNone(board.outcome())
                        position = board.cells, board.side_to_move
                        self.assertNotIn(position, visited)
                        visited.add(position)
                    self.assertEqual(board.count(Color.BLACK), board.count(Color.RED))
                    rows = tuple(board.to_rows())
                    self.assertNotIn(rows, finals)
                    self.assertNotIn(tuple(row[::-1] for row in rows), finals)
                    finals.add(rows)

    def test_bounds_and_impossible_short_schedule(self):
        for count, plies in ((0, 8), (1001, 8), (1, 0), (1, 33)):
            with self.subTest(count=count, plies=plies), self.assertRaises(ValueError):
                generated_openings(count, plies, 42)
        # Only eight distinct first moves after excluding reflections.
        with self.assertRaisesRegex(ValueError, "only 8 of 9"):
            generated_openings(9, 1, 42)
