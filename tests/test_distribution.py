"""Standalone installation, project boundaries and distribution requirements."""
import hashlib
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "tools"), str(ROOT / "lib")]
from fixture_paths import new_fixture
import install
from maint_paths import host_env
import maintenance_mounts as guard


class Distribution(unittest.TestCase):
    def setUp(self):
        self.case = new_fixture("安装 和路径-")
        self.home = self.case / "user"
        self.home.mkdir()
        self.entry = self.home / ".local/bin/ccbox"
        # Test installation of a separate distribution, next to the mock home.
        self.app = self.case / "source"
        self.app.mkdir()
        for name in ("ccbox", "Dockerfile", ".dockerignore", "tools/install.py", "tools/maint.py"):
            (self.app / name).parent.mkdir(exist_ok=True)
            shutil.copy(ROOT / name, self.app / name)
        shutil.copytree(ROOT / "lib", self.app / "lib", symlinks=True)

    def test_fresh_link_and_rejection_on_reinstall(self):
        with self.assertRaises(ValueError):
            install.check(ROOT, self.home)
        self.assertEqual(install.check(self.app, self.home), self.entry)
        self.assertFalse(list(self.home.iterdir()))
        install.install(self.app, self.home)
        self.assertEqual(self.entry.resolve(strict=True), self.app / "ccbox")
        with self.assertRaises(ValueError):
            install.install(self.app, self.home)
        self.assertEqual(self.entry.resolve(strict=True), self.app / "ccbox")
        result = subprocess.run([self.entry, "--help"], cwd=self.home,
                                stdin=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin", "HOME": str(self.home)},
                                capture_output=True, check=True, timeout=10)
        self.assertIn(b"--agent", result.stdout)

    def test_dangling_existing_alias_and_shared_directory(self):
        self.entry.parent.mkdir(parents=True)
        self.entry.symlink_to("missing")
        with self.assertRaises(ValueError):
            install.install(self.app, self.home)
        self.assertEqual(os.readlink(self.entry), "missing")
        self.entry.unlink()
        self.entry.parent.chmod(0o770)
        with self.assertRaises(ValueError):
            install.install(self.app, self.home)
        self.entry.parent.rmdir()
        self.entry.parent.symlink_to(self.case)
        with self.assertRaises(ValueError):
            install.install(self.app, self.home)
        self.assertFalse(os.path.lexists(self.case / "ccbox"))

    def test_only_real_home_for_apply(self):
        result = subprocess.run([sys.executable, "-IB", self.app / "tools/install.py", "--apply"],
                                env={"PATH": "/usr/bin:/bin", "HOME": str(self.home)},
                                capture_output=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"HOME", result.stderr)
        self.assertFalse(list(self.home.iterdir()))

    def test_peer_links_and_fail_closed_broken_administration(self):
        main, peer = self.case / "main", self.case / "linked 树"
        admin = main / ".git/worktrees/slot"
        admin.mkdir(parents=True)
        peer.mkdir()
        (peer / ".git").write_text("gitdir: " + str(admin) + "\n")
        (admin / "gitdir").write_text(str(peer / ".git") + "\n")
        (admin / "commondir").write_text("../..\n")
        self.assertEqual(guard.checkout(peer), main)
        self.assertTrue({main, peer} <= guard._family(main))
        self.assertTrue({main, peer} <= guard._family(peer))
        (admin / "commondir").write_text("../other\n")
        with self.assertRaises(ValueError):
            guard.checkout(peer)
        (admin / "commondir").write_text("../..\n")
        (admin / "gitdir").write_text(str(main / ".git") + "\n")
        with self.assertRaises(ValueError):
            guard.checkout(peer)
        (peer / ".git").unlink()
        (peer / ".git").symlink_to(admin / "gitdir")
        with self.assertRaises(ValueError):
            guard.checkout(peer)

    def test_untrusted_environment_cannot_move_protection(self):
        other = self.case / "public"
        other.mkdir()
        with patch.dict(os.environ, {"HOME": str(self.home), "CCBOX_DIR": str(other),
                                     "CCBOX_ROOT": str(other), "PWD": str(other)}):
            self.assertEqual(guard._source(), ROOT)
            for item in (ROOT, ROOT / "ccbox", ROOT / ".testing", ROOT.parent):
                self.assertTrue(guard.private(item, Path("/example-app")))
            self.assertFalse(guard.allowed(other, ROOT / "lib"))

    def test_no_orca_four_local_plans(self):
        project = self.case / "项目 Sample"
        project.mkdir()
        env = host_env(dict(HOME=str(self.home), PATH="/usr/bin:/bin", TMPDIR=str(self.home),
                            GIT_CONFIG_NOSYSTEM="1", GIT_CEILING_DIRECTORIES=str(self.case),
                            CCBOX_DRYRUN="1", CCBOX_ORCA="0"))
        for name in ("claude", "codex", "agy", "cursor"):
            with self.subTest(name=name):
                res = subprocess.run([ROOT / "ccbox", "--agent", name, "--", "--help"],
                                     cwd=project, env=env, capture_output=True, timeout=20, check=True)
                self.assertIn(b"docker run", res.stdout)
                self.assertIn(b"--help", res.stdout)
                for denied in (b"docker.sock", b"/orca/shim", b"ORCA_TERMINAL_HANDLE", b"CCBOX_TEST_TOKEN"):
                    self.assertNotIn(denied, res.stdout)

    def test_download_guards_and_denied_by_default_context(self):
        docker = (ROOT / "Dockerfile").read_text()
        self.assertNotIn("_VERSION=latest", docker)
        self.assertEqual(docker.count("sha256sum -c -"), 2)
        for label in ("AGY", "CURSOR"):
            key = label + "_INSTALLER_SHA256"
            self.assertIn("\nARG " + key + "\n", docker)
            guarded = docker.split("\nARG " + key + "\n", 1)[-1].split("\n\n", 1)[0]
            self.assertLess(guarded.index("sha256sum -c -"), guarded.index("bash /tmp/"))
            self.assertIn("--proto '=https'", guarded)
            self.assertIn("--proto-redir '=https'", guarded)
            self.assertIn(label + "_VERSION", guarded)
        self.assertTrue((ROOT / ".dockerignore").read_text().startswith("*\n"))

    def test_offline_installer_validation_rejects_wrong_digest_shapes_and_versions(self):
        docker = (ROOT / "Dockerfile").read_text().replace("\\\n", " ")
        for label in ("AGY", "CURSOR"):
            key = label + "_INSTALLER_SHA256"
            section = docker.split("\nARG " + key + "\n", 1)[-1].split("\n\n", 1)[0]
            self.assertEqual(section.count("&& curl "), 1)
            # Evaluate just the local argument precondition. Never run curl or the installer.
            guard = section.split("&& test ", 1)[1].split("&& curl ", 1)[0].strip()
            self.assertNotIn("curl", guard)
            for value, valid in (("", False), ("A" * 64, False), ("a" * 64, True), ("a" * 65, False),
                                 ("a" * 64 + "\n" + "b" * 64, False), ("!" * 64, False)):
                r = subprocess.run(["/bin/sh", "-c", "test " + guard],
                                   env={key: value, "PATH": "/usr/bin:/bin"}, timeout=5)
                self.assertEqual(r.returncode == 0, valid)
            ver = re.search(r"^ARG " + label + "_VERSION=(.+)$", section, re.M)[1]
            cmd = shlex.split(section.split("&& python3 -IB -c ", 1)[1].split(" < ", 1)[0])
            self.assertEqual(cmd[1:], ["$" + label + "_VERSION"])
            for line, valid in [(ver, True), ("client v" + ver + "\n", True), ("1" + ver, False),
                                (ver + "-extra", False), ("", False), (ver + ".2", False)]:
                r = subprocess.run([sys.executable, "-IB", "-c", cmd[0], ver],
                                   input=line.encode(), timeout=5)
                self.assertEqual(r.returncode == 0, valid)

    def test_only_selected_client_may_reach_download(self):
        docker = (ROOT / "Dockerfile").read_text().replace("\\\n", " ")
        self.assertRegex(docker, r"(?m)^# syntax=docker/dockerfile:1" + r"@sha256:[0-9a-f]{64}$")
        self.assertRegex(docker, r"(?m)^ARG NODE_IMAGE=node:24-trixie-slim" + r"@sha256:[0-9a-f]{64}$")
        label = next(line for line in docker.splitlines() if line.startswith("LABEL ccbox.agents="))
        for choice in ((), ("AGY",), ("CURSOR",), ("AGY", "CURSOR")):
            env = {i + "_INSTALLER_SHA256": "a" * 64 for i in choice}
            env["PATH"] = "/usr/bin:/bin"
            expected = " ".join(["claude", "codex", *(i.lower() for i in choice)])
            self.assertEqual(label, 'LABEL ccbox.agents="claude codex${AGY_INSTALLER_SHA256:+ agy}'
                                    '${CURSOR_INSTALLER_SHA256:+ cursor}"')
            args = label.partition("=")[2]
            self.assertEqual(subprocess.check_output(["/bin/sh", "-c", "printf '%s' " + args],
                                                    env=env, text=True, timeout=5), expected)
            for client in ("AGY", "CURSOR"):
                key = client + "_INSTALLER_SHA256"
                body = docker.split("\nARG " + key + "\n", 1)[1].split("\n\n", 1)[0]
                before = body.split("\nRUN ", 1)[1].split("&& curl ", 1)[0]
                self.assertIn('if [ "${' + key + '+x}" != x ]; then exit 0; fi;', before)
                self.assertNotIn("curl", before)
                self.assertNotIn("bash", before)
                self.assertLess(before.index("exit 0"), before.index("mkdir"))
                # Evaluate only the shell gate. Never download a script or write to a system path.
                local = before.replace("mkdir -p /tmp/" + client.lower() + "-home", ":")
                self.assertNotIn("/tmp", local)
                gate = ["/bin/sh", "-c", local + "&& echo selected"]
                outcome = subprocess.run(gate, env=env, timeout=5, capture_output=True, check=True)
                self.assertEqual(outcome.stdout, b"selected\n" if client in choice else b"")
                for invalid in ("", "a" * 63, "F" * 64, "\n" + "f" * 63):
                    bad = subprocess.run(gate, env=dict(env, **{key: invalid}), timeout=5, capture_output=True)
                    self.assertNotEqual(bad.returncode, 0)
                    self.assertFalse(bad.stdout)

    def test_missing_client_fails_before_creating_network_or_profile(self):
        project = self.case / "empty"
        project.mkdir()
        stub = self.case / "docker"
        stub.write_text("""#!/bin/sh
case "$*" in
  info|"image inspect local:test") exit 0 ;;
  "image inspect -f "*) echo "claude codex" ;;
  *) echo "$1" >> "$HOME/unexpected"; exit 99 ;;
esac
""")
        stub.chmod(0o700)
        env = host_env(dict(HOME=str(self.home), PATH=str(self.case) + ":/usr/bin:/bin",
                            TMPDIR=str(self.home), GIT_CONFIG_NOSYSTEM="1", CCBOX_ORCA="0",
                            CCBOX_IMAGE="local:test", GIT_CEILING_DIRECTORIES=str(self.case)))
        for agent, key in (("agy", "AGY"), ("cursor", "CURSOR")):
            result = subprocess.run([ROOT / "ccbox", "--isolated", "--agent", agent, "--", "--version"],
                                    cwd=project, env=env, stdin=subprocess.DEVNULL,
                                    timeout=20, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn((key + "_INSTALLER_SHA256").encode(), result.stderr)
            self.assertNotIn(b"login", result.stdout)
            self.assertFalse((self.home / "unexpected").exists())

    def test_bare_or_invalid_installer_build_arguments(self):
        env = dict(HOME=str(self.home), PATH="/usr/bin:/bin", CCBOX_IMAGE="local:test",
                   CCBOX_ORCA="0", CCBOX_DRYRUN="1", TMPDIR=str(self.home))
        def build(*args):
            return subprocess.run([ROOT / "ccbox", "build", "--", *args], env=env,
                                  stdin=subprocess.DEVNULL, timeout=10, capture_output=True)
        base = build()
        self.assertEqual(base.returncode, 0)
        self.assertNotIn(b"INSTALLER_SHA256", base.stdout)
        for client in ("AGY", "CURSOR"):
            key = client + "_INSTALLER_SHA256"
            for value in (key, key + "=", key + "=abc", key + "=" + "A" * 64):
                for argv in (("--build-arg", value), ("--build-arg=" + value,)):
                    bad = build(*argv)
                    self.assertNotEqual(bad.returncode, 0)
                    self.assertIn(key.encode(), bad.stderr)
                    self.assertNotIn(b"docker build", bad.stdout)
            verified = key + "=" + "a" * 64
            for argv in (("--build-arg", verified), ("--build-arg=" + verified,)):
                good = build(*argv)
                self.assertEqual(good.returncode, 0)
                self.assertIn(verified.encode(), good.stdout)

    def test_wrong_installer_bytes_never_pass_the_execution_gate(self):
        docker = (ROOT / "Dockerfile").read_text().replace("\\\n", " ")
        for client in ("AGY", "CURSOR"):
            key = client + "_INSTALLER_SHA256"
            name = "/tmp/" + client.lower() + "-install.sh"
            section = docker.split("\nARG " + key + "\n", 1)[1].split("\n\n", 1)[0]
            check = section.split(" -o " + name + " ", 1)[1].split("&& HOME=", 1)[0].strip()
            self.assertEqual(check, "&& printf '%s  %s\\n' \"$" + key + "\" " + name + " | sha256sum -c -")
            # macOS ships shasum. Check synthetic data only, without running any installer.
            command = check.removeprefix("&& ").replace(name, "sample").replace(
                "sha256sum", "/usr/bin/shasum -a 256") + " && printf allowed"
            known = b"fixture-approved\n"
            env = {key: hashlib.sha256(known).hexdigest(), "PATH": "/usr/bin:/bin", "HOME": str(self.home)}
            for data in (known, b"fixture-changed\n"):
                (self.case / "sample").write_bytes(data)
                p = subprocess.run(["/bin/sh", "-c", command], cwd=self.case, env=env, timeout=10,
                                   stdin=subprocess.DEVNULL, capture_output=True)
                self.assertEqual(p.returncode == 0, data == known)
                self.assertEqual(p.stdout.endswith(b"allowed"), data == known)


if __name__ == "__main__":
    unittest.main()
