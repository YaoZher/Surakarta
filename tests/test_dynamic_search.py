"""Budget decisions use a synthetic clock, then both real backends check legality."""
from dataclasses import asdict
from unittest import TestCase
from unittest.mock import patch

from engine import BoardState, Color
from engine.eval_config import get_eval_weights
from engine.evaluate import WIN_SCORE
from engine.native import LIBRARY
from engine.search import Searcher, SearchLimits, SearchTimeout, _extension_decision
from engine.zobrist import hash_board
from tools.auto_tune import coefficients, build_weights


START = BoardState.initial()
MOVES = START.legal_moves()


class AdaptiveTests(TestCase):
    def trace(self, scores, *, base=3, board=START, costs=None, enabled=True,
              expired=None, endgame=True, lmr=False):
        ai = Searcher(dynamic_depth=enabled, use_lmr=lmr)
        timeline = [100.0]
        calls = []
        moves = board.legal_moves()

        def fake(pos, depth, deadline, limits, alpha, beta):
            self.assertIs(pos, board)
            calls.append((depth, deadline))
            if expired == len(calls):
                raise SearchTimeout
            timeline[0] += .001 if costs is None else costs[len(calls) - 1]
            score, move = scores[len(calls) - 1]
            return score, moves[move]

        with patch("engine.search.time.perf_counter", side_effect=lambda: timeline[0]), \
                patch.object(ai, "_root_search", side_effect=fake):
            result = ai.search(board, SearchLimits(base, 5000, endgame_bonus=endgame))
        self.assertEqual(len({deadline for _, deadline in calls}), 1)
        return result, ai.stats, [d for d, _ in calls]

    def test_off_is_exact_fixed_search_and_stable_stops_early(self):
        _, stats, depths = self.trace([(10, 1), (5, 0), (4, 1)], enabled=False)
        self.assertEqual(depths, [1, 2, 3])
        self.assertEqual(stats.dynamic_target, 0)
        result, stats, depths = self.trace([(10, 0), (12, 0), (14, 0)])
        self.assertEqual((depths, stats.dynamic_target, stats.dynamic_stop), ([1, 2, 3], 3, "stable"))
        self.assertFalse(result.timed_out)

    def test_move_change_then_score_swing_reaches_hard_cap(self):
        result, stats, depths = self.trace([(0, 0), (10, 0), (12, 1), (202, 1), (20, 2)])
        self.assertEqual(depths, [1, 2, 3, 4, 5])
        self.assertEqual((stats.extension_reason, stats.dynamic_stop), ("move", "cap"))
        self.assertEqual((stats.dynamic_target, result.depth), (5, 5))
        self.assertEqual((stats.base_move, result.move), (MOVES[1], MOVES[2]))

    def test_score_threshold_and_tactical_flag_are_independent_triggers(self):
        shared = dict(change=False, tactical=False, first=True, elapsed=.01, previous=.002, remaining=1.)
        self.assertEqual(_extension_decision(swing=179, **shared), "stable")
        self.assertEqual(_extension_decision(swing=180, **shared), "score")
        self.assertEqual(_extension_decision(swing=10, **{**shared, "tactical": True}), "tactical")
        self.assertEqual(_extension_decision(swing=190, **{**shared, "remaining": .02}), "budget")

    def test_oversized_prediction_is_a_normal_stop(self):
        result, stats, depths = self.trace([(0, 0), (10, 0), (12, 1)], costs=[.01, .2, .9])
        self.assertEqual(depths, [1, 2, 3])
        self.assertEqual(stats.dynamic_stop, "budget")
        self.assertFalse(result.timed_out)

    def test_partial_iteration_and_failed_research_never_replace_last_move(self):
        for expired in (4, 5):
            # The fourth call returns a fail-high. The fifth retries the same
            # depth with a full window. Neither partial answer is a valid PV.
            result, stats, depths = self.trace([(0, 0), (10, 0), (12, 1), (5000, 2)], expired=expired)
            self.assertEqual((result.move, result.score, result.depth), (MOVES[1], 12, 3))
            self.assertEqual((stats.completed_depth, stats.dynamic_target), (3, 4))
            self.assertEqual(stats.dynamic_stop, "timeout")
            self.assertEqual(depths[-1], 4)
            self.assertTrue(result.timed_out)

    def test_no_stacking_existing_endgame_bonus(self):
        board = BoardState.from_rows(["B.R..B"] + ["......"] * 5, Color.BLACK)
        result, stats, depths = self.trace([(30, i % 2) for i in range(7)], board=board)
        self.assertEqual(depths, list(range(1, 8)))
        self.assertEqual((result.depth, stats.dynamic_target), (7, 0))

    def test_terminal_draw_and_one_move_win_bypass_extra_work(self):
        ai = Searcher(dynamic_depth=True)
        result = ai.search(START, SearchLimits(7, 5000, full_history=(hash_board(START),)*2))
        self.assertEqual((result.move, result.score, result.depth), (None, 0, 0))
        board = BoardState.from_rows(["RB....", "B.B..."] + ["......"] * 4, Color.BLACK)
        result = ai.search(board, SearchLimits(7, 5000, no_capture_plies=79))
        self.assertEqual((result.score, result.depth), (WIN_SCORE - 1, 1))

    def test_fixed_depth_matches_dynamic_at_completed_depth_on_both_backends(self):
        board = BoardState.from_rows("BBB..B .BBB.. .BB... R...R. RRR..R .R.RRR".split(), Color.RED)
        weights = get_eval_weights("tuned_2026")
        self.assertEqual(asdict(weights), asdict(build_weights(coefficients(weights))))
        for backend in (("python", "native") if LIBRARY.is_file() else ("python",)):
            a = Searcher(dynamic_depth=True, backend=backend, eval_weights=weights)
            b = Searcher(backend=backend, eval_weights=weights)
            r = a.search(board, SearchLimits(2, 30000))
            self.assertIn(r.depth, (3, 4))
            expected = b.search(board, SearchLimits(r.depth, 30000))
            self.assertEqual((r.move, r.score, r.nodes), (expected.move, expected.score, expected.nodes))
            self.assertIn(r.move, board.legal_moves())

    def test_cancel_preserves_depth_zero_and_legal_fallback(self):
        ai = Searcher(dynamic_depth=True, cancelled=lambda: True)
        result = ai.search(START, SearchLimits(7, 5000))
        self.assertEqual(result.depth, 0)
        self.assertTrue(result.timed_out)
        self.assertIn(result.move, MOVES)
