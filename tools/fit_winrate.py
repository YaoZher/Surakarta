"""Fit the local W/D/L display using past completed games. Only fitting needs NumPy + SciPy."""
from __future__ import annotations
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Class.WinEstimate import sample, Estimate, FEATURES, predict
from engine import BoardState, Color
from engine.zobrist import hash_board
from tools.match_openings import notation


def observations(path):
    doc = json.loads(path.read_text(encoding="utf-8"))
    for game in doc["games"]:
        if game["result"] not in ("win", "draw", "loss"):
            raise ValueError("Unfinished game")
        board = BoardState.initial()
        history = []
        quiet = 0
        winner = {"win": "current", "loss": "opponent", "draw": None}[game["result"]]
        # Preplayed moves were imposed by the protocol. Do not label them.
        seq = list(game["opening"]) + [r["move"] for r in game["moves"]]
        for i, token in enumerate(seq):
            if board.outcome(occurrences=1 + history.count(hash_board(board)), no_capture_plies=quiet):
                raise ValueError("Moves after adjudication")
            if i >= len(game["opening"]):
                x = sample(board, tuple(history), quiet, 80)
                if not isinstance(x, Estimate):
                    role = game["black"] if board.side_to_move == Color.BLACK else game["red"]
                    yield x, 1 if winner is None else (0 if winner == role else 2)
            move = next(m for m in board.legal_moves() if notation(m) == token)
            history.append(hash_board(board))
            quiet = 0 if move.is_capture else quiet + 1
            board = board.apply(move)
        verdict = board.outcome(occurrences=1 + history.count(hash_board(board)), no_capture_plies=quiet)
        roles = {None: None, Color.BLACK: game["black"], Color.RED: game["red"]}
        if verdict is None or roles[verdict.winner] != winner:
            raise ValueError("Wrong outcome")


def fit(rows, strength=8.0):
    import numpy as np
    from scipy.optimize import minimize
    x = np.array([r[0] for r in rows])
    y = np.eye(3)[[r[1] for r in rows]]

    def objective(params):
        w = params.reshape(3, len(FEATURES))
        scores = x @ w.T
        scores -= scores.max(axis=1, keepdims=True)
        v = np.exp(scores)
        denom = v.sum(axis=1, keepdims=True)
        loss = (np.log(denom).sum() - (scores * y).sum()
                + .5 * strength * (w[:, 1:] ** 2).sum())
        grad = (v / denom - y).T @ x
        grad[:, 1:] += strength * w[:, 1:]
        return loss, grad.ravel()

    solution = minimize(objective, np.zeros(3 * len(FEATURES)), method="L-BFGS-B",
                        jac=True, options={"maxiter": 600, "ftol": 1e-12})
    if not solution.success:
        raise RuntimeError(solution.message)
    return solution.x.reshape(3, -1).round(10).tolist()


def score(rows, model):
    """Multiclass Brier score over unsolved positions. Lower is better."""
    learned = baseline = 0.
    n = 0
    bins = [[0, 0., 0] for _ in range(5)]
    for x, target in rows:
        p = predict(x, model["coefficients"])
        for j in range(3):
            learned += (p[j] - (target == j)) ** 2
            baseline += (model["prior"][j] - (target == j)) ** 2
        b = bins[min(4, int(p[0] * 5))]
        b[0] += 1
        b[1] += p[0]
        b[2] += int(target == 0)
        n += 1
    return dict(positions=n, brier=learned/n, constant_brier=baseline/n,
                side_to_move_calibration=[(count, total/count, wins/count)
                                          for count, total, wins in bins if count])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("games", type=Path, nargs="+")
    dest = parser.add_mutually_exclusive_group(required=True)
    dest.add_argument("--output", type=Path)
    dest.add_argument("--check", type=Path)
    args = parser.parse_args()
    items = [r for p in args.games for r in observations(p)]
    if args.check:
        obj = json.loads(args.check.read_text(encoding="utf-8"))
    else:
        prior = [sum(r[1] == j for r in items) / len(items) for j in range(3)]
        obj = dict(features=FEATURES, coefficients=fit(items), penalty=8., prior=prior,
                   positions=len(items), files={p.name: sha256(p.read_bytes()).hexdigest()
                                               for p in args.games})
        with args.output.open("x", encoding="utf-8") as f:
            json.dump(obj, f, indent=2)
            f.write("\n")
    print(json.dumps(score(items, obj), indent=2))


if __name__ == "__main__":
    main()
