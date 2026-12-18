import unittest

from engine.board import BoardState, Color, Outcome
from engine.evaluate import WIN_SCORE, terminal_score
from engine.search import Searcher, SearchLimits
from engine.zobrist import hash_board
from networking.server import Player, Room, RoomService


class OutcomeTests(unittest.TestCase):
    def test_capture_alone_can_prevent_lockout(self):
        board = BoardState.from_rows(["RBRRRR"] + ["RRRRRR"] * 5, Color.BLACK)
        self.assertTrue(board.legal_captures())
        self.assertEqual(board.legal_moves(), board.legal_captures())
        self.assertIsNone(board.outcome())
        self.assertEqual(board.outcome(occurrences=3), Outcome(None, "threefold_repetition"))

    def test_quiet_moves_cannot_wrap_across_a_file_boundary(self):
        # F1 is blocked and A2 is empty. Only opening E2 should restore a move.
        for row2, blocked in (("....RR", True), (".....R", False)):
            board = BoardState.from_rows(["....RB", row2] + ["......"] * 4, Color.BLACK)
            self.assertEqual(not board.legal_moves(), blocked)
            self.assertEqual(board.is_terminal(), blocked)

    def test_blocked_player_loses_before_draw_rules(self):
        board = BoardState.from_rows(["BR....", "RR...."] + ["......"] * 4, Color.BLACK)
        self.assertFalse(board.legal_moves())
        self.assertTrue(board.legal_moves(Color.RED))
        self.assertTrue(board.is_terminal())
        self.assertEqual(board.winner(), Color.RED)
        self.assertEqual(board.outcome(occurrences=3, no_capture_plies=80),
                         Outcome(Color.RED, "no_legal_moves"))
        self.assertEqual(terminal_score(board), -WIN_SCORE)
        result = Searcher().search(board)
        self.assertIsNone(result.move)
        self.assertEqual(result.score, -WIN_SCORE)

    def test_no_capture_limit_draws_even_with_unequal_material(self):
        board = BoardState.from_rows(
            ["BR....", ".R....", "......", "......", "....R.", "......"], Color.BLACK)
        result = Searcher().search(board, SearchLimits(no_capture_plies=79))
        self.assertEqual(result.move.uci(), "0,0-1,0")
        self.assertEqual(result.score, 0)
        child = board.apply(result.move)
        self.assertEqual(child.outcome(no_capture_plies=80), Outcome(None, "no_capture_80"))
        self.assertIsNone(child.outcome(no_capture_plies=80, no_capture_limit=0))
        self.assertIsNone(Searcher().search(child, SearchLimits(no_capture_plies=80)).move)

    def test_room_and_search_agree_on_eightieth_quiet_ply(self):
        board = BoardState.from_rows(
            ["BR....", ".R....", "......", "......", "....R.", "......"], Color.BLACK)
        room = Room("ABCDEF", Player("B", socket=object()), Player("R", socket=object()),
                    board=board, status="playing", no_capture=79)
        RoomService()._move(room, "black", {"start": [0, 0], "end": [1, 0]})
        self.assertEqual(room.result, {"winner": None, "reason": "no_capture_80"})
        self.assertEqual(terminal_score(room.board, no_capture_plies=room.no_capture), 0)

    def test_repeated_root_is_finished_only_on_third_occurrence(self):
        board = BoardState.initial()
        self.assertIsNone(board.outcome(occurrences=2))
        self.assertEqual(board.outcome(occurrences=3), Outcome(None, "threefold_repetition"))
        result = Searcher().search(board, SearchLimits(full_history=(hash_board(board),) * 2))
        self.assertIsNone(result.move)
        self.assertEqual(result.score, 0)
