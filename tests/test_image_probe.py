"""Exercise the image-side probe with an in-memory filesystem and no client process."""
from io import BytesIO
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).parents[1] / "lib"))
import image_probe as probe


class ImageProbe(unittest.TestCase):
    def setUp(self):
        nodes, links, data = {}, {}, {}

        class MemoryPath(PurePosixPath):
            def lstat(self):
                if self not in nodes:
                    raise FileNotFoundError(str(self))
                return nodes[self]

            def resolve(self, *, strict):
                if not strict:
                    raise AssertionError("resolution must reject broken links")
                self.lstat()
                target = self.parent / links[self] if self in links else self
                target.lstat()
                return target

            def iterdir(self):
                return (p for p in nodes if p.parent == self and p != self)

            def is_file(self):
                return stat.S_ISREG(self.lstat().st_mode)

            def open(self, mode):
                if mode != "rb":
                    raise AssertionError("unexpected write")
                return BytesIO(data[self])

        self.launch = MemoryPath("/image/bin/tool")
        self.root = MemoryPath("/image/lib/tool")
        self.main, self.alias = self.root / "main", self.root / "alias"
        self.outside = MemoryPath("/image/lib/tool-shadow/main")
        self.paths = [self.launch, self.root]
        for p in (*self.launch.parents, *self.root.parents, self.root):
            nodes[p] = SimpleNamespace(st_uid=0, st_mode=stat.S_IFDIR | 0o755)
        links.update({self.launch: str(self.main), self.alias: "main"})
        for p in links:
            nodes[p] = SimpleNamespace(st_uid=0, st_mode=stat.S_IFLNK | 0o777)
        for p in (self.main, self.outside, self.root / "other"):
            data[p] = b"abcd"
            nodes[p] = SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o755, st_size=len(data[p]))
        self.nodes, self.links, self.data = nodes, links, data
        self.access = Mock(return_value=True)
        self.run = Mock(return_value=SimpleNamespace(stdout=b"1.2.3\n", stderr=b""))
        fs = SimpleNamespace(fsencode=os.fsencode, readlink=links.__getitem__, X_OK=os.X_OK,
                             access=self.access, path=SimpleNamespace(lexists=nodes.__contains__))
        process = SimpleNamespace(run=self.run, DEVNULL=subprocess.DEVNULL)
        mocks = patch.multiple(probe, os=fs, subprocess=process, Path=MemoryPath)
        mocks.start()
        self.addCleanup(mocks.stop)

    def test_fingerprint_tracks_contents_permissions_and_links(self):
        version, stamp = probe.probe(self.paths, True)
        self.assertEqual(version, "1.2.3")
        self.assertRegex(stamp, "^[a-f0-9]{64}$")
        self.assertEqual(stamp, probe.fingerprint(self.paths))
        self.access.assert_called_once_with(self.launch, os.X_OK)
        self.run.assert_called_once_with([str(self.launch), "--version"], stdin=subprocess.DEVNULL,
                                         capture_output=True, timeout=30, check=True)
        self.data[self.main] = b"abce"
        self.assertNotEqual(stamp, probe.fingerprint(self.paths))
        self.data[self.main] = b"abcd"
        self.nodes[self.main].st_mode ^= 0o200
        self.assertNotEqual(stamp, probe.fingerprint(self.paths))
        self.nodes[self.main].st_mode ^= 0o200
        self.links[self.alias] = "other"
        self.assertNotEqual(stamp, probe.fingerprint(self.paths))

    def test_no_unsafe_owner_mode_or_special_file(self):
        for path in (self.launch, self.alias, self.root, self.main, self.launch.parent, self.root.parent):
            with self.subTest(path=path):
                info = self.nodes[path]
                with patch.object(info, "st_uid", 1000), self.assertRaises(ValueError):
                    probe.probe(self.paths, True)
                if path not in self.links:
                    for bit in (0o020, 0o002):
                        with patch.object(info, "st_mode", info.st_mode | bit), self.assertRaises(ValueError):
                            probe.probe(self.paths, True)
        self.nodes[self.root / "other"].st_mode = stat.S_IFIFO | 0o600
        with self.assertRaises(ValueError):
            probe.probe(self.paths, True)
        self.run.assert_not_called()

    def test_links_cannot_escape_or_dangle(self):
        for link in (self.launch, self.alias):
            with self.subTest(link=link):
                self.links[link] = str(self.outside)
                with self.assertRaises(ValueError):
                    probe.probe(self.paths, True)
                self.links[link] = "missing"
                with self.assertRaises((OSError, ValueError)):
                    probe.probe(self.paths, True)
                self.links[link] = str(self.main)
        self.run.assert_not_called()

    def test_missing_partial_and_nonexecutable_installations(self):
        self.access.return_value = False
        with self.assertRaises(ValueError):
            probe.probe(self.paths, False)
        self.access.return_value = True
        self.links[self.launch] = str(self.root)
        with self.assertRaises(ValueError):
            probe.probe(self.paths, False)
        del self.nodes[self.launch]
        with self.assertRaises((OSError, ValueError)):
            probe.probe(self.paths, False)
        del self.nodes[self.root]
        self.assertIsNone(probe.probe(self.paths, True))
        self.run.assert_not_called()

    def test_single_file_stderr_bad_output_and_process_errors(self):
        self.run.return_value = SimpleNamespace(stdout=b"", stderr=b"  1.2.3\n")
        self.assertEqual(probe.probe([self.main], False), ["1.2.3", None])
        self.assertEqual(probe.probe([self.main], True)[1], probe.fingerprint([self.main]))
        for bad in (b" ", b"x" * 513, b"\xff"):
            self.run.return_value = SimpleNamespace(stdout=bad, stderr=b"")
            with self.assertRaises(ValueError):
                probe.probe(self.paths, True)
        for error in (subprocess.TimeoutExpired("tool", 30), subprocess.CalledProcessError(2, "tool"),
                      PermissionError("denied")):
            self.run.side_effect = error
            with self.assertRaises(type(error)):
                probe.probe(self.paths, False)


if __name__ == "__main__":
    unittest.main()
