"""Offline matches must use the referee's rules regardless of search version."""
import io
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from engine import Move, native
from tools import ai_match


class OfflineMatchTests(unittest.TestCase):
    @unittest.skipUnless(native.LIBRARY.is_file(), "build both native players first")
    def test_equal_native_players_reproduce_swapped_games_without_colour_bias(self):
        options = SimpleNamespace(opponent=ai_match.CURRENT, profile="paper_2022",
                                  opponent_profile="paper_2022", openings=3, native=True,
                                  opponent_native=True, depth=2, time_ms=10000, max_plies=180)
        report = ai_match.run(options)
        self.assertEqual(report["current"]["timeouts"] + report["opponent"]["timeouts"], 0)
        self.assertEqual(report["paired"]["scored_pairs"], 3)
        self.assertEqual(report["paired"]["score_rate"], 0.5)
        self.assertEqual(report["paired"]["pair_scores"]["1"], 3)
        for first, second in zip(report["games"][::2], report["games"][1::2]):
            for field in ("move", "depth", "score", "nodes"):
                self.assertEqual([m[field] for m in first["moves"]], [m[field] for m in second["moves"]])

    def test_help_and_mutually_exclusive_opening_modes(self):
        with patch("sys.argv", ["ai_match.py", "--help"]), patch("sys.stdout", io.StringIO()) as out:
            with self.assertRaises(SystemExit) as exit_code:
                ai_match.main()
            self.assertEqual(exit_code.exception.code, 0)
            self.assertIn(b"--pairs", out.getvalue().encode("ascii"))
        args = ["ai_match.py", "--openings", str(len(ai_match.OPENINGS)), "--pairs", "1"]
        with patch("sys.argv", args), patch("sys.stderr", io.StringIO()), patch.object(ai_match, "run") as run:
            with self.assertRaises(SystemExit) as exit_code:
                ai_match.main()
            self.assertEqual(exit_code.exception.code, 2)
            run.assert_not_called()
        self.assertEqual(ai_match.schedule(SimpleNamespace(openings=None))[0], ai_match.OPENINGS)

    def test_replay_verifies_every_move_and_the_verdict(self):
        settings = SimpleNamespace(max_plies=2)
        game = {"opening": [], "black": "current", "red": "opponent",
                "moves": [{"player": "current", "move": "A2B3"},
                          {"player": "opponent", "move": "C5D4"}],
                "reason": "ply_limit", "result": "unresolved"}
        verified = ai_match.replay_game(game, "current", (), settings)
        self.assertEqual(verified["result"], "unresolved")
        for change in ({"black": "opponent"}, {"result": "draw"}, {"reason": "no_pieces"},
                       {"opening": ["A2B3"]}, {"moves": game["moves"][:1]},
                       {"moves": game["moves"] * 2}, {"moves": game["moves"][::-1]},
                       {"moves": [{"player": "current", "move": "A1F6"}]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                ai_match.replay_game({**game, **change}, "current", (), settings)

    def test_replay_detects_trailing_move_after_terminal_opening(self):
        settings = SimpleNamespace(max_plies=2)
        opening = ("A2A3", "A5A4", "A3A2", "A4A5") * 2
        game = ai_match.play({}, "current", opening, settings)
        self.assertEqual(ai_match.replay_game(game, "current", opening, settings), game)
        game["moves"].append({"player": "current", "move": "A2A3"})
        with self.assertRaises(ValueError):
            ai_match.replay_game(game, "current", opening, settings)

    def test_phase_adjustment_and_optional_endgame_depth_are_recorded(self):
        with ai_match.load_engine(ai_match.CURRENT, "test") as package:
            player = ai_match.Player(package, "baseline")
            options = SimpleNamespace(depth=1, time_ms=1000)
            _, opening = player.choose(options, 0)
            self.assertEqual(opening["effective_ms"], 600)
            self.assertEqual(opening["target_depth"], 1)
            self.assertIn("score", opening)
            self.assertGreater(opening["qnodes"], 0)
            player.board = package.BoardState.from_rows(
                ["..B...", "......", "...RB.", ".R....", "......", "......"], package.Color.RED)
            _, endgame = player.choose(options, 0)
            self.assertEqual(endgame["effective_ms"], 800)
            self.assertEqual(endgame["target_depth"], 5)
            options.endgame_bonus = False
            _, fixed = player.choose(options, 0)
            self.assertEqual(fixed["target_depth"], 1)

    def test_generated_schedule_runs_two_games_per_line_and_preserves_odd_plies(self):
        options = SimpleNamespace(opponent=ai_match.CURRENT, profile="baseline",
                                  opponent_profile="baseline", pairs=2, seed=17, opening_plies=3,
                                  depth=1, time_ms=200, max_plies=1)
        lines, plan = ai_match.schedule(options)
        report = ai_match.run(options)
        self.assertEqual(report["schedule"], plan)
        self.assertEqual(plan["pairs"], 2)
        self.assertEqual(plan["seed"], 17)
        self.assertEqual([g["opening"] for g in report["games"]], [lines[0]] * 2 + [lines[1]] * 2)
        for game in report["games"]:
            self.assertEqual(game["moves"][0]["player"], game["red"])

    def test_generator_settings_cannot_silently_select_fixed_openings(self):
        for arg in ({"seed": 0}, {"opening_plies": 3}):
            with self.assertRaisesRegex(ValueError, "--pairs"):
                ai_match.schedule(SimpleNamespace(openings=3, **arg))

    @unittest.skipUnless(native.LIBRARY.is_file(), "build both native players first")
    def test_dual_native_keeps_profiles_and_options_when_colours_swap(self):
        options = SimpleNamespace(opponent=ai_match.CURRENT, profile="paper_2022",
                                  opponent_profile="baseline", openings=1, native=True,
                                  opponent_native=True, opponent_lmr=True, depth=2,
                                  time_ms=2000, max_plies=2)
        report = ai_match.run(options)
        for role in ("current", "opponent"):
            self.assertEqual(report[role]["backend"], "native")
            self.assertEqual(report[role]["moves"], 2)
            self.assertEqual(len(report[role]["native_library_sha256"]), 64)
            self.assertEqual(report[role]["native_source_sha256"],
                             native.source_id(ai_match.ROOT / "native").decode("ascii"))
        self.assertEqual(report["opponent"]["profile"], "baseline")
        self.assertTrue(report["opponent"]["lmr"])
        self.assertFalse(report["current"]["lmr"])

    def test_invalid_opponent_is_detected_before_play(self):
        options = SimpleNamespace(opponent=ai_match.CURRENT, profile="baseline",
                                  opponent_profile="nonexistent", openings=1)
        with patch.object(ai_match, "play") as play, self.assertRaisesRegex(ValueError, "unknown"):
            ai_match.run(options)
        play.assert_not_called()

    def test_native_benchmark_never_silently_compares_two_python_players(self):
        with ai_match.load_engine(ai_match.CURRENT, "test") as package:
            with patch.object(package.native, "library", side_effect=package.native.NativeError("unavailable")):
                ai_match.Player(package, "paper_2022")
                with self.assertRaises(package.native.NativeError):
                    ai_match.Player(package, "paper_2022", native=True)

    def test_lmr_stays_on_current_player_after_swapping_sides(self):
        options = SimpleNamespace(opponent=ai_match.CURRENT, profile="paper_2022",
                                  opponent_profile="paper_2022", openings=1,
                                  depth=5, time_ms=15000, max_plies=2, lmr=True)
        report = ai_match.run(options)
        self.assertTrue(report["current"]["lmr"])
        self.assertFalse(report["opponent"]["lmr"])
        self.assertGreater(report["current"]["lmr_reductions"], 0)
        self.assertEqual(report["opponent"]["lmr_reductions"], 0)
        for game in report["games"]:
            for move in game["moves"]:
                if move["player"] == "opponent":
                    self.assertEqual(move["lmr_reductions"], 0)

    def test_all_openings_swap_colours_and_count_caps_separately(self):
        options = SimpleNamespace(opponent=ai_match.CURRENT, profile="paper_2022",
                                  opponent_profile="baseline", openings=len(ai_match.OPENINGS),
                                  depth=1, time_ms=5, max_plies=2)
        with patch.object(ai_match.gc, "collect", wraps=ai_match.gc.collect) as collect:
            report = ai_match.run(options)
            self.assertEqual(collect.call_count, 2 * options.openings)
        self.assertEqual(report["current_results"]["unresolved"], 2 * options.openings)
        self.assertEqual(report["paired"]["unresolved_pairs"], options.openings)
        self.assertIsNone(report["paired"]["score_rate"])
        self.assertEqual(report["paired"]["by_color"]["red"]["unresolved"], options.openings)
        for i, opening in enumerate(ai_match.OPENINGS):
            games = report["games"][2*i:2*i+2]
            self.assertEqual([g["black"] for g in games], ["current", "opponent"])
            for game in games:
                self.assertEqual(game["opening"], opening)
                self.assertEqual(len(game["moves"]), 2)
                for metric in ("elapsed_ms", "nodes", "depth"):
                    self.assertGreaterEqual(game["moves"][0][metric], 0)

    def test_opening_counts_toward_threefold(self):
        opening = ("A2A3", "A5A4", "A3A2", "A4A5") * 2
        game = ai_match.play({}, "current", opening, SimpleNamespace(max_plies=1))
        self.assertEqual((game["result"], game["reason"]), ("draw", "threefold_repetition"))

    def test_search_gets_prior_positions_and_quiet_count_since_capture(self):
        with ai_match.load_engine(ai_match.CURRENT, "test") as package:
            player = ai_match.Player(package, "paper_2022")
            player.searcher.search = Mock(wraps=player.searcher.search)
            ai_match.play({"current": player}, "current", ai_match.OPENINGS[2],
                          SimpleNamespace(depth=1, time_ms=10, max_plies=1))
            board, limits = player.searcher.search.call_args.args
            self.assertEqual(board.ply, 6)
            self.assertEqual(len(limits.full_history), 6)
            self.assertEqual(limits.no_capture_plies, 2)
            self.assertEqual(limits.move_count, 4)

    def test_illegal_search_move_aborts_instead_of_being_scored(self):
        player = Mock()
        player.choose.return_value = Move((0, 0), (2, 2)), {}
        with self.assertRaisesRegex(ValueError, "illegal move .*current at ply 1"):
            ai_match.play({"current": player}, "current", (), SimpleNamespace(max_plies=1))
