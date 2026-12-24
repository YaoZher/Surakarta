"""Parity tests for the optional search engine and its Python fallback."""
from dataclasses import replace
import random
import threading
import unittest
from unittest.mock import patch

from engine import BoardState, Color, native
from engine.eval_config import EVAL_PROFILES
from engine.evaluate import evaluate
from engine.search import Searcher, SearchLimits
from engine.zobrist import hash_board
from tools.ai_benchmark import POSITIONS
from tools.ai_match import notation


class FallbackTests(unittest.TestCase):
    def test_single_player_rejects_reentry_and_recovers(self):
        ai = Searcher(backend="auto")
        board = BoardState.initial()
        limits = SearchLimits(2, 5000)
        ai.cancelled = lambda: ai.search(board, limits)
        with self.assertRaisesRegex(RuntimeError, "separate Searcher"):
            ai.search(board, limits)
        ai.cancelled = None
        self.assertEqual(ai.search(board, limits).depth, 2)

    def test_auto_handles_missing_or_incompatible_library(self):
        with patch.object(native, "library", side_effect=native.NativeError("unavailable")):
            ai = Searcher(backend="auto")
            board = BoardState.initial()
            result = ai.search(board, SearchLimits(2, 10000))
            self.assertEqual((ai.active_backend, result.depth), ("python", 2))
            self.assertIn(result.move, board.legal_moves())
            with self.assertRaises(native.NativeError):
                Searcher(backend="native").search(board)

    def test_unsupported_options_use_python(self):
        for config in (dict(defensive_extension_limit=1), dict(max_quiescence_depth=64)):
            ai = Searcher(backend="auto", **config)
            result = ai.search(BoardState.initial(), SearchLimits(1, 10000))
            self.assertEqual((ai.active_backend, result.depth), ("python", 1))

    def test_api_failure_retries_with_unchanged_deadline(self):
        board = BoardState.initial()
        ai = Searcher(backend="auto")
        deadlines = []
        def fail(board, depth, deadline, *args):
            deadlines.append(deadline)
            raise native.NativeError("native search failed")

        with patch("engine.search.prepare") as begin, patch.object(ai, "_check_time", wraps=ai._check_time) as check:
            begin.return_value.root.side_effect = fail
            result = ai.search(board, SearchLimits(2, 10000))
        self.assertEqual((ai.active_backend, result.depth), ("python", 2))
        self.assertEqual(set(deadlines), {call.args[0] for call in check.call_args_list})


@unittest.skipUnless(native.LIBRARY.is_file(), "run tools/build_native.py for C++ parity checks")
class NativeTests(unittest.TestCase):
    def test_stale_library_is_rejected_after_checkout(self):
        with patch.object(native, "source_id", return_value=b"changed"):
            with self.assertRaisesRegex(native.NativeError, "Rebuild"):
                native._open(native.LIBRARY)

    def test_previous_config_layout_is_rejected_before_search(self):
        with patch("engine.native.c.CDLL") as loader:
            loader.return_value.sa_version.return_value = 1
            with self.assertRaisesRegex(native.NativeError, "ABI"):
                native._open(native.LIBRARY)
            loader.return_value.sa_create.assert_not_called()

    def pair(self, **kwargs):
        return [Searcher(backend=name, defensive_extension_limit=0, paper_opening_ordering=True,
                         **kwargs) for name in ("python", "native")]

    def compare(self, pair, board, limits):
        baseline, cpp = pair
        a, b = [s.search(board, limits) for s in pair]
        self.assertFalse(a.timed_out or b.timed_out)
        self.assertEqual(replace(a, elapsed_ms=0), replace(b, elapsed_ms=0))
        self.assertEqual(baseline.stats, cpp.stats)
        self.assertEqual(baseline.history, cpp.history)
        self.assertEqual(baseline.killers, cpp.killers)
        if b.depth >= 2:
            self.assertEqual(cpp.active_backend, "native")
        return b

    def test_moves_hash_and_evaluation(self):
        rng = random.Random(20261222)
        profiles = list(EVAL_PROFILES.values())
        for i in range(280):
            row = rng.choices(".BR", weights=(3, 1, 1), k=36)
            board = BoardState.from_rows(["".join(row[j:j+6]) for j in range(0, 36, 6)],
                                         Color.RED if i % 2 else Color.BLACK)
            quiet = (0, 39, 40, 79, 81)[i % 5]
            weights = profiles[i % len(profiles)]
            ai = Searcher(eval_weights=weights)
            self.assertEqual(native.probe(board, ai, SearchLimits(no_capture_plies=quiet)),
                             (board.legal_moves(), evaluate(board, weights=weights, no_capture_plies=quiet),
                              hash_board(board)))

    def test_fixed_positions_and_warm_table(self):
        for name, (rows, side, turn) in POSITIONS.items():
            with self.subTest(name=name):
                board = BoardState.from_rows(rows.split(), getattr(Color, side))
                pair = self.pair(eval_weights=EVAL_PROFILES["paper_2022"])
                limits = SearchLimits(3, 30000, move_count=turn, endgame_bonus=False)
                self.compare(pair, board, limits)
                self.compare(pair, board, replace(limits, max_depth=2))
                self.compare(pair, board, limits)

    def test_safe_targets_match_python_after_perspective_and_profile_changes(self):
        paper = EVAL_PROFILES["paper_2022"]
        trial = replace(paper, safe_target=80)
        pair = self.pair(eval_weights=trial)
        for rows in ("...... .B.... ...... .RR... ...... ..B...",
                     "...... ...... ...RRB B..... ...... B.....",
                     "...... ...R.. ...... ...B.R ...... ....B.",
                     POSITIONS["middle"][0]):
            for side in (Color.BLACK, Color.RED):
                board = BoardState.from_rows(rows.split(), side)
                limits = SearchLimits(3, 30000, endgame_bonus=False)
                for w in (trial, paper):
                    for ai in pair:
                        ai.eval_weights = w
                    self.assertEqual(native.probe(board, pair[1], limits)[1], evaluate(board, weights=w))
                    self.compare(pair, board, limits)

    def test_repetition_and_last_piece_escape(self):
        start = BoardState.from_rows([".R....", "BR....", "......", "......", "....R.", "......"], Color.RED)
        pair = self.pair()
        for route, expected in (("E6E5", 0), ("E6D6", -999998)):
            board, prior = start, []
            middle = "E5D5" if route == "E6E5" else "D6D5"
            for token in ("E5E6", "A2A1", route, "A1A2", middle, "A2A1", "D5E5"):
                prior.append(hash_board(board))
                board = board.apply(next(m for m in board.legal_moves() if notation(m) == token))
            limits = SearchLimits(3, 30000, no_capture_plies=7, full_history=tuple(prior), endgame_bonus=False)
            self.assertEqual(self.compare(pair, board, limits).score, expected)
            self.assertEqual(self.compare(pair, board, replace(limits, no_capture_limit=8)).score, 0)

    def test_tiny_table_recent_moves_and_quiet_limit(self):
        board = BoardState.initial()
        for capacity in (0, 7):
            pair = self.pair(table_limit=capacity, reply_capture_penalty_scale=0.75)
            limits = SearchLimits(4, 30000, no_capture_plies=76, recent_moves=tuple(board.legal_moves()[:5]))
            self.compare(pair, board, limits)
            self.compare(pair, board, replace(limits, no_capture_plies=79))

    def test_lmr_and_backend_switch(self):
        board = BoardState.initial()
        pair = self.pair(use_lmr=True, eval_weights=EVAL_PROFILES["paper_2022"])
        self.compare(pair, board, SearchLimits(5, 30000))
        self.assertGreater(pair[1].stats.lmr_reductions, 0)
        pair[1].backend = "python"
        pair[1].search(board, SearchLimits(2, 30000))
        self.assertIsNone(pair[1]._native)

    def test_background_cancel_returns_a_legal_move(self):
        started, cancelled = threading.Event(), threading.Event()
        def stop():
            started.set()
            return cancelled.is_set()
        ai = Searcher(backend="native", cancelled=stop)
        board = BoardState.initial()
        result = []
        thread = threading.Thread(target=lambda: result.append(ai.search(board, SearchLimits(16, 10000))))
        thread.start()
        try:
            self.assertTrue(started.wait(3))
        finally:
            cancelled.set()
            thread.join(timeout=3)
        self.assertFalse(thread.is_alive())
        self.assertTrue(result[0].timed_out)
        self.assertIn(result[0].move, board.legal_moves())

    def test_callback_errors_reach_the_caller(self):
        def broken():
            raise ValueError("cancel failed")
        with self.assertRaisesRegex(ValueError, "cancel failed"):
            Searcher(backend="native", cancelled=broken).search(BoardState.initial())

    def test_timeout_keeps_the_last_complete_iteration(self):
        board = BoardState.initial()
        ai = Searcher(backend="native")
        result = ai.search(board, SearchLimits(16, 80))
        self.assertTrue(result.timed_out)
        self.assertIn(result.move, board.legal_moves())
        self.assertEqual(result.depth, ai.stats.completed_depth)
        if result.depth:
            check = Searcher(backend="native").search(board, SearchLimits(result.depth, 30000))
            self.assertEqual((result.move, result.score), (check.move, check.score))
