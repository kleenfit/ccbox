"""Offline release fixtures. No Docker, client programs, real network or filesystem changes."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import image_sources as src

BASE = "ccbox:base-" + "a" * 24
BUILD = "1234567890123456"
SHA = "ab" * 32
CURSOR = "2026.12.10-bbb5732"
SCRIPT = ('DOWNLOAD_URL="https://downloads.cursor.com/lab/' + CURSOR +
          '/${OS}/${ARCH}/agent-cli-package.tar.gz"\n')
URL = ("https://storage.googleapis.com/antigravity-public/antigravity-cli/"
       "1.2.3-" + BUILD + "/linux-arm/cli_linux_arm64.tar.gz")


class Releases(unittest.TestCase):
    def setUp(self):
        network = patch.object(src.http.client, "HTTPSConnection")
        self.connect = network.start()
        self.addCleanup(network.stop)
        self.conn = self.connect.return_value
        self.response = self.conn.getresponse.return_value.__enter__.return_value
        self.response.status = 200
        self.response.length = 0

    def reply(self, data):
        if not isinstance(data, (str, bytes)):
            data = json.dumps(data)
        self.response.read.return_value = data if isinstance(data, bytes) else data.encode()

    def test_registration_and_strict_versions(self):
        for agent in src.ROOTS:
            valid = CURSOR if agent == "cursor" else "0.182.1"
            self.assertTrue(src.valid_version(agent, valid))
            for bad in (None, 1, "", "latest", "１.２.３", "1.2", "01.2.3", "1.2.3-beta",
                        "2026.02.30-abc0123", "1.2.3" if agent == "cursor" else CURSOR,
                        valid + "\n", valid + "; id", valid + "/../evil", valid + "$(id)"):
                self.assertFalse(src.valid_version(agent, bad))
                with self.assertRaises(ValueError):
                    src.dockerfile(agent, "amd64", bad, BASE)
        for args in (("unknown", "arm64"), ("codex", "amd64\n"), ("cursor", "x64")):
            with self.assertRaises(ValueError):
                src.latest(*args)
        for base in ("ccbox:latest", BASE.upper(), BASE[:-1], BASE + "\nRUN id"):
            with self.assertRaises(ValueError):
                src.dockerfile("claude", "arm64", "1.2.3", base)
        for agent, digest, build in (("codex", SHA, None), ("cursor", SHA, BUILD),
                                     ("agy", SHA, BUILD + "\n"), ("agy", None, BUILD),
                                     ("agy", SHA, "000"), ("agy", SHA + " ", BUILD),
                                     ("cursor", SHA[:-1], None), ("cursor", "z" * 64, None)):
            with self.assertRaises(ValueError):
                src.dockerfile(agent, "arm64", CURSOR if agent == "cursor" else "1.2.3",
                               BASE, digest, build)
        self.connect.assert_not_called()

    def test_metadata_is_bounded_and_never_redirected(self):
        for code, body, remaining in ((301, "", 0), (404, "", 0), (200, "x" * 4097, 0),
                                      (200, b"\xff", 0), (200, SHA, 2)):
            self.reply(body)
            self.response.status, self.response.length = code, remaining
            with self.assertRaises(RuntimeError):
                src.dockerfile("cursor", "arm64", CURSOR, BASE)
        self.assertEqual(self.conn.request.call_count, 5)
        self.assertEqual(self.conn.close.call_count, 5)
        self.response.read.assert_called_with(4097)
        self.conn.request.side_effect = TimeoutError("private detail")
        with self.assertRaises(RuntimeError) as failure:
            src.latest("agy", "arm64")
        self.assertNotIn("private detail", str(failure.exception))

    def test_npm_reads_one_package_and_rejects_drift(self):
        for agent, name in (("claude", "@anthropic-ai/claude-code"), ("codex", "@openai/codex")):
            self.reply(dict(name=name, version="1.2.3"))
            self.assertEqual(src.latest(agent, "arm64"), "1.2.3")
            self.connect.assert_called_with("registry.npmjs.org", timeout=8)
            self.conn.request.assert_called_with("GET", "/" + name + "/latest")
        for body in ("{", "[]", '{"name":"@openai/codex","version":"0.1.2","version":"1.2.3"}',
                     dict(name="other", version="1.2.3"), dict(name="@openai/codex", version="latest")):
            self.reply(body)
            with self.assertRaises(RuntimeError):
                src.latest("codex", "amd64")

    def test_agy_release_cannot_float_or_change_platform(self):
        self.reply(dict(version="1.2.3", url=URL, sha512=SHA * 2))
        self.assertEqual(src.latest("agy", "arm64"), "1.2.3")
        self.conn.request.assert_called_with("GET", "/manifests/linux_arm64.json")
        with self.assertRaises(RuntimeError):
            src.dockerfile("agy", "arm64", "1.2.2", BASE)
        with self.assertRaises(RuntimeError):
            src.latest("agy", "amd64")
        build = src.dockerfile("agy", "arm64", "1.2.3", BASE, SHA)
        self.assertIn(URL, build)
        self.assertIn(SHA * 2, build)
        self.assertLess(build.index("sha512sum"), build.index("tar -x"))
        self.assertLess(build.index("sha256sum"), build.index("tar -x"))
        for url, digest in ((URL + "?redirect", SHA * 2), (URL.replace("1.2.3", "1.2.4"), SHA * 2),
                            (URL.replace("googleapis", "invalid"), SHA * 2), (URL, SHA), (URL, None)):
            self.reply(dict(version="1.2.3", url=url, sha512=digest))
            with self.assertRaises(RuntimeError):
                src.dockerfile("agy", "arm64", "1.2.3", BASE)

    def test_cursor_parses_only_exact_release_and_checksum(self):
        self.reply("#!/bin/bash\nexit 75\n" + SCRIPT)
        self.assertEqual(src.latest("cursor", "amd64"), CURSOR)
        self.conn.request.assert_called_with("GET", "/install")
        for data in (SCRIPT + SCRIPT, SCRIPT.replace("cursor.com", "invalid"),
                     SCRIPT.replace(CURSOR, "latest"), SCRIPT.replace(CURSOR, "$(id)")):
            self.reply(data)
            with self.assertRaises(RuntimeError):
                src.latest("cursor", "amd64")
        for data in (SHA, f"  {SHA.upper()} *agent-cli-package.tar.gz\r\n"):
            self.reply(data)
            build = src.dockerfile("cursor", "amd64", CURSOR, BASE)
            archive = f"/lab/{CURSOR}/linux/x64/agent-cli-package.tar.gz"
            self.conn.request.assert_called_with("GET", archive + ".sha256")
            self.assertIn("https://downloads.cursor.com" + archive, build)
            self.assertIn(SHA, build)
            self.assertLess(build.index("sha256sum"), build.index("tar --no-same-owner"))
        for data in (SHA + "  other", SHA + "\n" + SHA, "", "sha256:" + SHA):
            self.reply(data)
            with self.assertRaises(RuntimeError):
                src.dockerfile("cursor", "amd64", CURSOR, BASE)

    def test_batch_validates_all_targets_before_fetching(self):
        for versions in (None, {}, ["codex"], {"agy": "1.2.3", "codex": "latest"},
                         {"cursor": CURSOR, "claude\nFROM evil": "1.2.3"},
                         {"agy": "1.2.3", "cursor": CURSOR + "\nRUN id"}):
            with self.subTest(versions=versions), self.assertRaises(ValueError):
                src.batch_dockerfile(versions, "arm64", BASE)
        for arch, base in (("x64", BASE), ("arm64", BASE + "\nRUN id")):
            with self.assertRaises(ValueError):
                src.batch_dockerfile({"agy": "1.2.3"}, arch, base)
        self.connect.assert_not_called()

    def test_batch_keeps_four_fetches_separate_and_installs_in_order(self):
        versions = {"cursor": CURSOR, "codex": "0.182.1", "agy": "1.2.3", "claude": "2.3.4"}
        self.response.read.side_effect = [SHA.encode(),
                                          json.dumps(dict(version="1.2.3", url=URL, sha512=SHA * 2)).encode()]
        recipe = src.batch_dockerfile(versions, "arm64", BASE)
        self.assertEqual(self.conn.request.call_count, 2)
        self.assertIn("@openai/codex@0.182.1", recipe)
        self.assertIn("@anthropic-ai/claude-code@2.3.4", recipe)
        self.assertIn(SHA + "  archive", recipe)
        self.assertIn(SHA * 2 + "  archive", recipe)
        fetch, final = recipe.split(f"FROM {BASE}\n")
        self.assertEqual([line for line in fetch.splitlines() if line.startswith("FROM ")],
                         [f"FROM {BASE} AS fetch-{agent}" for agent in versions])
        self.assertEqual(len(final.splitlines()), len(versions))
        for agent, line in zip(versions, final.splitlines()):
            self.assertTrue(line.startswith(f"RUN --network=none --mount=type=bind,from=fetch-{agent},"))
            command = json.loads(line[line.index("["):])[-1]
            for name, paths in src.ROOTS.items():
                for path in paths:
                    self.assertEqual(path in command, name == agent)

    def test_batch_rejects_one_unverifiable_archive(self):
        self.reply("invalid checksum")
        with self.assertRaises(RuntimeError):
            src.batch_dockerfile({"codex": "1.2.3", "cursor": CURSOR}, "amd64", BASE)

    def test_explicit_pins_and_isolated_final_layer(self):
        for arch, cpu in (("amd64", "x64"), ("arm64", "arm64")):
            for agent, roots in src.ROOTS.items():
                with self.subTest(agent=agent, arch=arch):
                    version = CURSOR if agent == "cursor" else "1.2.3"
                    digest = SHA if agent in ("agy", "cursor") else None
                    build = src.dockerfile(agent, arch, version, BASE, digest,
                                           BUILD if agent == "agy" else None)
                    lines = build.splitlines()
                    self.assertEqual([line for line in lines if not line.startswith("RUN ")],
                                     [f"FROM {BASE} AS fetch", f"FROM {BASE}"])
                    self.assertEqual(lines[-2], f"FROM {BASE}")
                    self.assertTrue(lines[-1].startswith("RUN --network=none --mount=type=bind,from=fetch,"))
                    for line in lines:
                        if not line.startswith("RUN "):
                            continue
                        argv = json.loads(line[line.index("["):])
                        self.assertEqual(argv[:-1], ["/usr/bin/env", "-i", "PATH=/usr/local/bin:/usr/bin:/bin",
                                                    "HOME=/tmp", "/bin/sh", "-euc"])
                        subprocess.run(["/bin/sh", "-n", "-c", argv[-1]], check=True,
                                       env={"PATH": "/usr/bin:/bin"}, timeout=5)
                    for root in roots:
                        self.assertIn(root, lines[-1])
                    for other, paths in src.ROOTS.items():
                        if agent != other:
                            for path in paths:
                                self.assertNotIn(path, build)
                    for forbidden in ("/home/dev", "latest", "install.sh", "curl -L", "cursor.com/install"):
                        self.assertNotIn(forbidden, build)
                    if agent in ("claude", "codex"):
                        package = "@openai/codex" if agent == "codex" else "@anthropic-ai/claude-code"
                        self.assertIn("npm install -g --prefix /usr/local", build)
                        self.assertIn(package + "@" + version, build)
                        self.assertIn(package + "-linux-" + cpu, build)
                        self.assertIn("--include=optional --ignore-scripts", build)
                        if agent == "claude":
                            self.assertIn("--network=none", lines[2])
                            self.assertIn("--reuid=dev", lines[2])
                            self.assertIn("/install.cjs", lines[2])
                    elif agent == "agy":
                        self.assertIn(f"{version}-{BUILD}/linux-", build)
                        self.assertIn(f"cli_linux_{cpu}.tar.gz", build)
                        self.assertIn("install -o root -g root -m 0755", lines[-1])
                    else:
                        self.assertIn(f"/lab/{version}/linux/{cpu}/", build)
                        self.assertIn(f"/opt/cursor-agent/versions/{version}/cursor-agent", lines[-1])
        self.connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
