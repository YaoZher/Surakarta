"""The settings probe must stay independent of game state and the display."""
import threading
import os
import time
import unittest
from unittest.mock import patch

from Class.DepthProbe import DepthProbe, _MIDDLEGAME, estimated_probe_ms
from Class.Element.SearchAI import SearchAI
from Class.Settings import AISettings, DEPTH_OPTIONS
from engine import BoardState
from engine.eval_config import get_eval_weights
from engine.search import Searcher, SearchLimits, SearchResult


class DepthProbeTests(unittest.TestCase):
    def test_desktop_and_probe_select_the_same_engine(self):
        from engine import native

        for requested in ("auto", "python"):
            with patch.dict(os.environ, SURAKARTA_ENGINE=requested, SURAKARTA_OPENING_BOOK="",
                            SURAKARTA_DEFENSIVE_EXTENSION_LIMIT="0"):
                ai = SearchAI("black")
                ai.searcher.search(BoardState.initial(), SearchLimits(2, 5000))
                probe = DepthProbe(AISettings(time_ms=100))
                probe.run()
                self.assertEqual(ai.searcher.active_backend, probe.result.backend)
                expected = "native" if requested == "auto" and native.LIBRARY.is_file() else "python"
                self.assertEqual(probe.result.backend, expected)

    def test_middlegame_is_reachable_and_no_endgame_bonus_applies(self):
        board = BoardState.initial()
        line = ("B2A3 D5D4 D2D3 D4C4 B1B2 B5A4 A2B1 A6B5 C1D2 B5B4 F2F3 A4B5 "
                "A3A4 C6A4 D1C1 B4B3 C1B3 E5E4 D2C1 C4D5 D3C3 D5F3 E1D2 F3D2 E2D2")
        for token in line.split():
            legal = {"".join(f"{chr(65+c)}{r+1}" for r, c in (move.start, move.end)): move
                     for move in board.legal_moves()}
            self.assertIn(token, legal)
            board = board.apply(legal[token])
            self.assertIsNone(board.outcome())
        self.assertTrue(legal[token].is_capture)
        self.assertEqual(board.cells, _MIDDLEGAME.cells)
        self.assertEqual(board.side_to_move, _MIDDLEGAME.side_to_move)
        limits = SearchLimits()
        self.assertEqual(limits.target_depth(_MIDDLEGAME), limits.max_depth)

    def test_limits_and_conservative_depth(self):
        for depths in ((5, 3), (0, 2)):
            probe = DepthProbe(AISettings(depth=1, time_ms=10_000, eval_profile="solid",
                                          master=False, use_lmr=True))
            samples = [SearchResult(None, 0, depth, 5, 10, True) for depth in depths]
            with patch.object(Searcher, "search", autospec=True, side_effect=samples) as search:
                probe.start()
                probe.join(timeout=3)
            self.assertFalse(probe.is_alive())
            self.assertFalse(probe.error)
            self.assertEqual(probe.budget_ms, 10_000)
            self.assertEqual(probe.result.depths, depths)
            self.assertEqual(probe.result.depth, min(depths))
            first, second = search.call_args_list
            self.assertIsNot(first.args[0], second.args[0])
            for call, expected, budget in ((first, BoardState.initial(), 9204), (second, _MIDDLEGAME, 10_000)):
                searcher, board, limits = call.args
                self.assertEqual(searcher.eval_weights, get_eval_weights("solid"))
                self.assertTrue(searcher.use_lmr)
                self.assertEqual(board, expected)
                self.assertEqual(limits.time_ms, budget)
                self.assertEqual(limits.max_depth, DEPTH_OPTIONS[-1])

    def test_preview_and_search_share_live_budgets_without_double_phase_adjustment(self):
        for per_move, total, expected, estimate in (
            (5000, 60_000, [613, 739], 1352),
            (5000, 900_000, [5000, 5000], 8000),
            (10_000, 900_000, [9204, 10_000], 15522.4),
            (20_000, 0, [20_000, 20_000], 32_000),
            (100, 0, [100, 100], 200),
        ):
            settings = AISettings(time_ms=per_move, total_time_ms=total)
            probe = DepthProbe(settings)
            with patch.object(Searcher, "search", autospec=True,
                              return_value=SearchResult(None, 0, 2, 5, 10, True)) as search:
                self.assertAlmostEqual(estimated_probe_ms(settings), estimate)
                search.assert_not_called()
                probe.run()
            self.assertEqual([c.args[2].time_ms for c in search.call_args_list], expected)

    def test_cancel_during_opening_skips_second_sample(self):
        started = threading.Event()

        def search_until_cancelled(searcher, board, limits):
            started.set()
            deadline = time.monotonic() + 3
            while not searcher.cancelled() and time.monotonic() < deadline:
                time.sleep(0.005)
            return SearchResult(None, 0, 2, 100, 10, True)

        probe = DepthProbe(AISettings())
        self.assertTrue(probe.daemon)
        with patch.object(Searcher, "search", autospec=True, side_effect=search_until_cancelled) as search:
            probe.start()
            try:
                self.assertTrue(started.wait(timeout=3))
            finally:
                probe.cancel()
                probe.join(timeout=3)
            self.assertFalse(probe.is_alive())
            self.assertIsNone(probe.result)
            self.assertFalse(probe.error)
            self.assertEqual(search.call_count, 1)

    def test_failure_does_not_publish_a_partial_estimate(self):
        probe = DepthProbe(AISettings())
        with patch.object(Searcher, "search", side_effect=[
                SearchResult(None, 0, 4, 1000, 20, True), RuntimeError("search failed")]):
            probe.start()
            probe.join(timeout=3)
        self.assertTrue(probe.error)
        self.assertIsNone(probe.result)

    def test_real_search_respects_short_budget_setting(self):
        probe = DepthProbe(AISettings(time_ms=100, eval_profile="paper_2022"))
        self.assertEqual(probe.budget_ms, 100)
        probe.start()
        probe.join(timeout=5)
        self.assertFalse(probe.is_alive())
        self.assertFalse(probe.error)
        self.assertTrue(all(0 <= d <= DEPTH_OPTIONS[-1] for d in probe.result.depths))
