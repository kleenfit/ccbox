"""Mac Owner read commands must not perform the writer's stale sweep."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture
from test_org_lineage import team
import org_state as db
import org_cli as cli
import lead_ui
from worktree_host import Refused


class Observing(unittest.TestCase):
    def setUp(self):
        self.home = new_fixture()
        env = patch.dict(os.environ, dict(HOME=str(self.home), TMPDIR=str(self.home),
                                          PATH="/usr/bin:/bin", CCBOX_ORCA_BIN="/usr/bin/false",
                                          CCBOX_ORCA_DOCKER="/usr/bin/false"),clear=True)
        env.start()
        self.addCleanup(env.stop)

    def owner(self,*args):
        buf=StringIO()
        with redirect_stdout(buf):
            cli.main("owner",*args)
        return json.loads(buf.getvalue())

    def test_empty_home(self):
        for args in (("list",),("audit",),("recovery",),("profile","codex"),("defaults",),("requests",)):
            self.owner(*args)
            self.assertEqual([],list(self.home.iterdir()))

    def seed(self):
        s,d,l,w=team()
        for r in (d,l,w):
            r.update(priv=str(self.home),pid=99999999,cid="a"*64)
        db.commit(s)
        (self.home/"team-unread").touch()
        return s

    def test_lists_and_ui_never_sweep_or_touch_hints(self):
        self.seed()
        def files():
            return [(p,p.read_bytes(),p.stat().st_mtime_ns) for p in self.home.rglob("*") if p.is_file()]
        before=files()
        def visit(load,*args,recovery,recover):
            load()
            recovery()
        with patch.object(cli,"stale",side_effect=AssertionError("write")), \
                patch.object(db,"commit",side_effect=AssertionError("commit")), \
                patch.object(lead_ui,"run",visit):
            cli.ui()
            self.owner("recovery","--all")
            self.owner("list")
            self.owner("audit")
            self.owner("handover","D")
        self.assertEqual(before,files())

    def test_reader_releases_lock_and_detects_same_version_change(self):
        self.seed()
        def query(s):
            import fcntl
            fd=os.open(self.home/".config/ccbox/team",os.O_RDONLY)
            try:
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            finally:
                os.close(fd)
            with self.assertRaises(Refused):
                db.commit(s)
            p=self.home/".config/ccbox/team/registry.json"
            other=json.loads(p.read_bytes())
            other["sessions"]["W"]["busy"]=True
            p.write_text(json.dumps(other))
        with self.assertRaisesRegex(Refused,"变化"):
            cli.observe(query)

    def test_write_still_sweeps(self):
        self.seed()
        self.owner("defaults","all","worker")
        with db.locked() as s:
            self.assertEqual("lost",s["sessions"]["D"]["status"])


if __name__ == "__main__":
    unittest.main()
