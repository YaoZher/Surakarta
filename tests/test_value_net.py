"""Rules, symmetries, serialized network bounds and controlled tournament settings."""
import argparse
from copy import deepcopy
from dataclasses import replace
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from engine import BoardState, Color, native
from engine.neural import BASE, evaluate_neural, features, load_model, validate
from engine.search import Searcher, SearchLimits
from tools.master_match import CURRENT, run, verify


class ValueNetworkTests(unittest.TestCase):
    def test_antisymmetry_and_reflection(self):
        b = BoardState.from_rows(["BBB...", "R..BB.", ".B...R", "..R...", "RB....", "R....."], Color.RED)
        rev = replace(b, side_to_move=Color.BLACK)
        mirror = BoardState.from_rows([r[::-1] for r in b.to_rows()], Color.RED)
        for q in (0, 18, 40, 78):
            u, v = features(b, q), features(rev, q)
            self.assertEqual(features(mirror, q), u)
            self.assertEqual(v, tuple(-x for x in u[:8]) + u[8:])
            self.assertEqual(evaluate_neural(b, no_capture_plies=q),
                             -evaluate_neural(rev, no_capture_plies=q))

    def test_malformed_or_unsafe_integer_model(self):
        for key, value in [("v", [True]*16), ("w", [[32767]*16]*12),
                           ("divisor", 0), ("cap", 801), ("b", [1.5]*16), ("base", {})]:
            with self.assertRaises(ValueError):
                validate(dict(load_model(), **{key: value}))

    def test_preserves_direct_book_and_endgame_decisions(self):
        ai = Searcher(master=True, neural=True, eval_weights=BASE, use_book=True, use_endgames=True)
        self.assertIn(ai.search(BoardState.initial()).move, BoardState.initial().legal_moves())
        self.assertEqual(ai.stats.source, "book")
        b = BoardState.from_rows(["B..B..", "......", "......", "..R...", "......", ".....R"], Color.BLACK)
        self.assertEqual(ai.search(b).score, 500000)
        self.assertEqual(ai.stats.source, "endgame")
        self.assertIsNone(ai.search(b, SearchLimits(no_capture_plies=80)).move)

    @unittest.skipUnless(native.LIBRARY.is_file(), "requires native library")
    def test_same_enhancements_for_both_match_sides(self):
        with TemporaryDirectory() as folder:
            opts = argparse.Namespace(reference=CURRENT, suite="initial", pairs=1, variant="neural",
                                      time_ms=250, seed=1, workers=1, saturate=False, max_plies=2,
                                      output=Path(folder) / "small.json")
            doc = run(opts)
            engines = doc["config"]["engines"]
            self.assertTrue(engines["current"]["neural"])
            self.assertFalse(engines["opponent"]["neural"])
            for key in ("current", "opponent"):
                self.assertTrue(engines[key]["master"] and engines[key]["databases"])
                self.assertEqual(verify(doc)[key]["sources"], {"book": 2})
            broken = deepcopy(doc)
            broken["games"][0]["moves"][0]["nodes"] += 1
            with self.assertRaises(ValueError):
                verify(broken)
