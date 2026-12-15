"""Run a single search without calling Pygame or modifying match state."""
import threading

from engine import BoardState
from engine.search import Searcher, SearchLimits, SearchResult


class AISearchTask(threading.Thread):
    def __init__(self, searcher: Searcher, board: BoardState, limits: SearchLimits, step: int):
        super().__init__(name="Surakarta AI", daemon=True)
        self.searcher = searcher
        self.board = board
        self.limits = limits
        self.step = step
        self.cancelled = threading.Event()
        self.result: SearchResult | Exception | None = None

    def run(self):
        self.searcher.cancelled = self.cancelled.is_set
        try:
            self.result = self.searcher.search(self.board, self.limits)
        except Exception as error:
            self.result = error
        finally:
            self.searcher.cancelled = None
