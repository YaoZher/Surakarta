"""Offline coverage of win probabilities on the real Pygame game loop."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"
os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"

import pygame
from Class import I18n, Theme, WinEstimate
from Class.GameManager import GameManage
from Class.Globals import Globals
from engine import BoardState
from engine.zobrist import hash_board


class WinRateDesktopTests(unittest.TestCase):
    def setUp(self):
        Globals.reset()
        self.addCleanup(I18n.set_language, I18n.language())
        I18n.set_language("zh")
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        for p in (patch("Class.GameManager.RECORDS_DIR", root),
                  patch("Class.Settings.SETTINGS_PATH", root / "settings.json"),
                  patch.object(I18n, "LANGUAGE_PATH", root / "language.json")):
            p.start()
            self.addCleanup(p.stop)
        self.game = GameManage()
        self.panel = self.game.user_panel
        self.game.chess_board._animate_move = lambda *args: None
        pygame.event.clear()

    def tearDown(self):
        self.game._cancel_ai_turn()
        self.game.network.shutdown()
        Globals.reset()
        pygame.quit()

    def click(self, rect):
        pygame.event.post(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=rect.center))
        self.game.check_event()

    def key(self, key):
        pygame.event.post(pygame.event.Event(pygame.KEYDOWN, key=key, mod=0))
        self.game.check_event()

    def human_move(self):
        self.assertTrue(self.game.chess_board.moveChess(self.game.screen, (2, 3), (2, 4)))
        self.game._finish_move()

    def test_inference_only_after_real_positions_and_diagnostics_survive_switch(self):
        with patch.object(WinEstimate, "estimate", wraps=WinEstimate.estimate) as estimate:
            self.assertIsNone(self.panel.winrate)
            self.click(self.game.menu.buttons[0].rect)
            self.assertEqual(self.panel.winrate[0], "estimate")
            self.assertEqual(sum(self.panel.percentages(self.panel.winrate[1])), 100)
            estimate.assert_called_once_with(BoardState.initial(), history=(), quiet=0, limit=80)
            for _ in range(5):
                self.game._tick_local_game()
            self.assertEqual(estimate.call_count, 1)
            self.human_move()
            self.assertEqual(estimate.call_args.kwargs["history"], (hash_board(BoardState.initial()),))
            self.assertEqual(estimate.call_args.kwargs["quiet"], 1)
            self.game._tick_local_game()
            self.game._ai_task.join(timeout=3)
            self.game._tick_local_game()
            self.assertEqual(Globals.step, 2)
            self.assertIn("开局库", self.panel.ai_diagnostics.content)
            self.assertEqual(estimate.call_args.kwargs["history"], tuple(self.game._hashes[:-1]))
            self.key(pygame.K_F2)
            self.assertNotIn("开局库", self.panel.ai_diagnostics.content)
            self.assertEqual(estimate.call_count, 3)
            self.click(self.game.menu.buttons[1].rect)
            self.assertIsNone(self.game.user_panel.winrate)

    def test_hide_prevents_estimation_and_restores_the_current_board(self):
        with patch.object(WinEstimate, "estimate", wraps=WinEstimate.estimate) as estimate:
            self.click(self.panel.control_down.buttons[0].rect)
            self.click(self.panel.winrate_toggle)
            self.click(self.game.menu.buttons[0].rect)
            self.human_move()
            estimate.assert_not_called()
            self.key(pygame.K_F3)
            estimate.assert_called_once_with(self.game._positions[-1], history=tuple(self.game._hashes[:-1]),
                                             quiet=1, limit=80)
            self.key(pygame.K_F3)
            self.click(self.game.menu.buttons[1].rect)
            self.assertFalse(self.game.user_panel.winrate_enabled)
            self.assertIsNone(self.game.user_panel.winrate)

    def test_draw_and_clock_forfeit_override_the_last_estimate_even_if_hidden(self):
        self.click(self.game.menu.buttons[0].rect)
        self.game._no_capture_plies = 79
        self.human_move()
        self.assertEqual(self.panel.winrate, ("terminal", (0, 1, 0)))
        self.click(self.game.menu.buttons[1].rect)
        self.key(pygame.K_F3)
        self.click(self.game.menu.buttons[0].rect)
        self.game.game_over(result="# 红方获胜（黑方超时）")
        self.key(pygame.K_F3)
        self.assertEqual(self.game.user_panel.winrate, ("terminal", (0, 0, 1)))

    def test_network_hides_previous_data_and_blocks_estimation_and_toggle(self):
        self.click(self.game.menu.buttons[0].rect)
        self.game.game_over(result="# 黑方获胜")
        self.game.network.starting = True
        self.game.network._lock_controls()
        with patch.object(WinEstimate, "estimate") as estimate:
            self.game._update_winrate()
            self.key(pygame.K_F3)
            self.click(self.panel.winrate_toggle)
            self.game.network.redraw()
            estimate.assert_not_called()
        self.assertTrue(self.panel.winrate_enabled)
        self.assertTrue(self.panel.winrate_online)
        self.assertEqual(self.game.screen.get_at(self.panel.winrate_rect.center)[:3], Theme.APP_BG)

    def test_segments_follow_language_and_stay_clear_of_controls(self):
        panel, screen = self.panel, self.game.screen
        self.assertEqual(sum(panel.percentages((1/3, 1/3, 1/3))), 100)
        self.assertFalse(panel.winrate_rect.colliderect(panel.control_down.rect))
        self.assertFalse(panel.winrate_rect.colliderect(panel.ai_diagnostics.rect))
        for rtl in (False, True):
            I18n.set_language("ar" if rtl else "zh")
            for source in ("estimate", "endgame", "forced", "terminal"):
                panel.winrate = (source, (.4, .2, .4))
                panel.draw_winrate(screen)
                area = panel.winrate_rect
                self.assertTrue(area.contains(panel.winrate_toggle))
                left = screen.get_at((area.left + 20, area.top + 46))[:3]
                right = screen.get_at((area.right - 20, area.top + 46))[:3]
                self.assertEqual(left, Theme.RED_PIECE if rtl else Theme.BLACK_PIECE)
                self.assertEqual(right, Theme.BLACK_PIECE if rtl else Theme.RED_PIECE)

    def test_unavailable_model_does_not_interrupt_the_match(self):
        with patch.object(WinEstimate, "estimate", side_effect=OSError):
            self.click(self.game.menu.buttons[0].rect)
            self.human_move()
            self.assertTrue(Globals.game_start)
            self.assertEqual(Globals.step, 1)
            self.assertEqual(self.panel.winrate[0], "unavailable")
