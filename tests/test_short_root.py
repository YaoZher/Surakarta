"""Guard the short-clock candidate rule without requiring a particular node speed."""
import ctypes as c
from time import perf_counter
from unittest import TestCase,skipUnless
from unittest.mock import patch
from engine import BoardState,native
from engine.nnue import BASE
from engine.search import Searcher,SearchLimits,SearchTimeout

class ShortRootTests(TestCase):
    def test_guard(self):
        moves=BoardState.initial().legal_moves()
        session=object.__new__(native.Session)
        session.legal=moves
        session.ptr=None
        a,b=map(native._encode,moves[:2])
        def try_data(values):
            def read(ptr,out,size):
                out[:]=values
                return size
            session.lib=type('MockApi',(),{'sa_root_progress':staticmethod(read)})
            return session.improvement(moves[0],100)
        self.assertIsNone(try_data((-1,0,-1,0)))
        self.assertIsNone(try_data((a,-200,-1,0)))
        self.assertIsNone(try_data((b,0,a,120)))
        self.assertIsNone(try_data((a,0,a,140)))
        self.assertIsNone(try_data((a,10,b,109)))
        self.assertEqual(try_data((a,-20,b,80)),(moves[1],80,100))
        with self.assertRaises(native.NativeError):try_data((a,10,9999,150))

    @skipUnless(native.LIBRARY.exists(),'Build native first')
    def test_reset(self):
        b=BoardState.initial()
        s=Searcher(backend='native',master=True,nnue=True,eval_weights=BASE,defensive_extension_limit=0)
        opts=SearchLimits(max_depth=3,time_ms=15000)
        s.search(b,opts)
        p=s._native
        out=(c.c_int*4)()
        self.assertEqual(p.lib.sa_root_progress(p.ptr,out,3),-1)
        self.assertEqual(p.lib.sa_root_progress(p.ptr,out,4),4)
        self.assertIn(native._decode(out[0]),b.legal_moves())
        with self.assertRaises(SearchTimeout):
            p.root(b,4,perf_counter()-1,opts,-800,800,None)
        self.assertEqual(p.lib.sa_root_progress(p.ptr,out,4),4)
        self.assertEqual(tuple(out),(-1,0,-1,0))

    @skipUnless(native.LIBRARY.exists(),'Build native first')
    def test_depth_and_clock_limits(self):
        b=BoardState.initial()
        a,alt=b.legal_moves()[:2]
        for ms,cut,master,cancel,accept in [(1000,6,True,False,True),(3000,6,True,False,False),
                (1000,5,True,False,False),(1000,6,False,False,False),(1000,6,True,True,False)]:
            def run(self,b,d,*args):
                if d==cut:raise SearchTimeout
                return 10,a
            s=Searcher(backend='native',master=master,nnue=True,eval_weights=BASE,
                defensive_extension_limit=0,cancelled=lambda:cancel)
            with patch.object(Searcher,'_root_search',run),patch.object(native.Session,'improvement',return_value=(alt,110,100)):
                r=s.search(b,SearchLimits(max_depth=8,time_ms=ms))
            self.assertTrue(r.timed_out)
            self.assertEqual(r.depth,cut-1)
            self.assertEqual(r.move,alt if accept else a)
            self.assertEqual(s.stats.replaced_move,a if accept else None)
            self.assertEqual(s.stats.root_gain,100 if accept else 0)
