"""Depth limits shared by the searcher and desktop AI."""
import os
import unittest
from unittest.mock import Mock

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame

from Class import I18n, Theme
from Class.Assembly.UserPanel import UserPanel
from Class.Element.SearchAI import SearchAI
from engine import BoardState, Color
from engine.search import SearchLimits, SearchResult


class DepthLimitTests(unittest.TestCase):
    def test_endgame_boost_depends_on_board_and_choice(self):
        for count, bonus in ((7, 0), (6, 2), (5, 2), (4, 4), (2, 4)):
            with self.subTest(count=count):
                rows = ["B" * (count - 1) + "." * (7 - count)] + ["......"] * 4 + [".....R"]
                board = BoardState.from_rows(rows, Color.BLACK)
                self.assertEqual(SearchLimits(max_depth=12).target_depth(board), 12 + bonus)
                fixed = SearchLimits(max_depth=12, endgame_bonus=False)
                self.assertEqual(fixed.target_depth(board), 12)

    def test_adapter_passes_fixed_depth_to_real_search(self):
        board = BoardState.from_rows(["B....."] + ["......"] * 4 + [".....R"], Color.BLACK)
        ai = SearchAI("black")
        ai.configure(depth=1, endgame_bonus=False, time_ms=5_000,
                     total_time_ms=0, eval_profile="baseline")
        limits = ai.begin_turn(board)
        self.assertFalse(limits.endgame_bonus)
        result = ai.searcher.search(board, limits)
        self.assertEqual(result.depth, 1)
        self.assertFalse(result.timed_out)
        self.assertIn(result.move, board.legal_moves())


class SearchFeedbackTests(unittest.TestCase):
    def test_completed_depth_can_be_below_the_endgame_target(self):
        board = BoardState.from_rows(["RB....", "B.B..."] + ["......"] * 4, Color.BLACK)
        ai = SearchAI("black")
        ai.configure(depth=12, time_ms=100, total_time_ms=0, eval_profile="baseline")
        limits = ai.begin_turn(board)
        ai.last_result = ai.searcher.search(board, limits)
        text = UserPanel.format_ai_diagnostics(ai)
        self.assertIn("深度1/16", text)
        self.assertNotIn("剩余", text)
        self.assertNotIn("超时", text)
        ai.reset_game_state()
        self.assertEqual(ai.diagnostics()["target_depth"], 12)
        self.assertEqual(ai.diagnostics()["depth"], 0)

    def test_bilingual_feedback_fits_and_preserves_the_clock(self):
        pygame.init()
        self.addCleanup(pygame.quit)
        self.addCleanup(I18n.set_language, I18n.language())
        ai = SearchAI("black")
        ai.clock = Mock()
        ai.clock.remaining_ms.return_value = 7_200_000
        ai.last_target_depth = 16
        ai.last_result = SearchResult(None, 0, 12, 9_999_999, 20_007, True)
        for language in ("zh", "ar"):
            I18n.set_language(language)
            for forfeit, fallback, expected in (
                (False, False, "9,999,999节点"),
                (False, True, "已启用兜底"),
                (True, True, "超时判负"),
            ):
                ai.time_forfeit = forfeit
                ai.used_fallback = fallback
                text = UserPanel.format_ai_diagnostics(ai)
                self.assertIn(expected, text)
                visual = I18n.visual_text(text)
                for field in ("12/16", "20007ms", "120:00"):
                    self.assertIn(field, visual)
                if language == "ar":
                    self.assertNotRegex(visual, r"[\u3400-\u9fff]")
                # The 300 px player panel minus its two 14 px margins and text padding.
                surface = I18n.render_text(text, Theme.FONT_REGULAR, 11, Theme.TEXT_SECONDARY)
                self.assertLessEqual(surface.get_width(), 260)
