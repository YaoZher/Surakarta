"""Offline desktop checks. No test loads a real account or contacts an API."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"
os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"

import pygame

from Class import I18n
from Class.GameManager import GameManage
from Class.Globals import Globals
from engine import BoardState, Move
from engine.deepseek import DeepSeekError, DeepSeekPlayer
from engine.zobrist import hash_board


class DeepSeekDesktopTests(unittest.TestCase):
    def setUp(self):
        Globals.reset()
        self.addCleanup(I18n.set_language, I18n.language())
        I18n.set_language("zh")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        records = patch("Class.GameManager.RECORDS_DIR", Path(folder.name))
        records.start()
        self.addCleanup(records.stop)
        self.player = Mock(model="deepseek-flash", budget_cny=2.0, spent_cny=0.0)
        self.player.choose.side_effect = lambda board, **kwargs: board.legal_moves()[-1]
        factory = patch.object(DeepSeekPlayer, "from_env", return_value=self.player)
        self.factory = factory.start()
        self.addCleanup(factory.stop)
        self.game = GameManage()
        self.game.chess_board._animate_move = lambda *args: None
        self.black = self.game.user_panel.control_up
        self.red = self.game.user_panel.control_down
        pygame.event.clear()

    def tearDown(self):
        self.game._cancel_ai_turn()
        if self.game._ai_task:
            self.game._ai_task.join(timeout=2)
        self.game.network.shutdown()
        pygame.quit()
        Globals.reset()

    def click(self, button, mouse=1):
        pygame.event.post(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=mouse, pos=button.rect.center))
        self.game.check_event()

    def take_turn(self):
        self.game._tick_local_game()
        task = self.game._ai_task
        self.assertIsNotNone(task)
        task.join(timeout=2)
        self.assertFalse(task.is_alive())
        self.game._tick_local_game()

    def test_opt_in_is_explicit_and_reversible(self):
        self.click(self.black.buttons[4], mouse=3)
        self.click(self.red.buttons[1])
        self.factory.assert_not_called()
        self.click(self.black.buttons[4])
        self.assertIn("计费", self.game.user_panel.state.content)
        self.assertIn("2 CNY", self.game.user_panel.ai_diagnostics.content)
        self.assertIn("DeepSeek", self.black.name)
        I18n.set_language("ar")
        self.game.user_panel.draw(self.game.screen)
        for box in [self.game.user_panel.state, self.black.text_name, self.black.buttons[4].textbox]:
            self.assertNotRegex(box.rendered_content, r"[\u3400-\u9fff]")
            self.assertTrue(box.rect.contains(box.text_rect))
        self.click(self.black.buttons[0])
        self.click(self.game.menu.buttons[0])
        self.click(self.black.buttons[4])
        self.game._tick_local_game()
        self.assertFalse(self.black.buttons[4].is_abled)
        self.assertIsNone(self.game._ai_task)
        self.player.choose.assert_not_called()

    def test_missing_key_does_not_change_player(self):
        self.factory.side_effect = DeepSeekError("auth")
        self.click(self.black.buttons[4])
        self.assertIn("DEEPSEEK_API_KEY", self.game.user_panel.ai_diagnostics.content)
        self.assertFalse(self.game.chess_board.ai_black.is_start)
        self.assertFalse(self.game._deepseek_sides)

    def test_network_session_locks_paid_players(self):
        self.click(self.black.buttons[4])
        self.game.network.starting = True
        self.game.network._lock_controls()
        self.assertFalse(self.black.buttons[4].is_abled)
        self.assertFalse(self.red.buttons[4].is_abled)
        Globals.update_game_start(True)
        self.game._tick_local_game()
        self.assertIsNone(self.game._ai_task)
        self.player.choose.assert_not_called()

    def test_api_player_end_to_end_with_offline_transport(self):
        calls = []

        def transport(key, body, timeout):
            request = json.loads(body)
            state = json.loads(request["messages"][-1]["content"])
            calls.append((threading.get_ident(), state))
            return {"usage": {"prompt_tokens": 233, "completion_tokens": 9},
                    "choices": [{"finish_reason": "stop", "message": {"content": '{"move":2}'}}]}

        player = DeepSeekPlayer("testkey", transport=transport)
        self.factory.return_value = player
        self.click(self.black.buttons[4])
        self.assertEqual(calls, [])
        self.click(self.game.menu.buttons[0])
        self.take_turn()
        self.assertEqual(len(calls), 1)
        self.assertNotEqual(threading.get_ident(), calls[0][0])
        self.assertEqual(calls[0][1]["rows"], BoardState.initial().to_rows())
        self.assertIn("A2B3", calls[0][1]["steps"])
        self.assertEqual(self.game._local_board().to_rows()[2], ".B....")
        self.assertGreater(player.spent_cny, 0)
        self.assertIn(f"{player.spent_cny:.4f}", self.game.user_panel.ai_diagnostics.content)
        path = self.game._save_record("export").with_suffix(".json")
        self.assertNotIn("testkey", path.read_text(encoding="utf-8"))

    def test_local_black_vs_remote_red_uses_actual_history_and_saves_players(self):
        self.game.chess_board.ai_black.max_depth = 1
        self.click(self.black.buttons[1])
        self.click(self.red.buttons[4])
        self.click(self.game.menu.buttons[0])
        self.take_turn()
        self.player.choose.assert_not_called()
        board = self.game._local_board()
        self.take_turn()
        self.assertEqual(Globals.step, 2)
        args, kwargs = self.player.choose.call_args
        self.assertEqual(args[0], board)
        self.assertEqual(kwargs["history"], (hash_board(BoardState.initial()),))
        self.assertEqual(kwargs["quiet"], 1)
        self.assertEqual(self.game._local_board().to_rows(), board.apply(board.legal_moves()[-1]).to_rows())
        self.assertIn("DeepSeek", self.game.user_panel.ai_diagnostics.content)
        self.assertEqual(self.game.recorder.metadata["red_player"], self.player.model)
        self.assertIn(self.player.model, self.game._save_record("export").read_text(encoding="utf-8"))

    def test_bad_response_pauses_without_fallback_or_automatic_retry(self):
        self.click(self.black.buttons[4])
        self.click(self.game.menu.buttons[0])
        self.player.choose.side_effect = [
            DeepSeekError("budget"), Move((0, 0), (5, 5)), BoardState.initial().legal_moves()[1],
        ]
        for count in (1, 2):
            self.take_turn()
            self.assertTrue(Globals.game_stop)
            self.assertTrue(self.black.timer.is_stop)
            self.assertEqual(self.game._local_board(), BoardState.initial())
            self.assertEqual(Globals.step, 0)
            self.assertFalse(self.game.chess_board.ai_black.used_fallback)
            if count == 1:
                self.assertIn("预算", self.game.user_panel.state.content)
            self.game._tick_local_game()
            self.assertEqual(self.player.choose.call_count, count)
            self.click(self.black.buttons[3])
        self.take_turn()
        self.assertEqual(Globals.step, 1)
        self.assertFalse(Globals.game_stop)

    def test_pause_discards_pending_response_restart_preserves_budget(self):
        started = threading.Event()

        def pending(board, *, cancel, **kwargs):
            started.set()
            cancel.wait(timeout=2)
            return board.legal_moves()[0]

        self.player.choose.side_effect = pending
        self.click(self.black.buttons[4])
        self.click(self.red.buttons[4])
        self.click(self.game.menu.buttons[0])
        self.game._tick_local_game()
        self.assertTrue(started.wait(timeout=1))
        task = self.game._ai_task
        self.click(self.black.buttons[2])
        task.join(timeout=2)
        self.assertTrue(task.cancelled.is_set())
        self.game._tick_local_game()
        self.assertEqual(Globals.step, 0)
        self.player.spent_cny = 0.125
        self.click(self.game.menu.buttons[1])
        self.assertFalse(self.game._deepseek_sides)
        self.click(self.game.user_panel.control_up.buttons[4])
        self.factory.assert_called_once()
        self.assertIn("0.1250", self.game.user_panel.ai_diagnostics.content)
