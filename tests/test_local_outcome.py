from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"

import pygame

from Class.GameManager import GameManage
from Class.Globals import Globals


class LocalOutcomeTests(unittest.TestCase):
    def setUp(self):
        Globals.reset()
        records = tempfile.TemporaryDirectory()
        self.addCleanup(records.cleanup)
        directory = patch("Class.GameManager.RECORDS_DIR", Path(records.name))
        directory.start()
        self.addCleanup(directory.stop)
        self.game = GameManage()
        self.board = self.game.chess_board
        self.board._animate_move = lambda *args: None
        pygame.event.post(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1,
                                              pos=self.game.menu.buttons[0].rect.center))
        self.game.check_event()

    def tearDown(self):
        self.game.network.shutdown()
        pygame.quit()
        Globals.reset()

    def assert_finished(self, expected):
        self.assertFalse(Globals.game_start)
        self.assertTrue(self.game.user_panel.control_up.timer.is_stop)
        self.assertTrue(self.game.user_panel.control_down.timer.is_stop)
        self.assertTrue(self.game._finish_if_terminal())
        self.assertEqual([s for s in self.game.chess_manual.record if s.startswith("#")], [expected])

    def test_repetition_is_recorded_once_with_both_clocks_stopped(self):
        for start, end in [(3, 4), (6, 5), (4, 3), (5, 6)] * 2:
            self.assertTrue(Globals.game_start)
            self.assertTrue(self.board.moveChess(self.game.screen, (2, start), (2, end)))
            self.game._finish_move()
        self.assert_finished("# 和棋（三次重复）")
        for ai in (self.board.ai_black, self.board.ai_red):
            self.assertEqual(len(ai._history), 9)
            self.assertEqual(ai._no_capture_plies, 8)

    def test_blocked_ai_finishes_instead_of_waiting(self):
        for row in range(6):
            for col in range(6):
                color = "white"
                if row < 2 and col < 2:
                    color = "red" if row or col else "black"
                self.board.chess_locs[row + 2][col + 2].color = pygame.Color(color)
        Globals.black, Globals.red = 1, 3
        self.board.startAI(True)
        self.game._tick_local_game()
        self.assert_finished("# 红方获胜（无合法走法）")

    def test_dismissing_settings_restores_result_on_screen(self):
        self.game.game_over(result="# 黑方获胜")
        last = self.game.chess_manual.textboxes[-1]
        with patch.object(last, "draw", wraps=last.draw) as redraw:
            self.game._draw_scene()
            redraw.assert_called_once_with(self.game.screen)

    def test_export_after_settings_change_keeps_original_match_settings(self):
        self.game.game_over(result="# 黑方获胜")
        settings = self.game.ai_settings.to_dict()
        self.game.ai_settings = replace(self.game.ai_settings, depth=7 if settings["depth"] != 7 else 3)
        path = self.game.export_record().with_suffix(".json")
        record = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(record["current_settings"], settings)
        self.assertEqual(record["initial_settings"], settings)

    def test_quiet_ply_limit(self):
        self.game._no_capture_plies = 79
        self.assertTrue(self.board.moveChess(self.game.screen, (2, 3), (2, 4)))
        with patch.object(self.game.user_panel, "startTimer") as start:
            self.game._finish_move()
            start.assert_not_called()
        self.assert_finished("# 和棋（连续80手未吃子）")
