"""One more quiet ply ends the game, but a capture resets the counter."""
from dataclasses import replace
import unittest

from engine import BoardState, Color, native
from engine.eval_config import get_eval_weights
from engine.evaluate import WIN_SCORE
from engine.search import Searcher, SearchLimits


def black_can_force_win(board, plies):
    # Used only after a capture with four plies left. Neither repetition
    # nor the 80-ply rule can end the game within this short proof.
    result = board.outcome()
    if result is not None:
        return result.winner == Color.BLACK
    if not plies:
        return False
    choose = any if board.side_to_move == Color.BLACK else all
    return choose(black_can_force_win(board.apply(move), plies - 1)
                  for move in board.legal_moves())


class QuietBoundaryTests(unittest.TestCase):
    def search(self, board, *, quiet=78, limit=80, qdepth=8):
        limits = SearchLimits(max_depth=1, time_ms=5000, endgame_bonus=False,
                              no_capture_plies=quiet, no_capture_limit=limit)
        results = []
        for backend in ("python", "native") if native.LIBRARY.is_file() else ("python",):
            ai = Searcher(backend=backend, eval_weights=get_eval_weights("paper_2022"),
                          max_quiescence_depth=qdepth, defensive_extension_limit=0)
            result = ai.search(board, limits)
            self.assertFalse(result.timed_out)
            self.assertEqual(ai.active_backend, backend)
            results.append(replace(result, elapsed_ms=0))
        self.assertEqual(results[0], results[-1])
        return results[0]

    def test_all_replies_draw_despite_material_lead(self):
        board = BoardState.from_rows(["B.R..B"] + ["......"] * 5, Color.BLACK)
        self.assertEqual(self.search(board).score, 0)
        self.assertEqual(self.search(board, quiet=0, limit=2).score, 0)
        self.assertGreater(self.search(board, limit=0).score, 0)

    def test_capture_preserves_forced_win_instead_of_allowing_draw(self):
        board = BoardState.from_rows(
            ["......", ".B...R", "......", "......", ".B....", ".R...."], Color.BLACK)
        # The old stand-pat score favoured B5-C4. Every reply then draws.
        after = board.apply(next(m for m in board.legal_moves() if m.uci() == "4,1-3,2"))
        self.assertTrue(after.legal_moves())
        for reply in after.legal_moves():
            self.assertFalse(reply.is_capture)
            self.assertEqual(after.apply(reply).outcome(no_capture_plies=80).reason, "no_capture_80")
        result = self.search(board)
        self.assertTrue(result.move.is_capture)
        self.assertTrue(black_can_force_win(board.apply(result.move), 4))

    def test_forced_quiet_lockout_beats_draw_even_at_quiescence_cap(self):
        # Red must move B2-A1. Black can close B2 on the 80th quiet ply.
        board = BoardState.from_rows([".BB...", "BRB...", "BBB..."] + ["......"] * 3, Color.RED)
        self.assertEqual(self.search(board, qdepth=0).score, -WIN_SCORE + 2)

    def test_winning_capture_on_last_ply_beats_quiet_draw(self):
        board = BoardState.from_rows(["B...R."] + ["......"] * 5, Color.BLACK)
        # A1-B2, A1-A2 and A1-B1 must each allow an immediate red capture.
        self.assertEqual(self.search(board, qdepth=0).score, -WIN_SCORE + 2)
