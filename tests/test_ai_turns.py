"""Offline AI turn scheduling and search diagnostics."""
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"
os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"

import pygame

from Class.Element.SearchAI import SearchAI
from Class.GameManager import GameManage
from Class.Globals import Globals
from engine.time_control import TotalClock
from engine.board import BoardState
from engine.search import SearchResult
from engine.zobrist import hash_board


class SearchAdapterTests(unittest.TestCase):
    def test_stop_search_charges_elapsed_time_without_recording_a_move(self):
        ai = SearchAI("black")
        now = [1.0]
        ai.clock = TotalClock(now=lambda: now[0])
        board = BoardState.initial()
        limits = ai.begin_turn(board)
        now[0] += 0.25
        ai.stop_clock()
        now[0] += 2.0
        self.assertEqual(ai.clock.elapsed_ms(ai.engine_color), 250.0)
        self.assertEqual(ai._history, [hash_board(board)])
        self.assertEqual(ai._move_count, 0)
        self.assertEqual(ai.begin_turn(board).move_count, limits.move_count)
        ai.stop_clock()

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
        records = tempfile.TemporaryDirectory()
        self.addCleanup(records.cleanup)
        record_patch = patch("Class.GameManager.RECORDS_DIR", Path(records.name))
        record_patch.start()
        self.addCleanup(record_patch.stop)
        self.game = GameManage()

    def tearDown(self):
        self.game.network.shutdown()
        pygame.quit()
        Globals.reset()

    def click(self, button):
        pygame.event.post(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=button.rect.center))
        self.game.check_event()

    def start_match(self, *, red_ai=True):
        board = self.game.chess_board
        board._animate_move = lambda *args: None
        for ai in (board.ai_black, board.ai_red):
            ai.max_depth = 1
            ai.time_ms = 50
        self.click(self.game.user_panel.control_up.buttons[1])
        if red_ai:
            self.click(self.game.user_panel.control_down.buttons[1])
        self.click(self.game.menu.buttons[0])

    def test_two_ais_keep_playing_without_clicks(self):
        self.start_match()
        for step in range(1, 5):
            self.game._tick_local_game()
            self.assertEqual(Globals.step, step)
            self.assertEqual(Globals.is_black, step % 2 == 0)
            moves = [entry for entry in self.game.chess_manual.record if entry.startswith(("B", "R"))]
            self.assertEqual(len(moves), step)

    def test_ai_stops_at_human_turn(self):
        self.start_match(red_ai=False)
        self.game._tick_local_game()
        self.game._tick_local_game()
        self.assertEqual(Globals.step, 1)
        self.assertFalse(Globals.is_black)

    def test_window_close_delegates_network_result_to_shutdown(self):
        pygame.event.post(pygame.event.Event(pygame.QUIT))
        with patch.object(self.game, "network") as session, patch.object(self.game, "_save_record") as save:
            session.active = True
            with self.assertRaises(SystemExit):
                self.game.check_event()
            session.shutdown.assert_called_once_with()
            save.assert_not_called()

    def test_selecting_ai_works_with_limited_console_encoding(self):
        with io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict") as console:
            with patch("sys.stdout", console):
                self.click(self.game.user_panel.control_up.buttons[1])
                self.click(self.game.user_panel.control_down.buttons[1])
        self.assertTrue(self.game.chess_board.ai_black.is_start)
        self.assertTrue(self.game.chess_board.ai_red.is_start)
