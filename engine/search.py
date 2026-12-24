from __future__ import annotations

import os
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING
from dataclasses import dataclass, field
from functools import lru_cache
from heapq import heapify, heappop, heappush
from itertools import islice

from .board import BOARD_MASK, SQUARE_BITS, BoardState, Color, opponent
from .rules import has_quiet_move
from .eval_config import DEFAULT_EVAL_WEIGHTS, EvalWeights
from .evaluate import WIN_SCORE, evaluate, terminal_score
from .move import Move
from .native import NativeError, Session, prepare
from .opening_book import OpeningBook
from .paper_strategy import opening_order_bonuses
from .zobrist import hash_board

if TYPE_CHECKING:
    from .nnue import Accumulators

EXACT = 0
LOWER_BOUND = 1
UPPER_BOUND = 2
MOVE_ONLY = 3
INF = 10_000_000


def _winning_root(board, legal):
    """Skip building child boards if the opponent can still slide a piece."""
    enemy = board.bits(opponent(board.side_to_move))
    empty = BOARD_MASK ^ (board.black_bits | board.red_bits)
    for index, move in enumerate(legal, 1):
        sr, sc = move.start
        er, ec = move.end
        target = SQUARE_BITS[er][ec]
        after = enemy & ~target
        if not after:
            return index, move
        free = (empty | SQUARE_BITS[sr][sc]) & ~target
        if not has_quiet_move(after, free) and not board.apply(move).legal_captures():
            return index, move
    return 0, None

# ── Module‑1: capture‑ordering table (ref: SIA evaluation, Winands 2015/2016) ──
# Pieces on central squares are more valuable capture targets.
POSITION_CAPTURE_BONUS = [
    [0, 0, 0, 0, 0, 0],
    [0, 1, 2, 2, 1, 0],
    [0, 2, 3, 3, 2, 0],
    [0, 2, 3, 3, 2, 0],
    [0, 1, 2, 2, 1, 0],
    [0, 0, 0, 0, 0, 0],
]
POSITION_CAPTURE_SCALE = 50

# Repetition preferences affect ordering only, never the minimax score.
RECENT_MOVE_PENALTY = 1_500
BACKTRACK_PENALTY = 3_500

# ── Module‑4: time‑management constants ──
OPENING_PIECE_THRESHOLD = 20
MIDDLEGAME_PIECE_THRESHOLD = 10
OPENING_TIME_FACTOR = 0.6
ENDGAME_TIME_FACTOR = 0.8
MIDDLEGAME_TIME_FACTOR = 1.0
ENDGAME_DEPTH_THRESHOLD = 6
LATE_ENDGAME_DEPTH_THRESHOLD = 4
ENDGAME_DEPTH_BONUS = 2
LATE_ENDGAME_DEPTH_BONUS = 4
ASPIRATION_BASE = 350
ASPIRATION_DEPTH_FACTOR = 50
ASPIRATION_MIN = 200

# ── Move‑ordering weights ──
TT_MOVE_BONUS = 1_000_000
CAPTURE_BONUS = 80_000
KILLER_BONUS = 70_000
WIN_CAPTURE_BONUS = WIN_SCORE
CENTER_SCALE = 18
IMMEDIATE_RECAPTURE_PENALTY = 1_500
THREATENED_PER_TARGET_PENALTY = 200
GENERAL_REPLY_CAPTURE_PENALTY = 120
DEFENSIVE_EXTENSION_LIMIT = 8
HISTORY_DECAY = 0.85
HISTORY_MIN_ABS = 10
LMR_FULL_MOVES = 3
LMR_MARGIN = 100


@dataclass(frozen=True, slots=True)
class SearchLimits:
    max_depth: int = 4
    time_ms: int = 1_000
    # Kept for older callers. Only full_history counts toward a draw.
    recent_hashes: tuple[int, ...] = ()
    recent_moves: tuple[Move, ...] = ()
    no_capture_plies: int = 0
    no_capture_limit: int = 80
    # GHI fix: complete game position hashes for 3‑fold detection
    # (ref: Kishimoto & Müller 2004)
    full_history: tuple[int, ...] = ()
    move_count: int = 0
    endgame_bonus: bool = True

    def effective_time_ms(self, board: BoardState) -> float:
        """Phase-adjusted search budget, shared with the device test preview."""
        if self.time_ms < 800:
            return float(self.time_ms)
        pieces = board.count(Color.BLACK) + board.count(Color.RED)
        if pieces > OPENING_PIECE_THRESHOLD:
            factor = OPENING_TIME_FACTOR
        elif pieces > MIDDLEGAME_PIECE_THRESHOLD:
            factor = MIDDLEGAME_TIME_FACTOR
        else:
            factor = ENDGAME_TIME_FACTOR
        return self.time_ms * factor

    def target_depth(self, board: BoardState) -> int:
        """Iterative deepening target before any time or forced-win cutoff."""
        depth = max(1, self.max_depth)
        if not self.endgame_bonus:
            return depth
        pieces = board.count(Color.BLACK) + board.count(Color.RED)
        if pieces <= LATE_ENDGAME_DEPTH_THRESHOLD:
            return depth + LATE_ENDGAME_DEPTH_BONUS
        if pieces <= ENDGAME_DEPTH_THRESHOLD:
            return depth + ENDGAME_DEPTH_BONUS
        return depth


@dataclass(slots=True)
class SearchStats:
    nodes: int = 0
    tt_probes: int = 0
    tt_hits: int = 0
    cutoffs: int = 0
    qnodes: int = 0
    completed_depth: int = 0
    # A verified alternative from an interrupted iteration is not a full ply.
    replaced_move: Move | None = None
    root_gain: int = 0
    tt_stores: int = 0
    tt_replacements: int = 0
    tt_rejected: int = 0
    aspiration_windows: int = 0
    aspiration_researches: int = 0
    pvs_searches: int = 0
    killer_hits: int = 0
    threat_extensions: int = 0
    lmr_skips: int = 0
    lmr_researches: int = 0
    # Only the optional outer iterative-deepening controller writes these.
    dynamic_target: int = 0
    extension_reason: str = ""
    dynamic_stop: str = ""
    base_move: Move | None = None
    # Database answers are legal root decisions, not completed iterations.
    source: str = "search"

    @property
    def lmr_reductions(self) -> int:
        return self.lmr_skips + self.lmr_researches


@dataclass(frozen=True, slots=True)
class SearchResult:
    move: Move | None
    score: int
    depth: int
    nodes: int
    elapsed_ms: float
    timed_out: bool
    tt_probes: int = 0
    tt_hits: int = 0
    cutoffs: int = 0
    aspiration_windows: int = 0
    aspiration_researches: int = 0
    pvs_searches: int = 0


@dataclass(frozen=True, slots=True)
class TTEntry:
    depth: int
    score: int
    flag: int
    best_move: Move | None


# Position, side, distance from root, quiet plies, relevant ancestors.
TTKey = tuple[int, int, Color, int, int, tuple[int, ...]]


class SearchTimeout(Exception):
    pass


def _extension_decision(*, change: bool, swing: int, tactical: bool, first: bool,
                        elapsed: float, previous: float, remaining: float) -> str:
    """Decide on *one* more full iteration. Times are seconds, including re-search.

    Avoid spending the last fraction of the clock on an unlikely-to-finish
    iteration. The existing deadline, not this forecast, still stops search.
    """
    if not (change or swing >= 180 or tactical):
        return "stable"
    growth = min(7.0, max(2.0, elapsed / max(previous, .0001)))
    predicted = max(.001, elapsed) * (.5 * growth + 2)
    reason = "move" if change else "score" if swing >= 180 else "tactical"
    fraction = (.88 if first else .74) if reason != "tactical" else (.52 if first else .30)
    if predicted > (remaining - .004) * fraction:
        return "budget"
    return reason


def _configured_defensive_extension_limit() -> int:
    """Read the experimental defensive-extension cap without changing code."""
    try:
        requested = int(os.getenv("SURAKARTA_DEFENSIVE_EXTENSION_LIMIT", "0"))
    except ValueError:
        requested = 0
    return min(max(requested, 0), DEFENSIVE_EXTENSION_LIMIT)


def _configured_reply_capture_penalty_scale() -> float:
    """c022: configurable scale for reply-capture penalties in move ordering.

    Set SURAKARTA_REPLY_CAPTURE_PENALTY_SCALE to a float in [0.0, 2.0].
    Default 1.0 = c016 baseline.
    """
    try:
        requested = float(os.getenv("SURAKARTA_REPLY_CAPTURE_PENALTY_SCALE", "1.0"))
    except ValueError:
        requested = 1.0
    return min(max(requested, 0.0), 2.0)


@dataclass
class Searcher:
    table: dict[TTKey, TTEntry] = field(default_factory=dict)
    history: dict[Move, int] = field(default_factory=dict)
    stats: SearchStats = field(default_factory=SearchStats)
    killers: dict[int, tuple[Move, ...]] = field(default_factory=dict)
    max_quiescence_depth: int = 8
    table_limit: int = 300_000
    aspiration_delta: int = 350  # kept for compat; runtime value is adaptive now
    eval_weights: EvalWeights = DEFAULT_EVAL_WEIGHTS
    opening_book: OpeningBook | None = None
    # The tactic is symmetric but not yet proven to improve formal 15+0
    # strength, so the competition default is off.  Set the environment
    # variable to 4 or 8 for a reproducible experiment.
    defensive_extension_limit: int = field(
        default_factory=_configured_defensive_extension_limit
    )
    # c022: configurable scale for reply-capture penalties.
    # Default 1.0 = c016 baseline.
    reply_capture_penalty_scale: float = field(
        default_factory=_configured_reply_capture_penalty_scale
    )
    # Optional root sorting only; default off until independent validation.
    paper_opening_ordering: bool = field(default_factory=lambda:
        os.getenv("SURAKARTA_PAPER_OPENING_ORDERING", "0") == "1")
    cancelled: Callable[[], bool] | None = None
    use_lmr: bool = False
    backend: str = "python"
    dynamic_depth: bool = False
    master: bool = False
    use_book: bool = False
    use_endgames: bool = False
    neural: bool = False
    nnue: bool = False
    active_backend: str = field(default="python", init=False)
    _busy: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False, compare=False)
    _native: Session | None = field(default=None, init=False, repr=False, compare=False)
    _tt_context: tuple | None = field(default=None, init=False, repr=False)
    _tt_order: deque[TTKey] = field(default_factory=deque, init=False, repr=False, compare=False)
    _prior_counts: dict[int, int] = field(default_factory=dict, init=False, repr=False)
    _prior_repeated: bool = field(default=False, init=False, repr=False)
    _root_opening_bonuses: dict[Move, int] = field(default_factory=dict, init=False, repr=False)
    # Keep leaf scores local to each player/probe. Only static evaluation is
    # path-independent; repetition, terminal and forced-escape checks stay outside.
    _static_eval: Callable[..., int] = field(
        default_factory=lambda: lru_cache(maxsize=8192)(evaluate),
        init=False, repr=False, compare=False,
    )
    _neural_eval: Callable[..., int] | None = field(default=None, init=False, repr=False, compare=False)
    _accumulators: Accumulators | None = field(default=None, init=False, repr=False, compare=False)

    def search(self, board: BoardState, limits: SearchLimits | None = None) -> SearchResult:
        # CDLL releases the GIL. Two calls must never mutate the same
        # transposition table, history and killer slots concurrently.
        if not self._busy.acquire(blocking=False):
            raise RuntimeError("Use a separate Searcher for each concurrent search")
        try:
            return self._search(board, limits)
        finally:
            self._busy.release()

    def _search(self, board: BoardState, limits: SearchLimits | None) -> SearchResult:
        limits = limits or SearchLimits()
        if self.backend not in ("python", "auto", "native"):
            raise ValueError(f"Unknown search backend: {self.backend}")
        self._accumulators = None
        if self.nnue:
            if self.neural:
                raise ValueError("Choose either neural or NNUE, not both")
            from .nnue import BASE, load_model
            if self.eval_weights != BASE:
                raise ValueError("NNUE requires tuned_2026")
            load_model()
        elif self.neural:
            from .neural import BASE, load_model
            if self.eval_weights != BASE:
                raise ValueError("The residual model requires tuned_2026")
            load_model()
        self.active_backend = "python"
        self.stats = SearchStats()
        start_time = time.perf_counter()
        # Entries from another game history or ruleset cannot supply scores.
        # Keep the table across iterations and restarts of the same search.
        context = (
            limits.full_history,
            limits.no_capture_limit,
            self.eval_weights,
            self.max_quiescence_depth,
            self.defensive_extension_limit,
            self.reply_capture_penalty_scale,
            self.use_lmr,
            self.master,
            self.neural,
            self.nnue,
            self.backend,
            self.opening_book is not None,
        )
        if context != self._tt_context or len(self.table) > self.table_limit:
            self.table.clear()
            self._native = None
            self._tt_order.clear()
            self._tt_context = context
            self._prior_counts = Counter(limits.full_history)
            self._prior_repeated = len(self._prior_counts) != len(limits.full_history)

        # ── Module‑2: age history table (ref: SIA search enhancements) ──
        self._decay_history()

        # ── Module‑2: reset killer table each search ──
        self.killers = {}

        # ── Module‑4: time allocation by game phase (ref: SIA 5s/move experiments) ──
        effective_ms = limits.effective_time_ms(board)

        deadline = start_time + max(effective_ms, 1) / 1000.0

        terminal = terminal_score(
            board, occurrences=1 + self._prior_counts.get(hash_board(board), 0),
            no_capture_plies=limits.no_capture_plies, no_capture_limit=limits.no_capture_limit,
        )
        if terminal is not None:
            return SearchResult(None, terminal, 0, 0, 0.0, False)

        legal_moves = board.legal_moves()
        # A mate in one cannot be improved on, even with a larger budget.
        # Include quiet moves that seal the opponent's final escape.
        index, move = _winning_root(board, legal_moves)
        if move is not None:
            self.stats.nodes = index
            self.stats.completed_depth = 1
            self.stats.source = "immediate"
            elapsed = (time.perf_counter() - start_time) * 1000.0
            return SearchResult(move, WIN_SCORE - 1, 1, self.stats.nodes, elapsed, False)

        # Probe only at a nonterminal root. Do not leak a book estimate or
        # a history-dependent WDL result into the regular transposition table.
        if self.use_book or self.use_endgames:
            pieces = board.black_bits.bit_count() + board.red_bits.bit_count()
            lookup = None
            if self.use_endgames and pieces <= 4:
                from .endgame_db import lookup
                source = "endgame"
            elif self.use_book and pieces > 4 and len(limits.full_history) < 32:
                from .master_book import lookup
                source = "book"
            if lookup is not None and not (self.cancelled and self.cancelled()):
                hit = lookup(board, limits)
                if hit is not None and hit[0] in legal_moves:
                    self.stats.source = source
                    elapsed = (time.perf_counter() - start_time) * 1000.0
                    return SearchResult(hit[0], hit[1], 0, 0, elapsed, False)

        self._root_opening_bonuses = (opening_order_bonuses(
            board, legal_moves, own_move_count=limits.move_count,
        ) if self.paper_opening_ordering else {})
        last_piece = board.count(board.side_to_move) == 1
        if self.nnue and not last_piece and self.reply_capture_penalty_scale >= 0:
            best_move = self._root_fallback(board, legal_moves, limits.recent_moves)
        else:
            ordered = self._order_moves(board, legal_moves, None, depth=1, recent_moves=limits.recent_moves,
                                        opening_bonuses=self._root_opening_bonuses)
            best_move = ordered[0]
            if last_piece:
                # Keep the first safe fallback if the first iteration times out.
                best_move = next(
                    (move for move in ordered if not board.apply(move).legal_captures()), best_move,
                )
        best_score = -INF
        completed_depth = 0
        timed_out = False

        base_depth = limits.target_depth(board)
        # Endgame bonuses already provide at least two more plies. Never stack
        # the two extensions. Respect the native interface's supported range.
        dynamic = self.dynamic_depth and base_depth == limits.max_depth and 2 <= base_depth < 24
        max_depth = min(24, base_depth + 2) if dynamic else base_depth
        if dynamic:
            self.stats.dynamic_target = base_depth
            tactical = (any(m.is_capture for m in legal_moves)
                        or bool(board.legal_captures(opponent(board.side_to_move))))
            previous_cost = 0.0
        if self.backend != "python":
            try:
                self._native = prepare(self, limits, legal_moves, max_depth)
                self.active_backend = "native"
            except NativeError:
                self._native = None
                if self.backend == "native":
                    raise
        for depth in range(1, max_depth + 1):
            try:
                if dynamic:
                    iteration_start = time.perf_counter()
                if completed_depth > 0:
                    self.stats.aspiration_windows += 1
                    # ── Module‑4: adaptive aspiration window ──
                    delta = max(ASPIRATION_MIN, ASPIRATION_BASE + depth * ASPIRATION_DEPTH_FACTOR)
                    alpha = best_score - delta
                    beta = best_score + delta
                    score, move = self._root_search(board, depth, deadline, limits, alpha, beta)
                    if score <= alpha or score >= beta:
                        self.stats.aspiration_researches += 1
                        score, move = self._root_search(board, depth, deadline, limits, -INF, INF)
                else:
                    score, move = self._root_search(board, depth, deadline, limits, -INF, INF)
                if move is not None:
                    if dynamic:
                        changed = best_move != move
                        swing = abs(score - best_score)
                    best_score = score
                    best_move = move
                    completed_depth = depth
                    self.stats.completed_depth = depth
                if dynamic:
                    now = time.perf_counter()
                    cost = now - iteration_start
                    if depth >= base_depth:
                        if depth == base_depth:
                            self.stats.base_move = best_move
                        if depth == max_depth:
                            self.stats.dynamic_stop = "cap"
                            break
                        if move is None or len(legal_moves) == 1 or (
                                not (self.use_lmr or self.master) and 1 <= WIN_SCORE - best_score <= depth):
                            self.stats.dynamic_stop = "forced"
                            break
                        action = _extension_decision(
                            change=changed, swing=swing, tactical=tactical,
                            first=depth == base_depth, elapsed=cost,
                            previous=previous_cost, remaining=deadline - now)
                        if action in ("stable", "budget"):
                            self.stats.dynamic_stop = action
                            break
                        self.stats.dynamic_target = depth + 1
                        if depth == base_depth:
                            self.stats.extension_reason = action
                    previous_cost = cost
            except SearchTimeout:
                timed_out = True
                # At short clocks an entire layer seldom finishes. Accept only
                # an in-window improvement over the same layer's first move
                # when that first move equals our last completed PV.
                if (self.master and self.nnue and self._native is not None
                        and 0 < effective_ms <= 1200 and completed_depth >= 5
                        and depth == completed_depth + 1 and abs(best_score) < WIN_SCORE // 2
                        and (self.cancelled is None or not self.cancelled())):
                    change = self._native.improvement(best_move, 100)
                    if change is not None:
                        self.stats.replaced_move = best_move
                        best_move, best_score, self.stats.root_gain = change
                if dynamic:
                    self.stats.dynamic_stop = "timeout"
                break

        if self._native is not None:
            self._native.finish(self)
        if completed_depth == 0:
            best_score = self._evaluate(board, limits.no_capture_plies)

        elapsed = (time.perf_counter() - start_time) * 1000.0
        return SearchResult(
            best_move,
            best_score,
            completed_depth,
            self.stats.nodes,
            elapsed,
            timed_out,
            self.stats.tt_probes,
            self.stats.tt_hits,
            self.stats.cutoffs,
            self.stats.aspiration_windows,
            self.stats.aspiration_researches,
            self.stats.pvs_searches,
        )

    # ─────────────────────────────────────────────────────────────
    #  Module‑2: history decay
    # ─────────────────────────────────────────────────────────────

    def _decay_history(self) -> None:
        for key in list(self.history.keys()):
            val = int(self.history[key] * HISTORY_DECAY)
            if abs(val) < HISTORY_MIN_ABS:
                del self.history[key]
            else:
                self.history[key] = val

    # ─────────────────────────────────────────────────────────────
    #  Module‑1: threatened‑piece detection
    #  (ref: Quiescent Search lecture, Academia Sinica 2023)
    # ─────────────────────────────────────────────────────────────

    def _has_threatened_piece(self, board: BoardState) -> bool:
        """Return True when any piece of the side‑to‑move is under threat of capture."""
        enemy = opponent(board.side_to_move)
        return len(board.legal_captures(enemy)) > 0

    # ─────────────────────────────────────────────────────────────
    #  Root search (with PVS)
    # ─────────────────────────────────────────────────────────────

    @staticmethod
    def _tt_key(
        board: BoardState, no_capture_plies: int,
        path_history: tuple[int, ...] = (), *, ply: int = 0,
    ) -> TTKey:
        """Use both bitboards for exact identity. Mate scores depend on ply."""
        return (board.black_bits, board.red_bits, board.side_to_move,
                ply, no_capture_plies, path_history)

    def _tt_ancestors(
        self, path: tuple[int, ...], depth: int, occurrences: int,
    ) -> tuple[int, ...]:
        """Drop single-visit ancestors only when a third visit is impossible.

        A return to the same board and side takes at least four quiet plies:
        both players must move and undo a move. A past position visited once
        needs at least five more plies to occur twice again. Allow three
        regular plies plus the last-piece escape check. Quiescent captures
        cannot go back, but experimental quiet extensions require full history.
        Only the cache key is shortened. Draw checks retain the actual path.
        """
        if depth > 3 or self.defensive_extension_limit or occurrences > 1:
            return path
        if self._prior_counts and not self._prior_counts.keys().isdisjoint(path):
            return path
        if len(set(path)) != len(path):
            return path
        return ()

    def _root_search(
        self,
        board: BoardState,
        depth: int,
        deadline: float,
        limits: SearchLimits,
        alpha: int = -INF,
        beta: int = INF,
    ) -> tuple[int, Move | None]:
        if self._native is not None:
            try:
                return self._native.root(board, depth, deadline, limits, alpha, beta, self.cancelled)
            except NativeError:
                self._native = None
                if self.backend == "native":
                    raise
                # Retry this iteration in Python using the original deadline.
                self.active_backend = "python"
        if self.nnue and self._accumulators is None:
            from .nnue import Accumulators
            self._accumulators = Accumulators(board)
        best_score = -INF
        best_move: Move | None = None
        key = self._tt_key(board, limits.no_capture_plies)
        entry = self.table.get(key) if self.table_limit > 0 else None
        tt_move = entry.best_move if entry else None
        alpha_original = alpha

        root_history = (hash_board(board),)
        skips_before = self.stats.lmr_skips
        searched = 0
        for move in self._order_moves(
            board,
            board.legal_moves(),
            tt_move,
            depth,
            recent_moves=limits.recent_moves,
            ply=0,
            opening_bonuses=self._root_opening_bonuses,
        ):
            self._check_time(deadline)
            child = board.apply(move)
            if self.nnue:
                self._accumulators.advance(0, move)
            child_no_capture = 0 if move.is_capture else limits.no_capture_plies + 1
            # After a capture no earlier position can recur, even if the
            # pieces return to their old squares.
            path_history = () if move.is_capture else root_history
            if searched == 0:
                score = -self._negamax(
                    child, depth - 1, -beta, -alpha, 1, deadline,
                    child_no_capture, path_history,
                    limits,
                )
            else:
                self.stats.pvs_searches += 1
                score = -self._negamax(
                    child, depth - 1, -alpha - 1, -alpha, 1, deadline,
                    child_no_capture, path_history,
                    limits,
                )
                if alpha < score < beta:
                    score = -self._negamax(
                        child, depth - 1, -beta, -score, 1, deadline,
                        child_no_capture, path_history,
                        limits,
                    )
            if score > best_score:
                best_score = score
                best_move = move
            if score > alpha:
                alpha = score
            if alpha >= beta:
                # The aspiration caller will re-search with a full window.
                # Do not spend the remaining root budget proving a bound that
                # is already sufficient to trigger that re-search.
                self.stats.cutoffs += 1
                break
            searched += 1

        flag = EXACT
        if best_score <= alpha_original:
            flag = UPPER_BOUND
        elif best_score >= beta:
            flag = LOWER_BOUND
        if self.stats.lmr_skips != skips_before:
            flag = MOVE_ONLY
        self._store(key, TTEntry(depth, best_score, flag, best_move))
        return best_score, best_move

    # ─────────────────────────────────────────────────────────────
    #  Negamax (with GHI‑safe repetition detection)
    #  (ref: Kishimoto & Müller 2004)
    # ─────────────────────────────────────────────────────────────

    def _lmr_allowed(
        self, board: BoardState, depth: int, alpha: int, no_capture_plies: int,
        path: tuple[int, ...], occurrences: int, limits: SearchLimits, ply: int | None = None,
    ) -> bool:
        """Protect tactical positions and branches in reach of a draw."""
        if (self.defensive_extension_limit or self._prior_repeated
                or 0 < limits.no_capture_limit <= no_capture_plies + depth
                or occurrences > 1 or len(set(path)) != len(path)
                or not self._prior_counts.keys().isdisjoint(path)):
            return False
        black, red = board.black_bits.bit_count(), board.red_bits.bit_count()
        if min(black, red) <= 2 or black + red <= ENDGAME_DEPTH_THRESHOLD:
            return False
        return (not self._has_threatened_piece(board)
                and self._evaluate(board, no_capture_plies, ply) + LMR_MARGIN <= alpha)

    def _negamax(
        self,
        board: BoardState,
        depth: int,
        alpha: int,
        beta: int,
        ply: int,
        deadline: float,
        no_capture_plies: int,
        path_history: tuple[int, ...],
        limits: SearchLimits,
    ) -> int:
        self._check_time(deadline)
        self.stats.nodes += 1

        board_hash = hash_board(board)
        occurrences = 1 + self._prior_counts.get(board_hash, 0) + path_history.count(board_hash)
        terminal = terminal_score(
            board, ply, occurrences=occurrences,
            no_capture_plies=no_capture_plies, no_capture_limit=limits.no_capture_limit,
        )
        if terminal is not None:
            return terminal

        if depth <= 0:
            return self._quiescence(
                board, alpha, beta, ply, deadline, 0, no_capture_plies,
                limits.no_capture_limit, limits.full_history + path_history,
            )

        # The first two plies have no independent quiet move permutations.
        # Keep their ordering hints stable as the iterative horizon grows.
        ancestors = self._tt_ancestors(path_history, depth, occurrences) if ply >= 3 else path_history
        key = self._tt_key(board, no_capture_plies, ancestors, ply=ply)
        entry = None
        if self.table_limit > 0:
            entry = self.table.get(key)
            self.stats.tt_probes += 1
        alpha_original = alpha
        # Use the incoming window. A TT bound may narrow a principal node.
        # Protect the first two plies. With at most four remaining plies
        # a single prior visit cannot become a third in the regular search.
        reduce_late = (self.use_lmr and ply >= 2 and 3 <= depth <= 4
                       and beta == alpha + 1 and abs(alpha) < WIN_SCORE // 2)
        tt_move = entry.best_move if entry else None
        # A deeper iteration may suggest a useful move but its score and
        # bounds do not describe the horizon the player actually selected.
        if entry and entry.depth == depth and entry.flag != MOVE_ONLY:
            self.stats.tt_hits += 1
            if entry.flag == EXACT:
                return entry.score
            if entry.flag == LOWER_BOUND:
                alpha = max(alpha, entry.score)
            elif entry.flag == UPPER_BOUND:
                beta = min(beta, entry.score)
            if alpha >= beta:
                return entry.score

        best_score = -INF
        best_move: Move | None = None
        moves = board.legal_moves()

        searched = 0
        quiet_history = path_history + (board_hash,)
        skips_before = self.stats.lmr_skips
        for move, child in self._ordered_children(board, moves, tt_move, ply, limits.recent_moves):
            if self.nnue:
                self._accumulators.advance(ply, move)
            child_no_capture = 0 if move.is_capture else no_capture_plies + 1
            child_history = () if move.is_capture else quiet_history
            if searched == 0:
                score = -self._negamax(
                    child, depth - 1, -beta, -alpha, ply + 1, deadline,
                    child_no_capture, child_history,
                    limits,
                )
            else:
                self.stats.pvs_searches += 1
                if reduce_late and searched == LMR_FULL_MOVES:
                    reduce_late = self._lmr_allowed(
                        board, depth, alpha, no_capture_plies, path_history, occurrences, limits, ply,
                    )
                if (reduce_late and searched >= LMR_FULL_MOVES and not move.is_capture
                        and move != tt_move and move not in self.history
                        and move not in self.killers.get(ply, ())
                        and not child.legal_captures() and not child.legal_captures(board.side_to_move)):
                    probe = -self._negamax(
                        child, depth - 2, -alpha - 1, -alpha, ply + 1, deadline,
                        child_no_capture, child_history, limits,
                    )
                    if probe <= alpha:
                        # A speculative fail-low is only a reason to move
                        # on. Never propagate its raw score or a TT bound.
                        self.stats.lmr_skips += 1
                        best_score = alpha
                        searched += 1
                        continue
                    # Verify even a fail-high at normal depth before cutoff.
                    self.stats.lmr_researches += 1
                score = -self._negamax(
                    child, depth - 1, -alpha - 1, -alpha, ply + 1, deadline,
                    child_no_capture, child_history,
                    limits,
                )
                if alpha < score < beta:
                    score = -self._negamax(
                        child, depth - 1, -beta, -score, ply + 1, deadline,
                        child_no_capture, child_history,
                        limits,
                    )
            if score > best_score:
                best_score = score
                best_move = move
            if score > alpha:
                alpha = score
            if alpha >= beta:
                self.stats.cutoffs += 1
                self.history[move] = self.history.get(move, 0) + depth * depth
                self._record_killer(ply, move)
                break
            searched += 1

        flag = EXACT
        if best_score <= alpha_original:
            flag = UPPER_BOUND
        elif best_score >= beta:
            flag = LOWER_BOUND
        # A skipped verification anywhere below this node makes its score
        # selective. Keep the ordering hint, including for ancestors.
        if self.stats.lmr_skips != skips_before:
            flag = MOVE_ONLY
        self._store(key, TTEntry(depth, best_score, flag, best_move))
        return best_score

    # ─────────────────────────────────────────────────────────────
    #  Module‑1: quiescence with threat detection
    #  (ref: Quiescent Search lecture, Academia Sinica 2023)
    # ─────────────────────────────────────────────────────────────

    def _quiescence(
        self,
        board: BoardState,
        alpha: int,
        beta: int,
        ply: int,
        deadline: float,
        qdepth: int,
        no_capture_plies: int,
        no_capture_limit: int = 80,
        history: tuple[int, ...] = (),
    ) -> int:
        self._check_time(deadline)
        self.stats.qnodes += 1

        # Negamax checked the first node. A capture makes all previous
        # positions unreachable. Quiet defensive extensions retain history.
        if qdepth:
            terminal = terminal_score(
                board, ply, occurrences=1 + history.count(hash_board(board)) if history else 1,
                no_capture_plies=no_capture_plies, no_capture_limit=no_capture_limit,
            )
            if terminal is not None:
                return terminal

        if 0 < no_capture_limit == no_capture_plies + 1 and qdepth <= self.max_quiescence_depth:
            # Passing is impossible. Every quiet move ends the game now;
            # a lockout wins before the draw rule. Captures reset the clock.
            # Resolve this one forced ply even at the normal quiescence cap.
            for move in board.legal_moves():
                child = board.apply(move)
                if move.is_capture:
                    if self.nnue:
                        self._accumulators.advance(ply, move)
                    score = -self._quiescence(
                        child, -beta, -alpha, ply + 1, deadline, qdepth + 1,
                        0, no_capture_limit, (),
                    )
                else:
                    score = WIN_SCORE - ply - 1 if child.winner() == board.side_to_move else 0
                if score >= beta:
                    return beta
                alpha = max(alpha, score)
            return alpha

        if board.count(board.side_to_move) == 1 and self._last_piece_trapped(
            board, no_capture_plies, no_capture_limit, history,
        ):
            return -WIN_SCORE + ply + 2

        stand_pat = self._evaluate(board, no_capture_plies, ply)

        # ── Module‑1.1: threatened‑piece check ──
        # A capture threat is not a compulsory check. Keep the existing
        # stand-pat approximation, but resolve fail-high before raising alpha.
        if stand_pat >= beta:
            return beta
        alpha = max(alpha, stand_pat)
        if qdepth >= self.max_quiescence_depth:
            return alpha

        captures = board.legal_captures()
        tactical_moves = list(captures)
        if not captures and self.defensive_extension_limit > 0:
            enemy_captures = board.legal_captures(opponent(board.side_to_move))
            if not enemy_captures:
                return alpha
            defensive_moves = self._defensive_extension_moves(
                board,
                enemy_captures,
                limit=self.defensive_extension_limit,
            )
            if defensive_moves:
                self.stats.threat_extensions += len(defensive_moves)
                tactical_moves.extend(defensive_moves)

        for move in self._order_moves(board, tactical_moves, None, depth=1, ply=ply):
            child = board.apply(move)
            if self.nnue:
                self._accumulators.advance(ply, move)
            score = -self._quiescence(
                child, -beta, -alpha, ply + 1, deadline,
                qdepth + 1,
                0 if move.is_capture else no_capture_plies + 1,
                no_capture_limit,
                () if move.is_capture else history + (hash_board(board),),
            )
            if score >= beta:
                self.stats.threat_extensions += 1
                return beta
            if score > alpha:
                alpha = score
        return alpha

    @staticmethod
    def _last_piece_trapped(board, no_capture_plies, no_capture_limit, history):
        """Every legal move of the last man must permit an immediate winning capture."""
        for move in board.legal_moves():
            child = board.apply(move)
            if not child.legal_captures():
                return False
            if not move.is_capture:
                if no_capture_limit > 0 and no_capture_plies + 1 >= no_capture_limit:
                    return False
                if history.count(hash_board(child)) >= 2:
                    return False
        return True

    def _defensive_extension_moves(
        self,
        board: BoardState,
        enemy_captures: list[Move],
        *,
        limit: int = DEFENSIVE_EXTENSION_LIMIT,
    ) -> list[Move]:
        """Return a bounded set of quiet moves that reduce immediate threats."""
        threatened_targets = {move.end for move in enemy_captures}
        candidates: list[tuple[tuple[int, int, str], Move]] = []
        for move in board.legal_moves():
            if move.is_capture:
                continue
            child = board.apply(move)
            replies = child.legal_captures()
            still_targeted = any(reply.end == move.end for reply in replies)
            reduces_threat = len(replies) < len(enemy_captures)
            moves_threatened_piece = move.start in threatened_targets
            if not (reduces_threat or moves_threatened_piece or not replies):
                continue
            # Prefer removing the original target, then reducing the total
            # number of replies.  A move that is still immediately capturable
            # remains a last-resort defensive extension, never a top choice.
            key = (
                1 if still_targeted else 0,
                len(replies),
                move.uci(),
            )
            candidates.append((key, move))
        candidates.sort(key=lambda item: item[0])
        bounded_limit = min(max(limit, 0), DEFENSIVE_EXTENSION_LIMIT)
        return [move for _, move in candidates[:bounded_limit]]

    # ─────────────────────────────────────────────────────────────
    #  Module‑2: move ordering
    #  (ref: SIA, Winands 2015/2016; PVS paper, 2023)
    # ─────────────────────────────────────────────────────────────

    def _root_fallback(self, board, moves, recent_moves):
        """Best stable move when no iteration finishes. Immediate wins were checked."""
        if len(moves) == 1:
            return moves[0]
        # Even for a capture the reply adjustment is now nonpositive.
        # Inspect just the candidates that can still beat the current leader.
        scores = [(self._ordering_base(board, m, None, 1, recent_moves)
                   + self._root_opening_bonuses.get(m, 0), -i, m)
                  for i, m in enumerate(moves)]
        leader = None
        for upper, order, m in sorted(scores, reverse=True):
            if leader and (upper, order) <= leader[:2]:
                break
            score = upper + self._reply_score(m, board.apply(m))
            if not leader or (score, order) > leader[:2]:
                leader = (score, order, m)
        return leader[2]

    def _order_moves(
        self,
        board: BoardState,
        moves: list[Move],
        tt_move: Move | None,
        depth: int,
        recent_moves: tuple[Move, ...] = (),
        ply: int | None = None,
        opening_bonuses: dict[Move, int] | None = None,
    ) -> list[Move]:
        """Full stable order for the root, timeout fallback and tactical moves."""
        killer_key = ply if ply is not None else depth
        if len(moves) <= 1:
            if moves and moves[0] in self.killers.get(killer_key, ()):
                self.stats.killer_hits += 1
            return moves
        return sorted(
            moves,
            key=lambda m: self._move_score(
                board, m, tt_move, killer_key, recent_moves, depth,
            ) + (opening_bonuses.get(m, 0) if opening_bonuses else 0),
            reverse=True,
        )

    def _ordered_children(
        self, board: BoardState, moves: list[Move], tt_move: Move | None,
        ply: int, recent_moves: tuple[Move, ...],
    ) -> Iterator[tuple[Move, BoardState]]:
        """Yield the same stable order as a full sort, stopping work on cutoffs.

        Score all history and killer bonuses before descending into any child.
        A capture may win outright, so it must be resolved immediately. For a
        quiet move, replies can only lower its score. Defer building that child
        until its upper bound can beat the best fully scored move. The index
        breaks ties in the original legal order, including across both queues.
        """
        pending = []
        ready = []
        for index, move in enumerate(moves):
            score = self._ordering_base(board, move, tt_move, ply, recent_moves)
            if move.is_capture or self.reply_capture_penalty_scale < 0:
                child = board.apply(move)
                score += self._reply_score(move, child)
                ready.append((-score, index, move, child))
            else:
                pending.append((-score, index, move))
        pending.sort(reverse=True)
        heapify(ready)
        while pending or ready:
            if pending and (not ready or pending[-1] < ready[0]):
                neg_score, index, move = pending.pop()
                child = board.apply(move)
                adjustment = self._reply_score(move, child)
                if adjustment == 0:
                    yield move, child
                else:
                    heappush(ready, (neg_score - adjustment, index, move, child))
            else:
                _, _, move, child = heappop(ready)
                yield move, child

    def _move_score(
        self,
        board: BoardState,
        move: Move,
        tt_move: Move | None,
        killer_key: int,
        recent_moves: tuple[Move, ...],
        depth_tiebreaker: int = 1,
    ) -> int:
        score = self._ordering_base(board, move, tt_move, killer_key, recent_moves)
        try:
            child = board.apply(move)
        except ValueError:
            return score - 1_000_000
        return score + self._reply_score(move, child) + depth_tiebreaker

    def _ordering_base(
        self, board: BoardState, move: Move, tt_move: Move | None,
        killer_key: int, recent_moves: tuple[Move, ...],
    ) -> int:
        score = self.history.get(move, 0)

        if move == tt_move:
            score += TT_MOVE_BONUS

        if self.opening_book is not None:
            score += self.opening_book.bonus(board, move)

        if move in self.killers.get(killer_key, ()):
            score += KILLER_BONUS
            self.stats.killer_hits += 1

        # ── Module‑3: cycle detection (2‑step + 3‑step) ──
        if recent_moves:
            if self._is_cycle(move, recent_moves):
                score -= BACKTRACK_PENALTY
            elif move in recent_moves:
                score -= RECENT_MOVE_PENALTY

        if move.is_capture:
            score += CAPTURE_BONUS
            # ── Module‑1.2: position‑based capture bonus (SIA) ──
            end_row, end_col = move.end
            score += POSITION_CAPTURE_BONUS[end_row][end_col] * POSITION_CAPTURE_SCALE
        else:
            row, col = move.end
            score += (3 - abs(2.5 - row)) * CENTER_SCALE
            score += (3 - abs(2.5 - col)) * CENTER_SCALE
        return int(score)

    def _reply_score(self, move: Move, child: BoardState) -> int:
        replies = child.legal_captures()
        if not replies:
            if move.is_capture and child.winner() == opponent(child.side_to_move):
                return WIN_CAPTURE_BONUS
            return 0
        targets = {reply.end for reply in replies}
        scale = self.reply_capture_penalty_scale
        penalty = int(len(targets) * THREATENED_PER_TARGET_PENALTY * scale)
        if move.end in targets:
            penalty += int(IMMEDIATE_RECAPTURE_PENALTY * scale)
        return -penalty - int(GENERAL_REPLY_CAPTURE_PENALTY * scale)

    # ─────────────────────────────────────────────────────────────
    #  Module‑2: killer‑move recording
    # ─────────────────────────────────────────────────────────────

    def _record_killer(self, ply: int, move: Move) -> None:
        if move.is_capture:
            return
        current = self.killers.get(ply, ())
        updated = (move,) + tuple(existing for existing in current if existing != move)
        self.killers[ply] = updated[:2]

    # ─────────────────────────────────────────────────────────────
    #  Module‑3: cycle detection (2‑step backtrack + 3‑step cycle)
    # ─────────────────────────────────────────────────────────────

    @staticmethod
    def _is_cycle(move: Move, recent_moves: tuple[Move, ...]) -> bool:
        """Detect A→B→A (2‑step) and A→B→C→A (3‑step) cycles."""
        # 2‑step backtrack: A→B, B→A
        for recent in recent_moves:
            if move.start == recent.end and move.end == recent.start:
                return True
        # 3‑step cycle: A→B, B→C, C→A
        for recent in recent_moves:
            if recent.start == move.end:  # B→C found
                for other in recent_moves:
                    if other.start == recent.end and other.end == move.start:  # C→A found
                        return True
        return False

    # ─────────────────────────────────────────────────────────────
    #  Evaluation wrapper
    # ─────────────────────────────────────────────────────────────

    def _evaluate(
        self,
        board: BoardState,
        no_capture_plies: int,
        ply: int | None = None,
    ) -> int:
        if self.nnue:
            if self._accumulators is not None and ply is not None:
                return self._accumulators.score(board, no_capture_plies, ply)
            from .nnue import evaluate_nnue
            return evaluate_nnue(board, no_capture_plies=no_capture_plies, weights=self.eval_weights)
        if self.neural:
            if self._neural_eval is None:
                from .neural import evaluate_neural
                self._neural_eval = lru_cache(maxsize=8192)(evaluate_neural)
            return self._neural_eval(board, no_capture_plies=no_capture_plies, weights=self.eval_weights)
        return self._static_eval(board, no_capture_plies=no_capture_plies, weights=self.eval_weights)

    # ─────────────────────────────────────────────────────────────
    #  Transposition table
    # ─────────────────────────────────────────────────────────────

    def _store(self, key: TTKey, entry: TTEntry) -> None:
        self.stats.tt_stores += 1
        if self.table_limit <= 0:
            self.stats.tt_rejected += 1
            return
        existing = self.table.get(key)
        if existing is not None:
            if existing.depth > entry.depth:
                self.stats.tt_rejected += 1
                return
            self.stats.tt_replacements += 1
            self.table[key] = entry
            return
        if len(self._tt_order) != len(self.table):
            self._tt_order = deque(self.table)
        if len(self.table) >= self.table_limit:
            # A fresh dict iterator has to skip every deleted slot at the
            # front. Keep insertion order separately to bound the scan to 8.
            victim_key = min(islice(self._tt_order, 8), key=lambda item: self.table[item].depth)
            self._tt_order.remove(victim_key)
            self.table.pop(victim_key)
            self.stats.tt_replacements += 1
        self.table[key] = entry
        self._tt_order.append(key)

    def _check_time(self, deadline: float) -> None:
        if time.perf_counter() >= deadline or (self.cancelled is not None and self.cancelled()):
            raise SearchTimeout


def select_move(board: BoardState, limits: SearchLimits | None = None) -> SearchResult:
    return Searcher().search(board, limits)
