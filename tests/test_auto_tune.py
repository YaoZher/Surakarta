"""Check the fit, effective coefficients and independent opening split."""
from __future__ import annotations

import ast
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from engine import BoardState, Color, opponent
from engine.eval_config import EvalWeights
from engine.evaluate import evaluate
from engine.native import LIBRARY
from tools import auto_tune as tune


class AutoTuneTests(unittest.TestCase):
    def test_combined_weights_produce_exact_evaluation_deltas(self):
        self.assertEqual(tune.build_weights(tune.ORIGIN), tune.BASE)
        vectors = [tuple(b[i] for b in tune.BOUNDS) for i in (0, 1)]
        vectors.append(tuple(v + 1 for v in tune.ORIGIN))
        for values in vectors:
            w = tune.build_weights(values)
            self.assertEqual(tune.coefficients(w), values)
            for rows in ("...... .B.... ...... .RR... ...... ..B...",
                         "...... ...... ...RRB B..... ...... B.....",
                         "BBB..B .BBB.. .BB... R...R. RRR..R .R.RRR"):
                board = BoardState.from_rows(rows.split(), Color.BLACK)
                features = tune.features(board)
                other = replace(board, side_to_move=opponent(board.side_to_move))
                self.assertEqual(tune.features(other), tuple(-v for v in features))
                for quiet in (0, 40, 79):
                    score = evaluate(board, weights=tune.BASE, no_capture_plies=quiet)
                    delta = tune.errors([(features, score, 0)], values)[0]
                    self.assertEqual(delta, evaluate(board, weights=w, no_capture_plies=quiet))

    def test_inactive_features_keep_their_prior_and_extremes_are_bounded(self):
        rows = [((0, 1, 0, 0, 0, 0, 0), 0, 10000)] * 8
        values = tune.fit(rows, 0.0005)
        self.assertEqual(values[1], tune.BOUNDS[1][1])
        self.assertEqual(values[:1] + values[2:], tune.ORIGIN[:1] + tune.ORIGIN[2:])
        self.assertLess(tune.metrics(rows, values)["mae"], tune.metrics(rows, tune.ORIGIN)["mae"])
        with self.assertRaises(ValueError):
            tune.build_weights((0,) * 7)
        with self.assertRaises(ValueError):
            tune.fit([], 0.1)
        with self.assertRaises(ValueError):
            tune.fit(rows, 0)

    def test_split_uses_entire_openings_and_never_fits_on_validation_rows(self):
        openings = tune.generated_openings(10, 8, 271828)
        games = [[((1, 0, 0, 0, 0, 0, 0), 100, 101 + i)] * (i + 1) for i in range(10)]
        first = tune.report(games, openings, 271828, 5, 32)
        for index in (4, 9):
            games[index] = [((1, 0, 0, 0, 0, 0, 0), 0, 9000)] * (index + 1)
        second = tune.report(games, openings, 271828, 5, 32)
        self.assertEqual(first["baseline"]["train"]["positions"], 40)
        self.assertEqual(first["baseline"]["validation"]["positions"], 15)
        self.assertEqual(first["train_openings"], 8)
        self.assertNotEqual(first["data_sha256"], second["data_sha256"])
        self.assertEqual([r["values"] for r in first["trials"]],
                         [r["values"] for r in second["trials"]])
        self.assertEqual(tune.coefficients(EvalWeights(**first["weights"])),
                         first["selected"]["values"])

    def test_timeout_is_not_used_as_a_teacher_label(self):
        with patch.object(tune.Searcher, "search", return_value=SimpleNamespace(timed_out=True)):
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                tune.teacher(BoardState.initial(), 0, 5)

    def test_cli_rejects_unsafe_output_and_invalid_counts(self):
        with TemporaryDirectory() as folder, redirect_stderr(StringIO()):
            report = Path(folder) / "record.json"
            report.write_text("existing", encoding="utf-8")
            with self.assertRaises(SystemExit):
                tune.main(["--output", str(report)])
            self.assertEqual(report.read_text(encoding="utf-8"), "existing")
            with self.assertRaises(SystemExit):
                tune.main(["--output", str(Path(folder) / "new.json"), "--openings", "4"])
            for module in (report, Path(folder) / "new.json"):
                with self.assertRaises(SystemExit):
                    tune.main(["--output", str(Path(folder) / "new.json"), "--export-module", str(module)])
            self.assertFalse((Path(folder) / "new.json").exists())

    def test_export_is_a_single_literal_dictionary_and_rejects_unexpected_text(self):
        weights = tune.asdict(tune.BASE)
        tree = ast.parse(tune.module_text(weights))
        self.assertEqual(len(tree.body), 1)
        assignment = tree.body[0]
        self.assertIsInstance(assignment, ast.Assign)
        self.assertEqual(assignment.targets[0].id, "FITTED")
        self.assertEqual(ast.literal_eval(assignment.value), weights)
        for invalid in ({**weights, "mobility": "2 + 3"}, {**weights, "extra": 0},
                        {**weights, "piece_value": False}, {}):
            with self.assertRaises(ValueError):
                tune.module_text(invalid)

    @unittest.skipUnless(LIBRARY.is_file(), "native engine is optional")
    def test_fixed_seed_native_cli_is_reproducible(self):
        with TemporaryDirectory() as folder, redirect_stdout(StringIO()):
            reports = []
            for name in ("one.json", "two.json"):
                path = Path(folder) / name
                module = path.with_suffix(".py")
                tune.main(["--openings", "5", "--plies", "2", "--depth", "2", "--output", str(path),
                           "--export-module", str(module)])
                reports.append(json.loads(path.read_text(encoding="utf-8")))
                self.assertEqual(module.read_text(encoding="ascii"), tune.module_text(reports[-1]["weights"]))
            self.assertEqual(*reports)
            self.assertEqual(reports[0]["backend"], "native")
            self.assertGreater(reports[0]["selected"]["validation"]["positions"], 0)


if __name__ == "__main__":
    unittest.main()
