"""Paired scores from the current player's perspective."""
from collections import Counter


_POINTS = {"loss": 0, "draw": 0.5, "win": 1}
_SCORES = (0, 0.5, 1, 1.5, 2)


def _sign_p(wins: int, losses: int) -> float | None:
    """Two-sided exact sign test, assuming independent non-tied pairs."""
    n = wins + losses
    if not n:
        return None
    # Sum binomial coefficients as integers to avoid rounding small tails
    # to zero. A tied count of wins and losses puts the centre in both tails.
    term = tail = 1
    for k in range(1, min(wins, losses) + 1):
        term = term * (n - k + 1) // k
        tail += term
    return min(1.0, 2 * tail / (1 << n))


def summarize_pairs(games: list[dict]) -> dict:
    """Summarize adjacent games with one opening and swapped colours.

    Every game contributes to colour and reason counts. Only pairs with two
    adjudicated games contribute to the score and the sign test. A checkpoint
    may end after the first game of a pair.
    """
    colors = {color: dict.fromkeys((*_POINTS, "unresolved"), 0) for color in ("black", "red")}
    reasons = Counter()
    scores = Counter()
    unresolved = 0
    for i, game in enumerate(games):
        if {game["black"], game["red"]} != {"current", "opponent"}:
            raise ValueError(f"invalid roles in game {i + 1}")
        color = "black" if game["black"] == "current" else "red"
        if game["result"] not in colors[color]:
            raise ValueError(f"invalid result in game {i + 1}")
        colors[color][game["result"]] += 1
        reasons[game["reason"]] += 1
        if i % 2 == 0:
            continue
        first = games[i - 1]
        if (first["black"] == game["black"]
                or tuple(first["opening"]) != tuple(game["opening"])):
            raise ValueError(f"games {i} and {i + 1} must swap colours on the same opening")
        if "unresolved" in (first["result"], game["result"]):
            unresolved += 1
        else:
            scores[_POINTS[first["result"]] + _POINTS[game["result"]]] += 1

    count = sum(scores.values())
    points = sum(score * n for score, n in scores.items())
    wins, losses = scores[1.5] + scores[2], scores[0] + scores[0.5]
    return {
        "scored_pairs": count,
        "unresolved_pairs": unresolved,
        "unpaired_games": len(games) % 2,
        "score_rate": points / (2 * count) if count else None,
        "pair_scores": {str(score): scores[score] for score in _SCORES},
        "sign_test": {"wins": wins, "ties": scores[1], "losses": losses,
                      "p_two_sided": _sign_p(wins, losses)},
        "by_color": colors,
        "reasons": dict(reasons),
    }
