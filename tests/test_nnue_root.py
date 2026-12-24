"""Equivalence of the root shortcut against exhaustive legal move scoring."""
import random
import unittest
from engine import BoardState,Color,nnue
from engine.search import _winning_root,Searcher

def boards():
    rng=random.Random(783212)
    yield BoardState.initial()
    for i in range(480):
        n=rng.randint(2,35)
        red=rng.randint(1,n-1)
        cells=list('B'*(n-red)+'R'*red+'.'*(36-n))
        rng.shuffle(cells)
        yield BoardState.from_rows([''.join(cells[j:j+6]) for j in range(0,36,6)],Color.BLACK if i%2 else Color.RED)

class RootTests(unittest.TestCase):
    def test_bitboard_win_and_lazy_timeout_choice(self):
        rng=random.Random(76932)
        ai=Searcher(nnue=True,eval_weights=nnue.BASE)
        tested=wins=0
        for i,board in enumerate(boards()):
            legal=board.legal_moves()
            if board.outcome() or not legal:continue
            old=next(((i,m) for i,m in enumerate(legal,1) if board.apply(m).winner()==board.side_to_move),(0,None))
            self.assertEqual(_winning_root(board,legal),old)
            if old[0]:
                wins+=1
                continue
            ai._root_opening_bonuses={m:rng.randint(-30,30) for m in legal} if i%2 else {}
            ai.history={m:rng.randrange(18) for m in legal} if i%4 else {}
            ai.reply_capture_penalty_scale=(0.,.4,1.,1.75)[i%4]
            recent=tuple(legal[:3]) if i%3 else ()
            reference=ai._order_moves(board,legal,None,depth=1,recent_moves=recent,opening_bonuses=ai._root_opening_bonuses)
            self.assertEqual(ai._root_fallback(board,legal,recent),reference[0])
            tested+=1
        self.assertGreater(tested,200)
        self.assertGreater(wins,0)
