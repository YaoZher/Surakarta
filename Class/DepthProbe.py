"""Estimate practical search depth on two positions without starting a game."""
from __future__ import annotations

from dataclasses import dataclass
import threading

from Class.Settings import AISettings, DEPTH_OPTIONS
from engine import BoardState, Color, TotalClock
from engine.eval_config import get_eval_weights
from engine.search import Searcher, SearchLimits


# A 25-ply opening ending in a capture. Red has both tactical and quiet
# replies. The regression test replays every move from the initial board.
_MIDDLEGAME = BoardState.from_rows(
    ["BBB..B", ".BBB..", ".BB...", "R...R.", "RRR..R", ".R.RRR"], Color.RED,
)


@dataclass(frozen=True, slots=True)
class DepthResult:
    depths: tuple[int, int]

    @property
    def depth(self) -> int:
        """Use the lower completed depth. Zero means no reliable recommendation."""
        return min(self.depths)


class DepthProbe(threading.Thread):
    """One cancellable opening and middlegame sample using the live search engine."""

    def __init__(self, settings: AISettings):
        super().__init__(name="Surakarta depth probe", daemon=True)
        self.budget_ms = min(settings.time_ms, 1_500)
        self._total_ms = settings.total_time_ms
        self._profile = settings.eval_profile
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
            weights = get_eval_weights(self._profile)
            # Each sample assumes a fresh balance. Never start a player's clock.
            clock = TotalClock(initial_ms=self._total_ms) if self._total_ms else None
            depths = []
            for board in (BoardState.initial(), _MIDDLEGAME):
                if self._cancelled.is_set():
                    return
                budget = clock.budget_for_position(board, self.budget_ms) if clock else self.budget_ms
                limits = SearchLimits(max_depth=DEPTH_OPTIONS[-1], time_ms=budget)
                # A fresh searcher prevents the probe from changing a player's
                # transposition table, search statistics or game clock.
                searcher = Searcher(eval_weights=weights, cancelled=self._cancelled.is_set)
                depths.append(searcher.search(board, limits).depth)
            self._result = DepthResult((depths[0], depths[1]))
        except Exception:
            self.error = not self._cancelled.is_set()
