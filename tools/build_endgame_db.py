"""Rebuild or verify the exact small endgame database using only Python.

Run python -B tools/build_endgame_db.py --verify to compare every record.
Add --audit to cross-check the bundled table and public lookup against the
separate win/draw/loss solver and every legal continuation in each class.
"""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
from pathlib import Path
import sys
import zlib

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import endgame_db as db
from tools.endgame_audit import board, child_key, images, placements


def solve(size, smaller):
    """Retrograde attraction to a win/loss, resetting distance on captures."""
    counts = placements(size)
    keys = list(counts)
    indices = {k: i for i, k in enumerate(keys)}
    quiet, captures, values = [], [], []
    for key in keys:
        position = board(key)
        moves = position.legal_moves()
        edges = []
        best_capture = -1
        for move in moves:
            child = child_key(position, move)
            if move.is_capture:
                reply = smaller[child] if child[0] else -1
                best_capture = max(best_capture, (reply < 0) - (reply > 0))
            else:
                edges.append(indices[child])
        quiet.append(edges)
        captures.append(best_capture)
        values.append(0 if moves else -1)
    # A position is resolved in round d iff a decisive capture or terminal
    # node can be forced within d plies, but not within d-1. Unresolved is draw.
    for distance in range(1, 81):
        changes = {}
        for i, value in enumerate(values):
            if value:
                continue
            edges = quiet[i]
            if captures[i] > 0 or any(values[j] < 0 for j in edges):
                changes[i] = distance + 1
            elif captures[i] < 0 and all(values[j] > 0 for j in edges):
                changes[i] = -distance - 1
        if not changes:
            break
        for i, code in changes.items():
            values[i] = code
    else:
        raise RuntimeError("Retrograde search did not converge")
    outcomes = Counter()
    for k, v in zip(keys, values):
        outcomes["win" if v > 0 else "loss" if v < 0 else "draw"] += counts[k]
    print(f"{size} pieces: {len(keys)} classes, {sum(counts.values())} placements,"
          f" max distance {max(map(abs, values)) - 1}, {dict(outcomes)}", flush=True)
    return dict(zip(keys, values))


def build():
    raw = bytearray([127]) * db.SIZE
    current = {}
    for size in range(2, 5):
        current = solve(size, current)
        for (own, other), code in current.items():
            if abs(code) > db.MAX_DISTANCE + 1:
                raise ValueError("Distance exceeds the supported maximum")
            for a, b in set(zip(images(own), images(other))):
                offset = db.index(a, b)
                if raw[offset] != 127:
                    raise ValueError("Duplicate database index")
                raw[offset] = code & 255
    if 127 in raw:
        raise ValueError("Incomplete database")
    return bytes(raw)


def audit_lookup():
    """Check outcomes and the distance recurrence independently of solve()."""
    from engine.search import SearchLimits
    from tools.endgame_audit import solve as outcomes

    data = db._load()
    if data is None:
        raise ValueError("Cannot load the bundled database")
    limits = SearchLimits()
    smaller = {}
    for size in range(2, 5):
        table, _ = outcomes(size, smaller)
        playable = 0
        for key, expected in table.items():
            position = board(key)
            code = db._entry(data, position)
            if (code > 0) - (code < 0) != expected:
                raise ValueError(f"Wrong outcome at {key}")
            hit = db.lookup(position, limits)
            children = {}
            for move in position.legal_moves():
                child = position.apply(move)
                if not child.bits(child.side_to_move):
                    children[move] = (1, 1)
                else:
                    reply = db._entry(data, child)
                    children[move] = ((reply < 0) - (reply > 0), 1 if move.is_capture else abs(reply))
            if not children:
                if code != -1 or hit is not None:
                    raise ValueError(f"Wrong terminal record at {key}")
                continue
            playable += 1
            if hit is None or hit[1] != expected * db.SCORE or hit[0] not in children:
                raise ValueError(f"Invalid lookup at {key}")
            if max(result for result, _ in children.values()) != expected or children[hit[0]][0] != expected:
                raise ValueError(f"Outcome-changing move at {key}")
            if expected:
                best = (min if expected > 0 else max)(
                    dist for result, dist in children.values() if result == expected)
                if abs(code) - 1 != best or children[hit[0]][1] != best:
                    raise ValueError(f"Wrong distance to capture or terminal at {key}")
        print(f"Checked {len(table)} outcomes and {playable} playable classes")
        smaller = table


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=db.DATA)
    parser.add_argument("--verify", action="store_true", help="recompute and compare without writing")
    parser.add_argument("--audit", action="store_true", help="also check all bundled lookup decisions")
    args = parser.parse_args()
    if args.audit and (not args.verify or args.output.resolve() != db.DATA.resolve()):
        parser.error("--audit requires --verify on the bundled file")
    raw = build()
    digest = sha256(raw).hexdigest()
    print("raw sha256", digest)
    if args.verify:
        if bytes(db.decode(args.output.read_bytes())) != raw:
            parser.error("database differs from the computed records")
        print("All records match")
        if args.audit:
            audit_lookup()
    else:
        blob = zlib.compress(raw, 9)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(blob)
        print(args.output, len(blob), "bytes")


if __name__ == "__main__":
    main()
