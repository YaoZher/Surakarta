import io
import unittest
from unittest.mock import patch

from tools import ai_benchmark as bench


class BenchmarkTests(unittest.TestCase):
    def test_only_current_sample_uses_lmr_and_native_even_with_identical_engine_paths(self):
        row = (10, 5, 300, "E2D3", 10)
        with patch.object(bench, "POSITIONS", {"opening": ()}), patch("sys.stdout", io.StringIO()):
            with patch.object(bench, "sample", return_value=row) as run:
                bench.benchmark(bench.CURRENT, 5, 2000, 2, lmr=True, native=True)
            self.assertEqual([c.kwargs["lmr"] for c in run.call_args_list], [False, True, True, False])
            self.assertEqual([c.kwargs["native"] for c in run.call_args_list], [False, True, True, False])

    def test_positions_reach_depth_one_and_match(self):
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            bench.benchmark(bench.CURRENT, 1, 2000, 1)
        for name in bench.POSITIONS:
            self.assertIn(name, output.getvalue())

    def test_fixed_depth_rejects_different_moves_and_incomplete_search(self):
        first = (12.0, 4, 200, "E2D3", 17)
        for other in ((11.0, 4, 200, "A2B3", 17), (10.0, 3, 200, "E2D3", 17)):
            with patch.object(bench, "sample", side_effect=[first, other]), patch("sys.stdout", io.StringIO()):
                with self.assertRaisesRegex(ValueError, "opening"):
                    bench.benchmark(bench.CURRENT, 4, 1000, 1)

    def test_timed_search_accepts_different_depths_and_alternates_order(self):
        with patch.object(bench, "POSITIONS", {"opening": ()}), patch("sys.stdout", io.StringIO()):
            with patch.object(bench, "sample", side_effect=[(500, d, 200, "E2D3", 0) for d in (4, 5, 5, 4)]) as run:
                bench.benchmark("old", 12, 500, 2, timed=True)
            self.assertEqual([call.args[0] for call in run.call_args_list],
                             ["old", bench.CURRENT, bench.CURRENT, "old"])

    def test_node_reductions_require_opt_in_and_never_hide_score_changes(self):
        first = (12.0, 4, 200, "E2D3", 17)
        faster = (10.0, 4, 150, "E2D3", 17)
        with patch.object(bench, "POSITIONS", {"opening": ()}), patch("sys.stdout", io.StringIO()):
            with patch.object(bench, "sample", side_effect=[first, faster]):
                with self.assertRaisesRegex(ValueError, "node count"):
                    bench.benchmark("old", 4, 1000, 1)
            with patch.object(bench, "sample", side_effect=[first, faster]):
                bench.benchmark("old", 4, 1000, 1, allow_node_changes=True)
            for changed in ((10, 4, 150, "E2D3", 18), (10, 4, 150, "A2B3", 17), (10, 3, 150, "E2D3", 17)):
                with patch.object(bench, "sample", side_effect=[first, changed]):
                    with self.assertRaisesRegex(ValueError, "opening"):
                        bench.benchmark("old", 4, 1000, 1, allow_node_changes=True)
