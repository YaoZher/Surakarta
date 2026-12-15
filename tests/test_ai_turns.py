"""Offline AI turn scheduling and search diagnostics."""
import unittest

from Class.Element.SearchAI import SearchAI
from engine.board import BoardState
from engine.search import SearchResult


class SearchAdapterTests(unittest.TestCase):
    def test_fallback_replaces_only_move_and_preserves_search_stats(self):
        first, second = BoardState.initial().legal_moves()[:2]
        source = SearchResult(first, -42, 3, 240, 12.5, True, tt_probes=91,
                              tt_hits=13, cutoffs=8, aspiration_windows=4,
                              aspiration_researches=2, pvs_searches=56)
        fallback = SearchAI._fallback_result(second, source)
        self.assertEqual(fallback.move, second)
        self.assertEqual(fallback.tt_probes, 91)
        self.assertEqual(fallback.tt_hits, 13)
        self.assertEqual(fallback.cutoffs, 8)
        self.assertEqual(fallback.aspiration_windows, 4)
        self.assertEqual(fallback.aspiration_researches, 2)
        self.assertEqual(fallback.pvs_searches, 56)
