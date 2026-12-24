"""Verify uncompressed OCI diffIDs from a single docker image save stream. Never extract."""
import gzip
import hashlib
import io
import posixpath
import re
import subprocess
import tarfile
import threading
import time
import zlib

from image_sources import ROOTS, valid_version


_ID = r"sha256:[0-9a-f]{64}"
_BLOB = r"(?:blobs/sha256/[0-9a-f]{64}|(?:[A-Za-z0-9_-]+/)?layer\.tar)"
_CHUNK = 256 * 1024
_GIB = 1024 ** 3
_TIMEOUT = 300
_ZERO = bytes(512)


def _require(condition):
    if not condition:
        raise ValueError("Invalid or unsafe image layer")


class _Reader(io.RawIOBase):
    """A non-seeking view. The outer stream resumes exactly at the next member."""
    def __init__(self, source, size, deadline, digest=None):
        self.source, self.left, self.digest = source, size, digest
        self.deadline = deadline

    def readable(self):
        return True

    def readinto(self, buf):
        if time.monotonic() >= self.deadline:
            raise TimeoutError("Image verification timeout")
        data = self.source.read(min(len(buf), self.left))
        self.left -= len(data)
        if self.digest is not None:
            self.digest.update(data)
        buf[:len(data)] = data
        return len(data)


def _take(stream, size):
    data = stream.read(size)
    _require(len(data) == size)
    return data


def _pax(data):
    # BuildKit uses POSIX extended headers for long names and timestamps.
    values = {}
    while data:
        count, sep, _ = data.partition(b" ")
        _require(sep and count.isdigit() and len(count) <= 5)
        n = int(count)
        _require(len(count) + 3 < n <= len(data) and data[n - 1] == 10)
        key, eq, value = data[len(count) + 1:n - 1].partition(b"=")
        _require(eq and key not in values and key in
                 (b"path", b"linkpath", b"mtime", b"atime", b"ctime", b"uname", b"gname"))
        values[key] = value.decode("utf-8")
        data = data[n:]
    return values


def _members(stream):
    # Use the stdlib header/checksum decoder. Bound extensions before reading them,
    # disallow sparse files, and require an actual end marker with no hidden second tar.
    for _ in range(100000):
        block = _take(stream, 512)
        if block == _ZERO:
            _require(_take(stream, 512) == _ZERO)
            while True:
                tail = stream.read(_CHUNK)
                if not tail:
                    _require(stream.left > 0)
                    return
                _require(len(tail) % 512 == 0 and not tail.strip(b"\0"))
        item = tarfile.TarInfo.frombuf(block, "utf-8", "strict")
        if item.type == tarfile.XHDTYPE:
            _require(0 < item.size <= 16384)
            fields = _pax(_take(stream, item.size))
            _take(stream, -item.size % 512)
            item = tarfile.TarInfo.frombuf(_take(stream, 512), "utf-8", "strict")
            item.name = fields.get(b"path", item.name)
            item.linkname = fields.get(b"linkpath", item.linkname)
        _require(item.type in (b"0", b"\0", b"5", b"1", b"2") and 0 <= item.size <= stream.left)
        _require(item.isreg() or item.size == 0)
        part = _Reader(stream, item.size, stream.deadline)
        yield item, part
        remaining = part.left + (-item.size % 512)
        while remaining:
            remaining -= len(_take(stream, min(_CHUNK, remaining)))
    raise ValueError("Too many image members")


def _path(name):
    if name.startswith("./"):
        name = name[2:]
    _require(0 < len(name) <= 4096 and "\\" not in name and name.isprintable())
    parts = name.split("/")
    _require(len(parts) <= 128 and all(piece not in ("", ".", "..") for piece in parts))
    _require(not any(piece.startswith(".wh.") for piece in parts[:-1]))
    return "/" + name


def _launcher_target(roots, target):
    if roots == ROOTS["cursor"]:
        version = posixpath.basename(posixpath.dirname(target))
        return (valid_version("cursor", version) and
                target == f"{roots[-1]}/versions/{version}/cursor-agent")
    return target == roots[-1] + ("/bin/claude.exe" if roots == ROOTS["claude"] else "/bin/codex.js")


def _validator(roots):
    launcher, package = roots[0], roots[-1]
    parents = {"/"}
    for root in roots:
        while root != "/":
            root = posixpath.dirname(root)
            parents.add(root)

    def inside(path):
        return len(roots) == 2 and path.startswith(package + "/")

    def check(item, path, seen):
        directory, leaf = posixpath.split(path)
        if leaf.startswith(".wh."):
            _require(item.isreg() and not item.size)
            if leaf == ".wh..wh..opq":
                _require(len(roots) == 2 and (directory == package or inside(directory)))
            else:
                victim = leaf[4:]
                _require(victim not in ("", ".", "..") and not victim.startswith(".wh."))
                target = posixpath.join(directory, victim)
                _require(target in roots or inside(target))
        elif path in parents:
            _require(item.isdir() and item.mode == 0o755)
        else:
            _require(path in roots or inside(path))
            if path == launcher:
                _require(item.isreg() if len(roots) == 1 else item.issym())
            elif path == package:
                _require(item.isdir())
            if item.islnk():
                target = _path(item.linkname)
                _require(inside(target) and seen.get(target) in (b"0", b"\0"))
            if item.issym():
                link = item.linkname
                while link.startswith(("./", "../")):
                    step, _, link = link.partition("/")
                    if step == "..":
                        _require(directory != "/")
                        directory = posixpath.dirname(directory)
                        _require(path == launcher or directory == package or inside(directory))
                target = _path(posixpath.join(directory, link).removeprefix("/"))
                _require(inside(target))
                if path == launcher:
                    _require(_launcher_target(roots, target))
            return True
        return False

    return check


def _layer(stream, scopes, deadline):
    # Only the final uncompressed digest identifies the layer. Keep possible
    # client scopes separate while reading it, discarding each on its first
    # violation. A shared parent directory alone cannot identify a client.
    possible = {roots: _validator(roots) for roots in set(scopes)}
    changed = set()
    seen = {}
    total = 0
    digest = hashlib.sha256()
    for item, _ in _members(_Reader(stream, 4 * _GIB, deadline, digest)):
        name = item.name.removesuffix("/") if item.isdir() else item.name
        path = "/" if item.isdir() and name == "." else _path(name)
        total += len(path)
        _require(total < 8 * 1024 * 1024 and path not in seen)
        _require(item.uid == item.gid == 0 and 0 <= item.mode <= 0o777)
        _require(item.issym() or not item.mode & 0o022)
        for roots, check in tuple(possible.items()):
            try:
                if check(item, path, seen):
                    changed.add(roots)
            except ValueError:
                del possible[roots]
        _require(possible)
        seen[path] = item.type

    # Reject entries written through a link, regardless of header order.
    for path in seen:
        parent = posixpath.dirname(path)
        while parent != "/":
            _require(seen.get(parent, b"5") == b"5")
            parent = posixpath.dirname(parent)
    _require(len(possible) == 1)
    scope, = possible
    _require(scope in changed)
    return "sha256:" + digest.hexdigest(), scope


def _verify(stream, diff_ids, roots):
    # A save may put the manifest last. Match only the inspected, uncompressed
    # layer hashes. Names and order are not evidence, and base layers are unrelated.
    if roots in ROOTS.values():
        pending = dict.fromkeys(diff_ids, roots)
    else:
        _require(len(diff_ids) == len(roots))
        pending = dict(zip(diff_ids, roots))
        _require(len(pending) == len(diff_ids))
    deadline = time.monotonic() + _TIMEOUT
    for item, part in _members(_Reader(stream, 64 * _GIB, deadline)):
        if not pending or not item.isreg() or not re.fullmatch(_BLOB, item.name.removeprefix("./")):
            continue
        with io.BufferedReader(part) as blob:
            try:
                if blob.peek(2)[:2] == b"\x1f\x8b":
                    with gzip.GzipFile(fileobj=blob, mode="rb") as decoded:
                        result, scope = _layer(decoded, pending.values(), deadline)
                else:
                    result, scope = _layer(blob, pending.values(), deadline)
            except (ValueError, tarfile.TarError, EOFError, gzip.BadGzipFile, zlib.error):
                continue
            if pending.get(result) == scope:
                del pending[result]
    if pending:
        raise ValueError("Missing, damaged or out-of-scope candidate layer")


def verify_layers(iid, diff_ids, roots):
    """Verify all additional layers of a single-client candidate."""
    _require(roots in ROOTS.values())
    _export(iid, diff_ids, roots)


def verify_batch_layers(iid, diff_ids, roots_by_layer):
    """Bind each additional diff ID in inspected order to one client install RUN."""
    _require(isinstance(diff_ids, (list, tuple)) and isinstance(roots_by_layer, (list, tuple))
             and 0 < len(diff_ids) == len(roots_by_layer) <= len(ROOTS)
             and all(roots in ROOTS.values() for roots in roots_by_layer)
             and len(set(roots_by_layer)) == len(roots_by_layer))
    _require(all(isinstance(s, str) for s in diff_ids) and len(set(diff_ids)) == len(diff_ids))
    _export(iid, diff_ids, roots_by_layer)


def _export(iid, diff_ids, roots):
    """Verify a previously inspected image. Fail before running any candidate code."""
    _require(isinstance(iid, str) and re.fullmatch(_ID, iid))
    _require(isinstance(diff_ids, (list, tuple)) and 0 < len(diff_ids) <= 128
             and all(isinstance(s, str) and re.fullmatch(_ID, s) for s in diff_ids))
    try:
        with subprocess.Popen(["docker", "image", "save", iid], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
            timeout = threading.Timer(_TIMEOUT, child.kill)
            timeout.start()
            try:
                _verify(child.stdout, diff_ids, roots)
                if child.wait():
                    raise RuntimeError("Docker image export failed")
            finally:
                timeout.cancel()
                if child.poll() is None:
                    child.kill()
    except (OSError, tarfile.TarError, EOFError, zlib.error, subprocess.SubprocessError):
        raise RuntimeError("Cannot verify Docker image export") from None
