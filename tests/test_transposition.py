"""Score reuse must respect the requested horizon and draw rules."""
import unittest

from engine import BoardState, Color
from engine.eval_config import get_eval_weights
from engine.search import EXACT, INF, LOWER_BOUND, UPPER_BOUND, Searcher, SearchLimits, TTEntry
from engine.zobrist import hash_board
from tools.ai_match import notation


def play(board, line):
    history = []
    for token in line.split():
        history.append(hash_board(board))
        board = board.apply(next(m for m in board.legal_moves() if notation(m) == token))
    return board, tuple(history)


def engine(**kwargs):
    return Searcher(eval_weights=get_eval_weights("paper_2022"),
                    paper_opening_ordering=True, defensive_extension_limit=0, **kwargs)


class TranspositionTests(unittest.TestCase):
    def test_full_table_keeps_replacement_order_under_sustained_writes(self):
        board = BoardState.initial()
        for capacity in (1, 5, 12):
            ai = engine(table_limit=capacity)
            expected = {}
            for i in range(500):
                key = ai._tt_key(board, (i * 7) % 23)
                entry = TTEntry(1 + i % 5, i, EXACT, None)
                if key not in expected and len(expected) == capacity:
                    victim = min(list(expected)[:8], key=lambda k: expected[k].depth)
                    del expected[victim]
                if key not in expected or expected[key].depth <= entry.depth:
                    expected[key] = entry
                ai._store(key, entry)
                self.assertEqual(ai.table, expected)
                self.assertEqual(list(ai._tt_order), list(expected))

    def test_quiet_transposition_skips_the_second_subtree(self):
        start = BoardState.initial()
        a, left = play(start, "A2A3 A5A4 F2F3")
        b, right = play(start, "F2F3 A5A4 A2A3")
        self.assertEqual(a, b)
        self.assertNotEqual(left, right)
        ai = engine()
        limits = SearchLimits(1, 10000)
        ai.search(start, limits)
        score = ai._negamax(a, 2, -INF, INF, 3, float("inf"), 3, left, limits)
        nodes, hits = ai.stats.nodes, ai.stats.tt_hits
        cached = ai._negamax(b, 2, -INF, INF, 3, float("inf"), 3, right, limits)
        self.assertEqual(cached, score)
        self.assertEqual(ai.stats.nodes, nodes + 1)
        self.assertEqual(ai.stats.tt_hits, hits + 1)

    def test_only_safe_paths_omit_ancestors(self):
        ai = engine()
        simple = (1, 2, 3, 4, 5)
        repeated = (1, 2, 3, 4, 1)
        self.assertEqual(ai._tt_ancestors(simple, 3, 1), ())
        self.assertEqual(ai._tt_ancestors(simple, 4, 1), simple)
        self.assertEqual(ai._tt_ancestors(simple, 2, 2), simple)
        self.assertEqual(ai._tt_ancestors(repeated, 1, 1), repeated)
        ai.defensive_extension_limit = 1
        self.assertEqual(ai._tt_ancestors(simple, 1, 1), simple)

    def test_window_bounds_do_not_replace_a_full_search(self):
        board = BoardState.initial()
        limits = SearchLimits(2, 10000)
        expected = engine(table_limit=0)._negamax(board, 2, -INF, INF, 0, float("inf"), 0, (), limits)
        for flag, alpha in ((LOWER_BOUND, expected - 2), (UPPER_BOUND, expected + 1)):
            ai = engine()
            ai._negamax(board, 2, alpha, alpha + 1, 0, float("inf"), 0, (), limits)
            self.assertEqual(ai.table[ai._tt_key(board, 0)].flag, flag)
            actual = ai._negamax(board, 2, -INF, INF, 0, float("inf"), 0, (), limits)
            self.assertEqual(actual, expected)
            self.assertEqual(ai.table[ai._tt_key(board, 0)].score, expected)

    def test_distance_side_and_quiet_count_are_part_of_the_key(self):
        board = BoardState.initial()
        red = BoardState.from_rows(board.to_rows(), Color.RED)
        key = Searcher._tt_key(board, 0, ply=1)
        self.assertNotEqual(key, Searcher._tt_key(board, 0, ply=3))
        self.assertNotEqual(key, Searcher._tt_key(red, 0, ply=1))
        self.assertNotEqual(key, Searcher._tt_key(board, 79, ply=1))

    def test_capture_resets_only_the_search_ancestors(self):
        board = BoardState.from_rows(
            ["BBB..B", ".BBB..", ".BB...", "R...R.", "RRR..R", ".R.RRR"], Color.RED)
        ai = engine()
        ai.search(board, SearchLimits(2, 10000, no_capture_plies=9))
        capture = board.legal_captures()[0]
        child = board.apply(capture)
        self.assertIn(ai._tt_key(child, 0, ply=1), ai.table)
        self.assertNotIn(ai._tt_key(child, 0, (hash_board(board),), ply=1), ai.table)

    def test_only_one_history_of_the_same_board_allows_a_draw(self):
        # A1-A2 is forced. It either completes a threefold or loses the
        # last piece, depending on the route Red took from E6 to D5.
        start = BoardState.from_rows(
            [".R....", "BR....", "......", "......", "....R.", "......"], Color.RED)
        root, real = play(start, "E5E6")
        a, draw = play(root, "A2A1 E6E5 A1A2 E5D5 A2A1 D5E5")
        b, loss = play(root, "A2A1 E6D6 A1A2 D6D5 A2A1 D5E5")
        self.assertEqual(a, b)
        self.assertEqual(len(a.legal_moves()), 1)
        limits = SearchLimits(1, 10000, full_history=real, no_capture_plies=1, endgame_bonus=False)
        for paths in ((draw, loss), (loss, draw)):
            ai = engine()
            ai.search(root, limits)
            scores = {h: ai._negamax(a, 1, -INF, INF, 6, float("inf"), 7, h, limits) for h in paths}
            self.assertEqual(scores[draw], 0)
            self.assertLess(scores[loss], -900000)

    def test_lowering_depth_cannot_reuse_the_deeper_score(self):
        positions = (BoardState.initial(), BoardState.from_rows(
            ["BBB.BB", "B.BB.B", "B.RB.B", "......", ".RRR.R", "RRRRRR"], Color.BLACK))
        for board in positions:
            ai = engine()
            deep = ai.search(board, SearchLimits(3, 10000))
            shallow = ai.search(board, SearchLimits(2, 10000))
            reference = engine(table_limit=0).search(board, SearchLimits(2, 10000))
            self.assertNotEqual(reference.score, deep.score)
            self.assertEqual(shallow.depth, 2)
            self.assertEqual(shallow.score, reference.score)
            self.assertEqual(shallow.move, reference.move)

    def test_disabling_table_stops_probes_even_if_entries_exist(self):
        board = BoardState.initial()
        ai = engine()
        limits = SearchLimits(3, 10000)
        warm = ai.search(board, limits)
        self.assertTrue(ai.table)
        ai.table_limit = 0
        uncached = ai.search(board, limits)
        self.assertEqual((uncached.tt_hits, uncached.tt_probes), (0, 0))
        self.assertEqual(uncached.score, warm.score)
        self.assertFalse(ai.table)
        self.assertFalse(ai._tt_order)

    def test_context_change_discards_stale_scores_before_terminal_checks(self):
        board = BoardState.initial()
        ai = engine()
        ai.search(board, SearchLimits(2, 10000))
        self.assertTrue(ai.table)
        repeated = (hash_board(board),) * 2
        draw = ai.search(board, SearchLimits(2, 10000, full_history=repeated))
        self.assertEqual((draw.move, draw.score), (None, 0))
        self.assertFalse(ai.table)
        ai.search(board, SearchLimits(2, 10000))
        ai.eval_weights = get_eval_weights("solid")
        ai.search(board, SearchLimits(2, 10000, no_capture_plies=80))
        self.assertFalse(ai.table)

    def test_restart_retains_same_context_but_obeys_reduced_capacity(self):
        board = BoardState.initial()
        ai = engine()
        limits = SearchLimits(2, 10000)
        cold = ai.search(board, limits)
        warm = ai.search(board, limits)
        self.assertEqual((warm.move, warm.score), (cold.move, cold.score))
        self.assertGreater(warm.tt_hits, 0)
        ai.table_limit = 3
        small = ai.search(board, limits)
        self.assertEqual(small.score, cold.score)
        self.assertLessEqual(len(ai.table), 3)
