"""Regression tests for the local game settings, timer and window."""
import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame
from Class import I18n
from Class.Element.Timer import Timer
from Class.Settings import AISettings


class TimerTests(unittest.TestCase):
    def test_elapsed_minutes_and_reset(self):
        textbox = Mock()
        timer = Timer(textbox)
        screen = object()
        for seconds, label in ((3599, "59:59"), (3661, "61:01"), (7200, "120:00")):
            with self.subTest(seconds=seconds):
                timer.miliseconds = seconds * 1000
                timer._refresh_text(screen)
                textbox.updateContent.assert_called_with(screen, f"用时：{label}")

        timer.reset(screen)
        self.assertTrue(timer.is_stop)
        self.assertEqual(timer.miliseconds, 0)
        textbox.updateContent.assert_called_with(screen, "用时：00:00")


class SettingsTests(unittest.TestCase):
    def test_legacy_settings_keep_values_without_total_clock(self):
        payload = {"depth": 7, "time_ms": 250, "eval_profile": "solid"}
        self.assertEqual(AISettings.from_dict(payload), AISettings(**payload))

    def test_invalid_fields_fall_back_independently(self):
        payload = {"depth": None, "time_ms": "500", "total_time_ms": "invalid"}
        self.assertEqual(AISettings.from_dict(payload), AISettings(time_ms=500))
        self.assertEqual(AISettings.from_dict(None), AISettings())


class StartupTests(unittest.TestCase):
    def test_entry_point_preserves_arabic_caption(self):
        with patch.dict(os.environ):
            import main

        self.addCleanup(I18n.set_language, I18n.language())
        self.addCleanup(pygame.quit)
        I18n.set_language("ar")
        with patch.object(main.GameManage, "run", autospec=True) as run:
            main.main([])
            self.addCleanup(run.call_args.args[0].network.shutdown)
            self.assertEqual(pygame.display.get_caption()[0], "سوراكارتا")
