"""Run a single search without calling Pygame or modifying match state."""
import threading
import time

from engine import BoardState
from engine.search import Searcher, SearchLimits, SearchResult


class AISearchTask(threading.Thread):
    def __init__(self, searcher: Searcher, board: BoardState, limits: SearchLimits, step: int,
                 now=time.perf_counter, *, deepseek=None):
        super().__init__(name="Surakarta AI", daemon=True)
        self.searcher = searcher
        self.deepseek = deepseek
        self.board = board
        self.limits = limits
        self.step = step
        self.now = now
        self.finished_at: float | None = None
        self.cancelled = threading.Event()
        self.result: SearchResult | Exception | None = None

    def run(self):
        try:
            if self.deepseek is not None:
                start = self.now()
                move = self.deepseek.choose(self.board, quiet=self.limits.no_capture_plies,
                                            quiet_limit=self.limits.no_capture_limit,
                                            history=self.limits.full_history, cancel=self.cancelled)
                self.result = SearchResult(move, 0, 0, 0, (self.now() - start) * 1000, False)
            else:
                self.searcher.cancelled = self.cancelled.is_set
                self.result = self.searcher.search(self.board, self.limits)
        except Exception as error:
            self.result = error
        finally:
            self.finished_at = self.now()
            if self.deepseek is None:
                self.searcher.cancelled = None
