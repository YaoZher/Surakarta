from dataclasses import replace
import unittest
from unittest.mock import patch

from engine import BoardState, Color
from engine.eval_config import get_eval_weights
from engine.evaluate import evaluate
from engine.search import Searcher, SearchLimits
from engine.zobrist import hash_board


class EvaluationTests(unittest.TestCase):
    board = BoardState.from_rows(
        ["BBB..B", ".BBB..", ".BB...", "R...R.", "RRR..R", ".R.RRR"], Color.RED)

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
