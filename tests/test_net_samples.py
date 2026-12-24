"""The sample split unit is the opening, including all exploratory siblings."""
from __future__ import annotations

from collections import Counter
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import engine
from engine import BoardState, Color
from engine.native import LIBRARY
from tools import net_samples as samples


class NetSampleTests(unittest.TestCase):
    def test_openings_are_reproducible_and_distinct_under_all_symmetries(self):
        lines = samples.openings(engine, 27, samples.SEED)
        self.assertEqual(lines, samples.openings(engine, 27, samples.SEED))
        self.assertEqual(Counter(map(len, lines)), {n: 3 for n in range(6, 15)})
        unique = set()
        for line in lines:
            board, quiet, seen = samples.replay(engine, line)
            self.assertEqual(len(line), len(seen))
            self.assertLessEqual(quiet, len(line))
            self.assertEqual(board.count(Color.BLACK), board.count(Color.RED))
            unique.add(samples.canonical(board.black_bits, board.red_bits))
        self.assertEqual(len(unique), len(lines))

    def test_exclude_recolored_and_rotated_positions_across_groups(self):
        a, b = 1 | 8 | 32, 64 | 512 | 65536
        first = [9, a, b, 0, -11.5]
        rows = [(first, False)]
        for x, y in zip(samples.images(a), samples.images(b)):
            rows.extend([([4, x, y, 8, 10], True), ([14, y, x, 1, 11.5], True)])
        self.assertEqual(list(samples.distinct(rows)), [(first, False)])
        for invalid in ([0, 1, 2, 0, 0], [0, a, a, 0, 0], [0, a, b, 0, 900000],
                        [0, 1 << 36, b, 0, 0], [0, a, b, 80, 0]):
            with self.assertRaises(ValueError):
                list(samples.distinct([(invalid, False)]))

    def test_symmetric_teacher_and_row_orientation(self):
        board, quiet, _ = samples.replay(engine, samples.openings(engine, 2, 27)[1])
        self.assertEqual(board.side_to_move, Color.RED)
        first = SimpleNamespace(score=500)
        second = SimpleNamespace(score=-123)
        with patch.object(samples, "teacher", side_effect=[first, second]) as callback:
            item = samples.label(engine, board, quiet)
        self.assertEqual(item, [board.red_bits, board.black_bits, quiet, 311.5])
        self.assertEqual(callback.call_args_list[1].args[1], replace(board, side_to_move=Color.BLACK))
        with patch.object(samples, "teacher", side_effect=[first, SimpleNamespace(score=999999)]):
            self.assertIsNone(samples.label(engine, board, quiet))
        ending = BoardState.from_rows("B..B.. ...... ...... ..R... ...... .....R".split(), Color.BLACK)
        self.assertIsNone(samples.label(engine, ending, 0))

    def test_disallow_timeouts_and_partial_depth(self):
        with samples.load_engine(samples.CURRENT, "sample_test") as package:
            for result in (SimpleNamespace(timed_out=True),
                           SimpleNamespace(timed_out=False, score=11, depth=2)):
                with patch.object(package.search.Searcher, "search", return_value=result):
                    with self.assertRaises(RuntimeError):
                        samples.teacher(package, package.BoardState.initial(), 0)

    @unittest.skipUnless(LIBRARY.is_file(), "native engine not built")
    def test_native_sample_structure_and_determinism(self):
        lines = samples.openings(engine, 1, samples.SEED)
        job = (samples.CURRENT, 0, lines[0], samples.SEED, 2)
        raw = samples.collect(job)
        self.assertTrue(raw)
        self.assertEqual(samples.collect(job), raw)
        summary = samples.summarize(samples.CURRENT, lines, raw, samples.SEED, 2)
        self.assertEqual(summary["metadata"]["rows_sha256"], samples.checksum(summary["rows"]))
        self.assertEqual(summary["metadata"]["represented_groups"], 1)
        self.assertTrue(all(len(row) == 5 and row[0] == 0 for row in summary["rows"]))


if __name__ == "__main__":
    unittest.main()
