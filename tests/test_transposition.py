"""Score reuse must respect the requested horizon and draw rules."""
import unittest

from engine import BoardState, Color
from engine.eval_config import get_eval_weights
from engine.search import INF, Searcher, SearchLimits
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
