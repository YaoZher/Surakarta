"""ABI checks and integer residual parity, independent of external services."""
from dataclasses import replace
import random
import unittest
from unittest.mock import patch

from engine import BoardState, Color, native, neural
from engine.evaluate import evaluate
from engine.search import SearchLimits, Searcher
from engine.zobrist import hash_board


def player(backend="native", **kwargs):
    return Searcher(backend=backend, neural=True, eval_weights=neural.BASE,
                    defensive_extension_limit=0, paper_opening_ordering=True, **kwargs)


class NetworkBindingTests(unittest.TestCase):
    def test_legacy_library_rejected_before_passing_network(self):
        with patch("engine.native.c.CDLL") as loader:
            loader.return_value.sa_version.return_value = 2
            with self.assertRaisesRegex(native.NativeError, "ABI"):
                native._open(native.LIBRARY)
            loader.return_value.sa_create.assert_not_called()

    def test_classic_configuration_never_loads_model(self):
        with patch.object(neural, "load_model", side_effect=AssertionError):
            native._configure(Searcher(), SearchLimits())


@unittest.skipUnless(native.LIBRARY.is_file(), "build the native library first")
class NetworkParityTests(unittest.TestCase):
    def test_both_sides_and_quiet_counter_match_on_random_positions(self):
        rng = random.Random(4242)
        ai = player()
        for k in range(1000):
            pieces = rng.choices(".BR", weights=(4, 1, 1), k=36)
            board = BoardState.from_rows(
                ["".join(pieces[i:i+6]) for i in range(0, 36, 6)],
                Color.BLACK if k % 2 else Color.RED,
            )
            quiet = k % 81
            actual = native.probe(board, ai, SearchLimits(no_capture_plies=quiet))
            self.assertEqual(actual, (board.legal_moves(),
                                      neural.evaluate_neural(board, no_capture_plies=quiet),
                                      hash_board(board)))

    def test_rounding_and_saturation_with_substituted_parameters(self):
        board = BoardState.from_rows(["BB...R"] + ["......"] * 5, Color.BLACK)
        # One material point passes through neuron 0. 2047/1024 truncates to 1.
        for scale, output, expected in [(1, 2047, 1), (1, -2047, -1),
                                        (100, 10000, 800), (100, -10000, -800)]:
            w = [[0] * 16 for _ in range(12)]
            w[0][0] = scale
            model = dict(neural.load_model(), w=w, b=[0] * 16, v=[output] + [0] * 15)
            with patch.object(neural, "load_model", return_value=neural.validate(model)):
                actual = native.probe(board, player(), SearchLimits())[1]
                self.assertEqual(actual, evaluate(board, weights=neural.BASE) + expected)
                self.assertEqual(actual, neural.evaluate_neural(board))

    def test_full_search_matches_without_selective_pruning(self):
        for rows in ("BBBBBB BBBBBB ...... ...... RRRRRR RRRRRR",
                     "BBB..B .BBB.. .BB... R...R. RRR..R .R.RRR",
                     "...... ...... ...RRB B..... ...... B....."):
            board = BoardState.from_rows(rows.split(), Color.BLACK)
            limits = SearchLimits(3, 30000, endgame_bonus=False)
            engines = [player(backend) for backend in ("python", "native")]
            a, b = [engine.search(board, limits) for engine in engines]
            self.assertFalse(a.timed_out or b.timed_out)
            self.assertEqual(replace(a, elapsed_ms=0), replace(b, elapsed_ms=0))
            self.assertEqual(engines[0].stats, engines[1].stats)

    def test_toggling_the_network_invalidates_master_leaf_and_search_caches(self):
        board = BoardState.initial()
        limits = SearchLimits(3, 30000, endgame_bonus=False)
        ai = player(master=True)
        for neural_enabled in (True, False, True):
            last = ai._native
            ai.neural = neural_enabled
            reference = player(master=True)
            reference.neural = neural_enabled
            self.assertEqual(ai.search(board, limits).score, reference.search(board, limits).score)
            self.assertIsNot(ai._native, last)
            self.assertEqual(ai._native.neural, neural_enabled)
