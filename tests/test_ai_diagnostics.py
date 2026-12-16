"""Depth limits shared by the searcher and desktop AI."""
import unittest

from Class.Element.SearchAI import SearchAI
from engine import BoardState, Color
from engine.search import SearchLimits


class DepthLimitTests(unittest.TestCase):
    def test_endgame_boost_depends_on_board_and_choice(self):
        for count, bonus in ((7, 0), (6, 2), (5, 2), (4, 4), (2, 4)):
            with self.subTest(count=count):
                rows = ["B" * (count - 1) + "." * (7 - count)] + ["......"] * 4 + [".....R"]
                board = BoardState.from_rows(rows, Color.BLACK)
                self.assertEqual(SearchLimits(max_depth=12).target_depth(board), 12 + bonus)
                fixed = SearchLimits(max_depth=12, endgame_bonus=False)
                self.assertEqual(fixed.target_depth(board), 12)

    def test_adapter_passes_fixed_depth_to_real_search(self):
        board = BoardState.from_rows(["B....."] + ["......"] * 4 + [".....R"], Color.BLACK)
        ai = SearchAI("black")
        ai.configure(depth=1, endgame_bonus=False, time_ms=5_000,
                     total_time_ms=0, eval_profile="baseline")
        limits = ai.begin_turn(board)
        self.assertFalse(limits.endgame_bonus)
        result = ai.searcher.search(board, limits)
        self.assertEqual(result.depth, 1)
        self.assertFalse(result.timed_out)
        self.assertIn(result.move, board.legal_moves())
