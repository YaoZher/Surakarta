"""No native library, trained file or timed game is needed for these checks."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import master_match as mm


def manifest():
    info = {}
    for role, model, digest in (("current", "nnue.json", "1" * 64),
                                ("opponent", "value_net.json", "2" * 64)):
        info[role] = dict(profile="tuned_2026", dynamic=True, master=True,
                          databases=True, lmr=False, backend="native",
                          weights={"material": 1238}, nnue=role == "current",
                          neural=role == "opponent", model=model, model_sha256=digest,
                          data={"endgame4.bin": "a" * 64, "openings.json": "b" * 64,
                                model: digest})
    return info


def example():
    engines = manifest()
    config = dict(variant="nnue", suite="initial", seed=100, pairs=1, time_ms=250,
                  max_plies=2, engines=engines, depth=20, saturate=True,
                  total_ms=900000, endgame_bonus=True)
    games = []
    for black, red in (("current", "opponent"), ("opponent", "current")):
        moves = [dict(player=role, move=move, source="search", backend="native",
                      model_sha256=engines[role]["model_sha256"], elapsed_ms=1, depth=2,
                      effective_ms=250, target_depth=20, base_depth=20, nodes=23,
                      qnodes=5, lmr_reductions=0, lmr_researches=0, timed_out=True, score=0)
                 for role, move in ((black, "A2B3"), (red, "A5B4"))]
        games.append(dict(black=black, red=red, opening=[], moves=moves,
                          result="unresolved", reason="ply_limit"))
    return dict(config=config, games=games, indices=[0, 1], summary=mm.analyze(games))


class NNUEGameChecks(unittest.TestCase):
    def test_policy_only_duel_requires_distinct_builds_and_immutable_policy(self):
        doc = example()
        cfg = doc["config"]
        cfg.update(nnue_duel=True, fixed_per_move=True)
        for idx, role in enumerate(("current", "opponent")):
            info = cfg["engines"][role]
            info.update(model="nnue.json", nnue=True, neural=False, model_sha256="1"*64,
                        native_library_sha256=str(3+idx)*64, native_source_sha256=str(5+idx)*64)
            info["data"].pop("value_net.json", None)
            info["data"]["nnue.json"] = info["model_sha256"]
        now = cfg["engines"]["current"]
        now.update(policy=True, policy_sha256="7"*64)
        for g in doc["games"]:
            for m in g["moves"]:
                m["model_sha256"] = "1"*64
                if m["player"] == "current":
                    m["policy_sha256"] = now["policy_sha256"]
        self.assertEqual(mm.verify(doc), doc["summary"])
        for field in ("native_library_sha256", "native_source_sha256", "policy_sha256"):
            broken = deepcopy(doc)
            sides = broken["config"]["engines"]
            sides["current"][field] = sides["opponent"].get(field)
            with self.assertRaises(ValueError):
                mm.verify(broken)
        doc["games"][0]["moves"][0]["policy_sha256"] = "a"*64
        with self.assertRaises(ValueError):
            mm.verify(doc)

    def test_duel_requires_two_distinct_nnues_and_full_clock(self):
        doc = example()
        opts = doc["config"]
        opts.update(nnue_duel=True, fixed_per_move=True)
        with self.assertRaises(ValueError):
            mm.verify(doc)
        opponent = opts["engines"]["opponent"]
        opponent.update(neural=False, nnue=True, model="nnue.json")
        opponent["data"]["nnue.json"] = opponent["data"].pop("value_net.json")
        self.assertEqual(mm.verify(doc), doc["summary"])
        wrong = deepcopy(doc)
        wrong["games"][0]["moves"][0]["effective_ms"] = 150
        with self.assertRaises(ValueError):
            mm.verify(wrong)
        opponent["data"]["nnue.json"] = opponent["model_sha256"] = "1" * 64
        with self.assertRaises(ValueError):
            mm.check_nnue_engines(opts["engines"], duel=True)

    def test_schedule_cli(self):
        for count in (128, 192, 256):
            args = ["master_match.py", "--variant", "nnue", "--suite", "independent",
                    "--pairs", str(count), "--seed", "914873", "--saturate",
                    "--time-ms", "250", "--output", "mock-output.json"]
            with patch.object(mm.sys, "argv", args), patch.object(mm, "run") as run, \
                    patch("builtins.print"), patch.object(mm.Path, "exists", return_value=False):
                run.return_value = {"summary": {}}
                mm.main()
                opts = run.call_args.args[0]
                self.assertTrue(opts.saturate)
                self.assertEqual((opts.time_ms, opts.pairs), (250, count))
        jobs = mm.jobs(opts)
        self.assertEqual(len(jobs), 512)
        self.assertEqual(len(set(line for _, line in jobs)), 256)
        for (a, x), (b, y) in zip(jobs[::2], jobs[1::2]):
            self.assertEqual((a, b, len(x), x), ("current", "opponent", 8, y))

    def test_replay_and_tampering(self):
        doc = example()
        self.assertEqual(mm.verify(doc), doc["summary"])
        for path, wrong in [
            (("games", 0, "moves", 0, "backend"), "python"),
            (("games", 1, "moves", 0, "model_sha256"), "1" * 64),
            (("games", 0, "moves", 1, "move"), "A5A1"),
            (("games", 0, "result"), "win"),
            (("summary", "current", "moves"), 1),
            (("config", "depth"), 7),
            (("config", "engines", "current", "neural"), True),
            (("config", "engines", "opponent", "master"), False),
            (("config", "engines", "current", "data", "nnue.json"), "2" * 64),
            (("config", "engines", "opponent", "data", "openings.json"), "f" * 64),
            (("config", "engines", "opponent", "weights", "material"), 0),
        ]:
            with self.subTest(path=path):
                edited = target = deepcopy(doc)
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = wrong
                with self.assertRaises(ValueError):
                    mm.verify(edited)

    def test_entrant_uses_only_assigned_model_and_detects_fallback(self):
        def fake_init(player, package, profile, dynamic):
            player.searcher = SimpleNamespace(
                master=False, neural=False, nnue=False, dynamic_depth=dynamic,
                backend="native", active_backend="native",
                stats=SimpleNamespace(source="search", cutoffs=0, tt_hits=0))
        pkg = SimpleNamespace(__name__="mock_engine", __file__="mock_engine/__init__.py")
        opts = SimpleNamespace(variant="nnue")
        for variant in ("nnue", "neural"):
            with patch.object(mm.Contestant, "__init__", fake_init), \
                    patch.object(mm.Contestant, "choose", return_value=(None, {"depth": 2})), \
                    patch.object(mm, "model_digest", return_value="c" * 64) as digest, \
                    patch.object(mm, "import_module") as module:
                player = mm.Entrant(pkg, variant)
                module.assert_called_once_with("mock_engine." + variant)
                module.return_value.load_model.assert_called_once()
                self.assertEqual(player.model_path.name, mm.MODELS[variant])
                self.assertEqual(player.searcher.neural, variant == "neural")
                self.assertEqual(player.searcher.nnue, variant == "nnue")
                row = player.choose(opts, 0)[1]
                self.assertEqual((row["model_sha256"], row["backend"]), ("c" * 64, "native"))
                player.searcher.active_backend = "python"
                with self.assertRaises(RuntimeError):
                    player.choose(opts, 0)
                player.searcher.stats.source = "endgame"
                self.assertEqual(player.choose(opts, 0)[1]["backend"], "endgame")
                digest.return_value = "d" * 64
                with self.assertRaises(RuntimeError):
                    player.choose(opts, 0)


if __name__ == "__main__":
    unittest.main()
