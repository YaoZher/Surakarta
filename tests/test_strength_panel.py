import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame

from Class import I18n
from Class.DepthProbe import DepthResult
from Class.Element.SettingsPanel import SettingsPanel
from Class.Settings import AISettings, DEPTH_OPTIONS
from Class.GameManager import GameManage
from Class.Globals import Globals


def click(panel, rect):
    return panel.handle_event(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=rect.center))


class StrengthPanelTests(unittest.TestCase):
    def setUp(self):
        pygame.init()
        self.addCleanup(pygame.quit)
        self.screen = pygame.display.set_mode((1400, 700))
        self.addCleanup(I18n.set_language, I18n.language())
        self.original = AISettings(eval_profile="solid", total_time_ms=60000)
        self.panel = SettingsPanel(self.original)
        self.panel.open(self.original)

    def test_all_depths_and_controls_in_both_languages(self):
        panel = self.panel
        for language in ("zh", "ar"):
            I18n.set_language(language)
            panel.draw(self.screen)
            for key, rect in panel.controls.items():
                self.assertTrue(panel.card.contains(rect))
                self.assertEqual(rect.collidedictall(panel.controls, 1), [(key, rect)])
            panel.probe_result = DepthResult((5, 4))
            click(panel, panel.controls["lmr_on"])
            self.assertTrue(panel.settings.use_lmr)
            self.assertIsNone(panel.probe_result)
            panel.draw(self.screen)
            click(panel, panel.controls["lmr_off"])
            self.assertFalse(panel.settings.use_lmr)
            for depth in DEPTH_OPTIONS:
                click(panel, panel.depth_rects[depth])
                self.assertEqual(panel.settings.depth, depth)
            click(panel, panel.depth_plus)
            self.assertEqual(panel.settings.depth, 12)
            click(panel, panel.depth_rects[1])
            click(panel, panel.depth_minus)
            self.assertEqual(panel.settings.depth, 1)

    def test_actual_probe_backend_is_visible_in_both_languages(self):
        for lang in ("zh", "ar"):
            I18n.set_language(lang)
            for name, expected in (("native", "C++"), ("python", "Python")):
                self.panel.probe_result = DepthResult((7, 6), name)
                with patch.object(self.panel, "_label", wraps=self.panel._label) as labels:
                    self.panel._draw_probe(self.screen)
                title = labels.call_args_list[0].args[1]
                self.assertIn(expected, I18n.visual_text(title))

    def test_presets_then_manual_controls_and_cancel(self):
        panel = self.panel
        click(panel, panel.bonus_rects[False])
        click(panel, panel.preset_rects["deep"])
        self.assertEqual((panel.settings.depth, panel.settings.time_ms), (7, 10000))
        self.assertEqual(panel.settings.eval_profile, "solid")
        self.assertFalse(panel.settings.endgame_bonus)
        click(panel, panel.time_plus)
        self.assertIsNone(panel.settings.preset)
        self.assertEqual(panel.settings.time_ms, 15000)
        click(panel, panel.clock_plus)
        self.assertEqual(panel.settings.total_time_ms, 120000)
        click(panel, panel.profile_rects["baseline"])
        self.assertEqual(panel.settings.eval_profile, "baseline")
        self.assertEqual(click(panel, panel.cancel_rect), "cancel")
        panel.open(self.original)
        self.assertEqual(panel.settings, self.original)

    @patch("Class.Element.SettingsPanel.DepthProbe")
    def test_probe_duration_tracks_draft_clock_and_language_before_and_during_test(self, probe_type):
        panel = self.panel
        for lang in ("zh", "ar"):
            I18n.set_language(lang)
            panel.open(self.original)
            for key, seconds in ((None, "1.4"), ("clock_off", "8"), ("deep", "16"), ("probe", "16")):
                if key:
                    click(panel, panel.controls[key])
                with patch.object(panel, "_label", wraps=panel._label) as label:
                    panel._draw_probe(self.screen)
                detail = label.call_args.args[1]
                self.assertIn(seconds, detail)
                self.assertEqual(I18n.contains_arabic(detail), lang == "ar")
            panel.close()
        self.assertEqual(probe_type.return_value.cancel.call_count, 2)

    @patch("Class.Element.SettingsPanel.DepthProbe")
    def test_recommendation_is_opt_in_and_only_changes_depth(self, probe_type):
        probe = probe_type.return_value
        probe.is_alive.side_effect = (True, False)
        probe.error = False
        probe.result = DepthResult((5, 3))
        panel = self.panel
        click(panel, panel.controls["probe"])
        probe.start.assert_called_once()
        self.assertFalse(panel.poll_probe())
        self.assertTrue(panel.poll_probe())
        self.assertFalse(panel.poll_probe())
        self.assertEqual(panel.settings, self.original)
        for lang in ("zh", "ar"):
            I18n.set_language(lang)
            panel.draw(self.screen)
            click(panel, panel.controls["adopt"])
            self.assertEqual(panel.settings.depth, 3)
            self.assertEqual(panel.settings.time_ms, self.original.time_ms)
            self.assertEqual(panel.settings.eval_profile, self.original.eval_profile)
        click(panel, panel.time_minus)
        self.assertIsNone(panel.probe_result)
        self.assertEqual(click(panel, panel.apply_rect), "apply")
        self.assertFalse(panel.visible)

    @patch("Class.Element.SettingsPanel.DepthProbe")
    def test_stale_probes_never_apply_after_changes_or_cancel(self, probe_type):
        panel = self.panel
        for key in ("clock_minus", "time_minus", "baseline", "lmr_on", "probe", "cancel", "apply"):
            probe = probe_type.return_value
            probe.reset_mock()
            panel.open(self.original)
            click(panel, panel.controls["probe"])
            click(panel, panel.controls[key])
            probe.cancel.assert_called_once()
            self.assertFalse(panel.poll_probe())
            self.assertIsNone(panel.probe_result)

    @patch("Class.Element.SettingsPanel.DepthProbe")
    def test_incomplete_probe_cannot_be_adopted(self, probe_type):
        probe = probe_type.return_value
        probe.is_alive.return_value = False
        for result in (None, DepthResult((0, 2))):
            probe.result = result
            probe.error = result is None
            click(self.panel, self.panel.controls["probe"])
            self.assertTrue(self.panel.poll_probe())
            self.panel.draw(self.screen)
            click(self.panel, self.panel.controls["adopt"])
            self.assertEqual(self.panel.settings, self.original)


class SettingsFlowTests(unittest.TestCase):
    def setUp(self):
        Globals.reset()
        self.addCleanup(Globals.reset)
        self.addCleanup(pygame.quit)
        self.game = GameManage()
        self.addCleanup(self.game.network.shutdown)
        pygame.event.clear()

    def click(self, rect):
        pygame.event.post(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=rect.center))
        self.game.check_event()

    def test_apply_persists_to_disk_and_the_next_match_record(self):
        game = self.game
        panel = game.settings_panel
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            save = AISettings.save
            with patch.object(AISettings, "save", lambda s: save(s, path)):
                self.click(game.menu.buttons[4].rect)
                self.click(panel.preset_rects["light"])
                self.click(panel.depth_rects[12])
                self.click(panel.bonus_rects[False])
                self.click(panel.controls["lmr_on"])
                self.assertFalse(path.exists())
                self.click(panel.apply_rect)
            saved = AISettings.load(path)
            self.assertTrue(saved.use_lmr)
            self.assertEqual((saved.depth, saved.endgame_bonus, saved.time_ms), (12, False, 500))
            for ai in (game.chess_board.ai_black, game.chess_board.ai_red):
                self.assertTrue(ai.searcher.use_lmr)
                self.assertEqual((ai.max_depth, ai.endgame_bonus, ai.time_ms), (12, False, 500))
            with patch("Class.GameManager.RECORDS_DIR", Path(folder)):
                self.click(game.menu.buttons[0].rect)
                self.assertEqual(game.recorder.settings, saved.to_dict())
                self.assertFalse(game.menu.buttons[4].is_abled)

    def test_write_failure_keeps_session_settings_usable(self):
        panel = self.game.settings_panel
        self.click(self.game.menu.buttons[4].rect)
        self.click(panel.depth_rects[9])
        with patch.object(AISettings, "save", side_effect=PermissionError):
            self.click(panel.apply_rect)
        self.assertEqual(self.game.chess_board.ai_red.max_depth, 9)
        self.assertIn("未保存", self.game.user_panel.state.content)
        self.assertFalse(panel.visible)
