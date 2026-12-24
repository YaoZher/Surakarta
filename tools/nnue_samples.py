"""Depth-seven, symmetric labels generated with the frozen residual engine."""
from __future__ import annotations
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import random
import sys
from time import perf_counter
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.net_samples import openings, distinct, replay, branch, checksum
from tools.ai_match import load_engine, write_report


def harvest(folder, group, line, seed, plies, depth, until=None):
    with load_engine(folder, "frozen") as e:
        ai = e.search.Searcher(backend="native", master=True, neural=True,
            use_book=False, use_endgames=False, use_lmr=False, dynamic_depth=False,
            eval_weights=e.eval_config.get_eval_weights("tuned_2026"),
            paper_opening_ordering=True, defensive_extension_limit=0,
            reply_capture_penalty_scale=1.0)
        def search(b,q):
            result = ai.search(b, e.search.SearchLimits(max_depth=depth, time_ms=60000,
                endgame_bonus=False, no_capture_plies=q, move_count=b.ply//2+1))
            if result.timed_out:
                raise RuntimeError("Teacher timeout")
            if abs(result.score)<500000 and (result.depth!=depth or ai.active_backend!="native"):
                raise RuntimeError("Teacher depth/backend mismatch")
            return result
        def record(b,q,is_branch):
            if (b.black_bits|b.red_bits).bit_count() <= 4 or b.outcome(no_capture_plies=q):
                return None
            a=search(b,q)
            if abs(a.score)>=500000:
                return a.move
            side=b.side_to_move
            reverse=replace(b,side_to_move=e.opponent(side))
            if not reverse.outcome(no_capture_plies=q):
                z=search(reverse,q)
                if abs(z.score)<500000:
                    rows.append(([group,b.bits(side),b.bits(reverse.side_to_move),q,(a.score-z.score)/2],is_branch))
            return a.move
        rng=random.Random(f"nnue:{seed}:{group}")
        board,quiet,seen=replay(e,line)
        rows=[]
        offset=rng.randrange(6)
        for j in range(plies):
            if until is not None and perf_counter() >= until:
                break
            key=(board.black_bits,board.red_bits,board.side_to_move)
            if key in seen: break
            seen.add(key)
            m=record(board,quiet,False)
            if m is None: break
            if j%6==offset and (until is None or perf_counter()<until):
                sibling=branch(e,board,m,rng)
                if sibling is not None:
                    record(board.apply(sibling),0 if sibling.is_capture else quiet+1,True)
            board=board.apply(m)
            quiet=0 if m.is_capture else quiet+1
        return group,rows


def run(opts):
    start=perf_counter()
    root=opts.reference.resolve()
    with load_engine(root,"probe") as e:
        source=e.native.library().sa_source_id().decode("ascii")
        lines=openings(e,opts.groups,opts.seed)
    meta=dict(seed=opts.seed,groups=opts.groups,plies=opts.plies,depth=opts.depth,
        teacher="tuned_2026 + neural, enhanced pruning, no book or tablebase, fixed depth",
        model_sha256=sha256((root/"data/value_net.json").read_bytes()).hexdigest(),
        native_source_sha256=source,opening_sha256=checksum(lines),
        label="half difference of scores with alternating side to move",
        columns=["opening_id","own","enemy","quiet","target"])
    cache=opts.output.with_suffix(".checkpoint")
    done={}
    if cache.exists():
        with cache.open(encoding="utf-8") as f:
            if json.loads(next(f))!=meta: raise ValueError("Checkpoint mismatch")
            for l in f:
                n,rows=json.loads(l)
                done[n]=rows
    else:
        cache.parent.mkdir(parents=True,exist_ok=True)
        with cache.open("x",encoding="utf-8") as f:
            print(json.dumps(meta),file=f)
    with ProcessPoolExecutor(max_workers=opts.workers) as pool, cache.open("a",encoding="utf-8") as log:
        futures=[pool.submit(harvest,root,i,line,opts.seed,opts.plies,opts.depth)
                 for i,line in enumerate(lines) if i not in done]
        for fut in as_completed(futures):
            n,rows=fut.result()
            done[n]=rows
            print(json.dumps([n,rows],separators=(",",":")),file=log,flush=True)
            if len(done)<4 or len(done)%10==0:
                print(len(done),len(lines),sum(map(len,done.values())),round(perf_counter()-start,1),flush=True)
    payload=[v for i in range(len(lines)) for v in done[i]]
    unique=list(distinct(payload))
    rows=[r for r,_ in unique]
    meta.update(rows=len(rows),removed=len(payload)-len(rows),branches=sum(x for _,x in unique),
                rows_sha256=checksum(rows))
    write_report(opts.output,json.dumps(dict(metadata=meta,rows=rows),separators=(",",":")))
    print(meta,flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--reference",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--groups",type=int,default=360)
    p.add_argument("--seed",type=int,default=472201)
    p.add_argument("--depth",type=int,default=7)
    p.add_argument("--plies",type=int,default=46)
    p.add_argument("--workers",type=int,default=8)
    args=p.parse_args()
    if args.output.exists() or not 1<=args.workers<=32 or not 1<=args.groups<=4000 or not 1<=args.depth<=12 or not 1<=args.plies<=200:
        p.error("Choose an unused output, 1-32 workers, 1-4000 groups, depth 1-12 and 1-200 plies")
    run(args)
