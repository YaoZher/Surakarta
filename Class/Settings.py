from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SETTINGS_PATH = PROJECT_ROOT / "output" / "ui_settings.json"

# The previous release shipped this file even when no preferences were saved.
_SHIPPED_SETTINGS = {"depth": 5, "time_ms": 5_000, "total_time_ms": 900_000,
                     "eval_profile": "paper_2022"}

DEPTH_OPTIONS = tuple(range(1, 13))
TIME_OPTIONS_MS = (100, 250, 500, 1_000, 2_000, 3_000, 5_000, 10_000, 15_000, 20_000)
MAX_TOTAL_CLOCK_MS = 120 * 60_000
CLOCK_OPTIONS_MS = (0, *(minute * 60_000 for minute in range(1, 121)))
PROFILE_OPTIONS = ("baseline", "candidate_016", "solid", "paper_2022", "tuned_2026")
DEFAULT_PROFILE = "tuned_2026"

# Presets only change search effort. The match clock, evaluation profile and
# endgame preference belong to the player and survive preset changes.
STRENGTH_PRESETS = {
    "light": (3, 500),
    "balanced": (5, 5_000),
    "deep": (7, 10_000),
}


@dataclass(frozen=True, slots=True)
class AISettings:
    """User-facing AI controls shared by the Pygame UI and SearchAI."""

    depth: int = 12
    time_ms: int = 10_000
    total_time_ms: int = 900_000
    eval_profile: str = DEFAULT_PROFILE
    endgame_bonus: bool = True
    use_lmr: bool = False
    dynamic_depth: bool = True
    master: bool = True
    nnue: bool = True

    def __post_init__(self):
        # The model is a correction to tuned_2026, including for older settings
        # files that selected another evaluation profile before NNUE existed.
        object.__setattr__(self, "nnue", self.nnue is True and self.eval_profile == DEFAULT_PROFILE)

    @property
    def profile_label(self) -> str:
        return self.eval_profile + (" + NNUE" if self.nnue else "")

    @property
    def preset(self) -> str | None:
        return next((key for key, values in STRENGTH_PRESETS.items()
                     if values == (self.depth, self.time_ms)), None)

    def with_preset(self, key: str) -> AISettings:
        depth, time_ms = STRENGTH_PRESETS[key]
        return replace(self, depth=depth, time_ms=time_ms)

    def normalized(self) -> AISettings:
        depth = min(DEPTH_OPTIONS, key=lambda value: abs(value - int(self.depth)))
        time_ms = min(TIME_OPTIONS_MS, key=lambda value: abs(value - int(self.time_ms)))
        requested_clock = int(self.total_time_ms)
        total_time_ms = (0 if requested_clock <= 0 else 900_000 if requested_clock < 60_000
                         else min(MAX_TOTAL_CLOCK_MS, round(requested_clock / 60_000) * 60_000))
        profile = self.eval_profile if self.eval_profile in PROFILE_OPTIONS else DEFAULT_PROFILE
        return replace(
            self,
            depth=depth,
            time_ms=time_ms,
            total_time_ms=total_time_ms,
            eval_profile=profile,
            endgame_bonus=self.endgame_bonus if isinstance(self.endgame_bonus, bool) else True,
            use_lmr=self.use_lmr is True and self.master is not True,
            dynamic_depth=self.dynamic_depth is True,
            master=self.master is True,
        )

    def to_dict(self) -> dict[str, int | str]:
        value = self.normalized()
        return {
            "depth": value.depth,
            "time_ms": value.time_ms,
            "total_time_ms": value.total_time_ms,
            "eval_profile": value.eval_profile,
            "endgame_bonus": value.endgame_bonus,
            "use_lmr": value.use_lmr,
            "dynamic_depth": value.dynamic_depth,
            "master": value.master,
            "nnue": value.nnue,
        }

    @classmethod
    def from_dict(cls, payload: object) -> AISettings:
        defaults = cls()
        if not isinstance(payload, dict):
            return defaults

        def read_int(key: str, default: int) -> int:
            try:
                return int(payload.get(key, default))
            except (TypeError, ValueError, OverflowError):
                return default

        use_lmr = payload.get("use_lmr") is True
        return cls(
            depth=read_int("depth", defaults.depth),
            time_ms=read_int("time_ms", defaults.time_ms),
            total_time_ms=read_int("total_time_ms", defaults.total_time_ms),
            eval_profile=str(payload.get("eval_profile", defaults.eval_profile)),
            endgame_bonus=payload.get("endgame_bonus", defaults.endgame_bonus),
            use_lmr=use_lmr,
            dynamic_depth=payload.get("dynamic_depth", defaults.dynamic_depth) is True,
            master=payload.get("master", defaults.master and not use_lmr) is True,
            nnue=payload.get("nnue", defaults.nnue) is True,
        ).normalized()

    @classmethod
    def load(cls, path: Path | None = None) -> AISettings:
        path = path or SETTINGS_PATH
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return cls()
        return cls() if payload == _SHIPPED_SETTINGS else cls.from_dict(payload)

    def save(self, path: Path | None = None) -> None:
        path = path or SETTINGS_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self.normalized().to_dict(), ensure_ascii=True, indent=2) + "\n",
            encoding="utf-8",
        )
