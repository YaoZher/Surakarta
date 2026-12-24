"""Check data integrity, tempo, clocks, repetition and the public lookup."""
from __future__ import annotations

from dataclasses import replace
import unittest
from unittest.mock import patch
import zlib

from engine import BoardState, Color, opponent
from engine import endgame_db as db
from engine.search import Searcher, SearchLimits
from engine.zobrist import hash_board
from tools import endgame_audit as audit
from tools import build_endgame_db as builder


def position(rows):
    return BoardState.from_rows(rows.split(), Color.BLACK)


class EndgameDatabaseTests(unittest.TestCase):
    win = position("B..B.. ...... ...... ..R... ...... .....R")
    loss = position("...R.. ...B.. ...... RB.... ...... ......")
    draw = position("R....R ..B... ...... R..... ...... ......")

    def test_all_two_and_three_man_records_and_legal_moves(self):
        data = db._load()
        self.assertIsNotNone(data)
        self.assertEqual(len(data), 868770)
        smaller = {}
        for size in (2, 3):
            generated = builder.solve(size, smaller)
            for key, code in generated.items():
                for a, b in set(zip(audit.images(key[0]), audit.images(key[1]))):
                    self.assertEqual(data[db.index(a, b)], code)
                board = audit.board(key)
                move, score = db.lookup(board, SearchLimits())
                self.assertIn(move, board.legal_moves())
                self.assertEqual(score, db.SCORE * ((code > 0) - (code < 0)))
            smaller = generated

    def test_distance_to_progress_and_color_normalization(self):
        board = self.win
        history = [hash_board(BoardState.initial())]
        quiet = 0
        for ply in range(20):
            limits = SearchLimits(no_capture_plies=quiet, full_history=tuple(history))
            move, score = db.lookup(board, limits)
            self.assertEqual(score, db.SCORE if ply % 2 == 0 else -db.SCORE)
            self.assertIn(move, board.legal_moves())
            if ply == 0:
                self.assertEqual(move.start, (0, 3))
                self.assertIn(move.end, ((0, 4), (1, 4)))
            previous = abs(db._entry(db._load(), board))
            history.append(hash_board(board))
            board = board.apply(move)
            quiet = 0 if move.is_capture else quiet + 1
            if board.is_terminal():
                break
            if not move.is_capture:
                self.assertEqual(abs(db._entry(db._load(), board)), previous - 1)
        self.assertEqual(board.winner(), Color.BLACK)
        swap = str.maketrans("BR", "RB")
        other = BoardState.from_rows([row.translate(swap) for row in self.win.to_rows()], Color.RED)
        self.assertEqual(db.lookup(self.win, SearchLimits()), db.lookup(other, SearchLimits()))

    def test_draw_is_preserved_instead_of_taking_the_poisoned_piece(self):
        move, score = db.lookup(self.draw, SearchLimits())
        self.assertEqual(score, 0)
        self.assertEqual(move.start, (1, 2))
        self.assertIn(move.end, ((0, 1), (1, 1)))
        self.assertEqual(db.lookup(self.loss, SearchLimits())[1], -db.SCORE)

    def test_root_search_preserves_terminal_and_immediate_win_priority(self):
        ai = Searcher(use_endgames=True)
        limits = SearchLimits(max_depth=1, time_ms=1000, endgame_bonus=False)
        choice = ai.search(self.win, limits)
        self.assertEqual((choice.move, choice.score), db.lookup(self.win, limits))
        self.assertEqual((choice.depth, ai.stats.source), (0, "endgame"))
        direct = ai.search(position(".B.... R..... ...... ...... ...... ......"), limits)
        self.assertEqual((direct.depth, ai.stats.source), (1, "immediate"))
        self.assertGreater(direct.score, db.SCORE)
        expired = ai.search(self.win, replace(limits, no_capture_plies=80))
        self.assertEqual((expired.move, expired.score), (None, 0))
        with patch.object(db, "_load", return_value=None):
            fallback = ai.search(self.win, limits)
        self.assertEqual(fallback.depth, 1)
        self.assertNotEqual(ai.stats.source, "endgame")

    def test_no_capture_clock_and_outcome_priority(self):
        for board, quiet, score in ((self.win, 73, db.SCORE), (self.win, 74, 0),
                                    (self.loss, 78, -db.SCORE), (self.loss, 79, 0)):
            self.assertEqual(db.lookup(board, SearchLimits(no_capture_plies=quiet))[1], score)
        for board in (position("R.B... BB.... ...... ...... ...... ......"),
                      position(".B.... R..... ...... ...... ...... ......")):
            move, value = db.lookup(board, SearchLimits(no_capture_plies=79))
            self.assertEqual(value, db.SCORE)
            self.assertEqual(board.apply(move).winner(), Color.BLACK)
        self.assertIsNone(db.lookup(self.win, SearchLimits(no_capture_plies=80)))
        self.assertIsNone(db.lookup(self.win, SearchLimits(no_capture_limit=5)))
        unlimited = SearchLimits(no_capture_limit=0, no_capture_plies=99)
        self.assertEqual(db.lookup(self.win, unlimited)[1], db.SCORE)

    def test_double_visits_since_capture_fall_back(self):
        fresh = db.lookup(self.win, SearchLimits())
        code = hash_board(self.win.apply(fresh[0]))
        distant = hash_board(BoardState.initial())
        limits = SearchLimits(no_capture_plies=3, full_history=(code, distant, code))
        self.assertIsNone(db.lookup(self.win, limits))
        self.assertEqual(db.lookup(self.win, replace(limits, full_history=(code,))), fresh)
        older = replace(limits, full_history=(distant, distant, 1, 2, 3))
        self.assertEqual(db.lookup(self.win, older), fresh)
        repeat = replace(limits, full_history=(hash_board(self.win),) * 2)
        self.assertIsNone(db.lookup(self.win, repeat))

    def test_terminal_and_uncovered_boards(self):
        blocked = replace(position("RB.... BB.... ...... ...... ...... ......"),
                          side_to_move=opponent(Color.BLACK))
        self.assertTrue(blocked.is_terminal())
        for board in (blocked, BoardState.initial(), position("B..... ...... ...... ...... ...... ......")):
            self.assertIsNone(db.lookup(board, SearchLimits()))

    def test_missing_or_damaged_data_is_not_used(self):
        blob = db.DATA.read_bytes()
        self.assertEqual(len(db.decode(blob)), db.SIZE)
        for invalid in (blob[:-1], blob + b"extra", zlib.compress(bytes(db.SIZE))):
            with self.assertRaises(ValueError):
                db.decode(invalid)
        with patch.object(db, "_load", return_value=None):
            self.assertIsNone(db.lookup(self.win, SearchLimits()))


if __name__ == "__main__":
    unittest.main()
