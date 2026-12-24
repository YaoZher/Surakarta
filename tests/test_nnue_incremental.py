"""Differential checks for the native piece-feature folding and capture hint."""
from dataclasses import replace
from unittest import TestCase, skipUnless
from unittest.mock import patch

from engine import BoardState, Color, native, nnue
from engine.search import SearchLimits, Searcher


def additive_model():
    # Use full-range weights so truncating a folded row to int16 is visible.
    # Small readout weights keep the result away from the output clamp.
    model = dict(format=2, features=list(nnue.FEATURES), base=nnue.BASE.to_dict(),
                 cap=1600, divisor=1024, psq=[[0] * 64 for _ in range(72)],
                 w=[[0] * 64 for _ in range(16)], b=[0] * 64, v=[0] * 64)
    for j, region in enumerate((4, 5, 6, 7)):
        model["w"][0][j] = 32767
        model["w"][region][j] = -32767 if j % 2 else 32767
        model["w"][8][j] = 32767 if j % 2 else -32767
        model["v"][j] = j + 1
        for square in range(36):
            model["psq"][square][j] = 32767
            model["psq"][square + 36][j] = -32767
    return nnue.validate(model)


def player(backend):
    return Searcher(backend=backend, nnue=True, eval_weights=nnue.BASE,
                    paper_opening_ordering=True, defensive_extension_limit=0)


@skipUnless(native.LIBRARY.is_file(), "build the native engine")
class IncrementalTests(TestCase):
    def test_every_square_and_perspective(self):
        ai = player("native")
        with patch.object(nnue, "load_model", return_value=additive_model()):
            for square in range(36):
                cells = ["."] * 36
                cells[square] = cells[(square + 7) % 36] = "B"
                cells[(square + 13) % 36] = "R"
                rows = ["".join(cells[i:i + 6]) for i in range(0, 36, 6)]
                for side in (Color.RED, Color.BLACK):
                    board = BoardState.from_rows(rows, side)
                    self.assertEqual(native.probe(board, ai, SearchLimits())[1],
                                     nnue.evaluate_nnue(board), (square, side))

    def test_quiet_capture_and_repeated_root(self):
        limits = SearchLimits(3, 30000, endgame_bonus=False)
        tactical = BoardState.from_rows("...... ...... ...RRB B..... ...... B.....".split(), Color.BLACK)
        with patch.object(nnue, "load_model", return_value=additive_model()):
            for board, quiet in ((BoardState.initial(), 0), (tactical, 0), (tactical, 79)):
                python, cpp = player("python"), player("native")
                for depth in (3, 2):
                    request = replace(limits, max_depth=depth, no_capture_plies=quiet)
                    a = python.search(board, request)
                    b = cpp.search(board, request)
                    self.assertFalse(a.timed_out or b.timed_out)
                    self.assertEqual(replace(a, elapsed_ms=0), replace(b, elapsed_ms=0))
                    self.assertEqual(python.stats, cpp.stats)
