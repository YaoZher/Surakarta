"""Self-play data checks use only temporary local model and game files."""
from argparse import Namespace
from copy import deepcopy
from itertools import islice
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import engine
from engine import Color, native, nnue
from tools import nnue_selfplay as sp


class SelfPlayTests(unittest.TestCase):
    def test_openings_are_reproducible_and_symmetry_distinct(self):
        lines = list(islice(sp.openings(590001), 32))
        self.assertEqual(lines, list(islice(sp.openings(590001), 32)))
        roots = set()
        for line in lines:
            self.assertIn(len(line), range(6, 15))
            board, _, _ = sp.replay(engine, line)
            self.assertEqual(board.count(Color.BLACK), board.count(Color.RED))
            roots.add(sp.canonical(board.black_bits, board.red_bits))
        self.assertEqual(len(roots), len(lines))

    @unittest.skipUnless(native.LIBRARY.is_file(), "build the native library first")
    def test_resume_and_replay_reject_changed_labels_and_illegal_moves(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            opts = Namespace(model=root / "preview.json", output=root / "games.json",
                             seed=590001, seconds=0, workers=1, depth=2)
            model = dict(format=2, features=list(nnue.FEATURES), base=nnue.BASE.to_dict(),
                         cap=1600, divisor=1024, psq=[[i] * 64 for i in range(72)],
                         w=[[1] * 64] * 16, b=[0] * 64, v=[1] * 64)
            opts.model.write_text(json.dumps(model), encoding="utf-8")
            info = sp.run(opts)
            first = opts.output.read_bytes()
            data = json.loads(first)
            self.assertEqual(sp.verify(data), info)
            self.assertEqual(info["games"], 1)
            self.assertTrue(data["rows"])
            for group, own, enemy, quiet, result in data["rows"]:
                self.assertEqual(group, 0)
                self.assertGreater((own | enemy).bit_count(), 4)
                self.assertIn(result, (0, .5, 1))
                self.assertLess(quiet, 80)
            self.assertEqual(sp.run(opts), info)
            self.assertEqual(first, opts.output.read_bytes())
            corrupt = deepcopy(data)
            corrupt["rows"][0][-1] = 2
            corrupt["metadata"]["rows_sha256"] = sp.checksum(corrupt["rows"])
            with self.assertRaises(ValueError):
                sp.verify(corrupt)
            corrupt = deepcopy(data)
            corrupt["games"][0]["game"]["moves"][0]["move"] = "A1A1"
            corrupt["metadata"]["games_sha256"] = sp.checksum(corrupt["games"])
            with self.assertRaises(ValueError):
                sp.verify(corrupt)
            opts.depth = 3
            with self.assertRaisesRegex(ValueError, "checkpoint"):
                sp.run(opts)
