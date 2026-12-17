import random
import unittest
from unittest.mock import patch

from engine import BoardState, Color
from engine.opening_book import OpeningBook
from engine.search import Searcher, WIN_CAPTURE_BONUS


class MoveOrderingTests(unittest.TestCase):
    def test_cutoff_does_not_score_unvisited_quiet_moves(self):
        board = BoardState.initial()
        moves = board.legal_moves()
        ai = Searcher()
        with patch.object(ai, "_reply_score", wraps=ai._reply_score) as score:
            ordered = ai._ordered_children(board, moves, moves[-1], 1, ())
            self.assertEqual(next(ordered), (moves[-1], board.apply(moves[-1])))
            self.assertEqual(score.call_count, 1)

    def test_lazy_order_matches_stable_sort_even_if_child_updates_history(self):
        rng = random.Random(1701)
        board = BoardState.initial()
        recent = ()
        for turn in range(48):
            if board.is_terminal():
                board, recent = BoardState.initial(), ()
            moves = board.legal_moves()
            book = OpeningBook()
            if turn % 4 == 0:
                book.add(board, rng.choice(moves))
            ai = Searcher(opening_book=book, reply_capture_penalty_scale=(0, 0.75, 2)[turn % 3])
            ai.killers[2] = tuple(moves[-2:])
            ai.history = {move: rng.randrange(3) for move in moves}
            tt = rng.choice(moves) if turn % 2 else None
            expected = ai._order_moves(board, moves, tt, 3, recent, ply=2)
            pending = ai._ordered_children(board, moves, tt, 2, recent)
            first = next(pending)
            ai.history[expected[-1]] = 10_000_000
            self.assertEqual([first, *pending], [(m, board.apply(m)) for m in expected])
            chosen = rng.choice(board.legal_captures() or moves)
            board = board.apply(chosen)
            recent = (chosen,) + recent[:2]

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
