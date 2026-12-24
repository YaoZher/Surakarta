"""Entry points must not bill or overwrite settings on startup."""
import os
from unittest import TestCase
from unittest.mock import patch

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"

import pygame
from Class.GameManager import GameManage
from Class.Globals import Globals
from Class.Settings import AISettings
from engine import Color
from engine.deepseek import DeepSeekError
from tools import deepseek_game


class LauncherTests(TestCase):
    def setUp(self):
        Globals.reset()
        self.addCleanup(Globals.reset)
        self.addCleanup(pygame.quit)

    @patch.object(AISettings, "load", return_value=AISettings())
    @patch.object(AISettings, "save")
    def test_default_mode_is_enhanced_and_local(self, save, load):
        gm = GameManage()
        self.addCleanup(gm.network.shutdown)
        load.assert_called_once()
        self.assertTrue(gm.chess_board.ai_red.is_start)
        self.assertFalse(gm.chess_board.ai_black.is_start)
        self.assertEqual(gm.chess_board.ai_red.max_depth, 12)
        self.assertEqual(gm.chess_board.ai_red.time_ms, 10_000)
        self.assertTrue(gm.chess_board.ai_red.searcher.nnue)
        self.assertEqual(gm.ai_settings.eval_profile, "tuned_2026")
        self.assertTrue(gm.ai_settings.dynamic_depth and gm.ai_settings.master)
        self.assertTrue(gm.user_panel.winrate_enabled)
        self.assertFalse(gm.ai_settings.use_lmr)
        self.assertTrue(gm.ai_settings.endgame_bonus)
        self.assertFalse(gm._deepseek_sides)
        save.assert_not_called()

    def test_desktop_opt_in(self):
        with patch.dict(os.environ, DEEPSEEK_API_KEY="unit-test"), \
                patch("builtins.input", side_effect=["2", "y", "0.75"]), \
                patch("builtins.print"), patch("engine.deepseek._post") as send:
            player = deepseek_game.prompt()
            self.assertEqual(player.model, "deepseek-v4-pro")
            self.assertEqual(player.budget_cny, 0.75)
            self.assertTrue(player.thinking)
            gm = GameManage(deepseek_player=player)
            self.addCleanup(gm.network.shutdown)
            self.assertEqual(gm._deepseek_sides, {Color.RED})
            self.assertTrue(gm.chess_board.ai_black.is_start)
            self.assertTrue(gm.chess_board.ai_red.is_start)
            self.assertFalse(Globals.game_start)
            send.assert_not_called()

    def test_invalid_choice_rejected_before_key_entry(self):
        with patch("builtins.input", return_value="3"), patch("builtins.print"), \
                patch("tools.deepseek_game.getpass") as key:
            with self.assertRaises(DeepSeekError):
                deepseek_game.prompt()
            key.assert_not_called()
