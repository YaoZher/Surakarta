import json
import unittest

from tools.match_stats import summarize_pairs


def _pair(black_result, red_result):
    games = []
    for black, red, result in (("current", "opponent", black_result),
                               ("opponent", "current", red_result)):
        reason = {"unresolved": "ply_limit", "draw": "threefold_repetition"}.get(result, "no_pieces")
        games.append({"opening": ("A2B3", "C5D4"), "black": black, "red": red,
                      "result": result, "reason": reason})
    return games


class MatchStatsTests(unittest.TestCase):
    def test_paired_points_color_and_reasons(self):
        games = (_pair("loss", "loss") + _pair("draw", "loss") + _pair("win", "loss")
                 + _pair("draw", "draw") + _pair("win", "draw") + _pair("win", "win"))
        stats = summarize_pairs(games)
        self.assertEqual(stats["scored_pairs"], 6)
        self.assertEqual(stats["score_rate"], 0.5)
        self.assertEqual(stats["pair_scores"], {"0": 1, "0.5": 1, "1": 2, "1.5": 1, "2": 1})
        self.assertEqual(stats["sign_test"], {"wins": 2, "ties": 2, "losses": 2, "p_two_sided": 1.0})
        self.assertEqual(stats["by_color"]["black"], {"win": 3, "draw": 2, "loss": 1, "unresolved": 0})
        self.assertEqual(stats["by_color"]["red"], {"win": 1, "draw": 2, "loss": 3, "unresolved": 0})
        self.assertEqual(stats["reasons"], {"no_pieces": 8, "threefold_repetition": 4})
        self.assertEqual(json.loads(json.dumps(stats)), stats)

    def test_caps_and_half_pairs_do_not_change_the_score(self):
        games = (_pair("win", "draw") + _pair("loss", "unresolved")
                 + _pair("unresolved", "unresolved") + _pair("loss", "win")[:1])
        games[0]["opening"] = list(games[0]["opening"])  # restored from JSON
        stats = summarize_pairs(games)
        self.assertEqual(stats["unresolved_pairs"], 2)
        self.assertEqual(stats["unpaired_games"], 1)
        self.assertEqual(stats["scored_pairs"], 1)
        self.assertEqual(stats["score_rate"], 0.75)
        self.assertEqual(stats["sign_test"]["p_two_sided"], 1.0)
        self.assertEqual(stats["by_color"]["black"], {"win": 1, "draw": 0, "loss": 2, "unresolved": 1})
        self.assertEqual(stats["reasons"]["ply_limit"], 3)

    def test_empty_or_tied_sample_gives_no_sign_test(self):
        for games in ([], _pair("win", "loss")[:1], _pair("win", "unresolved")):
            stats = summarize_pairs(games)
            self.assertIsNone(stats["score_rate"])
            self.assertIsNone(stats["sign_test"]["p_two_sided"])
        stats = summarize_pairs(_pair("draw", "draw") + _pair("loss", "win"))
        self.assertEqual(stats["score_rate"], 0.5)
        self.assertIsNone(stats["sign_test"]["p_two_sided"])

    def test_exact_sign_test_uses_pairs_and_ignores_ties(self):
        games = _pair("draw", "win") * 5 + _pair("loss", "loss") + _pair("win", "loss") * 3
        stats = summarize_pairs(games)
        self.assertEqual(stats["sign_test"], {"wins": 5, "ties": 3, "losses": 1, "p_two_sided": 14 / 64})
        self.assertEqual(summarize_pairs(_pair("loss", "loss") * 3)["sign_test"]["p_two_sided"], 0.25)
        self.assertEqual(summarize_pairs(_pair("win", "win") * 1000)["sign_test"]["p_two_sided"], 2 ** -999)

    def test_inconsistent_games_are_rejected(self):
        for change in ({"opening": ()}, {"black": "current", "red": "opponent"},
                       {"black": "current"}, {"result": "unknown"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                games = _pair("win", "win")
                games[1].update(change)
                summarize_pairs(games)
