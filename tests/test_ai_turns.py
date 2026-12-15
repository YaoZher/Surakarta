"""Offline AI turn scheduling and search diagnostics."""
import io
import os
import unittest
from unittest.mock import patch

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"
os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"

import pygame

from Class.Element.SearchAI import SearchAI
from Class.GameManager import GameManage
from Class.Globals import Globals
from engine.board import BoardState
from engine.search import SearchResult
from engine.zobrist import hash_board


class SearchAdapterTests(unittest.TestCase):
    def test_red_sees_initial_position_without_double_counting_black_move(self):
        ai = SearchAI("red")
        initial = BoardState.initial()
        after_black = initial.apply(initial.legal_moves()[0])
        hashes = [hash_board(initial), hash_board(after_black)]
        ai.sync_game_history(after_black, hashes, 1)
        ai._sync_observed_position(after_black)
        self.assertEqual(ai._history, hashes)
        self.assertIsNot(ai._history, hashes)
        self.assertEqual(ai._no_capture_plies, 1)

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


class LocalAITurnTests(unittest.TestCase):
    def setUp(self):
        Globals.reset()
        self.game = GameManage()

    def tearDown(self):
        self.game.network.shutdown()
        pygame.quit()
        Globals.reset()

    def click(self, button):
        pygame.event.post(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=button.rect.center))
        self.game.check_event()

    def test_selecting_ai_works_with_limited_console_encoding(self):
        with io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict") as console:
            with patch("sys.stdout", console):
                self.click(self.game.user_panel.control_up.buttons[1])
                self.click(self.game.user_panel.control_down.buttons[1])
        self.assertTrue(self.game.chess_board.ai_black.is_start)
        self.assertTrue(self.game.chess_board.ai_red.is_start)
