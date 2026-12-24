"""Compare full refreshes, incremental stacks and both real search backends."""
from dataclasses import replace
import random
import unittest
from unittest.mock import patch

from engine import BoardState, Color, native, neural, nnue
from engine.board import opponent
from engine.search import Searcher, SearchLimits


def synthetic():
    rng = random.Random(6690)

    def row():
        return [rng.randint(-42, 42) for _ in range(64)]

    return nnue.validate(dict(format=2, features=list(nnue.FEATURES),
                              base=nnue.BASE.to_dict(), cap=1600, divisor=1024,
                              psq=[row() for _ in range(72)], w=[row() for _ in range(16)],
                              b=row(), v=row()))


def player(backend="python", **kwargs):
    return Searcher(backend=backend, nnue=True, eval_weights=nnue.BASE,
                    paper_opening_ordering=True, defensive_extension_limit=0, **kwargs)


TACTIC = BoardState.from_rows("...... ...... ...RRB B..... ...... B.....".split(), Color.BLACK)
MIDDLE = BoardState.from_rows("BBB..B .BBB.. .BB... R...R. RRR..R .R.RRR".split(), Color.RED)
LIMITS = SearchLimits(3, 30000, endgame_bonus=False)


class AdjacencyTests(unittest.TestCase):
    def test_each_unordered_pair_and_board_edge(self):
        self.assertEqual(nnue.FEATURES[:12], neural.FEATURES)
        self.assertEqual(nnue.FEATURES[12:], ("orthogonal_pairs", "diagonal_pairs",
                                             "orthogonal_contacts", "diagonal_contacts"))
        for a in range(36):
            for b in range(a + 1, 36):
                dr, dc = abs(a // 6 - b // 6), abs(a % 6 - b % 6)
                straight, diagonal = int(dr + dc == 1), int(dr == dc == 1)
                for colors, expected in (("BB", (straight, diagonal, 0, 0)),
                                         ("RR", (-straight, -diagonal, 0, 0)),
                                         ("BR", (0, 0, straight, diagonal))):
                    cells = ["."] * 36
                    cells[a], cells[b] = colors
                    board = BoardState.from_rows(["".join(cells[i:i+6]) for i in range(0, 36, 6)],
                                                 Color.BLACK)
                    self.assertEqual(nnue.features(board, 1)[12:], expected, (a, b, colors))

    def test_dense_boards_and_color_swap(self):
        checker = BoardState.from_rows(["BRBRBR", "RBRBRB"] * 3, Color.BLACK)
        self.assertEqual(nnue.features(checker, 80)[12:], (0, 0, 60, 0))
        for board in (BoardState.initial(), checker, TACTIC, MIDDLE):
            first = nnue.features(board, 71)
            self.assertEqual(first[:12], neural.features(board, 71))
            reverse = replace(board, side_to_move=opponent(board.side_to_move))
            second = nnue.features(reverse, 71)
            self.assertEqual(second, tuple(-v if i < 8 or i in (12, 13) else v
                                           for i, v in enumerate(first)))


class NnueTests(unittest.TestCase):
    def setUp(self):
        self.model = synthetic()
        model = patch.object(nnue, "load_model", return_value=self.model)
        model.start()
        self.addCleanup(model.stop)

    def test_invalid_layout_and_incompatible_modes(self):
        for field, value in (("psq", self.model["psq"][:-1]), ("w", self.model["w"][:12]),
                             ("v", [32768] * 64), ("v", [-32768] * 64), ("b", [False] * 64),
                             ("b", [0] * 32), ("format", 1), ("divisor", 0)):
            with self.assertRaises(ValueError):
                nnue.validate({**self.model, field: value})
        with self.assertRaises(ValueError):
            player(neural=True).search(TACTIC, LIMITS)
        with self.assertRaises(ValueError):
            Searcher(nnue=True).search(TACTIC, LIMITS)

    def test_32_unit_library_is_rejected_before_loading_weights(self):
        with patch("engine.native.c.CDLL") as loader:
            loader.return_value.sa_version.return_value = 4
            with self.assertRaisesRegex(native.NativeError, "ABI"):
                native._open(native.LIBRARY)
            loader.return_value.sa_create.assert_not_called()

    def test_legacy_expansion_preserves_integer_output_without_aliasing(self):
        old = dict(format=1, features=list(neural.FEATURES), base=nnue.BASE.to_dict(),
                   divisor=1024, cap=1600, psq=[row[:32] for row in self.model["psq"]],
                   w=[row[:32] for row in self.model["w"][:12]],
                   b=self.model["b"][:32], v=self.model["v"][:32])
        with self.assertRaises(ValueError):
            nnue.validate(old)
        with self.assertRaises(ValueError):
            nnue.expand_legacy(self.model)
        expanded = nnue.expand_legacy(old)
        for key in ("psq", "w"):
            for row, wide in zip(old[key], expanded[key]):
                self.assertEqual(wide, row + [0] * 32)
        self.assertEqual(expanded["w"][12:], [[0] * 64] * 4)
        for key in ("b", "v"):
            self.assertEqual(expanded[key], old[key] + [0] * 32)

        def legacy_readout(own, enemy, raw):
            total = 0
            for j in range(32):
                z = old["b"][j]
                for bits, start in ((own, 0), (enemy, 36)):
                    z += sum(old["psq"][start + k][j] for k in range(36) if bits & (1 << k))
                z += sum(row[j] * x for row, x in zip(old["w"], raw))
                total += max(z, 0) * old["v"][j]
            return total

        for board in (BoardState.initial(), TACTIC, MIDDLE):
            side = board.side_to_move
            own, enemy = board.bits(side), board.bits(opponent(side))
            x = nnue.features(board, 13)
            reverse = tuple(-v if i < 8 else v for i, v in enumerate(x[:12]))
            total = legacy_readout(own, enemy, x[:12]) - legacy_readout(enemy, own, reverse)
            expected = min(abs(total) // 1024, 1600) * (1 if total >= 0 else -1)
            self.assertEqual(nnue.residual(own, enemy, x, expanded), expected)
        expanded["w"][0][0] += 1
        self.assertNotEqual(expanded["w"][0][0], old["w"][0][0])

    @unittest.skipUnless(native.LIBRARY.is_file(), "build the native search engine")
    def test_new_features_and_upper_units_across_backends(self):
        rng = random.Random(2684)
        ai = player("native")
        for i in range(100):
            board = BoardState.from_rows(["".join(rng.choices("BR.", k=6)) for _ in range(6)],
                                         Color.RED if i % 2 else Color.BLACK)
            quiet = i % 81
            value = nnue.evaluate_nnue(board, no_capture_plies=quiet)
            reverse = replace(board, side_to_move=opponent(board.side_to_move))
            self.assertEqual(nnue.evaluate_nnue(reverse, no_capture_plies=quiet), -value)
            self.assertEqual(native.probe(board, ai, replace(LIMITS, no_capture_plies=quiet))[1], value)

    def test_siblings_captures_and_parent_rollback(self):
        stack = nnue.Accumulators(TACTIC)
        captures = 0

        def walk(board, ply):
            nonlocal captures
            side = board.side_to_move
            expected = nnue._refresh(board.bits(side), board.bits(opponent(side)), self.model)
            self.assertEqual(stack.layers[ply], expected)
            self.assertEqual(stack.score(board, 40, ply),
                             nnue.evaluate_nnue(board, no_capture_plies=40))
            if ply < 2 and not board.is_terminal():
                for move in board.legal_moves():
                    captures += int(move.is_capture)
                    stack.advance(ply, move)
                    walk(board.apply(move), ply + 1)
                    self.assertEqual(stack.layers[ply], expected)

        walk(TACTIC, 0)
        self.assertGreater(captures, 2)

    def test_python_search_refreshes_only_the_root(self):
        with patch.object(nnue, "_refresh", wraps=nnue._refresh) as refresh:
            ai = player()
            result = ai.search(TACTIC, LIMITS)
            self.assertEqual(result.depth, 3)
            self.assertGreater(ai.stats.qnodes, 10)
            self.assertEqual(refresh.call_count, 1)

    @unittest.skipUnless(native.LIBRARY.is_file(), "build the native search engine")
    def test_full_search_and_warm_table_match_across_backends(self):
        for board, quiet in ((BoardState.initial(), 0), (MIDDLE, 39), (TACTIC, 78)):
            a, b = player(), player("native")
            for depth in (3, 2):
                limits = replace(LIMITS, no_capture_plies=quiet, max_depth=depth)
                self.assertEqual(native.probe(board, b, limits)[1],
                                 nnue.evaluate_nnue(board, no_capture_plies=quiet))
                x, y = a.search(board, limits), b.search(board, limits)
                self.assertFalse(x.timed_out or y.timed_out)
                self.assertEqual(replace(x, elapsed_ms=0), replace(y, elapsed_ms=0))
                self.assertEqual(a.stats, b.stats)

    @unittest.skipUnless(native.LIBRARY.is_file(), "build the native search engine")
    def test_master_mode_never_reuses_wrong_evaluator(self):
        ai = player("native", master=True)
        for enabled in (True, False, True):
            previous = ai._native
            ai.nnue = enabled
            fresh = player("native", master=True)
            fresh.nnue = enabled
            self.assertEqual(ai.search(MIDDLE, LIMITS).score, fresh.search(MIDDLE, LIMITS).score)
            self.assertIsNot(ai._native, previous)
            self.assertEqual(ai._native.nnue, enabled)

    @unittest.skipUnless(native.LIBRARY.is_file(), "build the native search engine")
    def test_wide_output_sum_and_symmetric_saturation(self):
        model = {**self.model, "psq": [[32767] * 64] * 36 + [[0] * 64] * 36,
                 "w": [[0] * 64] * 16, "b": [0] * 64, "v": [32767] * 64}
        with patch.object(nnue, "load_model", return_value=nnue.validate(model)):
            for side, expected in ((Color.BLACK, 1600), (Color.RED, -1600)):
                board = replace(TACTIC, side_to_move=side)
                raw = nnue.evaluate(board, weights=nnue.BASE)
                self.assertEqual(nnue.evaluate_nnue(board) - raw, expected)
                self.assertEqual(native.probe(board, player("native"), LIMITS)[1] - raw, expected)


@unittest.skipUnless(native.LIBRARY.is_file() and nnue.MODEL_PATH.is_file(), "model and DLL needed")
class ShippedNnueTests(unittest.TestCase):
    def test_shipped_model_matches_on_both_sides(self):
        rng = random.Random(20261224)
        ai = player("native")
        for n in range(250):
            cells = rng.choices(".BR", weights=(4, 1, 1), k=36)
            board = BoardState.from_rows(["".join(cells[i:i+6]) for i in range(0, 36, 6)],
                                         Color.BLACK if n % 2 else Color.RED)
            quiet = n % 81
            self.assertEqual(native.probe(board, ai, replace(LIMITS, no_capture_plies=quiet))[1],
                             nnue.evaluate_nnue(board, no_capture_plies=quiet))
