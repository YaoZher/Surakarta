"""Play a colour-paired match against the frozen tuned + dynamic engine.

python -B tools/master_match.py --reference ../control2/engine --workers 10 --output output/master.json
python -B tools/master_match.py --verify output/master.json
python -B tools/master_match.py --variant nnue --reference ../control4/engine --suite independent --pairs 256 --seed 914873 --saturate --time-ms 250 --output output/nnue.json
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from hashlib import sha256
from importlib import import_module
import json
from math import isfinite
from pathlib import Path
from statistics import mean, median
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.ai_match import CURRENT, generated_openings, load_engine, play, replay_game, write_report
from tools.strength_match import Contestant, describe, summarize


MODELS = {"nnue": "nnue.json", "neural": "value_net.json"}
NNUE_ROLES = {"current": "nnue", "opponent": "neural"}
DUEL_ROLES = {"current": "nnue", "opponent": "nnue"}
BOOKS = ("endgame4.bin", "openings.json")


def policy_header(folder):
    return folder.parent / "native" / "policy.hpp"


def is_fingerprint(value):
    return isinstance(value, str) and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def model_digest(path):
    return sha256(path.read_bytes()).hexdigest()


def check_nnue_engines(info, duel=False):
    """Validate the two separately recorded model identities, also in offline replay."""
    for role, model in (DUEL_ROLES if duel else NNUE_ROLES).items():
        cfg = info[role]
        digest = cfg.get("model_sha256", "")
        if (cfg.get("backend") != "native" or cfg.get("profile") != "tuned_2026"
                or cfg.get("lmr") is not False or not all(cfg.get(k) is True
                for k in ("master", "databases", "dynamic"))
                or cfg.get("nnue") is not (model == "nnue")
                or cfg.get("neural") is not (model == "neural")
                or cfg.get("model") != MODELS[model]
                or not isinstance(digest, str) or len(digest) != 64
                or any(c not in "0123456789abcdef" for c in digest)
                or cfg.get("data", {}).get(MODELS[model]) != digest):
            raise ValueError(f"Invalid {role} model or search configuration")
    new, ref = info["current"], info["opponent"]
    for cfg in (new, ref):
        if "policy" in cfg or "policy_sha256" in cfg:
            if (cfg.get("policy") is not True or not cfg["nnue"]
                    or not is_fingerprint(cfg.get("policy_sha256"))
                    or not is_fingerprint(cfg.get("native_library_sha256"))
                    or not is_fingerprint(cfg.get("native_source_sha256"))):
                raise ValueError("Invalid policy identity")
    if new["model_sha256"] == ref["model_sha256"]:
        # A policy-only experiment deliberately fixes the value net.
        if (not duel or new.get("policy_sha256") == ref.get("policy_sha256")
                or any(not is_fingerprint(ref.get(k)) or not is_fingerprint(new.get(k))
                       or new[k] == ref[k] for k in ("native_source_sha256", "native_library_sha256"))):
            raise ValueError("Two distinct value or policy models are required")
    if not new.get("weights") or new["weights"] != ref.get("weights"):
        raise ValueError("Different base weights")
    for name in BOOKS:
        if not new["data"].get(name) or new["data"][name] != ref["data"].get(name):
            raise ValueError("Mismatched database fingerprints")


def schedule(opts):
    """Balance book-eligible and later starts without consulting either book."""
    if opts.suite == "initial":
        return ((),)
    if opts.suite == "independent":
        # For evaluator trials, start beyond the deepest stored book prefix.
        return generated_openings(opts.pairs, 8, opts.seed)
    half = opts.pairs // 2
    one = min(8, max(1, half // 3))
    return (generated_openings(one, 1, opts.seed)
            + generated_openings(half - one, 2, opts.seed + 1)
            + generated_openings(opts.pairs - half, 8, opts.seed + 2))


def jobs(opts):
    return [(color, line) for line in schedule(opts) for color in ("current", "opponent")]


class Entrant(Contestant):
    def __init__(self, package, variant):
        super().__init__(package, "tuned_2026", True)
        self.variant = variant
        if variant != "control":
            if not hasattr(self.searcher, "master"):
                raise ValueError("Missing enhanced search")
            self.searcher.master = variant in ("all", "search", "neural", "nnue")
            self.searcher.use_book = variant in ("all", "books", "neural", "nnue")
            self.searcher.use_endgames = self.searcher.use_book
            if variant in MODELS:
                if not hasattr(self.searcher, variant):
                    raise ValueError(f"Engine lacks {variant} support")
                self.searcher.neural = variant == "neural"
                if hasattr(self.searcher, "nnue"):
                    self.searcher.nnue = variant == "nnue"
                self.model_path = Path(package.__file__).parent / "data" / MODELS[variant]
                self.model_sha256 = model_digest(self.model_path)
                path = policy_header(Path(package.__file__).parent)
                self.policy_sha256 = model_digest(path) if variant == "nnue" and path.is_file() else None
                import_module(package.__name__ + "." + variant).load_model()

    def choose(self, options, quiet):
        move, row = super().choose(options, quiet)
        source = getattr(self.searcher.stats, "source", "search")
        if source == "search" and row["depth"] == 1 and row["score"] == self.package.search.WIN_SCORE - 1:
            source = "immediate"
        row.update(source=source, cutoffs=self.searcher.stats.cutoffs,
                   tt_hits=self.searcher.stats.tt_hits)
        if source == "search" and self.searcher.active_backend != "native":
            raise RuntimeError("A player fell back to Python")
        if options.variant == "nnue":
            # Hash outside the measured turn. Database and forced moves bypass
            # native search; record their actual source, not a fictitious search.
            if (not all((self.searcher.master, self.searcher.use_book,
                         self.searcher.use_endgames, self.searcher.dynamic_depth))
                    or getattr(self.searcher, "use_lmr", False)
                    or self.searcher.neural != (self.variant == "neural")
                    or getattr(self.searcher, "nnue", False) != (self.variant == "nnue")
                    or self.searcher.backend != "native"
                    or model_digest(self.model_path) != self.model_sha256):
                raise RuntimeError("Model or backend changed during the game")
            row.update(backend="native" if source == "search" else source,
                       model_sha256=self.model_sha256)
            if self.policy_sha256 is not None:
                row.update(policy_sha256=self.policy_sha256)
        return move, row


def fixture(options, black, opening):
    with load_engine(CURRENT, "new") as a, load_engine(options.reference, "control") as b:
        reference = {"nnue": "neural", "neural": "all"}.get(options.variant, "control")
        if getattr(options, "nnue_duel", False):
            reference = "nnue"
        players = {"current": Entrant(a, options.variant), "opponent": Entrant(b, reference)}
        return play(players, black, opening, options)


def analyze(games):
    report = summarize(games)
    report["groups"] = {}
    for name, early in (("early", True), ("later", False)):
        subset = [g for g in games if (len(g["opening"]) < 8) == early]
        if subset:
            s = summarize(subset)
            report["groups"][name] = {"results": s["results"], "paired": s["paired"]}
    for side in ("current", "opponent"):
        moves = [r for g in games for r in g["moves"] if r["player"] == side]
        searches = [r for r in moves if r["source"] == "search"]
        if not moves:
            continue
        report[side].update(
            sources=dict(Counter(r["source"] for r in moves)),
            total_ms=round(sum(r["elapsed_ms"] for r in moves), 3),
            lmr_reductions=sum(r["lmr_reductions"] for r in moves),
            full_research=sum(r["lmr_researches"] for r in moves),
            book_games=sum(any(r["source"] == "book" and r["player"] == side
                               for r in g["moves"]) for g in games),
            endgame_games=sum(any(r["source"] == "endgame" and r["player"] == side
                                  for r in g["moves"]) for g in games))
        if searches:
            report[side].update(
                search_mean_ms=round(mean(r["elapsed_ms"] for r in searches), 3),
                search_median_ms=median(r["elapsed_ms"] for r in searches),
                search_depth=round(mean(r["depth"] for r in searches), 4),
                search_nodes=round(mean(r["nodes"] + r["qnodes"] for r in searches), 1))
    return report


def verify(doc):
    opts = argparse.Namespace(**doc["config"])
    games = doc["games"]
    plan = jobs(opts)
    if len(games) != len(plan) or doc["indices"] != list(range(len(plan))):
        raise ValueError("Incomplete schedule")
    duel = getattr(opts, "nnue_duel", False)
    if duel and opts.variant != "nnue":
        raise ValueError("NNUE duel requires two NNUE engines")
    if opts.variant == "nnue":
        check_nnue_engines(opts.engines, duel)
        if (opts.depth != (20 if opts.saturate else 7) or not opts.endgame_bonus
                or opts.total_ms != 900000):
            raise ValueError("Unexpected NNUE match limits")
    for game, (black, opening) in zip(games, plan):
        replay_game(game, black, opening, opts)
        for r in game["moves"]:
            if r["source"] not in ("book", "endgame", "immediate", "search"):
                raise ValueError("Unknown move source")
            if r["source"] in ("book", "endgame") and (
                    (r["player"] != "current" and opts.variant not in ("neural", "nnue"))
                    or r["depth"] or r["nodes"] or opts.variant == "search"):
                raise ValueError("Invalid database hit")
            if opts.variant == "nnue":
                backend = "native" if r["source"] == "search" else r["source"]
                if (r.get("backend") != backend
                        or r.get("policy_sha256") != opts.engines[r["player"]].get("policy_sha256")
                        or r.get("model_sha256") != opts.engines[r["player"]]["model_sha256"]):
                    raise ValueError("Invalid backend or model fingerprint in move record")
            if not 0 < r["effective_ms"] <= opts.time_ms or not isfinite(r["elapsed_ms"]) or r["elapsed_ms"] < 0:
                raise ValueError("Invalid time control")
            if getattr(opts, "fixed_per_move", False) and r["effective_ms"] != opts.time_ms:
                raise ValueError("Unequal per-move allowance")
    if doc["summary"] != analyze(games):
        raise ValueError("Invalid summary")
    return doc["summary"]


def engines(opts):
    new = describe(CURRENT, "tuned_2026", True)
    ref = describe(opts.reference, "tuned_2026", True)
    if new["weights"] != ref["weights"]:
        raise ValueError("The two engines must use identical fitted weights")
    new.update(master=opts.variant != "books", databases=opts.variant != "search")
    if new["databases"]:
        files = [p for p in (CURRENT / "data").glob("*") if p.is_file()]
        if len(files) < 2:
            raise ValueError("Build the opening and endgame databases before playing")
        new["data"] = {p.name: sha256(p.read_bytes()).hexdigest() for p in files}
    ref.update(master=False, databases=False)
    if opts.variant in ("neural", "nnue"):
        ref.update(master=True, databases=True, neural=False)
        new["neural"] = opts.variant == "neural"
        if MODELS[opts.variant] not in new["data"]:
            raise ValueError("Missing value network")
        ref["data"] = {}
        for name in BOOKS:
            digest = sha256((opts.reference / "data" / name).read_bytes()).hexdigest()
            if new["data"].get(name) != digest:
                raise ValueError("Mismatched opening or endgame database")
            ref["data"][name] = digest
    if opts.variant == "nnue":
        duel = getattr(opts, "nnue_duel", False)
        for role, cfg, folder in (("current", new, CURRENT), ("opponent", ref, opts.reference)):
            model = (DUEL_ROLES if duel else NNUE_ROLES)[role]
            name = MODELS[model]
            digest = model_digest(folder / "data" / name)
            cfg.update(nnue=model == "nnue", neural=model == "neural",
                       model=name, model_sha256=digest)
            if model == "nnue" and policy_header(folder).is_file():
                cfg.update(policy=True, policy_sha256=model_digest(policy_header(folder)))
            cfg["data"] = {**{k: cfg["data"][k] for k in BOOKS}, name: digest}
        check_nnue_engines({"current": new, "opponent": ref}, duel)
    return {"current": new, "opponent": ref}


def recover_partial(path, config, plan, opts):
    """Only reuse legally replayed games from exactly the same event."""
    doc = json.loads(path.read_text(encoding="utf-8"))
    if doc["config"] != config or "summary" in doc or len(doc["indices"]) != len(doc["games"]):
        raise ValueError("Partial tournament does not match this plan")
    result = {}
    for i, game in zip(doc["indices"], doc["games"]):
        if type(i) is not int or i in result or not 0 <= i < len(plan):
            raise ValueError("Invalid saved game index")
        black, opening = plan[i]
        replay_game(game, black, opening, opts)
        result[i] = game
    return result


def run(opts):
    # Standard uses the unmodified depth policy of the previous release.
    # Saturate raises both ceilings so the same short clock limits each search.
    opts.depth = 20 if opts.saturate else 7
    opts.endgame_bonus = True
    plan = jobs(opts)
    config = {k: v for k, v in vars(opts).items() if k not in ("output", "reference", "verify", "resume")}
    config.update(engines=engines(opts), total_ms=900000,
                  code={p.name: sha256(p.read_bytes()).hexdigest()
                        for p in (Path(__file__), Path(sys.modules[play.__module__].__file__),
                                  Path(sys.modules[Contestant.__module__].__file__))})
    finished = recover_partial(opts.output, config, plan, opts) if getattr(opts, "resume", False) else {}
    with ProcessPoolExecutor(max_workers=opts.workers) as pool:
        pending = {pool.submit(fixture, opts, color, line): i
                   for i, (color, line) in enumerate(plan) if i not in finished}
        for future in as_completed(pending):
            i = pending[future]
            g = finished[i] = future.result()
            print(f'{len(finished)}/{len(plan)} #{i+1} {g["result"]} {len(g["moves"])}', flush=True)
            if len(finished) % 4 == 0 or len(finished) == len(plan):
                doc = {"config": config, "indices": sorted(finished),
                       "games": [finished[j] for j in sorted(finished)]}
                write_report(opts.output, json.dumps(doc, separators=(",", ":")) + "\n")
    if config["engines"] != engines(opts):
        raise RuntimeError("Engine or databases changed during match")
    doc = {"config": config, "indices": sorted(finished),
           "games": [finished[j] for j in sorted(finished)]}
    doc["summary"] = analyze(doc["games"])
    verify(doc)
    write_report(opts.output, json.dumps(doc, separators=(",", ":")) + "\n")
    return doc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", type=Path)
    parser.add_argument("--reference", type=Path, default=CURRENT)
    parser.add_argument("--variant", choices=("all", "search", "books", "neural", "nnue"), default="all")
    parser.add_argument("--suite", choices=("mixed", "initial", "independent"), default="mixed")
    parser.add_argument("--pairs", type=int, default=48)
    parser.add_argument("--seed", type=int, default=732611)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--time-ms", type=int, default=5000)
    parser.add_argument("--max-plies", type=int, default=240)
    parser.add_argument("--saturate", action="store_true")
    parser.add_argument("--nnue-duel", action="store_true",
                        help="with --variant nnue, compare two distinct NNUE engines")
    parser.add_argument("--resume", action="store_true", help="resume a partial tournament with matching configuration")
    parser.add_argument("--output", type=Path)
    opts = parser.parse_args()
    if opts.verify:
        summary = verify(json.loads(opts.verify.read_text(encoding="utf-8")))
    else:
        if opts.nnue_duel and opts.variant != "nnue":
            parser.error("--nnue-duel requires --variant nnue")
        if not opts.nnue_duel:
            del opts.nnue_duel  # preserve old checkpoint settings
        if opts.suite == "initial":
            opts.pairs = 1
        elif not 4 <= opts.pairs <= 256:
            parser.error("schedule needs 4 to 256 pairs")
        if not opts.output or opts.output.exists() != opts.resume:
            parser.error("provide a new --output path, or --resume with an existing partial file")
        if not 1 <= opts.workers <= 32 or min(opts.time_ms, opts.max_plies) < 1:
            parser.error("invalid worker count, time or move limit")
        summary = run(opts)["summary"]
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
