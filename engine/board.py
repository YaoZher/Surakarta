from __future__ import annotations

from dataclasses import InitVar, dataclass, field
from enum import IntEnum
from typing import NamedTuple

from .move import Coord, Move


class Color(IntEnum):
    EMPTY = 0
    BLACK = 1
    RED = 2


class Outcome(NamedTuple):
    winner: Color | None
    reason: str


def opponent(color: Color) -> Color:
    if color == Color.BLACK:
        return Color.RED
    if color == Color.RED:
        return Color.BLACK
    raise ValueError("empty squares do not have an opponent")


_CHAR_TO_COLOR = {
    ".": Color.EMPTY,
    "0": Color.EMPTY,
    "B": Color.BLACK,
    "R": Color.RED,
}
_COLOR_TO_CHAR = {
    Color.EMPTY: ".",
    Color.BLACK: "B",
    Color.RED: "R",
}

# Row-major bit 0 is A1 and bit 35 is F6. No padding between rows.
SQUARE_BITS = tuple(tuple(1 << (6 * r + c) for c in range(6)) for r in range(6))
BOARD_MASK = (1 << 36) - 1


@dataclass(frozen=True, slots=True)
class BoardState:
    cells: tuple[tuple[Color, ...], ...]
    side_to_move: Color = Color.BLACK
    ply: int = 0
    black_bits: int = field(init=False, repr=False, compare=False)
    red_bits: int = field(init=False, repr=False, compare=False)
    _move_bits: InitVar[tuple[int, int] | None] = field(default=None, kw_only=True)

    def __post_init__(self, _move_bits: tuple[int, int] | None) -> None:
        # Direct construction and dataclasses.replace rebuild from the cells.
        # Only apply() already knows the updated pair without scanning 36 squares.
        if _move_bits is None:
            black = red = 0
            for row, bits in zip(self.cells, SQUARE_BITS):
                for piece, bit in zip(row, bits):
                    if piece == Color.BLACK:
                        black |= bit
                    elif piece == Color.RED:
                        red |= bit
        else:
            black, red = _move_bits
        object.__setattr__(self, "black_bits", black)
        object.__setattr__(self, "red_bits", red)

    def bits(self, color: Color) -> int:
        if color == Color.BLACK:
            return self.black_bits
        if color == Color.RED:
            return self.red_bits
        if color == Color.EMPTY:
            return BOARD_MASK ^ (self.black_bits | self.red_bits)
        return 0

    @classmethod
    def initial(cls) -> BoardState:
        return cls.from_rows(
            [
                "BBBBBB",
                "BBBBBB",
                "......",
                "......",
                "RRRRRR",
                "RRRRRR",
            ],
            side_to_move=Color.BLACK,
        )

    @classmethod
    def from_rows(cls, rows: list[str] | tuple[str, ...], side_to_move: Color) -> BoardState:
        if len(rows) != 6:
            raise ValueError("Surakarta board must have exactly 6 rows")
        parsed: list[tuple[Color, ...]] = []
        for row in rows:
            if len(row) != 6:
                raise ValueError("Surakarta board rows must have exactly 6 columns")
            parsed.append(tuple(_CHAR_TO_COLOR[ch] for ch in row))
        if side_to_move not in (Color.BLACK, Color.RED):
            raise ValueError("side_to_move must be BLACK or RED")
        return cls(tuple(parsed), side_to_move)

    def to_rows(self) -> list[str]:
        return ["".join(_COLOR_TO_CHAR[cell] for cell in row) for row in self.cells]

    def at(self, coord: Coord) -> Color:
        row, col = coord
        return self.cells[row][col]

    def count(self, color: Color) -> int:
        return self.bits(color).bit_count()

    def legal_moves(self, color: Color | None = None) -> list[Move]:
        from .rules import generate_legal_moves

        return generate_legal_moves(self, self.side_to_move if color is None else color)

    def legal_captures(self, color: Color | None = None) -> list[Move]:
        from .rules import generate_legal_captures

        return generate_legal_captures(self, self.side_to_move if color is None else color)

    def apply(self, move: Move) -> BoardState:
        sr, sc = move.start
        r, c = move.end
        if sr < 0 or sc < 0 or r < 0 or c < 0:
            raise IndexError("negative board coordinate")
        moving = self.cells[sr][sc]
        if moving != self.side_to_move:
            raise ValueError("move start does not contain the side to move")
        target = self.cells[r][c]
        if move.is_capture:
            if target != opponent(moving):
                raise ValueError("capture target must contain an opponent piece")
        elif target != Color.EMPTY:
            raise ValueError("quiet move target must be empty")

        # Unchanged rows are immutable and can be shared by sibling nodes.
        rows = list(self.cells)
        source = SQUARE_BITS[sr][sc]
        rows[sr] = rows[sr][:sc] + (Color.EMPTY,) + rows[sr][sc + 1:]
        dest = SQUARE_BITS[r][c]
        rows[r] = rows[r][:c] + (moving,) + rows[r][c + 1:]
        if moving == Color.BLACK:
            masks = (self.black_bits ^ source ^ dest, self.red_bits & ~dest)
            next_side = Color.RED
        else:
            masks = (self.black_bits & ~dest, self.red_bits ^ source ^ dest)
            next_side = Color.BLACK
        return BoardState(tuple(rows), next_side, self.ply + 1, _move_bits=masks)

    def outcome(
        self, *, occurrences: int = 1, no_capture_plies: int = 0, no_capture_limit: int = 80,
    ) -> Outcome | None:
        """Apply room v1 rules. Occurrences include this board and its side to move."""
        if not self.black_bits:
            return Outcome(Color.RED if self.red_bits else None, "no_pieces")
        if not self.red_bits:
            return Outcome(Color.BLACK, "no_pieces")
        from .rules import has_quiet_move

        empty = BOARD_MASK ^ (self.black_bits | self.red_bits)
        if not has_quiet_move(self.bits(self.side_to_move), empty) and not self.legal_captures():
            return Outcome(opponent(self.side_to_move), "no_legal_moves")
        if occurrences >= 3:
            return Outcome(None, "threefold_repetition")
        if no_capture_limit > 0 and no_capture_plies >= no_capture_limit:
            return Outcome(None, f"no_capture_{no_capture_limit}")
        return None

    def is_terminal(self) -> bool:
        return self.outcome() is not None

    def winner(self) -> Color | None:
        outcome = self.outcome()
        return outcome.winner if outcome else None
