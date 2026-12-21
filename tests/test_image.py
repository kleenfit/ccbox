"""Check exact build inputs and simulate firewall commands without root or network."""
import hashlib
import json
import runpy
import shutil
import sys
from pathlib import Path
import subprocess
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import dev_init, new_fixture

ROOT = Path(__file__).resolve().parents[1]
IMAGE = ROOT / "image"


class Image(unittest.TestCase):
    def test_build_context(self):
        copies = [line.split() for line in (ROOT / "Dockerfile").read_text().splitlines()
                  if line.startswith("COPY ")]
        sources = {s for _, mode, *paths, dest in copies for s in paths}
        self.assertEqual(len(sources), 15)
        rules = (ROOT / ".dockerignore").read_text().splitlines()
        self.assertEqual([r for r in rules if r and not r.startswith("#")],
                         ["*", "!Dockerfile", *sorted("!" + s for s in sources),
                          ".archive", ".testing", ".worktrees", "local-notes"])
        for name in sources:
            path = ROOT / name
            self.assertTrue(path.is_file() and not path.is_symlink())
            self.assertTrue(path.resolve().is_relative_to(IMAGE))
        for agent in ("claude", "codex", "agy", "cursor"):
            self.assertIn(["COPY", "--chmod=0644", f"image/trust/{agent}-trust.py",
                           f"/opt/ccbox/{agent}/trust.py"], copies)
        self.assertTrue(json.loads((IMAGE / "policy/managed-settings.json").read_text())
                        ["disableClaudeAiConnectors"])

    def test_installed_file_manifest(self):
        verifier = runpy.run_path(str(ROOT / "tests/verify-image.py"))
        manifest = verifier["manifest"]()
        self.assertEqual(len(manifest), 18)
        for src, dest, mode in [
            ("bin/dev-init.sh", "/opt/ccbox/dev-init.sh", "0755"),
            ("trust/claude-trust.py", "/opt/ccbox/claude/trust.py", "0644"),
            ("bin/guide.py", "/opt/ccbox/guide.py", "0644"),
            ("policy/guide.md", "/opt/ccbox/guide.md", "0644"),
            ("policy/container-AGENTS.md", "/etc/claude-code/CLAUDE.md", "0644"),
        ]:
            self.assertEqual(manifest[dest], (mode, hashlib.sha256((IMAGE / src).read_bytes()).hexdigest()))
        compile(verifier["CHECK"], "verify-image", "exec")

    def test_entrypoint(self):
        src = (IMAGE / "bin/entrypoint.sh").read_text()
        self.assertLess(src.index("init-firewall.sh"), src.index("exec setpriv"))
        for flag in ("--reuid=dev", "--regid=dev", "--inh-caps=-all", "--bounding-set=-all", "--no-new-privs"):
            self.assertIn(flag, src)

    def test_seed_updates_and_cursor_persistence(self):
        # Materialize the /opt/ccbox COPY instructions in a temporary tree.
        base = new_fixture()
        layer = base / "layer"
        for line in (ROOT / "Dockerfile").read_text().splitlines():
            if not line.startswith("COPY "):
                continue
            _, mode, *paths, dest = line.split()
            if not dest.startswith("/opt/ccbox/"):
                continue
            for path in paths:
                dst = layer / dest.removeprefix("/opt/ccbox/")
                if dest.endswith("/"):
                    dst /= Path(path).name
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / path, dst)
        init = dev_init(layer / "dev-init.sh")
        for agent in ("claude", "codex", "agy", "cursor"):
            home = base / agent
            for name in (".claude", ".codex", ".gemini", ".cursor"):
                (home / name).mkdir(parents=True)
            env = dict(HOME=str(home), TMPDIR=str(home), GIT_CEILING_DIRECTORIES=str(base),
                       LAYER=str(layer), CCBOX_AGENT=agent,
                       PATH=str(Path(sys.executable).parent) + ":/usr/bin:/bin",
                       GIT_CONFIG_NOSYSTEM="1")
            def launch():
                subprocess.run(["/bin/bash", "-c", init, "fixture", "true"],
                               cwd=home, env=env, timeout=15, check=True)
            launch()
            settings = home / ".claude/settings.json"
            self.assertEqual(settings.read_bytes(), (layer / "seed/settings.json").read_bytes())
            fresh=json.loads(settings.read_bytes())
            self.assertIs(fresh["remoteControlAtStartup"],False)
            self.assertEqual(fresh["permissions"]["defaultMode"],"bypassPermissions")
            if agent=="claude":
                # New, opted in, opted out, and a user-owned config with no key.
                # Run the same init with ordinary and synthetic Orca launch args.
                client=home/"claude"
                client.write_text('#!/bin/sh\nfor arg do printf "%s\\n" "$arg"; done\n')
                client.chmod(0o700)
                def plan(argv, dispatched=False):
                    meta={"ORCA_TERMINAL_HANDLE":"term_demo"} if dispatched else {}
                    out=subprocess.run(["/bin/bash","-c",init,"fixture","claude",*argv],
                        cwd=home,env=dict(env,PATH=str(home)+":"+env["PATH"],**meta),
                        timeout=15,check=True,capture_output=True,text=True)
                    self.assertEqual(out.stdout.splitlines(),argv)
                seed=settings.read_bytes()
                plan([])
                plan(["--model","sonnet","--effort","low"],True)
                self.assertEqual(settings.read_bytes(),seed)
                for enabled in (True,False,None):
                    data={"custom":True,"permissions":{"defaultMode":"plan"}}
                    if enabled is not None:
                        data["remoteControlAtStartup"]=enabled
                    original=(json.dumps(data,indent=4)+"\n").encode()
                    settings.write_bytes(original)
                    plan([],True)
                    plan(["/rc"])
                    plan(["/remote-control"])
                    plan(["remote-control","--name","demo"])
                    self.assertEqual(settings.read_bytes(),original)
            settings.write_text('{"custom": true}')
            if agent in ("agy", "codex"):
                data = home / (".gemini" if agent == "agy" else ".codex")
                guide = data / "AGENTS.md"
                self.assertIn("ccbox-managed", guide.read_text().splitlines()[0])
                guide.write_text("mine")
            if agent == "cursor":
                directory = home / ".config/cursor"
                self.assertEqual(directory.resolve(), home / ".cursor/ccbox-config")
                (directory / "fixture").write_text("persist")
            launch()
            self.assertEqual(json.loads(settings.read_text()), {"custom": True})
            if agent in ("agy", "codex"):
                self.assertEqual(guide.read_text(), "mine")
            if agent == "cursor":
                self.assertEqual((directory / "fixture").read_text(), "persist")

    def firewall(self, mode, ok=True, **env):
        tmp = str(new_fixture())
        log = Path(tmp) / "rules"
        log.touch()
        for name in ("iptables", "ip6tables", "getent"):
            script = Path(tmp) / name
            script.write_text("""#!/bin/bash
echo "${0##*/} $*" >> "$LOG"
case "${0##*/} $*" in
  "getent "*) exit 1 ;;
  "iptables -S OUTPUT") echo '-P OUTPUT DROP' ;;
  "iptables -C "*) exit "${FAIL_CHECK:-0}" ;;
esac
""")
            script.chmod(0o700)
        r = subprocess.run(["/bin/bash", IMAGE / "bin/init-firewall.sh", mode],
                           env=dict(HOME=tmp, TMPDIR=tmp, PATH=tmp + ":/usr/bin:/bin", LOG=str(log),
                                    CCBOX_STRICT_DOMAINS="203.0.113.4", **env),
                           text=True, capture_output=True, check=False, timeout=10)
        self.assertEqual(r.returncode == 0, ok, r.stderr)
        return log.read_text()

    def test_firewall_modes(self):
        for mode in ("web", "strict"):
            rules = self.firewall(mode)
            self.assertIn("iptables -P OUTPUT DROP", rules)
            self.assertIn("ip6tables -P OUTPUT DROP", rules)
            self.assertLess(rules.index("192.168.0.0/16 -j REJECT"), rules.index("--dport 443"))
            self.assertEqual("--dport 80 -j ACCEPT" in rules, mode == "web")
            self.assertEqual("-d 127.0.0.11 -j REJECT" in rules, mode == "strict")
            self.assertEqual("-d 203.0.113.4 --dport 443" in rules, mode == "strict")
        self.firewall("invalid", False)
        self.firewall("web", False, FAIL_CHECK="1")


if __name__ == "__main__":
    unittest.main()
