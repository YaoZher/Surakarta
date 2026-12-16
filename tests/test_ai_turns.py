"""Offline AI turn scheduling and search diagnostics."""
import io
import os
from pathlib import Path
import tempfile
import threading
import time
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
    def test_direct_adapter_cannot_play_past_a_draw(self):
        ai = SearchAI("black")
        board = BoardState.initial()
        ai.sync_game_history(board, [hash_board(board)] * 3, 8)
        self.assertIsNone(ai.begin_turn(board))
        self.assertIsNone(ai.last_result.move)
        self.assertFalse(ai.used_fallback)
        self.assertEqual(ai.last_result.score, 0)
        self.assertEqual(ai._move_count, 0)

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
        self.game._cancel_ai_turn()
        if self.game._ai_task:
            self.game._ai_task.join(timeout=2)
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

    def wait_for_move(self):
        before = Globals.step
        timeout = time.monotonic() + 5
        while Globals.step == before and time.monotonic() < timeout:
            self.game._tick_local_game()
            time.sleep(0.005)
        self.assertEqual(Globals.step, before + 1)

    def test_two_ais_keep_playing_without_clicks(self):
        self.start_match()
        for step in range(1, 5):
            self.wait_for_move()
            self.assertEqual(Globals.step, step)
            self.assertEqual(Globals.is_black, step % 2 == 0)
            moves = [entry for entry in self.game.chess_manual.record if entry.startswith(("B", "R"))]
            self.assertEqual(len(moves), step)
            for ai in (self.game.chess_board.ai_black, self.game.chess_board.ai_red):
                self.assertEqual(ai._history, self.game._hashes)
            self.assertEqual(len(self.game._hashes), step + 1)

    def test_depth_one_plays_with_total_clock_off(self):
        self.start_match(red_ai=False)
        ai = self.game.chess_board.ai_black
        ai.configure(depth=1, time_ms=500, total_time_ms=0, eval_profile="baseline")
        self.wait_for_move()
        self.assertIsNone(ai.clock)
        self.assertEqual(ai.last_result.depth, 1)
        self.assertFalse(ai.used_fallback)

    def test_ai_stops_at_human_turn(self):
        self.start_match(red_ai=False)
        self.wait_for_move()
        self.game._tick_local_game()
        self.assertEqual(Globals.step, 1)
        self.assertFalse(Globals.is_black)

    def test_pause_cancels_background_search_and_resume_applies_one_move(self):
        self.start_match()
        ai = self.game.chess_board.ai_black
        started = threading.Event()
        touched = []

        def wait_for_pause(board, limits):
            touched.append(threading.get_ident())
            started.set()
            timeout = time.monotonic() + 2
            while not ai.searcher.cancelled() and time.monotonic() < timeout:
                time.sleep(0.002)
            return SearchResult(board.legal_moves()[0], 0, 1, 1, 1, True)

        with patch.object(ai.searcher, "search", side_effect=wait_for_pause):
            self.game._tick_local_game()
            self.assertTrue(started.wait(timeout=1))
            task = self.game._ai_task
            self.assertNotEqual(touched[0], threading.get_ident())
            self.click(self.game.user_panel.control_up.buttons[2])
            task.join(timeout=3)
            self.assertFalse(task.is_alive())
            self.assertTrue(task.cancelled.is_set())
            self.assertTrue(Globals.game_stop)
            self.game._tick_local_game()
            self.assertEqual(Globals.step, 0)
            self.assertEqual(ai._move_count, 0)
            self.assertEqual(len(ai._history), 1)
        self.click(self.game.user_panel.control_up.buttons[3])
        with patch.object(self.game.chess_board, "_animate_move",
                          side_effect=lambda *_: touched.append(threading.get_ident())):
            self.wait_for_move()
        self.assertEqual(touched[1:], [threading.get_ident()])
        self.assertEqual(ai._move_count, 1)
        self.assertEqual(len(ai._history), 2)

    def test_restart_discards_completed_but_unapplied_result(self):
        self.start_match()
        self.game._tick_local_game()
        task = self.game._ai_task
        task.join(timeout=2)
        self.assertFalse(task.is_alive())
        self.assertIsNotNone(task.result)
        self.click(self.game.menu.buttons[1])
        self.assertTrue(task.cancelled.is_set())
        self.assertIsNone(self.game._ai_task)
        self.assertFalse(Globals.game_start)
        self.assertEqual(Globals.step, 0)
        self.assertEqual(self.game._hashes, [])

    def test_stale_result_does_not_overwrite_a_changed_board(self):
        self.start_match()
        self.game._tick_local_game()
        task = self.game._ai_task
        task.join(timeout=2)
        board = self.game.chess_board
        board.chess_locs[2][2].color = pygame.Color("white")
        changed = self.game._local_board()
        self.game._tick_local_game()
        self.assertTrue(task.cancelled.is_set())
        self.assertEqual(self.game._local_board(), changed)
        self.assertEqual(Globals.step, 0)

    def test_window_close_cancels_pending_move(self):
        self.start_match()
        self.game._tick_local_game()
        task = self.game._ai_task
        pygame.event.post(pygame.event.Event(pygame.QUIT))
        with self.assertRaises(SystemExit):
            self.game.check_event()
        self.assertTrue(task.cancelled.is_set())
        self.assertEqual(Globals.step, 0)

    def test_ui_redraw_after_search_does_not_charge_ai_clock(self):
        self.start_match()
        ai = self.game.chess_board.ai_black
        now = [0.0]
        ai.clock = TotalClock(initial_ms=500, now=lambda: now[0])
        self.game._tick_local_game()
        self.game._ai_task.join(timeout=2)
        self.assertFalse(self.game._ai_task.is_alive())
        now[0] += 1
        self.game._tick_local_game()
        self.assertFalse(ai.time_forfeit)
        self.assertEqual(ai.clock.remaining_ms(ai.engine_color), 500)
        self.assertEqual(Globals.step, 1)

    def test_late_search_result_cannot_change_position_after_timeout(self):
        self.start_match()
        ai = self.game.chess_board.ai_black
        now = [0.0]
        ai.clock = TotalClock(initial_ms=500, now=lambda: now[0])
        original = ai.searcher.search

        def slow_search(board, limits):
            result = original(board, limits)
            now[0] += 1
            return result

        with patch.object(ai.searcher, "search", side_effect=slow_search):
            self.game._tick_local_game()
            self.game._ai_task.join(timeout=2)
        self.game._tick_local_game()
        self.assertTrue(ai.time_forfeit)
        self.assertFalse(Globals.game_start)
        self.assertEqual(Globals.step, 0)
        self.assertEqual(len(ai._history), 1)
        self.assertIn("超时", self.game.chess_manual.record[-1])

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
