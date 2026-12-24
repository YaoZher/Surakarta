"""Book hits must match the referee, the turn and the entire opening history."""
from dataclasses import replace
from hashlib import sha256
import json
import unittest
from unittest.mock import patch

from engine import BoardState, Color
from engine import master_book as book
from engine.search import Searcher, SearchLimits
from engine.zobrist import hash_board
from tools.match_openings import notation


class BookTests(unittest.TestCase):
    def test_every_first_move_and_reply_has_a_legal_continuation(self):
        root = BoardState.initial()
        counts = [0, 0, 0]

        def visit(board, history, quiet):
            limits = SearchLimits(full_history=history, no_capture_plies=quiet)
            move, score = book.lookup(board, limits)
            self.assertIn(move, board.legal_moves())
            self.assertIs(type(score), int)
            counts[len(history)] += 1
            if len(history) < 2:
                for step in board.legal_moves():
                    visit(board.apply(step), history + (hash_board(board),),
                          0 if step.is_capture else quiet + 1)
        visit(root, (), 0)
        self.assertEqual(counts, [1, 16, 256])

    def test_mirror_is_replayed_even_on_reconstructed_ui_boards(self):
        root = BoardState.initial()
        limits = SearchLimits(full_history=(hash_board(root),), no_capture_plies=1)
        replies = {}
        for move in root.legal_moves():
            board = root.apply(move)
            rebuilt = BoardState.from_rows(board.to_rows(), Color.RED)
            self.assertEqual(book.lookup(rebuilt, limits), book.lookup(board, limits))
            reply, score = book.lookup(rebuilt, limits)
            replies[notation(move)] = notation(reply), score
        flip = str.maketrans("ABCDEF", "FEDCBA")
        for step, (reply, score) in replies.items():
            self.assertEqual(replies[step.translate(flip)], (reply.translate(flip), score))

    def test_missing_wrong_repeated_or_late_history_never_matches(self):
        board = BoardState.initial()
        child = board.apply(board.legal_moves()[0])
        limits = SearchLimits(full_history=(hash_board(board),), no_capture_plies=1)
        for other in (SearchLimits(), replace(limits, no_capture_plies=0),
                      replace(limits, no_capture_limit=1), replace(limits, full_history=(0,)),
                      replace(limits, full_history=(hash_board(child),)),
                      replace(limits, full_history=limits.full_history * 2),
                      replace(limits, full_history=tuple(range(7)))):
            self.assertIsNone(book.lookup(child, other))
        self.assertIsNone(book.lookup(replace(child, side_to_move=Color.BLACK), limits))
        self.assertIsNone(book.lookup(replace(child, ply=21), limits))
        self.assertIsNone(book.lookup(board, replace(limits, no_capture_plies=0)))

    def test_opt_in_search_returns_the_raw_score_without_claiming_depth(self):
        board, limits = BoardState.initial(), SearchLimits(max_depth=1)
        searcher = Searcher(use_book=True)
        result = searcher.search(board, limits)
        self.assertEqual((result.move, result.score), book.lookup(board, limits))
        self.assertEqual((result.nodes, result.depth, searcher.stats.source), (0, 0, "book"))
        with patch.object(book, "lookup", side_effect=AssertionError("unexpected book lookup")):
            normal = Searcher().search(board, limits)
            self.assertIn(normal.move, board.legal_moves())

    def test_bad_resources_are_rejected_instead_of_substituting_a_move(self):
        payload = json.loads(book.BOOK_PATH.read_text(encoding="utf-8"))
        original = payload["entries"][0][1]
        payload["entries"][0][1] = "F2F3" if original != "F2F3" else "A2A3"
        with self.assertRaises(ValueError):
            book.validate(payload)
        payload["entries"][0][1] = "A1A1"
        payload["metadata"]["entries_sha256"] = sha256(
            json.dumps(payload["entries"], separators=(",", ":")).encode()).hexdigest()
        with self.assertRaises(ValueError):
            book.validate(payload)
        book._load.cache_clear()
        self.addCleanup(book._load.cache_clear)
        with patch.object(book, "BOOK_PATH") as missing:
            missing.read_text.side_effect = FileNotFoundError
            self.assertIsNone(book.lookup(BoardState.initial(), SearchLimits()))
