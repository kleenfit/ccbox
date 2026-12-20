"""Counterexamples to the diagnostic's live sampling invariants, never release fixtures."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parent))
from native_public import validate, Refused


class Public(unittest.TestCase):
    def setUp(self):
        self.expected=("rt","run","did")
        self.sample=dict(started=1,ended=2,nonce="fresh")
        self.row=dict(runtime="rt",run="run",dispatch="did",owner="did",endpoint="rt",
                      coordinator="D",manager="D",generation=2,reader=2,worker="W",live=True,
                      instance="p",workerInstance="p",container="cid",original="cid",owned=True,
                      resource="resource",recorded="resource",count=1,version="cli",
                      tree="checkout",engine="engine",start="t",image="sha",task="1",managerInstance="d",
                      registry="reg",list="all")

    def check(self, now=3, nonce="fresh", **changes):
        row=dict(self.row,**changes)
        return validate(dict(self.sample,observations=[row,row]),self.expected,nonce,now)

    def test_expired_or_replayed(self):
        self.assertEqual(self.check(),self.row)
        for kwargs in (dict(now=62),dict(now=0),dict(nonce="old")):
            with self.assertRaises(Refused):
                self.check(**kwargs)

    def test_wrong_scope_or_changed_ownership(self):
        for k in ("runtime","run","dispatch","endpoint","owner","coordinator","workerInstance",
                  "container","resource","reader","owned","live"):
            with self.subTest(k=k), self.assertRaises(Refused):
                self.check(**{k:"other"})

    def test_missing_fields(self):
        for k in self.row:
            row=self.row.copy()
            del row[k]
            with self.subTest(k=k), self.assertRaises((KeyError,Refused)):
                validate(dict(self.sample,observations=[row,row]),self.expected,"fresh",3)

    def test_switch_mid_sample(self):
        for k in ("owner","registry","generation","worker","engine","list","start"):
            with self.subTest(k=k), self.assertRaises(Refused):
                validate(dict(self.sample,observations=[self.row,dict(self.row,**{k:"changed"})]),
                         self.expected,"fresh",3)


if __name__=="__main__":
    unittest.main()
