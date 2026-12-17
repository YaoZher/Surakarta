import unittest
from unittest.mock import patch

from engine.board import BoardState, Color
from engine.evaluate import WIN_SCORE
from engine.eval_config import get_eval_weights
from engine.search import Searcher, SearchLimits, SearchTimeout
from engine.zobrist import hash_board


class SearchTests(unittest.TestCase):
    def test_phase_budget_keeps_short_controls_and_scales_long_ones(self):
        start = BoardState.initial()
        end = BoardState.from_rows(["B....R"] + ["......"] * 5, Color.RED)
        self.assertEqual(SearchLimits(time_ms=799).effective_time_ms(start), 799)
        self.assertEqual(SearchLimits(time_ms=5000).effective_time_ms(start), 3000)
        self.assertEqual(SearchLimits(time_ms=5000).effective_time_ms(end), 4000)

    def test_forced_draw_outranks_negative_score_despite_recent_position(self):
        board = BoardState.initial()
        history = []
        moves = ("D2C3 E5D4 C3C4 C6C4 E2E3 E6E5 A2B3 "
                 "F5F4 B1A2 F4F5 A2B1 F5F4 B1A2 F4F5")
        for text in moves.split():
            history.append(hash_board(board))
            start = (int(text[1]) - 1, ord(text[0]) - 65)
            end = (int(text[3]) - 1, ord(text[2]) - 65)
            board = board.apply(next(m for m in board.legal_moves()
                                     if m.start == start and m.end == end))
        for depth in (2, 4):
            searcher = Searcher(eval_weights=get_eval_weights("paper_2022"),
                                paper_opening_ordering=True)
            result = searcher.search(board, SearchLimits(
                max_depth=depth, time_ms=10_000, move_count=8, no_capture_plies=10,
                full_history=tuple(history), recent_hashes=tuple(history[-8:])))
            self.assertEqual(result.depth, depth)
            self.assertEqual(result.score, 0)
            self.assertEqual(result.move.uci(), "1,0-0,1")
            self.assertEqual(history.count(hash_board(board.apply(result.move))), 2)

    def test_quiet_lockout_wins_even_when_a_draw_is_one_move_away(self):
        board = BoardState.from_rows(["RB....", "B.B..."] + ["......"] * 4, Color.BLACK)
        result = Searcher().search(board, SearchLimits(time_ms=1, no_capture_plies=79))
        self.assertEqual(result.move.uci(), "1,2-1,1")
        self.assertEqual(result.score, WIN_SCORE - 1)
        self.assertEqual(result.depth, 1)
        self.assertFalse(result.timed_out)

    def test_fallback_saves_last_piece_instead_of_taking_poisoned_capture(self):
        board = BoardState.from_rows(
            ["......", "......", "R.R.R.", ".R..RR", ".....B", "......"], Color.BLACK)
        searcher = Searcher()
        with patch.object(searcher, "_root_search", side_effect=SearchTimeout):
            result = searcher.search(board)
        self.assertTrue(board.legal_captures())
        self.assertEqual(result.move.uci(), "4,5-5,5")
        self.assertFalse(board.apply(result.move).legal_captures())

    def test_shallow_search_forces_capture_of_last_piece(self):
        board = BoardState.from_rows(
            [".B....", "......", "......", "..BBB.", "..B...", "R....B"], Color.BLACK)
        searcher = Searcher(eval_weights=get_eval_weights("paper_2022"))
        result = searcher.search(board, SearchLimits(1, 1000))
        self.assertEqual(result.score, WIN_SCORE - 3)
        child = board.apply(result.move)
        replies = [child.apply(move) for move in child.legal_moves()]
        self.assertTrue(replies)
        self.assertTrue(all(reply.legal_captures() for reply in replies))
        # A reply that draws immediately is an escape, even on a threatened square.
        self.assertFalse(searcher._last_piece_trapped(child, 79, 80, ()))
        self.assertFalse(searcher._last_piece_trapped(child, 1, 80, (hash_board(replies[0]),) * 2))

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
