import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import ai_match
from tools.match_stats import summarize_pairs
from tools.match_summary import render_summary


def _report(results):
    games = []
    for index, result in enumerate(results):
        black, red = ("opponent", "current") if index % 2 else ("current", "opponent")
        reason = {"draw": "threefold_repetition", "unresolved": "ply_limit"}.get(result, "no_pieces")
        games.append(dict(black=black, red=red, opening=[], reason=reason, result=result))
    metrics = dict(engine_sha256="a" * 64, moves=0, nodes=0, timeouts=0, mean_ms=None, mean_depth=None)
    return {
        "schedule": dict(pairs=3, mode="fixed", openings_sha256="c" * 64),
        "paired": summarize_pairs(games),
        "depth": 5, "time_ms": 100, "endgame_bonus": True, "max_plies": 120,
        "current_results": {key: results.count(key) for key in ("win", "draw", "loss", "unresolved")},
        "current": dict(metrics, backend="native", profile="paper_2022", lmr=True,
                        native_source_sha256="b" * 64),
        "opponent": dict(metrics, backend="python", profile="baseline", lmr=False),
    }


class MatchSummaryTests(unittest.TestCase):
    def test_cli_resumes_and_writes_separate_json_and_markdown(self):
        with TemporaryDirectory() as folder:
            root = Path(folder) / "reports"
            out, md, db = root / "match.json", root / "report.md", root / "games.db"
            args = ["ai_match.py", "--pairs", "1", "--seed", "33", "--depth", "1",
                    "--max-plies", "1", "--output", str(out), "--markdown", str(md),
                    "--checkpoint", str(db)]
            with patch("sys.argv", args), patch("sys.stdout", io.StringIO()) as stdout, \
                    patch("sys.stderr", io.StringIO()) as stderr:
                ai_match.main()
                data = json.loads(out.read_text(encoding="utf-8"))
                self.assertEqual(len(data["games"]), 2)
                self.assertNotIn("games", json.loads(stdout.getvalue()))
                self.assertEqual(md.read_text(encoding="utf-8"), render_summary(data))
                ai_match.main()
                self.assertIn("Restored 2/2", stderr.getvalue())
                self.assertEqual(data, json.loads(out.read_text(encoding="utf-8")))
                for option in ("--output", "--markdown"):
                    with self.assertRaises(SystemExit) as error, patch("sys.argv", args + [option, str(db)]):
                        ai_match.main()
                    self.assertEqual(error.exception.code, 2)

    def test_failed_report_replace_preserves_previous_file(self):
        with TemporaryDirectory() as folder:
            dest = Path(folder) / "result"
            dest.write_text("previous", encoding="utf-8")
            with patch.object(Path, "replace", side_effect=OSError("busy")), self.assertRaises(OSError):
                ai_match.write_report(dest, "new")
            self.assertEqual(list(dest.parent.iterdir()), [dest])
            self.assertEqual(dest.read_text(encoding="utf-8"), "previous")

    def test_generated_opening_and_unresolved_games(self):
        options = SimpleNamespace(opponent=ai_match.CURRENT, profile="paper_2022",
                                  opponent_profile="baseline", depth=1, time_ms=10, pairs=1,
                                  opening_plies=8, seed=42, max_plies=1, endgame_bonus=False)
        report = ai_match.run(options)
        text = render_summary(report)
        self.assertIn("种子 42，每组预走 8 手", text)
        self.assertIn("残局自动加深关闭", text)
        self.assertIn("达到手数上限 2 局", text)
        self.assertIn("1 组含未决对局", text)
        self.assertIn("配对得分率暂无数据", text)
        del report["games"]
        self.assertEqual(text, render_summary(json.loads(json.dumps(report))))

    def test_partial_report_with_a_scored_pair(self):
        report = _report(["win", "draw", "loss", "unresolved", "loss"])
        report["current"].update(moves=40, nodes=100500, mean_ms=12, mean_depth=4.125, timeouts=3)
        text = render_summary(report)
        self.assertIn("3 组内置开局", text)
        self.assertIn("| 当前方 | `paper_2022` | C++ | 开启 |", text)
        self.assertIn("| 对照方 | `baseline` | Python | 关闭 |", text)
        self.assertIn("b" * 12, text)
        self.assertIn("75.00%", text)
        self.assertIn("1 局尚未配对", text)
        self.assertIn("| 黑 | 1 | 0 | 2 | 0 |", text)
        self.assertIn("| 组数 | 0 | 0 | 0 | 1 | 0 |", text)
        self.assertIn("三次重复 1 局", text)
        self.assertIn("双侧精确符号检验 p = 1", text)
        self.assertIn("| 100,500 | 2,512.50 | 3 |", text)
        self.assertTrue(text.endswith("\n"))

    def test_no_samples_or_only_tied_pairs(self):
        for results, expected in (([], "暂无数据"), (["win", "loss", "draw", "draw"], "50.00%")):
            text = render_summary(_report(results))
            self.assertIn(expected, text)
            self.assertIn("无法检验", text)
            self.assertIn("| 当前方 | 0 | — | — | 0 | — | 0 |", text)
            self.assertNotIn("None", text)
            self.assertNotIn("p =", text)
