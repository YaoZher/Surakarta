from dataclasses import replace
import unittest
from unittest.mock import patch

from engine import BoardState, Color, opponent
from engine.eval_config import EVAL_PROFILES, get_eval_weights
from engine.evaluate import (CENTER, INNER_RING, OUTER_RING, _position_rows,
                             blended_position_values, evaluate)
from engine.search import Searcher, SearchLimits
from engine.zobrist import hash_board


class EvaluationTests(unittest.TestCase):
    board = BoardState.from_rows(
        ["BBB..B", ".BBB..", ".BB...", "R...R.", "RRR..R", ".R.RRR"], Color.RED)

    def test_all_six_bit_row_scores_match_individual_square_weights(self):
        for w in EVAL_PROFILES.values():
            base = blended_position_values(w.paper_position_blend)
            rows = _position_rows(w.paper_position_blend, w.inner_ring_control,
                                  w.outer_ring_control, w.center_control)
            for r in range(6):
                for mask in range(64):
                    squares = {(r, c) for c in range(6) if mask & (1 << c)}
                    expected = (sum(base[r][c] for _, c in squares)
                                + len(squares & INNER_RING) * w.inner_ring_control
                                + len(squares & OUTER_RING) * w.outer_ring_control
                                + len(squares & CENTER) * w.center_control)
                    self.assertEqual(rows[r][mask], expected)

    def test_bit_mobility_agrees_with_supplied_legal_moves(self):
        for board in (self.board, BoardState.initial(),
                      BoardState.from_rows(["B.B.R.", ".....R"] + ["......"] * 4, Color.BLACK)):
            for side in (Color.BLACK, Color.RED):
                moves = board.legal_moves(side)
                replies = board.legal_moves(opponent(side))
                for weights in EVAL_PROFILES.values():
                    for quiet in (0, 39, 40, 80):
                        expected = evaluate(board, side, weights=weights, no_capture_plies=quiet,
                                            my_moves=moves, enemy_moves=replies)
                        self.assertEqual(evaluate(board, side, weights=weights, no_capture_plies=quiet),
                                         expected)
                        self.assertEqual(evaluate(board, side, weights=weights, no_capture_plies=quiet,
                                                  my_moves=moves), expected)

    def test_leaf_cache_separates_sides_profiles_and_quiet_counts(self):
        with patch("engine.search.evaluate", wraps=evaluate) as score:
            ai = Searcher()
            for profile in ("baseline", "paper_2022"):
                ai.eval_weights = get_eval_weights(profile)
                for side in (Color.RED, Color.BLACK):
                    board = replace(self.board, side_to_move=side)
                    for quiet in (0, 42):
                        expected = evaluate(board, no_capture_plies=quiet, weights=ai.eval_weights)
                        self.assertEqual(ai._evaluate(board, quiet), expected)
                        self.assertEqual(ai._evaluate(board, quiet), expected)
            self.assertEqual(score.call_count, 8)
            Searcher()._evaluate(self.board, 0)
            self.assertEqual(score.call_count, 9)

    def test_cached_score_cannot_override_repetition(self):
        ai = Searcher()
        self.assertGreater(ai._evaluate(self.board, 0), 0)
        limits = SearchLimits(full_history=(hash_board(self.board),) * 2)
        result = ai.search(self.board, limits)
        self.assertEqual((result.move, result.score), (None, 0))
