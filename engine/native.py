"""Optional local C++17 search library. No compiler or third-party bindings at runtime."""
from __future__ import annotations

import ctypes as c
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import sys
import time
import weakref

from .board import Color
from .evaluate import _position_rows
from .move import Move
from .zobrist import _PIECE_KEYS, _SIDE_KEY


class NativeError(RuntimeError):
    """Unavailable or incompatible engine, or a rejected search request."""


_I, _U, _D, _P = c.c_int, c.c_uint64, c.c_double, c.c_void_p
_Ints, _Hashes = c.POINTER(_I), c.POINTER(_U)
_Stop = c.CFUNCTYPE(_I)
_Values = _I * (36 * 36 * 2)
_Keys = _U * 73
_KEYS = _Keys(*(key for side in (Color.BLACK, Color.RED)
                for row in _PIECE_KEYS[side] for key in row), _SIDE_KEY)


class _ResidualNet(c.Structure):
    _fields_ = [("w", (_I * 16) * 12), ("b", _I * 16), ("v", _I * 16)]


class _Nnue(c.Structure):
    _fields_ = [("psq", (_I * 64) * 72), ("w", (_I * 64) * 16),
                ("b", _I * 64), ("v", _I * 64)]


def _nnue(weights):
    from .nnue import BASE, load_model

    if weights != BASE:
        raise NativeError("NNUE requires tuned_2026")
    model = load_model()
    return _Nnue(tuple(map(tuple, model["psq"])), tuple(map(tuple, model["w"])),
                 tuple(model["b"]), tuple(model["v"]))


def _residual_net(weights):
    from .neural import BASE, load_model

    if weights != BASE:
        raise NativeError("The residual model requires tuned_2026")
    model = load_model()
    w, b, v = model["w"], model["b"], model["v"]
    return _ResidualNet(tuple(tuple(row) for row in w), tuple(b), tuple(v))


class _Config(c.Structure):
    _fields_ = [
        ("coefficients", _I * 11), ("squares", _I * 36), ("quiet_limit", _I),
        ("max_qdepth", _I), ("capacity", _I), ("use_lmr", _I), ("scale", _D), ("keys", _Keys),
        ("net", _ResidualNet),
        ("nnue", _Nnue),
    ]


class _Stats(c.Structure):
    _fields_ = [(name, c.c_longlong) for name in (
        "nodes", "tt_probes", "tt_hits", "cutoffs", "qnodes", "tt_stores",
        "tt_replacements", "tt_rejected", "pvs_searches", "killer_hits",
        "threat_extensions", "lmr_skips", "lmr_researches",
    )]


def _configure(ai, limits):
    w = ai.eval_weights
    # Compute integer means here, preserving Python floor division.
    coeff = (
        w.piece_value, w.mobility, (w.capture_opportunity + w.enemy_capture_threat) // 2,
        (w.capture_attack_boost + w.enemy_capture_attack_boost) // 2,
        (w.target_diversity + w.enemy_target_threat) // 2
        + (w.own_piece_under_threat + w.enemy_piece_under_threat) // 2,
        w.target_attack_boost, w.endgame_material, w.endgame_capture_delta,
        w.long_no_capture_mobility, w.long_no_capture_target, w.safe_target,
    )
    rows = _position_rows(w.paper_position_blend, w.inner_ring_control,
                          w.outer_ring_control, w.center_control)
    squares = tuple(row[1 << col] for row in rows for col in range(6))
    if any(not isinstance(x, int) or abs(x) > 10000 for x in coeff + squares):
        raise NativeError("Custom weights require Python")
    flags = int(bool(ai.use_lmr)) | (int(bool(getattr(ai, "master", False))) << 1)
    neural = bool(getattr(ai, "neural", False))
    nnue = bool(getattr(ai, "nnue", False))
    if neural and nnue:
        raise NativeError("Choose either neural or NNUE, not both")
    flags |= (int(neural) << 2) | (int(nnue) << 3)
    config = _Config(coeff, squares, limits.no_capture_limit, ai.max_quiescence_depth,
                     ai.table_limit, flags, ai.reply_capture_penalty_scale, _KEYS)
    if nnue:
        config.nnue = _nnue(w)
    elif neural:
        config.net = _residual_net(w)
    return config


def source_id(folder: Path) -> bytes:
    """Identify the translation unit and headers across Git checkouts."""
    digest = sha256()
    for path in sorted([folder / "engine.cpp", *folder.glob("*.hpp")]):
        digest.update(path.name.encode("utf-8") + b"\0")
        digest.update(path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest().encode("ascii")


def _open(path):
    try:
        lib = c.CDLL(str(path))

        def bind(name, result, *args):
            func = getattr(lib, "sa_" + name)
            func.argtypes, func.restype = args, result
            return func

        version = bind("version", _I, _I, _I)
        if version(c.sizeof(_Config), c.sizeof(_Stats)) != 5:
            raise NativeError("Incompatible native engine ABI")
        if bind("source_id", c.c_char_p)() != source_id(path.parents[1] / "native"):
            raise NativeError("Native sources have changed. Rebuild with tools/build_native.py")
        config = c.POINTER(_Config)
        bind("create", _P, config, _Hashes, _I)
        bind("destroy", None, _P)
        bind("begin", _I, _P, _Ints, _Ints, _Ints, _I, _D)
        bind("root", _I, _P, _U, _U, _I, _I, _I, _I, _I, _D, _Stop, _Ints)
        bind("root_progress", _I, _P, _Ints, _I)
        bind("finish", None, _P, c.POINTER(_Stats), _Ints, _Ints)
        bind("probe", _I, config, _U, _U, _I, _I, _Ints, _I, _Ints, _Hashes)
        return lib
    except (OSError, AttributeError) as exc:
        raise NativeError(str(exc)) from exc


_SUFFIX = {"win32": ".dll", "darwin": ".dylib"}.get(sys.platform, ".so")
LIBRARY = Path(__file__).resolve().with_name("_surakarta_native" + _SUFFIX)


@lru_cache(maxsize=1)
def library():
    return _open(LIBRARY)


def _encode(move):
    a, b = move.start
    x, y = move.end
    if not all(0 <= n < 6 for n in (a, b, x, y)):
        raise NativeError("Invalid move coordinates")
    return ((6 * a + b) * 36 + 6 * x + y) * 2 + int(move.is_capture)


def _decode(index):
    if not 0 <= index < 2592:
        raise NativeError("Invalid native move")
    return Move(divmod(index // 72, 6), divmod(index // 2 % 36, 6), bool(index & 1))


def probe(board, ai, limits):
    """Return legal moves, static evaluation and repetition key for parity tests."""
    cfg = _configure(ai, limits)
    ids, score, key = (_I * 432)(), _I(), _U()
    n = library().sa_probe(cfg, board.black_bits, board.red_bits, board.side_to_move,
                           limits.no_capture_plies, ids, len(ids), c.byref(score), c.byref(key))
    if n < 0:
        raise NativeError("Native probe failed")
    return [_decode(i) for i in ids[:n]], score.value, key.value


class Session:
    """One native table per player. Recreate it when the search context changes."""

    def __init__(self, ai, limits):
        self.lib = library()
        self.capacity = ai.table_limit
        self.master = bool(getattr(ai, "master", False))
        self.neural = bool(getattr(ai, "neural", False))
        self.nnue = bool(getattr(ai, "nnue", False))
        cfg = _configure(ai, limits)
        prior = (_U * len(limits.full_history))(*limits.full_history)
        self.ptr = self.lib.sa_create(cfg, prior, len(prior))
        if not self.ptr:
            raise NativeError("Native initialization failed")
        # The interpreter can exit while a daemon worker is inside CDLL.
        # Free on normal collection, never from an exit hook on a live call.
        weakref.finalize(self, self.lib.sa_destroy, self.ptr).atexit = False

    def begin(self, ai, limits, moves):
        history, opening = _Values(), _Values()
        for move, value in ai.history.items():
            if not 0 < value < 2**31:
                raise NativeError("Custom history requires Python")
            history[_encode(move)] = value
        for move, bonus in ai._root_opening_bonuses.items():
            opening[_encode(move)] = bonus
        recent = (_I * len(limits.recent_moves))(*map(_encode, limits.recent_moves))
        if self.lib.sa_begin(self.ptr, history, opening, recent, len(recent),
                             ai.reply_capture_penalty_scale):
            raise NativeError("Native ordering initialization failed")
        self.legal = moves

    def root(self, board, depth, deadline, limits, alpha, beta, cancelled):
        # CDLL releases the GIL. C++ samples the event on this same thread.
        from .search import SearchTimeout
        result = (_I * 2)()
        errors = []

        def check_cancelled():
            try:
                return int(bool(cancelled()))
            except BaseException as error:
                # Exceptions cannot cross a ctypes callback boundary.
                errors.append(error)
                return 1

        stop = _Stop(check_cancelled) if cancelled is not None else _Stop()
        status = self.lib.sa_root(
            self.ptr, board.black_bits, board.red_bits, board.side_to_move,
            depth, alpha, beta, limits.no_capture_plies,
            max(0.0, deadline - time.perf_counter()), stop, result,
        )
        if errors:
            raise errors[0]
        if status == 1:
            raise SearchTimeout
        if status != 0:
            raise NativeError("Native search failed")
        move = _decode(result[1])
        if move not in self.legal:
            raise NativeError("Native engine returned an illegal move")
        return result[0], move

    def improvement(self, previous, margin):
        """Require the prior PV and its challenger to have both been searched."""
        data = (_I * 4)()
        if self.lib.sa_root_progress(self.ptr, data, len(data)) != len(data):
            raise NativeError("Invalid root telemetry")
        first, upper, candidate, value = data
        if (first != _encode(previous) or candidate < 0 or first == candidate
                or value - upper < margin):
            return None
        move = _decode(candidate)
        if move not in self.legal:
            raise NativeError("Invalid root challenger")
        return move, value, value - upper

    def finish(self, ai):
        stats, history, killers = _Stats(), _Values(), (_I * 128)()
        self.lib.sa_finish(self.ptr, stats, history, killers)
        for name, _ in stats._fields_:
            setattr(ai.stats, name, getattr(stats, name))
        ai.history = {_decode(i): value for i, value in enumerate(history) if value}
        ai.killers = {i // 2: tuple(_decode(m) for m in killers[i:i+2] if m >= 0)
                      for i in range(0, len(killers), 2) if killers[i] >= 0}


def prepare(ai, limits, moves, max_depth):
    if (ai.opening_book is not None or ai.defensive_extension_limit
            or max_depth > 24 or not 0 <= ai.max_quiescence_depth <= 32
            or not 0 <= ai.table_limit <= 2**31 - 1
            or not 0 <= limits.no_capture_plies <= 1_000_000
            or not 0 <= limits.no_capture_limit <= 1_000_000
            or not 0 <= ai.reply_capture_penalty_scale <= 2):
        raise NativeError("Unsupported native search settings")
    session = ai._native
    if (session is None or session.capacity != ai.table_limit
            or session.master != bool(getattr(ai, "master", False))
            or session.nnue != bool(getattr(ai, "nnue", False))
            or session.neural != bool(getattr(ai, "neural", False))):
        session = Session(ai, limits)
    session.begin(ai, limits, moves)
    return session
