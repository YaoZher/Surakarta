"""GUI and match tests for enhanced search and local databases."""
import os
from argparse import Namespace
from collections import Counter
from copy import deepcopy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"
os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"

import pygame
from Class import I18n
from Class.Assembly.UserPanel import UserPanel
from Class.DepthProbe import DepthProbe
from Class.GameManager import GameManage
from Class.Globals import Globals
from Class.Settings import AISettings
from engine import BoardState
from engine.native import LIBRARY
from engine.search import Searcher, SearchLimits, SearchResult
from engine.zobrist import hash_board
from tools.master_match import CURRENT, schedule, run, verify


class EnhancedTests(TestCase):
    def setUp(self):
        Globals.reset()
        self.addCleanup(Globals.reset)
        self.addCleanup(pygame.quit)
        self.addCleanup(I18n.set_language, I18n.language())
        I18n.set_language("zh")

    def test_real_opening_reply_and_session_toggle(self):
        with patch.dict(os.environ):
            import main
        with (patch.object(sys, "argv", ["main.py", "--master"]),
              patch.object(GameManage, "run", autospec=True) as launch,
              patch.object(AISettings, "load", return_value=AISettings()),
              patch.object(AISettings, "save") as save, patch("engine.deepseek._post") as post):
            main.main()
            game = launch.call_args.args[0]
            self.addCleanup(game.network.shutdown)
            self.assertFalse(game._deepseek_sides)
            self.assertTrue(game.ai_settings.master)
            save.assert_not_called()
            ai = game.chess_board.ai_red
            self.assertTrue(ai.is_start and ai.searcher.master and ai.searcher.use_book)
            self.assertFalse(ai.searcher.use_lmr)
            game.chess_board.initChess()
            board = BoardState.initial()
            for move in board.legal_moves():
                child = board.apply(move)
                ai.sync_game_history(child, [hash_board(board), hash_board(child)], 1)
                limits = ai.begin_turn(child)
                res = ai.searcher.search(child, limits)
                self.assertIn(res.move, child.legal_moves())
                self.assertEqual((res.depth, ai.searcher.stats.source), (0, "book"))
                ai.finish_turn(child, res, game.chess_board)
                self.assertIn("开局库", UserPanel.format_ai_diagnostics(ai))
            panel = game.settings_panel
            panel.open(game.ai_settings)
            for language in ("ar", "zh"):
                I18n.set_language(language)
                game._draw_scene()
                self.assertTrue(game.menu.mode_label.rect.contains(game.menu.mode_label.text_rect))
                if language == "ar":
                    self.assertNotRegex(game.menu.mode_label.rendered_content, r"[\u3400-\u9fff]")
                    self.assertNotRegex(UserPanel.format_ai_diagnostics(ai), r"[\u3400-\u9fff]")
            for rect in (panel.controls["engine_off"], panel.apply_rect):
                pygame.event.post(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=rect.center))
                game.check_event()
            self.assertFalse(ai.searcher.master or ai.searcher.use_endgames or ai.searcher.use_book)
            self.assertTrue(ai.searcher.dynamic_depth)
            self.assertEqual(ai.eval_profile, "tuned_2026")
            save.assert_called_once()
            post.assert_not_called()

    def test_probe_and_settings(self):
        cfg = AISettings(master=True, dynamic_depth=True, eval_profile="tuned_2026")
        self.assertEqual(AISettings.from_dict(cfg.to_dict()), cfg)
        self.assertFalse(AISettings.from_dict({"master": "yes"}).master)
        with patch.object(Searcher, "search", autospec=True,
                          return_value=SearchResult(None, 0, 8, 100, 10, False)) as search:
            probe = DepthProbe(cfg)
            probe.run()
        self.assertEqual(probe.result.depth, 8)
        for call in search.call_args_list:
            self.assertTrue(call.args[0].master)
            self.assertFalse(call.args[0].use_book)

    def test_root_history_and_terminal_checks_precede_lookup(self):
        ai = Searcher(use_book=True)
        start = BoardState.initial()
        self.assertIn(ai.search(start).move, start.legal_moves())
        self.assertEqual(ai.stats.source, "book")
        repeated = (hash_board(start),) * 2
        self.assertIsNone(ai.search(start, SearchLimits(full_history=repeated)).move)
        self.assertNotEqual(ai.stats.source, "book")

    def test_balanced_schedule(self):
        opts = Namespace(pairs=48, suite="mixed", seed=732611)
        self.assertEqual(Counter(map(len, schedule(opts))), {1: 8, 2: 16, 8: 24})
        self.assertEqual(len(set(schedule(opts))), 48)

    @skipUnless(LIBRARY.is_file(), "requires the optional native library")
    def test_control_hits_and_damage_detection(self):
        with TemporaryDirectory() as tmp:
            opts = Namespace(suite="initial", seed=123, pairs=1, workers=1, max_plies=2,
                             reference=CURRENT, time_ms=50, variant="all", saturate=True,
                             output=Path(tmp) / "tiny.json")
            doc = run(opts)
            self.assertEqual(verify(doc)["current"]["sources"], {"book": 2})
            self.assertEqual(verify(doc)["opponent"]["sources"], {"search": 2})
            for key, value in (("source", "endgame"), ("move", "B1A1"), ("effective_ms", 51)):
                broken = deepcopy(doc)
                broken["games"][1]["moves"][0][key] = value
                with self.assertRaises(ValueError):
                    verify(broken)
