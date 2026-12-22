"""Use identical search options in local games and device measurements."""
import os
from pathlib import Path

from engine.eval_config import get_eval_weights
from engine.opening_book import OpeningBook
from engine.search import Searcher


def local_searcher(profile: str, *, use_lmr=False, cancelled=None) -> Searcher:
    book = os.getenv("SURAKARTA_OPENING_BOOK", "")
    backend = "python" if os.getenv("SURAKARTA_ENGINE", "").lower() == "python" else "auto"
    return Searcher(
        eval_weights=get_eval_weights(profile),
        opening_book=OpeningBook.load(book) if book and Path(book).is_file() else None,
        backend=backend, use_lmr=use_lmr, cancelled=cancelled,
    )
