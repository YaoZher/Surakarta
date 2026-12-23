"""Commit one complete game at a time. A failed game is replayed from its opening."""
from __future__ import annotations

from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path
import sqlite3


def _encode(data) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)


@contextmanager
def checkpoint(path: Path | None, plan: dict):
    if path is None:
        yield None
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        with db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not tables:
                db.execute("CREATE TABLE plan (config TEXT NOT NULL)")
                db.execute("INSERT INTO plan VALUES (?)", (_encode(plan),))
                db.execute("CREATE TABLE games (id INTEGER PRIMARY KEY, data TEXT NOT NULL, digest TEXT NOT NULL)")
            elif tables != {"plan", "games"} or db.execute("SELECT config FROM plan").fetchall() != [
                    (_encode(plan),)]:
                raise ValueError("checkpoint does not match this match plan or engine build")
        yield db


def saved_games(db, total: int):
    if db is None:
        return
    for index, (number, data, digest) in enumerate(db.execute("SELECT id, data, digest FROM games ORDER BY id")):
        if index >= total or index != number:
            raise ValueError("unexpected or missing game in checkpoint")
        if not isinstance(data, str) or sha256(data.encode()).hexdigest() != digest:
            raise ValueError(f"checkpoint game {index + 1} failed its checksum")
        yield json.loads(data)


def save_game(db, index: int, game: dict):
    if db is None:
        return
    data = _encode(game)
    # No replacement. Another process must never overwrite a completed game.
    with db:
        db.execute("INSERT INTO games VALUES (?, ?, ?)", (index, data, sha256(data.encode()).hexdigest()))
