import math
import unittest
from unittest.mock import patch

from Class.WinEstimate import Estimate, estimate, predict
from engine import BoardState, Color, opponent
from engine.zobrist import hash_board


class EstimateTests(unittest.TestCase):
    def test_display_symmetry_and_normalization_after_a_move(self):
        start = BoardState.initial()
        board = start.apply(start.legal_moves()[0])
        first = estimate(board, history=(hash_board(start),), quiet=1)
        self.assertEqual(first.source, "estimate")
        other = BoardState.from_rows([line.translate(str.maketrans("BR", "RB")) for line in board.to_rows()],
                                     opponent(board.side_to_move))
        swapped = estimate(other, quiet=1)
        self.assertEqual((first.black, first.red, first.draw), (swapped.red, swapped.black, swapped.draw))
        for p in (first, estimate(start)):
            self.assertAlmostEqual(p.black + p.red + p.draw, 1)
            self.assertTrue(all(0 < q < 1 and math.isfinite(q) for q in (p.black, p.draw, p.red)))

    def test_draw_boundaries_and_result_override(self):
        b = BoardState.initial()
        v = Estimate(0., 1., 0., "terminal")
        self.assertEqual(estimate(b, quiet=80), v)
        self.assertEqual(estimate(b, history=(hash_board(b),) * 2), v)
        self.assertEqual(estimate(b, quiet=80, limit=0).source, "estimate")
        b = BoardState.from_rows(["R....."] + ["......"] * 5, Color.BLACK)
        self.assertEqual(estimate(b, quiet=80), Estimate(0., 0., 1., "terminal"))

    def test_solved_paths_do_not_consult_the_predictor(self):
        with patch("Class.WinEstimate.model", side_effect=AssertionError):
            win = BoardState.from_rows(["B..B..", "......", "......", "..R...", "......", ".....R"],
                                      Color.BLACK)
            self.assertEqual(estimate(win), Estimate(1., 0., 0., "endgame"))
            self.assertEqual(estimate(win, quiet=79), Estimate(0., 1., 0., "endgame"))
            one = BoardState.from_rows([".B....", "R....."] + ["......"] * 4, Color.BLACK)
            self.assertEqual(estimate(one), Estimate(1., 0., 0., "forced"))

    def test_stable_softmax_reserves_certain_results(self):
        for x in (-1e6, 1e6):
            p = predict([x], [[-1], [0], [1]])
            self.assertAlmostEqual(sum(p), 1.)
            self.assertLess(max(p), 1.)
            self.assertGreater(min(p), 0.)
