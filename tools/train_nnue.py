"""Train a dual-perspective integer NNUE from deep search, then self-play.

Only fitting imports NumPy. No external data sources, sockets or GPU required.
The deployed first layer expands 1,020 independent parameters to 5,760 integers.
"""
from __future__ import annotations
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    for name in ("MKL_NUM_THREADS","OPENBLAS_NUM_THREADS","OMP_NUM_THREADS"):
        os.environ[name]="1"

from engine import nnue, neural
from tools.ai_match import write_report
from tools.net_samples import TRANSFORMS, canonical, checksum, replay
from tools.match_openings import generated_openings
from tools.train_value_net import dataset, inference as old_inference, metrics, SCALES

VALUE = 700.
UNIT = 512.
H = nnue.HIDDEN
BATCH = 512
FACTORS = (2.,)*72 + SCALES + (4.,4.,5.,5.,1.)
# Columns 0..15 are symmetric, 16..63 are six sets of eight directional
# filters. A rotation or reflection permutes hidden units within a set.
def tied_indices():
    import numpy as np
    ids, entries = {}, []
    for i in range(90):
        for j in range(H):
            if j < 16:
                if i < 72:
                    orbit = min(mapping[i%36].bit_length()-1 for mapping in TRANSFORMS)
                    key = ("orbit", j, i//36, orbit)
                else:
                    key = ("invariant", j, i)
            else:
                template, sym = divmod(j-16,8)
                mapped = (36*(i//36)+TRANSFORMS[sym][i%36].bit_length()-1) if i<72 else i
                key = ("direction", template, mapped)
            entries.append(ids.setdefault(key,len(ids)))
    return np.array(entries,dtype=int).reshape(90,H)


def pack(coefs, index):
    import numpy as np
    m=coefs[index]
    w=np.rint(m[:89]*UNIT/np.asarray(FACTORS)[:,None]).astype(int)
    v=np.rint(m[89]*VALUE*nnue.DIVISOR/UNIT).astype(int)
    return nnue.validate(dict(format=2,base=neural.BASE.to_dict(),features=list(nnue.FEATURES),
        cap=nnue.CAP,divisor=nnue.DIVISOR,psq=w[:72].tolist(),w=w[72:88].tolist(),
        b=w[88].tolist(),v=v.tolist()))


def initialize(index,seed,initial):
    import numpy as np
    rng=np.random.default_rng(seed)
    par=rng.normal(0,.095,index.max()+1)
    if initial is None:
        old=neural.load_model()
        # Warm-start the first 16 units from the existing 224-parameter model.
        par[index[:72,:16]]=0
        par[index[72:84,:16]]=np.asarray(old["w"])*np.array(SCALES)[:,None]/256
        par[index[84:88,:16]]=0
        par[index[88,:16]]=np.asarray(old["b"])/256
        par[index[89,:16]]=np.asarray(old["v"])*256/(neural.DIVISOR*VALUE)
        par[index[89,16:]]=rng.normal(0,.018,size=6).repeat(8)
    else:
        w=np.asarray(initial["psq"]+initial["w"]+[initial["b"]])
        par[index[:89]]=w*np.array(FACTORS)[:,None]/UNIT
        par[index[89]]=np.array(initial["v"])*UNIT/(nnue.DIVISOR*VALUE)
        if pack(par,index)!=initial:
            raise ValueError("Expected a symmetry-tied checkpoint")
    return par


def encoded(rows):
    import numpy as np
    groups,sets,raw,base,y=dataset(rows)
    bits=np.asarray([r[1:3] for r in rows],dtype=np.int64)
    sq=((bits[:,:,None]>>np.arange(36))&1).reshape(-1,72)
    old=base+old_inference(raw,neural.load_model())
    def pairs(z):
        right=z & ~nnue._RIGHT
        left=z & ~nnue._LEFT
        return ((right & (z >> 1)).bit_count()+(z & (z >> 6)).bit_count(),
                (right & (z >> 7)).bit_count()+(left & (z >> 5)).bit_count())
    def interactions(own, enemy):
        a,b=pairs(own)
        c,d=pairs(enemy)
        x,y=pairs(own|enemy)
        return a-c,b-d,x-a-c,y-b-d
    raw=np.column_stack((raw,np.asarray([interactions(a,b) for _,a,b,_,_ in rows])))
    x=np.column_stack((sq,raw,np.ones(len(rows),dtype=np.int64)))
    other=x.copy()
    other[:,:36]=sq[:,36:]
    other[:,36:72]=sq[:,:36]
    other[:,72:80]*=-1
    other[:,84:86]*=-1
    return dict(groups=groups,sets=sets,raw=raw,x=x,other=other,base=base,y=y,old=old)


def scores(data,model,mask=slice(None)):
    import numpy as np
    # All multiply-adds here are integers small enough to be exactly represented
    # by float64. Verify the scalar integer version independently on export.
    w=np.asarray(model["psq"]+model["w"]+[model["b"]],dtype=np.float64)
    h=np.maximum(data["x"][mask]@w,0)-np.maximum(data["other"][mask]@w,0)
    u=np.trunc((h@model["v"])/nnue.DIVISOR)
    return data["base"][mask]+np.clip(u,-nnue.CAP,nnue.CAP)


def result_logits(data,values,idx):
    # The side to move has a tactical advantage in nonquiet positions.
    # A *training-only* offset accounts for tempo; the deployed network
    # remains exactly antisymmetric. Logits are not a UI win probability.
    raw=data["raw"][idx]
    return values/1350. + .12 + .46*np_min_captures(raw)


def np_min_captures(raw):
    import numpy as np
    return np.minimum(raw[:,10],2)


def log_loss(data,values,idx):
    import numpy as np
    logits=result_logits(data,values,idx)
    return float(np.mean(np.logaddexp(0,logits)-data["y"][idx]*logits))


def evaluation_roots(pairs,seed):
    import engine
    keys=set()
    for line in generated_openings(pairs,8,seed):
        board,_,_=replay(engine,line)
        keys.add(canonical(board.black_bits,board.red_bits))
    if len(keys)!=pairs:
        raise ValueError("Equivalent test roots")
    return keys


def selected_rows(deep,paths,reserved=()):
    """Global D4 and color-swap deduplication across both supervision stages."""
    seen={canonical(a,b) for _,a,b,_,_ in deep}
    seen.update(reserved)
    rows=[]
    games=duplicates=0
    for i,path in enumerate(paths):
        doc=json.loads(path.read_bytes())
        meta=doc["metadata"]
        games+=meta["games"]
        if meta["rows"]!=len(doc["rows"]) or checksum(doc["rows"])!=meta["rows_sha256"]:
            raise ValueError("Self-play count mismatch")
        for gid,a,b,q,y in doc["rows"]:
            if not (0<=gid<1000000 and a>0 and b>0 and not a&b and (a|b)<1<<36
                    and (a|b).bit_count()>4 and 0<=q<80 and y in (0,.5,1)):
                raise ValueError("Bad self-play observation")
            key=canonical(a,b)
            if key in seen:
                duplicates+=1
                continue
            seen.add(key)
            rows.append([gid+1000000*i,a,b,q,y])
    return rows,dict(games=games,rows=len(rows),duplicates=duplicates,rounds=len(paths))


def optimize(deep,games,index,start,seed,epochs,consider):
    import numpy as np
    rng=np.random.default_rng(seed)
    par=initialize(index,seed,start)
    inv=index.ravel()
    m=np.zeros_like(par)
    s=np.zeros_like(par)
    n=0
    def batches(data):
        ids=data["sets"]["train"]
        return (data["x"][ids]/FACTORS,data["other"][ids]/FACTORS,
                data["base"][ids],data["y"][ids],data["raw"][ids])
    supervised=batches(deep)
    actual=batches(games) if games is not None else None
    def gradient(d,ids,w,v,wdl):
        x,r,base,y,raw=d
        x,r=x[ids],r[ids]
        left,right=x@w,r@w
        h=np.maximum(left,0)-np.maximum(right,0)
        delta=h@v
        if wdl:
            logits=(base[ids]+VALUE*delta)/1350.+.12+.46*np_min_captures(raw[ids])
            g=(1./(1.+np.exp(-np.clip(logits,-36,36)))-y[ids])*VALUE/1350.
            g*=np.where(raw[ids,10]==0,1.45,.75)
        else:
            g=np.clip(delta-(y[ids]-base[ids])/VALUE,-450./VALUE,450./VALUE)
            g*=np.where(raw[ids,10]==0,1.45,.85)
        g/=len(ids)
        dh=g[:,None]*v
        dw=x.T@(dh*(left>0))-r.T@(dh*(right>0))
        return np.vstack((dw,h.T@g))
    for epoch in range(1,epochs+1):
        order=rng.permutation(len((actual if actual is not None else supervised)[0]))
        rate=(.0011 if actual is not None else .005)*(.18+.82*(1-epoch/epochs))
        for j in range(0,len(order),BATCH):
            n+=1
            batch=order[j:j+BATCH]
            w=par[index[:89]]
            v=par[index[89]]
            if actual is not None:
                ids=rng.integers(0,len(supervised[0]),size=len(batch))
                grad=gradient(supervised,ids,w,v,False)+.9*gradient(actual,batch,w,v,True)
            else:
                grad=gradient(supervised,batch,w,v,False)
            g=np.bincount(inv,weights=grad.ravel())+.00012*par
            m=.9*m+.1*g
            s=.999*s+.001*g*g
            par-=rate*(m/(1-.9**n))/(np.sqrt(s/(1-.999**n))+1.e-8)
        if epoch==1 or epoch==epochs or epoch%(2 if actual is not None else 4)==0:
            consider(epoch,pack(par,index))


def fit(opts):
    import numpy as np
    doc=json.loads(opts.deep.read_bytes())
    if checksum(doc["rows"])!=doc["metadata"]["rows_sha256"]:
        raise ValueError("Changed teacher labels")
    if doc["metadata"]["model_sha256"]!=sha256(neural.MODEL_PATH.read_bytes()).hexdigest():
        raise ValueError("Wrong baseline network")
    paths=opts.selfplay
    initial=nnue.validate(json.loads(opts.initial.read_bytes())) if opts.initial else None
    if bool(initial)!=bool(paths):
        raise ValueError("Self-play tuning needs a pretrained checkpoint")
    if paths and json.loads(paths[-1].read_bytes())["metadata"]["model_sha256"]!=sha256(opts.initial.read_bytes()).hexdigest():
        raise ValueError("Wrong self-play model")
    reserved=evaluation_roots(opts.match_pairs,opts.match_seed)
    training=[row for row in doc["rows"] if canonical(row[1],row[2]) not in reserved]
    samples,info=selected_rows(training,paths,reserved)
    print("Feature extraction",len(training),info,flush=True)
    deep=encoded(training)
    actual=encoded(samples) if paths else None
    index=tied_indices()
    valid=deep["sets"]["validation"]
    loss0=metrics((deep["old"]-deep["y"])[valid])["huber"]
    if actual is not None:
        av=actual["sets"]["validation"]
        ce0=log_loss(actual,actual["old"][av],av)
    trials=[]
    best=None
    epochs=opts.epochs or (12 if actual is not None else 80)
    seeds=(1279+len(paths),) if paths else (2381,9649,12781)
    for seed in seeds:
        def consider(epoch,net):
            nonlocal best
            m=metrics(scores(deep,net,valid)-deep["y"][valid])
            loss=m["huber"]/loss0
            if actual is not None:
                ce=log_loss(actual,scores(actual,net,av),av)
                m["selfplay_log_loss"]=ce
                loss=.35*loss+.65*ce/ce0
            trial=dict(seed=seed,epoch=epoch,objective=loss,**m)
            trials.append(trial)
            if best is None or loss<best[0]["objective"]:
                best=trial,net
        optimize(deep,actual,index,initial,seed,epochs,consider)
        print("Completed seed",seed,"best validation",best[0],flush=True)
    choice,net=best
    new=scores(deep,net)
    summary={}
    for key,mask in deep["sets"].items():
        before=metrics((deep["old"]-deep["y"])[mask])
        after=metrics((new-deep["y"])[mask])
        summary[key]=dict(rows=int(mask.sum()),groups=len(np.unique(deep["groups"][mask])),
                          before=before,after=after,mae_drop=1-after["mae"]/before["mae"])
        if actual is not None:
            idx=actual["sets"][key]
            info[key]=dict(rows=int(idx.sum()),groups=len(np.unique(actual["groups"][idx])),
                before_log_loss=log_loss(actual,actual["old"][idx],idx),
                after_log_loss=log_loss(actual,scores(actual,net,idx),idx))
    for k in range(0,len(new),max(1,len(new)//256)):
        _,a,b,_,_=training[k]
        if nnue.residual(a,b,deep["raw"][k].tolist(),net)!=new[k]-deep["base"][k]:
            raise AssertionError("Integer inference mismatch")
    payload=json.dumps(net,indent=2)+"\n"
    report=dict(parameters=index.size,independent_parameters=int(index.max()+1),
        summary=summary,selected=choice,selfplay=info,candidates=trials,
        model_sha256=sha256(payload.encode()).hexdigest(),teacher=doc["metadata"],
        reserved=dict(seed=opts.match_seed,roots=len(reserved),plies=8,
                      excluded_teacher_rows=len(doc["rows"])-len(training)),
        selfplay_sources=[sha256(path.read_bytes()).hexdigest() for path in paths],
        seeds=seeds,epochs=epochs,optimizer="Adam",
        split="group mod 10: 0..7 train, 8 validation, 9 held out",
        selection="quantized validation Huber, then 35% relative Huber and 65% relative WDL cross-entropy",
        baseline_sha256=sha256(neural.MODEL_PATH.read_bytes()).hexdigest())
    write_report(opts.model,payload)
    write_report(opts.report,json.dumps(report,indent=2)+"\n")
    print("Held-out metrics",summary["test"],flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--deep",type=Path,required=True)
    p.add_argument("--initial",type=Path)
    p.add_argument("--selfplay",action="append",default=[],type=Path)
    p.add_argument("--epochs",type=int)
    p.add_argument("--match-pairs",type=int,default=256)
    p.add_argument("--match-seed",type=int,default=914873)
    p.add_argument("--model",type=Path,required=True)
    p.add_argument("--report",type=Path,required=True)
    args=p.parse_args()
    if args.model.exists() or args.report.exists() or args.model.resolve()==args.report.resolve() or (args.epochs is not None and args.epochs<1):
        p.error("Use two distinct fresh output paths and positive epochs")
    fit(args)
