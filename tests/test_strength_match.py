"""Confirm the colour assignment, pair-level scoring and replay checks."""
from argparse import Namespace
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from engine.native import LIBRARY
from tools.strength_match import CURRENT, run, summarize, verify


class ReportTests(TestCase):
    def test_unresolved_games_drop_the_entire_pair_from_scoring(self):
        games = []
        for result in ("win", "win", "loss", "draw", "win", "unresolved"):
            a, b = ("current", "opponent") if len(games) % 2 == 0 else ("opponent", "current")
            games.append(dict(black=a, red=b, opening=[], reason="test", result=result, moves=[]))
        report = summarize(games)
        self.assertEqual(report["paired"]["scored_pairs"], 2)
        self.assertEqual(report["paired"]["unresolved_pairs"], 1)
        self.assertEqual(report["paired"]["score_rate"], .625)
        self.assertEqual(report["paired"]["bootstrap_95"], [.25, 1.])
        self.assertEqual(report["results"]["unresolved"], 1)

    @skipUnless(LIBRARY.is_file(), "requires the optional native library")
    def test_three_modes_and_replay(self):
        with TemporaryDirectory() as tmp:
            for mode in ("both", "tuned", "dynamic"):
                opts = Namespace(mode=mode, seed=1387, output=Path(tmp)/(mode + ".json"),
                                 reference=CURRENT, pairs=1, max_plies=2, workers=1, time_ms=10)
                doc = run(opts)
                current = doc["config"]["engines"]["current"]
                self.assertEqual(current["dynamic"], mode != "tuned")
                self.assertEqual(current["profile"], "paper_2022" if mode == "dynamic" else "tuned_2026")
                opponent = doc["config"]["engines"]["opponent"]
                self.assertFalse(opponent["dynamic"])
                self.assertEqual(opponent["profile"], "paper_2022")
                self.assertEqual(doc["summary"]["results"], {"unresolved": 2})
                self.assertEqual(verify(doc)["current"]["moves"], 2)
                for field in ("move", "result", "order", "summary"):
                    bad = deepcopy(doc)
                    if field == "move":
                        bad["games"][0]["moves"][0]["move"] = "A1A1"
                    elif field == "result":
                        bad["games"][1]["result"] = "win"
                    elif field == "order":
                        bad["games"].reverse()
                    else:
                        bad["summary"]["current"]["changed"] += 1
                    with self.assertRaises(ValueError):
                        verify(bad)
