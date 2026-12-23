from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import ai_match


class MatchCheckpointTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "run" / "games.sqlite"
        self.options = SimpleNamespace(
            opponent=ai_match.CURRENT, profile="baseline", opponent_profile="paper_2022",
            depth=1, time_ms=500, max_plies=2, seed=123, pairs=2, checkpoint=self.path,
        )

    def test_resume_at_half_pair_without_repeating_saved_searches(self):
        def interrupt(done, total, restored):
            self.assertEqual((done, total, restored), (1, 4, False))
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            ai_match.run(self.options, progress=interrupt)
        events = []
        report = ai_match.run(self.options, progress=lambda *args: events.append(args))
        self.assertEqual(events, [(1, 4, True), (2, 4, False), (3, 4, False), (4, 4, False)])
        self.assertEqual(report["current_results"]["unresolved"], 4)
        with patch.object(ai_match.Player, "choose", side_effect=AssertionError("repeated search")):
            self.assertEqual(ai_match.run(self.options), report)

    def test_different_plan_or_binary_cannot_reuse_results(self):
        self.options.pairs = 1
        report = ai_match.run(self.options)
        for change in ({"pairs": 2}, {"seed": 124}, {"time_ms": 300}, {"max_plies": 1},
                       {"depth": 2}, {"lmr": True}, {"endgame_bonus": False},
                       {"opponent_profile": "baseline"}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "match plan"):
                ai_match.run(SimpleNamespace(**{**vars(self.options), **change}))
        with patch.object(ai_match, "engine_hash", return_value="new version"):
            with self.assertRaisesRegex(ValueError, "match plan"):
                ai_match.run(self.options)
        self.assertEqual(ai_match.run(self.options), report)

    def test_changed_engine_does_not_commit_a_game(self):
        with patch.object(ai_match, "engine_hash", side_effect=["a", "b", "c"]):
            with self.assertRaisesRegex(ValueError, "changed during match"):
                ai_match.run(self.options)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM games").fetchone()[0], 0)

    def test_fail_closed_on_damage_wrong_verdict_or_missing_middle_game(self):
        report = ai_match.run(self.options)
        data = json.dumps({**report["games"][0], "result": "win"})
        with closing(sqlite3.connect(self.path)) as db:
            with db:
                db.execute("UPDATE games SET data=? WHERE id=0", (data,))
            with self.assertRaisesRegex(ValueError, "checksum"):
                ai_match.run(self.options)
            with db:
                db.execute("UPDATE games SET digest=? WHERE id=0", (sha256(data.encode()).hexdigest(),))
            with self.assertRaisesRegex(ValueError, "verdict"):
                ai_match.run(self.options)
            with db:
                db.execute("DELETE FROM games WHERE id=0")
            with self.assertRaisesRegex(ValueError, "missing game"):
                ai_match.run(self.options)
