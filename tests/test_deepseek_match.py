"""Real Python referee, real local engine, deterministic offline DeepSeek transport."""
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from engine.deepseek import DeepSeekError, DeepSeekPlayer, PROMPT_VERSION
from tools import deepseek_match as arena


KEY = "test-only-credential"


def offline_move(key, body, timeout):
    state = json.loads(json.loads(body)["messages"][1]["content"])
    move = min((state["captures"] or state["steps"]).values())
    return {"usage": {"prompt_tokens": 130, "completion_tokens": 8},
            "choices": [{"finish_reason": "stop",
                         "message": {"content": json.dumps({"move": move})}}]}


class DeepSeekMatchTests(unittest.TestCase):
    def setUp(self):
        network = patch("engine.deepseek.http.client.HTTPSConnection",
                        side_effect=AssertionError("offline test attempted a network request"))
        self.https = network.start()
        self.addCleanup(network.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "match.json"

    def play(self, transport=offline_move, *, max_plies=120, pairs=1, cap=2, workers=2):
        options = Namespace(depth=1, time_ms=1000, native=False, max_plies=max_plies,
                            pairs=pairs, seed=1234, workers=workers, output=self.path)
        player = DeepSeekPlayer(KEY, transport=transport, budget_cny=cap)
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            report = arena.run(options, player)
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn(KEY, raw + stdout.getvalue())
        self.assertFalse(list(self.path.parent.glob("*.pending")))
        self.assertEqual(json.loads(raw), json.loads(json.dumps(report)))
        self.https.assert_not_called()
        return json.loads(raw)

    def test_full_paired_games_replay_without_key_or_api(self):
        report = self.play()
        first, second = report["games"]
        self.assertEqual(report["indices"], [0, 1])
        self.assertEqual((first["black"], second["black"]), ("current", "opponent"))
        self.assertEqual((first["red"], second["red"]), ("opponent", "current"))
        self.assertEqual(first["opening"], second["opening"])
        self.assertEqual(len(first["opening"]), 8)
        self.assertEqual(report["config"]["prompt_version"], PROMPT_VERSION)
        self.assertEqual(report["config"]["current"]["profile"], "paper_2022")
        self.assertEqual(report["config"]["opponent"], "deepseek-flash")
        result = report["summary"]
        self.assertEqual(result["paired"]["scored_pairs"], 1)
        self.assertEqual(result["opponent"]["moves"], report["usage"]["requests"])
        self.assertGreater(report["usage"]["estimated_cny"], 0)
        for game in (first, second):
            self.assertEqual(game["moves"][0]["player"], game["black"])
            self.assertEqual(game["moves"][1]["player"], game["red"])
            for move in game["moves"]:
                if move["player"] == "opponent":
                    self.assertNotIn("score", move)
                    self.assertEqual(move["prompt_tokens"], 130)
        output = io.StringIO()
        with (patch.object(sys, "argv", ["match", "--verify", str(self.path)]),
              patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}),
              patch.object(arena, "getpass", side_effect=AssertionError("asked for key")),
              patch.object(arena, "DeepSeekPlayer", side_effect=AssertionError("created client")),
              redirect_stdout(output)):
            arena.main()
        self.assertEqual(json.loads(output.getvalue()), result)

    def test_ply_limit_produces_unresolved_pairs_not_draws(self):
        report = self.play(max_plies=2, pairs=2)
        result = arena.verify(report)
        self.assertEqual(result["local"], {"unresolved": 4})
        self.assertEqual(result["paired"]["reasons"], {"ply_limit": 4})
        self.assertEqual(result["paired"]["scored_pairs"], 0)
        self.assertEqual(result["paired"]["unresolved_pairs"], 2)
        self.assertIsNone(result["paired"]["score_rate"])
        self.assertNotEqual(report["games"][0]["opening"], report["games"][2]["opening"])
        self.assertTrue(all(len(game["moves"]) == 2 for game in report["games"]))

    def test_invalid_move_keeps_only_the_verified_prefix_and_does_not_substitute(self):
        bad = {"usage": {"prompt_tokens": 100, "completion_tokens": 8},
               "choices": [{"finish_reason": "stop", "message": {"content": '{"move":0}'}}]}
        report = self.play(Mock(return_value=bad))
        self.assertEqual([len(g["prefix"]) for g in report["games"]], [1, 0])
        self.assertEqual(report["usage"]["requests"], 2)
        self.assertTrue(all(g["moves"] == [] for g in report["games"]))
        score = arena.verify(report)
        self.assertEqual(score["paired"]["reasons"], {"invalid_move": 2})
        self.assertIsNone(score["opponent"]["median_ms"])

    def test_no_budget_or_authentication_does_not_score_a_win(self):
        send = Mock(side_effect=DeepSeekError("auth"))
        report = self.play(send, cap="0.000001", workers=1)
        send.assert_not_called()
        self.assertEqual(report["usage"]["estimated_cny"], 0)
        self.assertEqual(arena.verify(report)["local"], {"unresolved": 2})
        self.assertEqual([g["reason"] for g in report["games"]], ["budget", "cancelled"])
        report = self.play(send, workers=1)
        send.assert_called_once()
        self.assertEqual([g["reason"] for g in report["games"]], ["auth", "cancelled"])
        self.assertEqual(arena.verify(report)["paired"]["scored_pairs"], 0)

    def test_rejects_changed_schedule_move_player_result_or_summary(self):
        original = self.play()
        for field in ("missing", "indices", "seed", "opening", "swap", "move",
                      "player", "verdict", "extra", "summary"):
            with self.subTest(field=field):
                report = deepcopy(original)
                game = report["games"][0]
                if field == "missing":
                    report["games"].pop()
                elif field == "indices":
                    report["indices"].reverse()
                elif field == "seed":
                    report["config"]["seed"] += 1
                elif field == "opening":
                    game["opening"][0] = "A1A1"
                elif field == "swap":
                    report["games"].reverse()
                elif field == "move":
                    game["moves"][0]["move"] = "A1A1"
                elif field == "player":
                    game["moves"][0]["player"] = "opponent"
                elif field == "verdict":
                    game["result"] = "loss" if game["result"] == "win" else "win"
                    report["summary"] = arena.summary(report["games"])
                elif field == "extra":
                    game["moves"].append(game["moves"][-1])
                else:
                    report["summary"]["current"]["moves"] += 1
                with self.assertRaises(ValueError):
                    arena.verify(report)

    def test_rejects_fabricated_interruption_even_if_summary_recomputed(self):
        report = self.play(Mock(side_effect=DeepSeekError("network")))
        self.assertEqual(arena.verify(report)["paired"]["reasons"], {"network": 2})
        for changes in ({"prefix": []}, {"prefix": ["A1A1"]}, {"reason": "no_pieces"},
                        {"reason": "ply_limit"}, {"result": "win"}, {"prefix": None}):
            with self.subTest(changes=changes):
                modified = deepcopy(report)
                modified["games"][0].update(changes)
                modified["summary"] = arena.summary(modified["games"])
                with self.assertRaises(ValueError):
                    arena.verify(modified)
        report["config"]["max_plies"] = 1
        with self.assertRaises(ValueError):
            arena.verify(report)
        completed = self.play()
        game = completed["games"][0]
        game["prefix"] = [row["move"] for row in game["moves"]]
        game.update(result="unresolved", reason="network", moves=[])
        completed["summary"] = arena.summary(completed["games"])
        with self.assertRaises(ValueError):
            arena.verify(completed)

    def test_cli_requires_explicit_live_mode_key_and_new_output(self):
        for args, expected in (([], 2), (["--live"], 2),
                               (["--live", "--output", str(self.path)], 1),
                               (["--live", "--ask-key", "--output", str(self.path)], 2)):
            with (self.subTest(args=args), patch.object(sys, "argv", ["match", *args]),
                  patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}),
                  patch.object(sys, "stdin", io.StringIO()),
                  redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error):
                arena.main()
            self.assertEqual(error.exception.code, expected)
            self.assertFalse(self.path.exists())
        self.path.write_text("keep", encoding="utf-8")
        with (patch.object(sys, "argv", ["match", "--live", "--output", str(self.path)]),
              patch.dict(os.environ, {"DEEPSEEK_API_KEY": KEY}),
              redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error):
            arena.main()
        self.assertEqual(error.exception.code, 2)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "keep")
        self.https.assert_not_called()
