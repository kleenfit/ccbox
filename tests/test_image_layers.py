"""Synthetic docker save streams only. All tars, including compressed layers, stay in memory."""
import gzip
import hashlib
from io import BytesIO
from pathlib import Path
import subprocess
import sys
import tarfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1] / "lib"))
import image_layers as layers


IID = "sha256:" + "a" * 64
AGY = layers.ROOTS["agy"]
CLAUDE = layers.ROOTS["claude"]
BIN, PACKAGE = (s[1:] for s in CLAUDE)
ENTRY = PACKAGE + "/bin/claude.exe"


def sha(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def member(path, data=b"", kind=tarfile.REGTYPE, target="", mode=0o755, uid=0, gid=0, pax=None):
    obj = tarfile.TarInfo(path)
    obj.size, obj.mode, obj.uid, obj.gid = len(data), mode, uid, gid
    obj.type, obj.linkname, obj.pax_headers = kind, target, pax or {}
    return obj, data


def directory(path, **kw):
    return member(path, kind=tarfile.DIRTYPE, **kw)


def link(path, target):
    return member(path, kind=tarfile.SYMTYPE, target=target, mode=0o777)


def archive(*items):
    raw = BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as output:
        for obj, data in items:
            output.addfile(obj, BytesIO(data))
    return raw.getvalue()


def blob(data):
    return member("blobs/sha256/" + sha(data)[7:], data)


class Layers(unittest.TestCase):
    def check(self, raw, roots=CLAUDE):
        layers._verify(BytesIO(archive(blob(raw))), [sha(raw)], roots)

    def test_gzip_oci_and_uncompressed_legacy_use_diff_ids_in_any_order(self):
        old = archive(member("home/dev/unrelated", b"base layer"))
        layer = archive(directory("usr/"), directory("usr/local"), directory(PACKAGE, pax={"mtime": "1.123"}),
                        member(PACKAGE + "/.wh..wh..opq", mode=0),
                        member(PACKAGE + "/.wh.old"), member(ENTRY, b"new"),
                        member(PACKAGE + "/node_modules/native", kind=tarfile.LNKTYPE, target=ENTRY),
                        link(PACKAGE + "/bin/alias", "../bin/claude.exe"),
                        link(BIN, "/" + ENTRY))
        more = archive(member(PACKAGE + "/node_modules/" + "a" * 160, b"x" * 600000))
        packed = gzip.compress(more)
        saved = archive(blob(b"{}"), blob(old), blob(packed), member("b" * 64 + "/layer.tar", layer),
                        member("manifest.json", b"[]"))
        layers._verify(BytesIO(saved), [sha(layer), sha(more)], CLAUDE)
        for ids in ([sha(layer), sha(old)], [sha(packed)], [IID]):
            with self.assertRaises(ValueError):
                layers._verify(BytesIO(saved), ids, CLAUDE)
        self.check(archive(member("./usr/local/bin/agy", b"agy")), AGY)
        codex = layers.ROOTS["codex"]
        self.check(archive(link("usr/local/bin/codex", "../lib/node_modules/@openai/codex/bin/codex.js"),
                           member(codex[1][1:] + "/bin/codex.js")), codex)
        cursor = "opt/cursor-agent/versions/2026.12.10-abcdef0/cursor-agent"
        self.check(archive(directory("opt"), member(cursor), link("usr/local/bin/cursor-agent", "/" + cursor)),
                   layers.ROOTS["cursor"])

    def test_rejects_other_roots_parent_changes_whiteouts_and_specials(self):
        for invalid in (
                member("home/dev/.claude/settings.json"), member("usr/local/bin/codex"),
                member(PACKAGE + "-other/main"), member(PACKAGE + "/../other"),
                member("/" + ENTRY), member(PACKAGE + "//other"), member("usr/local/bin/.wh.codex"),
                member("usr/local/.wh.bin"), member("usr/local/bin/.wh..wh..opq"),
                member(PACKAGE + "/.wh..."), member(PACKAGE + "/.wh.bad", b"x"),
                directory("usr/local", mode=0o777), directory("usr/local/bin", uid=1000),
                directory("usr/local", mode=0o700), directory(PACKAGE, gid=1000),
                link("usr/local", "/" + ENTRY), member(PACKAGE + "/bad", uid=1000),
                member(PACKAGE + "/bad", mode=0o4755), member(PACKAGE + "/bad", mode=0o666),
                member(PACKAGE + "/bad", kind=tarfile.FIFOTYPE),
                member(PACKAGE + "/bad", kind=tarfile.CHRTYPE),
                member(PACKAGE + "/bad", pax={"SCHILY.xattr.security.capability": "unsafe"}),
                member(PACKAGE + "/bad", pax={"path": "home/dev/unrelated"})):
            with self.subTest(member=invalid[0].name), self.assertRaises(ValueError):
                self.check(archive(member(ENTRY), invalid))

    def test_rejects_unexpected_links_duplicates_and_writes_through_links(self):
        path = PACKAGE + "/bin/alias"
        for items in (
                [link(BIN, "/usr/local/bin/codex")],
                [link(BIN, "/" + PACKAGE + "/other")],
                [link(path, "../../../other")],
                [link(path, "/" + PACKAGE + "-extra/file")],
                [member(path, kind=tarfile.LNKTYPE, target="usr/local/bin/codex")],
                [member(path, kind=tarfile.LNKTYPE, target=PACKAGE + "/unknown")],
                [link(path, "claude.exe"), member(path + "/child")],
                [member(path + "/child"), link(path, "claude.exe")],
                [member(ENTRY)]):
            with self.subTest(items=items), self.assertRaises(ValueError):
                self.check(archive(member(ENTRY), *items))
        with self.assertRaises(ValueError):
            self.check(archive(link("usr/local/bin/agy", "/home/dev/agy")), AGY)

    def test_truncated_corrupt_and_hidden_payloads_fail_closed(self):
        clean = archive(member(ENTRY, b"ok"))
        for bad in (clean[:1024], clean + archive(member("home/dev/other")),
                    clean[:1024] + b"x" * 512 + clean[1536:], clean[:-1]):
            with self.assertRaises(ValueError):
                self.check(bad)
        for bad in (archive(blob(gzip.compress(clean)[:-3])), archive(blob(clean))[:1200]):
            with self.assertRaises(ValueError):
                layers._verify(BytesIO(bad), [sha(clean)], CLAUDE)
        with patch.object(layers.time, "monotonic", side_effect=[1, 302]), self.assertRaises(TimeoutError):
            layers._verify(BytesIO(archive(blob(clean))), [sha(clean)], CLAUDE)

    @patch.object(layers.threading, "Timer")
    @patch.object(layers.subprocess, "Popen")
    def test_four_client_batch_checks_inspected_order_in_one_export(self, popen, timer):
        codex = layers.ROOTS["codex"]
        cursor = layers.ROOTS["cursor"]
        raw = [
            archive(directory("usr/"), member(ENTRY, b"claude"), link(BIN, "/" + ENTRY)),
            archive(directory("usr/"), member(codex[1][1:] + "/bin/codex.js", b"codex")),
            archive(directory("usr/"), member(AGY[0][1:], b"agy")),
            archive(directory("opt/"), member(cursor[1][1:] + "/cli", b"cursor")),
        ]
        ids = [sha(layer) for layer in raw]
        scopes = [CLAUDE, codex, AGY, cursor]
        saved = archive(blob(gzip.compress(raw[2])), blob(archive(member("etc/base"))),
                        blob(raw[1]), blob(raw[3]), member("legacy/layer.tar", raw[0]))
        child = popen.return_value.__enter__.return_value
        child.stdout = BytesIO(saved)
        child.wait.return_value = child.poll.return_value = 0
        layers.verify_batch_layers(IID, ids, scopes)
        popen.assert_called_once_with(["docker", "image", "save", IID], stdin=subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        timer.assert_called_once_with(300, child.kill)
        for wrong in (ids[::-1], ids[:-1] + [IID]):
            child.stdout = BytesIO(saved)
            with self.assertRaises(ValueError):
                layers.verify_batch_layers(IID, wrong, scopes)

    @patch.object(layers.subprocess, "Popen")
    def test_batch_requires_exact_unique_layer_and_scope_counts_before_export(self, popen):
        ids = [IID, "sha256:" + "b" * 64]
        for digests, scopes in (
                ([], []), (ids, [CLAUDE]), (ids[:1], [CLAUDE, AGY]),
                (ids, [CLAUDE, CLAUDE]), ([IID, IID], [CLAUDE, AGY]),
                (ids, [CLAUDE, ("/",)]), (ids, [CLAUDE, CLAUDE + AGY]),
                (ids, CLAUDE), ([IID, "bad"], [CLAUDE, AGY])):
            with self.subTest(digests=digests, scopes=scopes), self.assertRaises(ValueError):
                layers.verify_batch_layers(IID, digests, scopes)
        popen.assert_not_called()

    def test_batch_rejects_cross_client_paths_links_and_whiteouts(self):
        codex = layers.ROOTS["codex"]
        other = codex[1][1:] + "/bin/codex.js"
        first = archive(member(other, b"codex"))
        for bad in (member(other), link(PACKAGE + "/alias", "/" + other),
                    member(PACKAGE + "/alias", kind=tarfile.LNKTYPE, target=other),
                    member("usr/local/bin/.wh.codex"), directory(codex[1][1:]),
                    member(PACKAGE + "/alias", kind=tarfile.LNKTYPE, target=PACKAGE + "/missing")):
            second = archive(directory("usr/"), bad, member(ENTRY, b"claude"))
            saved = archive(blob(first), blob(second))
            with self.subTest(path=bad[0].name, kind=bad[0].type), self.assertRaises(ValueError):
                layers._verify(BytesIO(saved), [sha(first), sha(second)], [codex, CLAUDE])

    @patch.object(layers.threading, "Timer")
    @patch.object(layers.subprocess, "Popen")
    def test_export_is_fixed_read_only_and_failure_does_not_pass(self, popen, timer):
        raw = archive(member(ENTRY))
        saved = archive(blob(raw))
        for identifier, ids, roots in (("ccbox:latest", [sha(raw)], CLAUDE), (IID, [], CLAUDE),
                                        (IID, ["bad"], CLAUDE), (IID, [sha(raw)], ("/",))):
            with self.assertRaises(ValueError):
                layers.verify_layers(identifier, ids, roots)
        popen.assert_not_called()
        child = popen.return_value.__enter__.return_value
        child.stdout = BytesIO(saved)
        child.wait.return_value = child.poll.return_value = 0
        layers.verify_layers(IID, [sha(raw)], CLAUDE)
        popen.assert_called_once_with(["docker", "image", "save", IID], stdin=subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        timer.assert_called_once_with(300, child.kill)
        timer.return_value.start.assert_called_once_with()
        timer.return_value.cancel.assert_called_once_with()
        child.stdout = BytesIO(saved)
        child.wait.return_value = -9
        with self.assertRaises(RuntimeError):
            layers.verify_layers(IID, [sha(raw)], CLAUDE)
        child.stdout = BytesIO(b"")
        child.poll.return_value = None
        with self.assertRaises(ValueError):
            layers.verify_layers(IID, [sha(raw)], CLAUDE)
        child.kill.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
