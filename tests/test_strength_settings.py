from pathlib import Path
import tempfile
import unittest

from Class.Settings import AISettings, DEPTH_OPTIONS, STRENGTH_PRESETS, TIME_OPTIONS_MS


class StrengthSettingsTests(unittest.TestCase):
    def test_presets_only_change_search_effort(self):
        custom = AISettings(depth=8, time_ms=2000, total_time_ms=0,
                            eval_profile="solid", endgame_bonus=False)
        self.assertIsNone(custom.preset)
        self.assertEqual(AISettings(depth=5, time_ms=5_000).preset, "balanced")
        for name, pair in STRENGTH_PRESETS.items():
            applied = custom.with_preset(name)
            self.assertEqual((applied.depth, applied.time_ms), pair)
            self.assertEqual(applied.preset, name)
            self.assertEqual(applied.normalized(), applied)
            self.assertEqual(applied.total_time_ms, 0)
            self.assertEqual(applied.eval_profile, "solid")
            self.assertFalse(applied.endgame_bonus)

    def test_full_range_and_clamping(self):
        self.assertEqual(DEPTH_OPTIONS, tuple(range(1, 13)))
        self.assertEqual(AISettings(depth=0, time_ms=1).normalized(),
                         AISettings(depth=1, time_ms=100))
        self.assertEqual(AISettings(depth=99, time_ms=99999).normalized(),
                         AISettings(depth=12, time_ms=20000))
        for value in TIME_OPTIONS_MS:
            self.assertEqual(AISettings(time_ms=value).normalized().time_ms, value)

    def test_lmr_requires_an_explicit_boolean_and_survives_preset_changes(self):
        from Class.Assembly.ChessBoard import ChessBoard

        for payload in ({}, {"use_lmr": "true"}, {"use_lmr": 1}, {"use_lmr": None}):
            self.assertFalse(AISettings.from_dict(payload).use_lmr)
        board = ChessBoard(0, 700, 0, 700)
        for enabled in (True, False):
            settings = AISettings(master=False, use_lmr=enabled).with_preset("deep")
            saved = AISettings.from_dict(settings.to_dict())
            self.assertEqual(saved.use_lmr, enabled)
            board.apply_ai_settings(saved)
            for ai in (board.ai_black, board.ai_red):
                self.assertEqual(ai.searcher.use_lmr, enabled)

    def test_saved_custom_depth_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            for depth in DEPTH_OPTIONS:
                custom = AISettings(depth=depth, time_ms=3000, total_time_ms=0,
                                    eval_profile="solid", endgame_bonus=False)
                custom.save(path)
                self.assertEqual(AISettings.load(path), custom)

    def test_old_files_keep_automatic_endgames_and_both_sides_accept_fixed_depth(self):
        from Class.Assembly.ChessBoard import ChessBoard
        from engine import BoardState, Color

        for payload in ({"depth": 5}, {"endgame_bonus": "false"}):
            self.assertTrue(AISettings.from_dict(payload).endgame_bonus)
        board = ChessBoard(0, 700, 0, 700)
        board.apply_ai_settings(AISettings(depth=12, time_ms=20000, total_time_ms=0,
                                          endgame_bonus=False))
        for ai, side in ((board.ai_black, Color.BLACK), (board.ai_red, Color.RED)):
            position = BoardState.from_rows(["B....."] + ["......"] * 4 + [".....R"], side)
            limits = ai.begin_turn(position)
            self.assertEqual(limits.target_depth(position), 12)
            self.assertEqual(limits.time_ms, 20000)
