"""Optional, opt-in DeepSeek chess player. No network activity at import time."""
from __future__ import annotations

from collections import Counter
from decimal import Decimal, InvalidOperation
import http.client
import json
import os
import threading
import time

from .board import BoardState, Color
from .move import Move
from .zobrist import hash_board

# Peak uncached CNY per million tokens, 2026-12-24. Ignore cache discounts.
# https://api-docs.deepseek.com/zh-cn/quick_start/pricing/
PRICES = {"deepseek-flash": (2, 8), "deepseek-v4-pro": (9, 27)}
HOST = "api.deepseek.com"
PROMPT_VERSION = 2
SYSTEM = (
    'Play Surakarta to win. Board columns A-F left to right, rows 1-6 top to bottom. '
    'B=black R=red .=empty. Move one step in any of 8 directions into empty space '
    'or capture the first enemy along an unblocked straight route through one or more '
    'corner arcs. Arcs connect the matching row and column counted from a corner '
    '(second line to second, third to third). Captures are optional. '
    'Win by eliminating or immobilizing the opponent. Threefold repetition including '
    'turn or reaching the quiet limit (0 = disabled) draws. Consider countercaptures and future threats. '
    'Each legal move is listed as from-square + to-square mapped to an integer ID. '
    'Choose exactly one ID in the captures or steps dictionary. '
    'Return only JSON with the chosen integer, e.g. {"move":3}.'
)


class DeepSeekError(RuntimeError):
    """Only pass stable, safe codes to the UI. Never forward an API body or a key."""
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _notation(move):
    return "".join(chr(65 + c) + str(r + 1) for r, c in (move.start, move.end))


def _single_move(pairs):
    # A duplicate key would otherwise silently select the final move.
    if len(pairs) != 1 or pairs[0][0] != "move":
        raise ValueError
    return dict(pairs)


def position(board: BoardState, quiet=0, history=(), quiet_limit=80):
    """Transmit rules and observable game state only. No evaluation or search order."""
    counts = Counter(history)
    if board.outcome(occurrences=counts[hash_board(board)] + 1, no_capture_plies=quiet,
                     no_capture_limit=quiet_limit):
        raise DeepSeekError("invalid_move")
    ordered = sorted(board.legal_moves(), key=_notation)
    legal = dict(enumerate(ordered, 1))
    payload = {
        "turn": "B" if board.side_to_move == Color.BLACK else "R",
        "rows": board.to_rows(),
        "quiet_plies": quiet,
        "quiet_limit": quiet_limit,
        "captures": {_notation(m): k for k, m in legal.items() if m.is_capture},
        "steps": {_notation(m): k for k, m in legal.items() if not m.is_capture},
        "repeats_on_move": {_notation(m): counts[h] + 1 for m in ordered
                            if counts[h := hash_board(board.apply(m))]},
    }
    return json.dumps(payload, separators=(",", ":")), legal


def _post(key, body, timeout):
    # Fixed HTTPS origin. No redirect following, tool calls or user-provided URLs.
    conn = http.client.HTTPSConnection(HOST, timeout=timeout)
    try:
        conn.request("POST", "/chat/completions", body, headers={
            "Content-Type": "application/json", "Authorization": "Bearer " + key,
        })
        response = conn.getresponse()
        if response.status != 200:
            raise DeepSeekError({401: "auth", 403: "auth", 402: "budget",
                                 429: "rate_limit", 400: "config"}.get(response.status, "network"))
        return json.loads(response.read(256 * 1024))
    except (OSError, http.client.HTTPException):
        raise DeepSeekError("network") from None
    except (ValueError, RecursionError):
        raise DeepSeekError("invalid_response") from None
    finally:
        conn.close()


class DeepSeekPlayer:
    """Thread-safe shared cost ceiling. Each request contains a single position."""

    def __init__(self, key: str, *, model="deepseek-flash", budget_cny=2,
                 thinking=False, timeout=30, transport=None):
        if not key or not key.isascii() or not key.isprintable() or " " in key:
            raise DeepSeekError("auth")
        try:
            limit = Decimal(str(budget_cny))
            if not limit.is_finite() or not 0 < limit <= 10000:
                raise DeepSeekError("config")
            self._cap = int(limit * 1_000_000)
        except (InvalidOperation, ValueError, OverflowError):
            raise DeepSeekError("config") from None
        if model not in PRICES or not 0 < timeout <= 120:
            raise DeepSeekError("config")
        self.model = model
        self.thinking = thinking
        self.timeout = timeout
        self._key = key
        self._transport = transport or _post
        self._lock = threading.Lock()
        self._spent = 0
        self._usage = Counter()

    @classmethod
    def from_env(cls):
        thinking = os.getenv("SURAKARTA_DEEPSEEK_THINKING") == "1"
        return cls(os.getenv("DEEPSEEK_API_KEY", "").strip(),
                   model=os.getenv("SURAKARTA_DEEPSEEK_MODEL", "deepseek-flash"),
                   budget_cny=os.getenv("SURAKARTA_DEEPSEEK_BUDGET_CNY", "2"),
                   thinking=thinking, timeout=120 if thinking else 30)

    @property
    def budget_cny(self):
        return self._cap / 1_000_000

    @property
    def spent_cny(self):
        with self._lock:
            return self._spent / 1_000_000

    def usage(self):
        with self._lock:
            return {**self._usage, "estimated_cny": self._spent / 1_000_000}

    def choose(self, board: BoardState, *, quiet=0, history=(), cancel=None, quiet_limit=80) -> Move:
        return self.decide(board, quiet=quiet, history=history, cancel=cancel, quiet_limit=quiet_limit)[0]

    def decide(self, board: BoardState, *, quiet=0, history=(), cancel=None, quiet_limit=80):
        """Return a validated move plus safe telemetry. Fail closed on any error."""
        if cancel is not None and cancel.is_set():
            raise DeepSeekError("cancelled")
        state, legal = position(board, quiet, history, quiet_limit)
        max_tokens = 8192 if self.thinking else 64
        payload = {
            "model": self.model, "max_tokens": max_tokens, "stream": False,
            "messages": [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": state}],
            "thinking": {"type": "enabled" if self.thinking else "disabled"},
            "response_format": {"type": "json_object"},
        }
        if self.thinking:
            payload["reasoning_effort"] = "low"
        else:
            payload["temperature"] = 0
        body = json.dumps(payload, separators=(",", ":")).encode()
        inp, out = PRICES[self.model]
        # Bound input conservatively by all ASCII request bytes plus message overhead.
        reserve = (len(body) + 512) * inp + max_tokens * out
        with self._lock:
            if self._spent + reserve > self._cap:
                raise DeepSeekError("budget")
            self._spent += reserve
            self._usage["requests"] += 1
        start = time.perf_counter()
        response = self._transport(self._key, body, self.timeout)
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        # Missing/ambiguous usage, including lost responses, retains full reservation.
        try:
            usage = response["usage"]
            prompt, completion = usage["prompt_tokens"], usage["completion_tokens"]
            if any(type(x) is not int or x < 0 for x in (prompt, completion)) or prompt == 0:
                raise ValueError
            cost = prompt * inp + completion * out
            with self._lock:
                self._spent += cost - reserve
                self._usage.update(prompt_tokens=prompt, completion_tokens=completion)
            if cancel is not None and cancel.is_set():
                raise DeepSeekError("cancelled")
            choice = response["choices"][0]
            if choice["finish_reason"] != "stop":
                raise DeepSeekError("invalid_response")
            parsed = json.loads(choice["message"]["content"], object_pairs_hook=_single_move)
            if not isinstance(parsed, dict) or set(parsed) != {"move"}:
                raise ValueError
            token = parsed["move"]
        except (KeyError, IndexError, AttributeError, TypeError, ValueError, RecursionError):
            raise DeepSeekError("invalid_response") from None
        if type(token) is not int or token not in legal:
            raise DeepSeekError("invalid_move")
        return legal[token], {"elapsed_ms": elapsed, "prompt_tokens": prompt,
                              "completion_tokens": completion, "estimated_cny": cost / 1_000_000}
