"""Exercise the default desktop with isolated settings and offline Pygame controls."""
import json
from dataclasses import replace
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"
os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"

import pygame
from Class import I18n
from Class.Assembly.UserPanel import UserPanel
from Class.DepthProbe import DepthProbe, DepthResult
from Class.Element.SearchAI import SearchAI
from Class.GameManager import GameManage
from Class.Globals import Globals
from Class.Settings import AISettings
from engine import BoardState, Color
from engine.eval_config import get_eval_weights
from engine.search import Searcher, SearchResult


class EnhancedDesktopTests(TestCase):
    def setUp(self):
        Globals.reset()
        self.addCleanup(Globals.reset)
        self.addCleanup(pygame.quit)
        self.addCleanup(I18n.set_language, I18n.language())
        I18n.set_language("zh")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.path = root / "prefs.json"
        records = patch("Class.GameManager.RECORDS_DIR", root / "records")
        records.start()
        self.addCleanup(records.stop)
        settings = patch("Class.Settings.SETTINGS_PATH", self.path)
        settings.start()
        self.addCleanup(settings.stop)

    def start(self):
        self.game = GameManage()
        self.addCleanup(self.game.network.shutdown)
        pygame.event.clear()
        return self.game

    def click(self, rect):
        pygame.event.post(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=rect.center))
        self.game.check_event()

    def test_launcher_configures_local_players_without_billing_or_disk_changes(self):
        with patch.dict(os.environ):
            import main
        with (patch.object(GameManage, "run", autospec=True) as run,
              patch("engine.deepseek._post") as send):
            main.main([])
            game = run.call_args.args[0]
            self.addCleanup(game.network.shutdown)
            send.assert_not_called()
        self.assertFalse(Globals.game_start)
        self.assertFalse(game.chess_board.ai_black.is_start)
        self.assertTrue(game.chess_board.ai_red.is_start)
        self.assertFalse(game._deepseek_sides)
        for ai in (game.chess_board.ai_black, game.chess_board.ai_red):
            self.assertEqual((ai.max_depth, ai.time_ms, ai.total_time_ms), (12, 10_000, 900_000))
            self.assertTrue(ai.endgame_bonus)
            self.assertTrue(ai.searcher.dynamic_depth)
            self.assertTrue(ai.searcher.nnue)
            self.assertFalse(ai.searcher.neural)
            self.assertTrue(ai.searcher.master and ai.searcher.use_book and ai.searcher.use_endgames)
            self.assertFalse(ai.searcher.use_lmr)
            self.assertEqual(ai.searcher.eval_weights, get_eval_weights("tuned_2026"))
        self.assertEqual(game.menu.profile_label.content, "tuned_2026 + NNUE")
        self.assertIn("NNUE 四代强化版", game.menu.mode_label.content)
        self.assertIn("动态搜索", game.menu.mode_label.content)
        self.assertFalse(self.path.exists())

    def test_changes_survive_restart_and_only_apply_saves(self):
        game = self.start()
        panel = game.settings_panel
        self.click(game.menu.buttons[4].rect)
        self.click(panel.controls["dynamic_off"])
        self.click(panel.controls["paper_2022"])
        self.click(panel.cancel_rect)
        self.assertFalse(self.path.exists())
        self.assertTrue(game.ai_settings.dynamic_depth)
        self.assertEqual(game.ai_settings.eval_profile, "tuned_2026")
        self.click(game.menu.buttons[4].rect)
        self.click(panel.controls["dynamic_off"])
        self.click(panel.controls["paper_2022"])
        self.click(panel.depth_rects[4])
        self.click(panel.apply_rect)
        self.assertIn("常规搜索", game.menu.mode_label.content)
        self.assertEqual(game.menu.profile_label.content, "paper_2022")
        self.click(game.menu.buttons[0].rect)
        self.assertFalse(game.recorder.settings["dynamic_depth"])
        self.assertFalse(game.recorder.settings["nnue"])
        self.assertEqual(game.recorder.settings["eval_profile"], "paper_2022")
        self.click(game.menu.buttons[1].rect)
        self.assertEqual(game.chess_board.ai_red.max_depth, 4)
        self.assertTrue(game.chess_board.ai_red.is_start)
        for ai in (game.chess_board.ai_black, game.chess_board.ai_red):
            self.assertFalse(ai.searcher.dynamic_depth)
            self.assertEqual(ai.searcher.eval_weights, get_eval_weights("paper_2022"))
            self.assertFalse(ai.searcher.use_book)
            self.assertFalse(ai.searcher.nnue)
        self.assertEqual(AISettings.load(), game.ai_settings)

    def test_switch_between_nnue_and_tuned_preserves_other_options(self):
        game = self.start()
        panel = game.settings_panel
        self.click(game.menu.buttons[4].rect)
        for key in ("depth_4", "clock_off", "bonus_off", "time_minus", "dynamic_off"):
            self.click(panel.controls[key])
        before = panel.settings
        panel.probe_result = DepthResult((6, 5))
        self.click(panel.controls["tuned_2026"])
        self.assertIsNone(panel.probe_result)
        self.assertEqual(panel.settings, replace(before, nnue=False))
        self.click(panel.apply_rect)
        self.assertEqual(AISettings.load(), replace(before, nnue=False))
        for ai in (game.chess_board.ai_black, game.chess_board.ai_red):
            self.assertFalse(ai.searcher.nnue)
            self.assertTrue(ai.searcher.use_book and ai.searcher.use_endgames)
        self.click(game.menu.buttons[4].rect)
        self.click(panel.controls["solid"])
        self.click(panel.controls["nnue"])
        self.click(panel.apply_rect)
        self.assertEqual(AISettings.load(), before)
        self.assertTrue(game.chess_board.ai_red.searcher.nnue)
        previous = before.to_dict()
        del previous["nnue"]
        self.assertEqual(AISettings.from_dict(previous), before)
        self.assertFalse(AISettings.from_dict(dict(previous, eval_profile="solid", nnue=True)).nnue)
        self.assertFalse(AISettings.from_dict(dict(previous, nnue="true")).nnue)

    def test_missing_weights_offer_local_fallback_before_starting(self):
        game = self.start()
        with patch("engine.nnue.load_model", side_effect=FileNotFoundError):
            self.click(game.menu.buttons[0].rect)
        self.assertFalse(Globals.game_start)
        self.assertIsNone(game.recorder)
        self.assertFalse(self.path.exists())
        self.assertIn("NNUE", game.user_panel.state.content)
        self.assertEqual(game.menu.profile_label.content, "tuned_2026")
        self.assertEqual(game.ai_settings, AISettings(nnue=False))
        self.click(game.menu.buttons[0].rect)
        self.assertTrue(Globals.game_start)
        self.assertFalse(game.recorder.settings["nnue"])
        self.assertNotIn("请再次点击开始", game.user_panel.ai_diagnostics.content)

    def test_previous_bundled_file_upgrades_without_overwriting_it(self):
        old = json.dumps({"depth": 5, "time_ms": 5000, "total_time_ms": 900000,
                          "eval_profile": "paper_2022"})
        self.path.write_text(old, encoding="utf-8")
        self.assertEqual(self.start().ai_settings, AISettings())
        self.assertEqual(self.path.read_text(encoding="utf-8"), old)
        custom = AISettings(depth=5, eval_profile="paper_2022", master=False, dynamic_depth=False)
        custom.save()
        self.assertEqual(AISettings.load(), custom)

    def test_failed_save_keeps_changes_for_restart_only(self):
        game = self.start()
        panel = game.settings_panel
        self.click(game.menu.buttons[4].rect)
        self.click(panel.depth_rects[9])
        with patch.object(AISettings, "save", side_effect=PermissionError):
            self.click(panel.apply_rect)
        self.assertFalse(panel.visible)
        self.assertEqual(game.chess_board.ai_red.max_depth, 9)
        self.assertIn("未保存", game.user_panel.state.content)
        self.click(game.menu.buttons[0].rect)
        self.click(game.menu.buttons[1].rect)
        self.assertEqual(game.chess_board.ai_red.max_depth, 9)
        self.assertFalse(self.path.exists())

    def test_existing_custom_settings_and_restore_defaults(self):
        old = {"depth": 3, "time_ms": 500, "eval_profile": "solid", "use_lmr": True}
        self.path.write_text(json.dumps(old), encoding="utf-8")
        game = self.start()
        custom = AISettings(**old, master=False)
        self.assertEqual(game.ai_settings, custom)
        self.assertTrue(game.chess_board.ai_red.searcher.use_lmr)
        panel = game.settings_panel
        self.click(game.menu.buttons[4].rect)
        self.click(panel.controls["defaults"])
        self.assertEqual(panel.settings, AISettings())
        self.assertEqual(game.ai_settings, custom)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), old)
        self.click(panel.apply_rect)
        self.assertEqual(AISettings.load(), AISettings())
        self.assertEqual(game.ai_settings, AISettings())
        self.assertTrue(game.chess_board.ai_red.searcher.use_book)
        for payload in ({"dynamic_depth": 1}, {"dynamic_depth": "false"}):
            self.assertFalse(AISettings.from_dict(payload).dynamic_depth)

    def test_mode_controls_and_footer_fit_both_languages(self):
        game = self.start()
        panel = game.settings_panel
        for language in ("zh", "ar"):
            I18n.set_language(language)
            panel.open(game.ai_settings)
            game._draw_scene()
            for label in (game.menu.mode_label, game.menu.depth_label, game.menu.profile_label):
                self.assertTrue(label.rect.contains(label.text_rect))
                if language == "ar":
                    self.assertNotRegex(label.rendered_content, r"[\u3400-\u9fff]")
            for name, rect in panel.controls.items():
                self.assertTrue(panel.card.contains(rect))
                self.assertEqual(rect.collidedictall(panel.controls, 1), [(name, rect)])
            panel.probe_result = DepthResult((14, 13))
            self.assertEqual(panel.probe_result.depth, 12)
            self.click(panel.controls["dynamic_off"])
            self.assertIsNone(panel.probe_result)
            self.assertFalse(panel.settings.dynamic_depth)
            self.click(panel.controls["dynamic_on"])
            self.assertTrue(panel.settings.dynamic_depth)
            self.click(panel.cancel_rect)

    def test_depth_probe_uses_the_selected_weights_and_dynamic_controller(self):
        settings = AISettings(eval_profile="tuned_2026", dynamic_depth=True)
        with patch.object(Searcher, "search", autospec=True,
                          return_value=SearchResult(None, 0, 13, 100, 10, False)) as search:
            probe = DepthProbe(settings)
            probe.run()
        self.assertEqual(search.call_count, 2)
        self.assertEqual(probe.result.depth, 12)
        for call in search.call_args_list:
            self.assertTrue(call.args[0].dynamic_depth)
            self.assertTrue(call.args[0].nnue)
            self.assertEqual(call.args[0].eval_weights, get_eval_weights("tuned_2026"))

    def test_completed_depth_and_target_do_not_stack_with_endgame_bonus(self):
        board = BoardState.from_rows(["......", "......", "...RRB", "B.....", "......", "B....."],
                                     Color.BLACK)
        ui = SimpleNamespace(chess_locs=[[object() for _ in range(10)] for _ in range(10)])
        for bonus in (False, True):
            ai = SearchAI("black")
            ai.configure(depth=2, time_ms=5000, total_time_ms=0, eval_profile="tuned_2026",
                         endgame_bonus=bonus, dynamic_depth=True)
            ai.searcher.backend = "python"
            limits = ai.begin_turn(board)
            result = ai.searcher.search(board, limits)
            ai.finish_turn(board, result, ui)
            self.assertEqual(ai.searcher.stats.dynamic_target, 0 if bonus else 4)
            self.assertEqual(ai.diagnostics()["target_depth"], 4)
            self.assertIn("4/4", UserPanel.format_ai_diagnostics(ai))
