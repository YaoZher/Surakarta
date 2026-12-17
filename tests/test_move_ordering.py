import unittest
from unittest.mock import patch

from engine import BoardState, Color
from engine.search import Searcher, WIN_CAPTURE_BONUS


class MoveOrderingTests(unittest.TestCase):
    def test_single_move_needs_no_reply_scoring(self):
        board = BoardState.initial()
        moves = board.legal_moves()[:1]
        searcher = Searcher(killers={1: tuple(moves)})
        with patch.object(BoardState, "legal_captures", side_effect=AssertionError):
            self.assertEqual(searcher._order_moves(board, moves, None, 1), moves)
            self.assertEqual(searcher._order_moves(board, [], None, 1), [])
        self.assertEqual(searcher.stats.killer_hits, 1)

    def test_capture_priority_preserves_wins_and_recaptures(self):
        board = BoardState.from_rows(
            ["......", "......", "R.R.R.", ".R..RR", ".....B", "......"], Color.BLACK)
        capture = board.legal_captures()[0]
        child = board.apply(capture)
        self.assertTrue(child.legal_captures())
        ai = Searcher(reply_capture_penalty_scale=1.0)
        unsafe = ai._move_score(board, capture, None, 0, ())
        ai.reply_capture_penalty_scale = 0.0
        self.assertEqual(ai._move_score(board, capture, None, 0, ()) - unsafe, 1820)
        self.assertLess(unsafe, WIN_CAPTURE_BONUS)
        # Remove every opponent except the target of the same capture.
        rows = [list(row.replace("R", ".")) for row in board.to_rows()]
        r, c = capture.end
        rows[r][c] = "R"
        win = BoardState.from_rows(["".join(row) for row in rows], Color.BLACK)
        self.assertIn(capture, win.legal_captures())
        self.assertGreater(ai._move_score(win, capture, None, 0, ()), WIN_CAPTURE_BONUS)
