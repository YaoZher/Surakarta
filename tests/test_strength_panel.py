import os
import unittest

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame

from Class import I18n
from Class.Element.SettingsPanel import SettingsPanel
from Class.Settings import AISettings, DEPTH_OPTIONS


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
            for depth in DEPTH_OPTIONS:
                click(panel, panel.depth_rects[depth])
                self.assertEqual(panel.settings.depth, depth)
            click(panel, panel.depth_plus)
            self.assertEqual(panel.settings.depth, 12)
            click(panel, panel.depth_rects[1])
            click(panel, panel.depth_minus)
            self.assertEqual(panel.settings.depth, 1)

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
