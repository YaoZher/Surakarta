"""Estimate practical search depth on two positions without starting a game."""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import threading

from Class.Settings import AISettings, DEPTH_OPTIONS
from Class.LocalEngine import local_searcher
from engine import BoardState, Color, TotalClock
from engine.search import SearchLimits


# A 25-ply opening ending in a capture. Red has both tactical and quiet
# replies. The regression test replays every move from the initial board.
_MIDDLEGAME = BoardState.from_rows(
    ["BBB..B", ".BBB..", ".BB...", "R...R.", "RRR..R", ".R.RRR"], Color.RED,
)


def _samples(time_ms: int, total_ms: int) -> Iterator[tuple[BoardState, SearchLimits]]:
    # Each sample assumes a fresh balance. Never start a player's clock.
    clock = TotalClock(initial_ms=total_ms) if total_ms else None
    for board in (BoardState.initial(), _MIDDLEGAME):
        budget = clock.budget_for_position(board, time_ms) if clock else time_ms
        yield board, SearchLimits(max_depth=DEPTH_OPTIONS[-1], time_ms=budget)


def estimated_probe_ms(settings: AISettings) -> float:
    """Preview both phase-adjusted budgets. Search applies the adjustment itself."""
    return sum(limits.effective_time_ms(board)
               for board, limits in _samples(settings.time_ms, settings.total_time_ms))


@dataclass(frozen=True, slots=True)
class DepthResult:
    depths: tuple[int, int]
    backend: str = "python"

    @property
    def depth(self) -> int:
        """Only the base depth is editable. Extra dynamic plies can exceed the slider."""
        return min(DEPTH_OPTIONS[-1], *self.depths)


class DepthProbe(threading.Thread):
    """One cancellable opening and middlegame sample using the live search engine."""

    def __init__(self, settings: AISettings):
        super().__init__(name="Surakarta depth probe", daemon=True)
        self.budget_ms = settings.time_ms
        self._total_ms = settings.total_time_ms
        self._profile = settings.eval_profile
        self._use_lmr = settings.use_lmr
        self._dynamic_depth = settings.dynamic_depth
        self._master = settings.master
        self._nnue = settings.nnue
        self._cancelled = threading.Event()
        self._result: DepthResult | None = None
        self.error = False

    def cancel(self) -> None:
        self._cancelled.set()

    @property
    def result(self) -> DepthResult | None:
        return None if self._cancelled.is_set() else self._result

    def run(self) -> None:
        try:
            depths = []
            backends = set()
            for board, limits in _samples(self.budget_ms, self._total_ms):
                if self._cancelled.is_set():
                    return
                # A fresh searcher prevents the probe from changing a player's
                # transposition table, search statistics or game clock.
                searcher = local_searcher(self._profile, use_lmr=self._use_lmr,
                                          cancelled=self._cancelled.is_set)
                searcher.dynamic_depth = self._dynamic_depth
                # Measure live search throughput, even on a known opening.
                searcher.master = self._master
                searcher.nnue = self._nnue
                depths.append(searcher.search(board, limits).depth)
                backends.add(searcher.active_backend)
            if len(backends) != 1:
                raise RuntimeError("Search engine changed during depth test")
            self._result = DepthResult((depths[0], depths[1]), backends.pop())
        except Exception:
            self.error = not self._cancelled.is_set()
