"""Late move reductions must stay opt-in and respect the nominal horizon."""
import unittest
from unittest.mock import patch

from engine import BoardState, Color
from engine.eval_config import get_eval_weights
from engine.search import (
    INF, LOWER_BOUND, MOVE_ONLY, Searcher, SearchLimits, SearchTimeout, TTEntry,
)
from engine.zobrist import hash_board


class LateMoveTests(unittest.TestCase):
    def setUp(self):
        self.board = BoardState.initial()
        self.ai = Searcher(use_lmr=True, defensive_extension_limit=0,
                           eval_weights=get_eval_weights("paper_2022"),
                           paper_opening_ordering=True)
        self.moves = self.board.legal_moves()[:5]
        self.limits = SearchLimits(5, 15000, endgame_bonus=False)

    def scout(self, replies, *, depth=3, beta=1001, ply=2, quiet=2, path=(1, 2)):
        # Call the real parent, controlling only its ordered children and their
        # replies. Scores in replies are from the child's perspective.
        children = [(m, self.board.apply(m)) for m in self.moves]
        with patch.object(self.ai, "_ordered_children", return_value=children), \
                patch.object(self.ai, "_negamax", side_effect=replies) as search:
            score = Searcher._negamax(self.ai, self.board, depth, 1000, beta, ply,
                                      float("inf"), quiet, path, self.limits)
        return score, [call.args for call in search.call_args_list]

    def test_shallow_fail_high_needs_confirmation_before_cutoff(self):
        score, calls = self.scout([-900] * 3 + [-1500, -950, -800])
        self.assertEqual([c[1] for c in calls], [2, 2, 2, 1, 2, 1])
        self.assertEqual(calls[3][0], calls[4][0])
        self.assertEqual(calls[3][2:], calls[4][2:])
        self.assertEqual(calls[3][2:5], (-1001, -1000, 3))
        self.assertEqual(calls[3][6:8], (3, (1, 2, hash_board(self.board))))
        self.assertEqual((score, self.ai.stats.cutoffs), (1000, 0))
        self.assertFalse(self.ai.killers)
        self.assertFalse(self.ai.history)
        self.assertEqual((self.ai.stats.lmr_reductions, self.ai.stats.lmr_researches), (2, 1))
        key = self.ai._tt_key(self.board, 2, (1, 2), ply=2)
        self.assertEqual(self.ai.table[key].flag, MOVE_ONLY)

    def test_verified_cutoff_uses_full_depth_score_and_updates_history(self):
        score, calls = self.scout([-900] * 3 + [-1500, -1010])
        self.assertEqual([c[1] for c in calls], [2, 2, 2, 1, 2])
        self.assertEqual((score, self.ai.stats.cutoffs), (1010, 1))
        self.assertEqual(self.ai.killers[2], (self.moves[3],))
        self.assertIn(self.moves[3], self.ai.history)

    def test_cancel_during_verification_never_stores_parent(self):
        with self.assertRaises(SearchTimeout):
            self.scout([-900] * 3 + [-1500, SearchTimeout()])
        self.assertFalse(self.ai.table)
        self.assertFalse(self.ai.history)

    def test_protected_moves_and_narrowed_principal_node_keep_depth(self):
        self.ai.history[self.moves[3]] = 1
        self.ai.killers[2] = (self.moves[4],)
        _, calls = self.scout([-900] * 5)
        self.assertEqual([c[1] for c in calls], [2] * 5)
        self.ai.history.clear()
        self.ai.killers.clear()
        key = self.ai._tt_key(self.board, 2, (1, 2), ply=2)
        self.ai.table[key] = TTEntry(3, 1001, LOWER_BOUND, None)
        _, calls = self.scout([-900] * 5, beta=1002)
        self.assertEqual([c[1] for c in calls], [2] * 5)

    def test_early_shallow_repeated_and_draw_sensitive_nodes_keep_depth(self):
        for options in ({"ply": 1}, {"depth": 2}, {"depth": 5}, {"quiet": 77},
                        {"path": (1, 2, 1)}, {"path": (hash_board(self.board),)}):
            with self.subTest(options=options):
                self.ai.table.clear()
                _, calls = self.scout([-900] * 5, **options)
                self.assertEqual([c[1] for c in calls], [options.get("depth", 3) - 1] * 5)

    def test_last_pieces_and_defensive_extensions_are_protected(self):
        small = BoardState.from_rows(["B....R"] + ["......"] * 4 + ["B....R"], Color.RED)
        self.assertFalse(self.ai._lmr_allowed(small, 3, 1000, 0, (), 1, self.limits))
        six = BoardState.from_rows(["BBB..."] + ["......"] * 4 + ["...RRR"], Color.RED)
        self.assertFalse(self.ai._lmr_allowed(six, 3, 1000, 0, (), 1, self.limits))
        self.ai.defensive_extension_limit = 1
        self.assertFalse(self.ai._lmr_allowed(self.board, 3, 1000, 0, (), 1, self.limits))

    def test_repeated_game_history_disables_reductions(self):
        limits = SearchLimits(1, 1000, full_history=(1, 2, 3, 4, 1))
        self.ai.search(self.board, limits)
        self.assertFalse(self.ai._lmr_allowed(self.board, 3, 1000, 0, (), 1, limits))
        self.ai.search(self.board, SearchLimits(1, 1000, full_history=(1, 2)))
        self.assertFalse(self.ai._lmr_allowed(self.board, 3, 1000, 0, (2,), 1, self.limits))
        self.assertTrue(self.ai._lmr_allowed(self.board, 3, 1000, 0, (3,), 1, self.limits))

    def test_real_search_keeps_only_ordering_hints_for_selective_ancestors(self):
        self.assertFalse(Searcher().use_lmr)
        result = self.ai.search(self.board, self.limits)
        self.assertEqual(result.depth, 5)
        self.assertGreater(self.ai.stats.lmr_skips, 0)
        self.assertEqual(self.ai.table[self.ai._tt_key(self.board, 0)].flag, MOVE_ONLY)
        self.ai.use_lmr = False
        full = self.ai.search(self.board, self.limits)
        self.assertEqual(self.ai.stats.lmr_reductions, 0)
        self.assertFalse(any(entry.flag == MOVE_ONLY for entry in self.ai.table.values()))
        self.assertEqual(full.score, result.score)

    def test_move_only_entry_never_supplies_bounds(self):
        key = self.ai._tt_key(self.board, 2, (1, 2), ply=2)
        self.ai.table[key] = TTEntry(3, INF, MOVE_ONLY, self.moves[3])
        _, calls = self.scout([-900] * 5)
        self.assertEqual(self.ai.stats.tt_hits, 0)
        self.assertEqual([c[1] for c in calls], [2, 2, 2, 2, 1])
