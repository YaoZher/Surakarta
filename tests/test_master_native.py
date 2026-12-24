"""Native master search is opt-in. It must not leak bounds across modes."""
from dataclasses import replace
import unittest
from unittest.mock import patch

from engine import BoardState, Color, native
from engine.eval_config import get_eval_weights
from engine.evaluate import WIN_SCORE
from engine.search import Searcher, SearchLimits
from engine.zobrist import hash_board


def player(master=True, **kwargs):
    return Searcher(backend="native", master=master, use_lmr=False,
                    defensive_extension_limit=0, paper_opening_ordering=True,
                    eval_weights=get_eval_weights("tuned_2026"), **kwargs)


START = BoardState.initial()
LIMITS = SearchLimits(max_depth=7, time_ms=30000, endgame_bonus=False, move_count=1)


@unittest.skipUnless(native.LIBRARY.is_file(), "build the native library first")
class MasterNativeTests(unittest.TestCase):
    def test_master_alone_uses_reductions_and_rechecks_promising_moves(self):
        reference = player(False).search(START, LIMITS)
        ai = player()
        result = ai.search(START, LIMITS)
        self.assertEqual(ai.active_backend, "native")
        self.assertEqual((result.score, result.depth), (reference.score, 7))
        self.assertIn(result.move, START.legal_moves())  # Symmetric lines can tie.
        self.assertGreater(ai.stats.lmr_skips, 0)
        self.assertGreater(ai.stats.lmr_researches, 0)
        self.assertLess(result.nodes, reference.nodes)

    def test_toggling_master_recreates_native_table(self):
        ai = player()
        ai.search(START, replace(LIMITS, max_depth=5))
        old = ai._native
        ai.master = False
        limits = replace(LIMITS, max_depth=4)
        actual = ai.search(START, limits)
        self.assertIsNot(ai._native, old)
        self.assertFalse(ai._native.master)
        self.assertEqual(ai.stats.lmr_reductions, 0)
        self.assertEqual(actual.score, player(False).search(START, limits).score)

    def test_no_reductions_in_endgame_or_with_repeated_history(self):
        ai = player()
        board = BoardState.from_rows(["B.R..B"] + ["......"] * 5, Color.BLACK)
        result = ai.search(board, LIMITS)
        self.assertEqual((result.score, ai.stats.lmr_reductions), (WIN_SCORE - 7, 0))
        prior = hash_board(START.apply(START.legal_moves()[0]))
        ai.search(START, replace(LIMITS, max_depth=5, full_history=(prior, prior)))
        self.assertEqual(ai.stats.lmr_reductions, 0)

    def test_cache_does_not_override_a_draw_or_lockout(self):
        ai = player()
        limits = replace(LIMITS, max_depth=1)
        board = BoardState.from_rows(["B.R..B"] + ["......"] * 5, Color.BLACK)
        self.assertGreater(ai.search(board, limits).score, 0)
        near_draw = replace(limits, no_capture_plies=78)
        self.assertEqual(ai.search(board, near_draw).score, 0)
        locked = BoardState.from_rows([".BB...", "BRB...", "BBB..."] + ["......"] * 3, Color.RED)
        self.assertEqual(ai.search(locked, near_draw).score, -WIN_SCORE + 2)
        self.assertGreater(ai.search(board, limits).score, 0)

    def test_cancelled_extension_keeps_last_complete_iteration(self):
        ai = player(dynamic_depth=True)
        ai.cancelled = lambda: ai.stats.completed_depth >= 5
        limits = replace(LIMITS, max_depth=5)
        with patch("engine.search._extension_decision", return_value="move"):
            result = ai.search(START, limits)
        expected = player().search(START, limits)
        self.assertTrue(result.timed_out)
        self.assertEqual((result.depth, result.move, result.score), (5, expected.move, expected.score))
        self.assertEqual(ai.stats.dynamic_stop, "timeout")
