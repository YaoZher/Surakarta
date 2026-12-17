from dataclasses import replace
import random
import unittest

from engine import BoardState, Color
from engine.zobrist import _PIECE_KEYS, _SIDE_KEY, hash_board


class PositionHashTests(unittest.TestCase):
    def test_row_cache_preserves_history_keys_for_both_sides(self):
        board = BoardState.initial()
        self.assertEqual(hash_board(board), 4189321071856858424)
        rng = random.Random(1217)
        for _ in range(160):
            reference = 0
            for r, row in enumerate(board.cells):
                for c, piece in enumerate(row):
                    if piece:
                        reference ^= _PIECE_KEYS[piece][r][c]
            self.assertEqual(hash_board(replace(board, side_to_move=Color.BLACK)), reference)
            self.assertEqual(hash_board(replace(board, side_to_move=Color.RED)), reference ^ _SIDE_KEY)
            if board.is_terminal():
                board = BoardState.initial()
            else:
                board = board.apply(rng.choice(board.legal_captures() or board.legal_moves()))
