"""Train, quantize and audit a small residual network. Needs NumPy only for fitting."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    for key in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS"):
        os.environ[key] = "1"

from engine import BoardState, Color
from engine.evaluate import evaluate
from engine.neural import BASE, CAP, DIVISOR, FEATURES, HIDDEN, features, residual, validate

SCALES = (2, 12, 2, 2, 1.5, 1.5, 1.5, 2, 20, 60, 3, 8)
TARGET_SCALE = 600.
HUBER = 450.
STEPS = 110
BATCH = 256
SEEDS = (71237, 71117, 71641)


def recover(a, b):
    if min(a, b) <= 0 or (a & b) or (a | b) >= 1 << 36:
        raise ValueError("Invalid position")
    text = "".join("B" if (a >> i) & 1 else "R" if (b >> i) & 1 else "." for i in range(36))
    return BoardState.from_rows([text[i:i+6] for i in range(0, 36, 6)], Color.BLACK)


def dataset(rows):
    import numpy as np
    data = []
    for group, a, b, quiet, target in rows:
        board = recover(a, b)
        base = evaluate(board, weights=BASE, no_capture_plies=quiet)
        data.append((group, *features(board, quiet), base, target))
    sample = np.asarray(data, dtype=np.float64)
    groups = sample[:, 0].astype(np.int64)
    if not np.isfinite(sample).all() or groups.min() < 0:
        raise ValueError("Invalid sample")
    # A whole trajectory and all its exploratory siblings stay in one split.
    sets = {"train": groups % 10 < 8, "validation": groups % 10 == 8, "test": groups % 10 == 9}
    if not all(m.any() for m in sets.values()):
        raise ValueError("Need nonempty opening groups in all three splits")
    return groups, sets, sample[:, 1:13].astype(np.int64), sample[:, -2], sample[:, -1]


def pack(params, blend=1.):
    import numpy as np
    w, b, v = params
    return validate(dict(format=1, features=list(FEATURES), base=BASE.to_dict(),
                         cap=CAP, divisor=DIVISOR,
                         w=np.rint(w * 256 / np.array(SCALES)[:, None]).astype(int).tolist(),
                         b=np.rint(b * 256).astype(int).tolist(),
                         v=np.rint(v * TARGET_SCALE * blend * DIVISOR / 256).astype(int).tolist()))


def inference(raw, net):
    import numpy as np
    w = np.asarray(net["w"], np.int64)
    d = raw[:, :8] @ w[:8]
    u = raw[:, 8:] @ w[8:] + net["b"]
    z = (np.maximum(u + d, 0) - np.maximum(u - d, 0)) @ net["v"]
    return np.sign(z) * np.minimum(CAP, np.abs(z) // DIVISOR)


def metrics(error):
    import numpy as np
    x = np.abs(error)
    loss = np.where(x < HUBER, .5*x*x, HUBER*(x - .5*HUBER))
    return dict(rows=len(x), mae=round(float(x.mean()), 4),
                rmse=round(float(np.sqrt((x*x).mean())), 4),
                huber=round(float(loss.mean()), 4))


def fit(train, y, validate_at_epoch, seed):
    import numpy as np
    rng = np.random.default_rng(seed)
    params = [rng.normal(0., .20, (12, HIDDEN)), rng.normal(0., .22, HIDDEN),
              rng.normal(0., .08, HIDDEN)]
    first, second = ([np.zeros_like(p) for p in params] for _ in range(2))
    t = 0
    for epoch in range(1, STEPS + 1):
        order = rng.permutation(len(train))
        rate = .009 * (.15 + .85 * (1 - epoch / STEPS))
        for offset in range(0, len(order), BATCH):
            ids = order[offset:offset+BATCH]
            x = train[ids]
            w, b, v = params
            d = x[:, :8] @ w[:8]
            u = x[:, 8:] @ w[8:] + b
            a, c = u + d, u - d
            h = np.maximum(0, a) - np.maximum(0, c)
            # Both colour perspectives share a hidden layer and output vector.
            g = np.clip(h @ v - y[ids], -HUBER/TARGET_SCALE, HUBER/TARGET_SCALE) / len(ids)
            dh = g[:, None] * v
            left, right = dh * (a > 0), dh * (c > 0)
            du = left - right
            dw = np.vstack((x[:, :8].T @ (left + right), x[:, 8:].T @ du))
            grads = (dw, du.sum(axis=0), h.T @ g)
            t += 1
            for p, grad, m, s in zip(params, grads, first, second):
                grad += .00015 * p
                m *= .9
                m += .1 * grad
                s *= .999
                s += .001 * grad**2
                p -= rate * (m / (1 - .9**t)) / (np.sqrt(s / (1 - .999**t)) + 1e-8)
        if epoch == 1 or epoch % 5 == 0:
            validate_at_epoch(epoch, params)


def train(source):
    import numpy as np
    groups, subsets, raw, base, target = dataset(source["rows"])
    train_ids, valid = subsets["train"], subsets["validation"]
    x = raw[train_ids] / np.asarray(SCALES)
    y = (target[train_ids] - base[train_ids]) / TARGET_SCALE
    trials = []
    best = None
    for seed in SEEDS:
        def consider(epoch, params):
            nonlocal best
            for blend in (.50, .75, 1.0):
                net = pack(params, blend)
                adjustment = inference(raw[valid], net)
                m = metrics(base[valid] + adjustment - target[valid])
                item = dict(seed=seed, epoch=epoch, blend=blend, **m)
                trials.append(item)
                if best is None or item["huber"] < best[0]["huber"]:
                    best = (item, net)
        fit(x, y, consider, seed)
        print("Finished seed", seed, "best validation", best[0], flush=True)
    selected, net = best
    if selected["huber"] >= metrics(base[valid] - target[valid])["huber"]:
        raise ValueError("No quantized candidate improves validation loss")
    adjustment = inference(raw, net)
    for i in range(0, len(raw), max(1, len(raw)//500)):
        if residual(raw[i].tolist(), net) != adjustment[i]:
            raise AssertionError("Scalar inference mismatch")
    summary = {}
    for name, mask in subsets.items():
        before = metrics((base-target)[mask])
        after = metrics((base+adjustment-target)[mask])
        summary[name] = dict(groups=len(np.unique(groups[mask])), before=before, after=after,
                             mae_drop=1-after["mae"]/before["mae"],
                             saturations=int((np.abs(adjustment[mask]) == CAP).sum()))
    return net, dict(selected=selected, summary=summary, candidates=trials,
                     optimizer="Adam", target_scale=TARGET_SCALE, scales=SCALES, seeds=SEEDS,
                     parameters=12*HIDDEN+2*HIDDEN, epochs=STEPS, batch_size=BATCH,
                     split="group mod 10: 0..7 train, 8 validation, 9 held out")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("samples", type=Path)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.model.resolve() == args.report.resolve() or any(p.exists() for p in (args.model, args.report)):
        parser.error("Give two new and distinct output paths")
    data = args.samples.read_bytes()
    net, audit = train(json.loads(data))
    audit["dataset_sha256"] = hashlib.sha256(data).hexdigest()
    for path, value in ((args.model, net), (args.report, audit)):
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(value, indent=2) + "\n"
        with path.open("x", encoding="utf-8", newline="\n") as f:
            f.write(text)
        if path == args.model:
            audit["model_sha256"] = hashlib.sha256(text.encode()).hexdigest()
    print(json.dumps(audit["summary"], indent=2))


if __name__ == "__main__":
    main()
