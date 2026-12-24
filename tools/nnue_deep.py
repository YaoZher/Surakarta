"""Timed, restartable deepening with a bound on active jobs."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import perf_counter

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.nnue_samples import harvest, checksum, distinct, load_engine, write_report
from tools.match_openings import generated_openings

# Keep phase and split independent from search depth.
PATTERN = (7, 8, 7, 7, 8, 7, 7, 9, 7, 8, 7, 7, 8, 7, 7, 8, 7, 9, 7, 8, 7, 7, 7)


def line_for(index, seed):
    return generated_openings(1, 6 + index % 11, seed + 31 * index)[0]


def run(opts):
    root = opts.reference.resolve()
    base = json.loads(opts.warmup.read_text(encoding="utf-8"))
    with load_engine(root, "deep") as pkg:
        native = pkg.native.library().sa_source_id().decode("ascii")
    model = sha256((root/"data/value_net.json").read_bytes()).hexdigest()
    first = base["metadata"]
    if native != first["native_source_sha256"] or model != first["model_sha256"] or checksum(base["rows"]) != first["rows_sha256"]:
        raise ValueError("Teacher changed")
    meta = dict(seed=opts.seed, seconds=opts.seconds, workers=opts.workers, native_source_sha256=native,
                model_sha256=model, warmup_sha256=first["rows_sha256"], pattern=list(PATTERN))
    cache = opts.output.with_suffix(".checkpoint")
    done, elapsed = {}, 0.
    if cache.exists():
        with cache.open(encoding="utf-8") as f:
            if json.loads(next(f)) != meta:
                raise ValueError("Different teacher or schedule in checkpoint")
            for l in f:
                elapsed, i, data = json.loads(l)
                done[i] = data
    else:
        cache.parent.mkdir(parents=True,exist_ok=True)
        with cache.open("x",encoding="utf-8") as f:
            print(json.dumps(meta),file=f)
    start = perf_counter() - elapsed
    end = start + opts.seconds
    i, total = 0, sum(map(len, done.values()))
    with ProcessPoolExecutor(max_workers=opts.workers) as pool, cache.open("a", encoding="utf-8") as f:
        pending = set()
        while True:
            while len(pending)<opts.workers and perf_counter()<end:
                if i not in done:
                    pending.add(pool.submit(harvest,root,first["groups"]+i,line_for(i,opts.seed),
                                            opts.seed,48,PATTERN[i%len(PATTERN)],end))
                i += 1
            if not pending:
                break
            finished,pending = wait(pending,return_when=FIRST_COMPLETED)
            for future in finished:
                group,data = future.result()
                idx = group-first["groups"]
                done[idx]=data
                total+=len(data)
                elapsed=round(perf_counter()-start,2)
                print(json.dumps([elapsed,idx,data],separators=(",",":")),file=f,flush=True)
                print(f"{elapsed:.0f} / {opts.seconds} s, {len(done)} extra groups, {total} extra rows",flush=True)
    raw=[(r,False) for r in base["rows"]]+[r for j in sorted(done) for r in done[j]]
    rows=[r for r,extra in distinct(raw)]
    counts=Counter(7 if r[0]<first["groups"] else PATTERN[(r[0]-first["groups"])%len(PATTERN)] for r in rows)
    meta.update(rows=len(rows), groups=len({r[0] for r in rows}), depths=dict(counts),
                warmup_groups=first["groups"], elapsed=elapsed, rows_sha256=checksum(rows))
    write_report(opts.output,json.dumps({"metadata":meta,"rows":rows},separators=(",",":")))
    print(meta,flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--reference",type=Path,required=True)
    p.add_argument("--warmup",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--seed",type=int,default=637211)
    p.add_argument("--seconds",type=int,default=1500)
    p.add_argument("--workers",type=int,default=18)
    args=p.parse_args()
    if args.output.exists() or not 1<=args.workers<=32 or args.seconds<1:
        p.error("Invalid options or existing output")
    run(args)
