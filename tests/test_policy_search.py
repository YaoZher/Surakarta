"""Fourth-generation optional native policy, diagnostics and table regression checks."""
import ctypes as c
from dataclasses import replace
from unittest import TestCase, skipUnless
from unittest.mock import patch

from engine import BoardState, native
from engine.nnue import BASE
from engine.search import Searcher, SearchLimits
from engine.zobrist import hash_board


def player(**options):
    settings = dict(backend="native", master=True, nnue=True, eval_weights=BASE,
                    defensive_extension_limit=0, use_book=False, use_endgames=False)
    return Searcher(**{**settings, **options})


def counters(ai):
    api = ai._native.lib.sa_search_counters
    api.argtypes = c.c_void_p, c.POINTER(c.c_longlong), c.c_int
    api.restype = c.c_int
    values = (c.c_longlong * 8)()
    if api(ai._native.ptr, values, len(values)) != len(values):
        raise RuntimeError("Unsupported native search counters")
    return tuple(values)


START = BoardState.initial()
LIMITS = SearchLimits(max_depth=4, time_ms=30000, endgame_bonus=False)


@skipUnless(native.LIBRARY.is_file(), "build the native search engine")
class PolicySearchTests(TestCase):
    def test_inference_and_reset(self):
        ai = player()
        result = ai.search(START, LIMITS)
        self.assertIn(result.move, START.legal_moves())
        self.assertEqual(result.depth, 4)
        nodes, moves, changed, root, *_ = counters(ai)
        self.assertGreaterEqual(root, 4)
        self.assertGreater(nodes, root)
        self.assertGreaterEqual(moves, nodes * 2)
        self.assertGreater(changed, 0)
        self.assertLessEqual(changed, nodes)
        api = ai._native.lib.sa_search_counters
        self.assertEqual(api(ai._native.ptr, (c.c_longlong * 7)(), 7), -1)
        ai._native.begin(ai, LIMITS, START.legal_moves())
        self.assertFalse(any(counters(ai)))

    def test_policy_is_exclusive_to_master_nnue(self):
        for options in (dict(nnue=False), dict(master=False), dict(nnue=False, neural=True)):
            ai = player(**options)
            ai.search(START, replace(LIMITS, max_depth=2))
            self.assertFalse(any(counters(ai)), options)

    def test_policy_preserves_exact_scores_with_repetitions_and_tiny_tables(self):
        # A repeated ancestor also disables selective late-move reductions.
        child = hash_board(START.apply(START.legal_moves()[0]))
        original = native._configure

        def disabled(ai, limits):
            config = original(ai, limits)
            config.use_lmr |= 16
            return config

        for capacity, quiet in ((0, 0), (1, 0), (7, 78), (8, 79), (513, 0)):
            req = replace(LIMITS, no_capture_plies=quiet,
                          full_history=(child ^ 4096, child, child))
            off, on = player(table_limit=capacity), player(table_limit=capacity)
            with patch.object(native, "_configure", new=disabled):
                reference = off.search(START, req)
            result = on.search(START, req)
            self.assertFalse(any(counters(off)))
            self.assertGreater(counters(on)[1], 0)
            self.assertFalse(reference.timed_out or result.timed_out)
            self.assertIn(result.move, START.legal_moves())
            self.assertEqual(result.score, reference.score)
            self.assertEqual(on.stats.lmr_reductions, 0)
