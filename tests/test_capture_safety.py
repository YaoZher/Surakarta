from dataclasses import replace
import unittest
from unittest.mock import patch

from engine import BoardState, Color
from engine.eval_config import get_eval_weights
from engine.evaluate import evaluate, safe_target_count


class CaptureSafetyTests(unittest.TestCase):
    def test_trial_changes_one_weight_without_replacing_the_default(self):
        from Class.Settings import PROFILE_OPTIONS
        paper = get_eval_weights("paper_2022")
        self.assertEqual(paper.safe_target, 0)
        self.assertEqual(get_eval_weights("paper_safe_80"), replace(paper, safe_target=80))
        self.assertNotIn("paper_safe_80", PROFILE_OPTIONS)

    def test_landing_square_must_be_safe_after_vacating_the_source(self):
        paper = get_eval_weights("paper_2022")
        trial = replace(paper, safe_target=80)
        cases = (
            # Same number of targets, but only red can take without losing the capturer.
            ("B.R... ..R... ...... ...... ...... ..B...", 0, 1, -132),
            # The second attacker is safe even though red can take a different piece.
            ("...... ...R.. ...... ...B.R ...... ....B.", 1, 2, 14),
            # Two safe captures of D2 count as one target.
            ("...... ..BR.. ...... ...... ...... RB....", 1, 0, -284),
            # The reply C4-B4 exists even though B4-C4 is blocked.
            ("...... .B.... ...... .RR... ...... ..B...", 0, 2, -706),
            # Moving F3 opens E3-D3. Moving A4 instead keeps the lane blocked.
            ("...... ...... ...RRB B..... ...... B.....", 1, 0, 995),
        )
        for rows, black, red, original in cases:
            for turn in (Color.BLACK, Color.RED):
                with self.subTest(rows=rows, turn=turn):
                    board = BoardState.from_rows(rows.split(), turn)
                    for side, count in ((Color.BLACK, black), (Color.RED, red)):
                        captures = board.legal_captures(side)
                        self.assertEqual(safe_target_count(board, side, captures), count)
                        self.assertEqual(safe_target_count(board, side, captures[::-1]), count)
                    self.assertEqual(evaluate(board, Color.BLACK, weights=paper), original)
                    expected = original + 80 * (black - red)
                    self.assertEqual(evaluate(board, Color.BLACK, weights=trial), expected)
                    self.assertEqual(evaluate(board, Color.RED, weights=trial), -expected)

    def test_disabled_bonus_does_not_generate_replies(self):
        board = BoardState.from_rows("...... ...... ...RRB B..... ...... B.....".split(), Color.BLACK)
        with patch("engine.evaluate.safe_target_count", side_effect=AssertionError("unnecessary work")):
            self.assertEqual(evaluate(board, weights=get_eval_weights("paper_2022")), 995)
