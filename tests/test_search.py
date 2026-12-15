import unittest
from unittest.mock import patch

from engine.board import BoardState
from engine.search import Searcher, SearchTimeout


class SearchTests(unittest.TestCase):
    def test_cancellation_stops_before_searching_children(self):
        searcher = Searcher(cancelled=lambda: True)
        result = searcher.search(BoardState.initial())
        self.assertTrue(result.timed_out)
        self.assertEqual((result.depth, result.nodes), (0, 0))

    def test_timeout_before_first_iteration_keeps_depth_zero(self):
        board = BoardState.initial()
        searcher = Searcher()
        with patch.object(searcher, "_root_search", side_effect=SearchTimeout):
            result = searcher.search(board)
        self.assertTrue(result.timed_out)
        self.assertIn(result.move, board.legal_moves())
        self.assertEqual(result.depth, 0)
        self.assertEqual(result.depth, searcher.stats.completed_depth)
