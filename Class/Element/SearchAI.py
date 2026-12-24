import os
from dataclasses import replace
from Class.LocalEngine import local_searcher
from Class.Settings import MAX_TOTAL_CLOCK_MS

from engine import BoardState, Color, TotalClock
from engine.eval_config import get_eval_weights
from engine.evaluate import terminal_score
from engine.search import SearchLimits, SearchResult
from engine.zobrist import hash_board


class SearchAI:
    def __init__(self, chess_color):
        self.chess_color = chess_color
        self.engine_color = self._to_engine_color(chess_color)
        self.is_start = False
        # The formal UI default is the cross-budget control.  Per-colour
        # overrides make role experiments explicit without hard-coding an
        # opponent strategy or changing the legacy constructor API.
        role_name = "BLACK" if self.engine_color == Color.BLACK else "RED"
        role_profile = os.getenv(f"SURAKARTA_{role_name}_EVAL_PROFILE", "")
        self.eval_profile = os.getenv("SURAKARTA_EVAL_PROFILE", role_profile or "baseline")
        self.searcher = local_searcher(self.eval_profile)
        self.max_depth = self._env_int("SURAKARTA_AI_DEPTH", 5, 1, 12)
        self.endgame_bonus = True
        # SURAKARTA_AI_MS remains a useful fixed-budget override for quick UI
        # debugging. Competition mode defaults to one 15-minute clock per AI
        # and has no increment.
        self.time_ms = self._env_int("SURAKARTA_AI_MS", 5_000, 50, 20_000)
        self.total_time_ms = self._env_int("SURAKARTA_TOTAL_TIME_MS", 900_000, 0, MAX_TOTAL_CLOCK_MS)
        self.clock = TotalClock(initial_ms=self.total_time_ms) if self.total_time_ms > 0 else None
        self.last_budget_ms = self.time_ms
        self.last_target_depth = self.max_depth
        self.time_forfeit = False
        self.last_result: SearchResult | None = None
        self.last_error = ""
        self.used_fallback = False
        # GHI: track full game position hashes for 3‑fold detection
        # (ref: Kishimoto & Müller 2004)
        self._history: list[int] = []
        self._move_count: int = 0
        self._last_observed_counts: tuple[int, int] | None = None
        self._no_capture_plies: int = 0
        self.no_capture_limit = self._env_int("SURAKARTA_NO_CAPTURE_LIMIT", 80, 0, 300)

    def configure(
        self,
        *,
        depth: int,
        time_ms: int,
        total_time_ms: int,
        eval_profile: str,
        endgame_bonus: bool = True,
        use_lmr: bool = False,
        dynamic_depth: bool = False,
        master: bool = False,
        nnue: bool = False,
    ) -> None:
        """Apply settings from the UI and reset per-game search context."""
        if nnue and eval_profile != "tuned_2026":
            raise ValueError("NNUE requires tuned_2026")
        self.max_depth = max(1, min(12, int(depth)))
        self.endgame_bonus = endgame_bonus
        self.searcher.use_lmr = use_lmr
        self.searcher.dynamic_depth = dynamic_depth
        self.searcher.master = master
        self.searcher.nnue = nnue
        self.searcher.use_book = master and eval_profile == "tuned_2026"
        self.searcher.use_endgames = master
        self.time_ms = max(50, min(20_000, int(time_ms)))
        self.total_time_ms = max(0, min(MAX_TOTAL_CLOCK_MS, int(total_time_ms)))
        self.eval_profile = eval_profile
        self.searcher.eval_weights = get_eval_weights(eval_profile)
        self.reset_game_state()

    def getChessLocs(self, chess_board):
        # Kept for compatibility with the original AI API.
        return None

    def to_engine_board(self, chess_board) -> BoardState:
        rows: list[str] = []
        for row in range(2, 8):
            values: list[str] = []
            for col in range(2, 8):
                color = self._to_engine_color(chess_board.chess_locs[row][col].color)
                if color == Color.BLACK:
                    values.append("B")
                elif color == Color.RED:
                    values.append("R")
                else:
                    values.append(".")
            rows.append("".join(values))
        return BoardState.from_rows(rows, side_to_move=self.engine_color)

    def ai_move(self, chess_board):
        """Compatibility entry point for callers that need a synchronous move."""
        try:
            board = self.to_engine_board(chess_board)
        except Exception as error:
            self.last_result = None
            self.last_error = f"board conversion failed: {error}"
            return None, None
        limits = self.begin_turn(board)
        if limits is None:
            return None, None
        try:
            result = self.searcher.search(board, limits)
        except Exception as error:
            result = error
        return self.finish_turn(board, result, chess_board)

    def begin_turn(self, board: BoardState) -> SearchLimits | None:
        """Prepare immutable search inputs on the thread that owns the UI."""
        self.last_error = ""
        self.last_result = None
        self.last_target_depth = self.max_depth
        self.used_fallback = False
        self.time_forfeit = False
        self._sync_observed_position(board)
        full_history = tuple(self._history[:-1])
        score = terminal_score(
            board, occurrences=1 + full_history.count(self._history[-1]),
            no_capture_plies=self._no_capture_plies, no_capture_limit=self.no_capture_limit,
        )
        if score is not None:
            self.last_result = SearchResult(None, score, 0, 0, 0.0, False)
            return None
        recent_hashes = tuple(full_history[-8:])

        budget_ms = self.time_ms
        if self.clock is not None:
            if not self.clock.start_turn(self.engine_color):
                self.time_forfeit = True
                self.last_result = SearchResult(None, 0, 0, 0, 0.0, False)
                self.last_error = "AI total clock expired before search"
                return None
            budget_ms = self.clock.budget_for_position(board, self.time_ms)
        self.last_budget_ms = budget_ms
        limits = SearchLimits(
            max_depth=self.max_depth,
            time_ms=budget_ms,
            recent_hashes=recent_hashes,
            no_capture_plies=self._no_capture_plies,
            no_capture_limit=self.no_capture_limit,
            full_history=full_history,
            move_count=self._move_count + 1,
            endgame_bonus=self.endgame_bonus,
        )
        # Capture the target before the move changes the piece count.
        self.last_target_depth = limits.target_depth(board)
        return limits

    def stop_clock(self, finished_at=None):
        if self.clock is not None:
            self.clock.stop_turn(self.engine_color, finished_at=finished_at)

    def finish_turn(self, board: BoardState, result: SearchResult | Exception, chess_board, *, finished_at=None):
        """Validate the worker result before updating game history or touching pieces."""
        self.stop_clock(finished_at)
        legal_moves = board.legal_moves()
        if isinstance(result, Exception):
            self.last_result = self._fallback_result(legal_moves[0])
            self.last_error = f"search failed: {result}"
            self.used_fallback = True
        elif result.move not in legal_moves:
            self.last_result = self._fallback_result(legal_moves[0], result)
            self.last_error = "search returned illegal move"
            self.used_fallback = True
        else:
            self.last_result = result
            if self.searcher.dynamic_depth and self.searcher.stats.dynamic_target:
                self.last_target_depth = self.searcher.stats.dynamic_target

        if self.clock is not None and self.clock.is_expired(self.engine_color):
            self.time_forfeit = True
            self.last_error = "AI total clock expired during search"
            return None, None

        # Cancelled or forfeited searches must never advance the move count.
        self._move_count += 1
        child = board.apply(self.last_result.move)
        self._history.append(hash_board(child))
        self._last_observed_counts = (child.count(Color.BLACK), child.count(Color.RED))
        self._no_capture_plies = 0 if self.last_result.move.is_capture else self._no_capture_plies + 1

        start = self.last_result.move.start
        end = self.last_result.move.end
        start_chess = chess_board.chess_locs[start[0] + 2][start[1] + 2]
        end_chess = chess_board.chess_locs[end[0] + 2][end[1] + 2]
        return start_chess, end_chess

    def diagnostics(self) -> dict[str, int | float | bool | str | None]:
        result = self.last_result
        remaining_ms = self.clock.remaining_ms(self.engine_color) if self.clock is not None else None
        return {
            "source": self.searcher.stats.source if result and not self.used_fallback else "search",
            "depth": result.depth if result else 0,
            "target_depth": self.last_target_depth,
            "elapsed_ms": result.elapsed_ms if result else 0.0,
            "nodes": result.nodes if result else 0,
            "timed_out": result.timed_out if result else False,
            "fallback": self.used_fallback,
            "budget_ms": self.last_budget_ms,
            "remaining_ms": remaining_ms,
            "time_forfeit": self.time_forfeit,
        }

    def reset_game_state(self) -> None:
        """Reset the 15+0 clock and repetition context for a new UI game."""
        self._history.clear()
        self._move_count = 0
        self.last_result = None
        self.last_target_depth = self.max_depth
        self.last_budget_ms = self.time_ms
        self.last_error = ""
        self.used_fallback = False
        self.time_forfeit = False
        self._last_observed_counts = None
        self._no_capture_plies = 0
        if self.total_time_ms > 0:
            self.clock = TotalClock(initial_ms=self.total_time_ms)
        else:
            self.clock = None

    def _sync_observed_position(self, board: BoardState) -> None:
        """Add the current UI position before searching.

        The adapter is called only on this colour's turns, so the current
        board is the authoritative observation after the opponent's move.
        Comparing material counts lets the adapter keep the same no-capture
        counter as headless play without changing the legacy UI call sites.
        """
        current_hash = hash_board(board)
        counts = (board.count(Color.BLACK), board.count(Color.RED))
        if not self._history:
            self._history.append(current_hash)
        elif self._history[-1] != current_hash:
            if self._last_observed_counts is not None:
                if counts != self._last_observed_counts:
                    self._no_capture_plies = 0
                else:
                    self._no_capture_plies += 1
            self._history.append(current_hash)
        self._last_observed_counts = counts

    def sync_game_history(self, board: BoardState, hashes: list[int], no_capture_plies: int) -> None:
        """Seed either colour from the complete game, including the current position."""
        self._history = list(hashes)
        self._last_observed_counts = (board.count(Color.BLACK), board.count(Color.RED))
        self._no_capture_plies = no_capture_plies

    @staticmethod
    def _fallback_result(move, source: SearchResult | None = None) -> SearchResult:
        if source is None:
            return SearchResult(move, 0, 0, 0, 0.0, False)
        return replace(source, move=move)

    @staticmethod
    def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
        try:
            value = int(os.getenv(name, str(default)))
        except ValueError:
            value = default
        return max(minimum, min(maximum, value))

    @staticmethod
    def _to_engine_color(color) -> Color:
        rgb = (
            getattr(color, "r", None),
            getattr(color, "g", None),
            getattr(color, "b", None),
        )
        if rgb == (0, 0, 0):
            return Color.BLACK
        if rgb == (255, 0, 0):
            return Color.RED
        if rgb == (255, 255, 255):
            return Color.EMPTY

        text = str(color).lower()
        if "black" in text or text == "b":
            return Color.BLACK
        if "red" in text or text == "r":
            return Color.RED
        return Color.EMPTY
