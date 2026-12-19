"""Score reuse must respect the requested horizon and draw rules."""
import unittest

from engine import BoardState, Color
from engine.eval_config import get_eval_weights
from engine.search import Searcher, SearchLimits


def engine(**kwargs):
    return Searcher(eval_weights=get_eval_weights("paper_2022"),
                    paper_opening_ordering=True, defensive_extension_limit=0, **kwargs)


class TranspositionTests(unittest.TestCase):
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
