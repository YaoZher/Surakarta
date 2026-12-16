from pathlib import Path
import tempfile
import unittest

from Class.Settings import AISettings, DEPTH_OPTIONS, TIME_OPTIONS_MS


class StrengthSettingsTests(unittest.TestCase):
    def test_full_range_and_clamping(self):
        self.assertEqual(DEPTH_OPTIONS, tuple(range(1, 13)))
        self.assertEqual(AISettings(depth=0, time_ms=1).normalized(),
                         AISettings(depth=1, time_ms=100))
        self.assertEqual(AISettings(depth=99, time_ms=99999).normalized(),
                         AISettings(depth=12, time_ms=20000))
        for value in TIME_OPTIONS_MS:
            self.assertEqual(AISettings(time_ms=value).normalized().time_ms, value)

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
