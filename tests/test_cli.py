"""Black-box CLI tests. Use the same fixture for both versions, never a real daemon."""
import codecs
import hashlib
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_paths import new_fixture
from maint_paths import host_env

ROOT = Path(__file__).resolve().parents[1]
BASE = "initial"


def docker_argv(output):
    # Bash printf %q in the C locale emits ANSI-C quoted UTF-8 bytes.
    # Convert those complete tokens to ordinary shell quotes without eval.
    def unescape(match):
        raw = codecs.escape_decode(match.group(1).encode("ascii"))[0]
        return shlex.quote(raw.decode("utf-8"))

    return shlex.split(re.sub(r"(?<!\S)\$'((?:\\.|[^'\\])*)'(?=\s|$)", unescape, output))


class CLI(unittest.TestCase):
    def setUp(self):
        # /tmp and /private are intentionally denied as project mount sources.
        self.root = new_fixture("中文 orca-")
        self.project = self.root / "project space"
        self.home = self.root / "home"
        self.bin = self.home / "bin"
        self.calls = self.home / "calls"
        self.bin.mkdir(parents=True)
        self.project.mkdir()
        # Both launchers use this case's Apple tool cache. Compare stderr verbatim.
        self.env = dict(PATH=f"{self.bin}:/usr/bin:/bin", HOME=str(self.home),
                        xcrun_db=str(self.root / "xcrun_db"),
                        TMPDIR=str(self.home), GIT_CEILING_DIRECTORIES=str(self.root),
                        CCBOX_DRYRUN="1", LC_ALL="C",
                        GIT_CONFIG_NOSYSTEM="1", TERM="xterm")
        for name in ("docker", "orca"):
            exe = self.bin / name
            exe.write_text('#!/bin/bash\necho "$0 $*" >> "$HOME/calls"\nexit 99\n')
            exe.chmod(0o700)
        self.exe = self.bin / "ccbox"
        self.exe.symlink_to(os.path.relpath(ROOT / "ccbox", self.bin))

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.project, env=self.env, text=True)

    def worktree(self):
        self.git("init", "-q")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", "fixture", "--allow-empty")
        self.git("config", "extensions.worktreeConfig", "true")
        child = self.root / "child"
        self.git("worktree", "add", "--detach", "-q", str(child))
        return child

    def invoke(self, *args, exe=None, cwd=None, stdin="", baseline=False, **env):
        child = {**self.env, **env}
        return subprocess.run([exe or self.exe, *args], cwd=cwd or self.project, input=stdin,
                              env=child if baseline else host_env(child),
                              text=True, capture_output=True, timeout=15)

    def plan(self, *args, **kw):
        result = self.invoke(*args, **kw)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.calls.exists())
        return docker_argv(result.stdout)

    def rejected(self, *args, **kw):
        result = self.invoke(*args, **kw)
        self.assertNotEqual(result.returncode, 0, args)
        self.assertIn("ccbox:", result.stderr)
        self.assertFalse(self.calls.exists())

    def test_agent_volume_alias_and_passthrough(self):
        for alias, binary, vol, dest in [
            ("claude", "claude", "ccbox-home", ".claude"),
            ("codex", "codex", "ccbox-codex-home", ".codex"),
            ("antigravity", "agy", "ccbox-agy-home", ".gemini"),
            ("cursor-agent", "cursor-agent", "ccbox-cursor-home", ".cursor"),
        ]:
            args = ["--model", "opus[1m]", "-r", "a b", "--", "shell"]
            plan = self.plan("--agent=" + alias, "--", *args)
            self.assertIn(f"type=volume,source={vol},target=/home/dev/{dest}", plan)
            self.assertEqual(plan[-len(args)-1:], [binary, *args])
            self.assertEqual(sum(s.startswith("type=volume,") for s in plan), 1)
            if alias != "claude":
                self.rejected("--agent", alias, "--strict")
                self.rejected("serve", "--agent", alias)
        self.rejected("--agent", "unknown")
        self.rejected("--ro")
        self.rejected("--agent")

    def test_quoted_passthrough(self):
        args = ["中文 orca\\路径", "it's 中文", "$HOME", "a b", "line\nbreak", ""]
        self.assertEqual(self.plan("--", *args)[-len(args):], args)

    def test_runtime_defaults(self):
        plan = self.plan("--isolated", "--strict", CCBOX_CLAUDE_TRUST="off")
        digest = hashlib.sha256(str(self.project).encode()).hexdigest()[:6]
        self.assertIn(f"type=volume,source=ccbox-home-project-space-{digest},target=/home/dev/.claude", plan)
        for token in ("--init", "ccbox-net", "ALL", "no-new-privileges=true", "8g", "10",
                      "1024", "CCBOX_NET=strict", "CCBOX_CLAUDE_TRUST=0"):
            self.assertIn(token, plan)
        self.assertEqual([plan[i+1] for i, v in enumerate(plan) if v == "--cap-add"],
                         ["NET_ADMIN", "NET_RAW", "SETUID", "SETGID", "SETPCAP", "KILL"])
        self.assertNotIn("--privileged", plan)

    def test_orca_opt_in(self):
        for mode in ([], ["--strict"]):
            plan = self.plan(*mode, ORCA_TERMINAL_HANDLE="term_demo")
            self.assertIn("ccbox.orca.terminal=term_demo", plan)
            self.assertEqual(any("target=/usr/local/bin/orca,readonly" in a for a in plan), not mode)
        plan = self.plan(ORCA_TERMINAL_HANDLE="bad term", CCBOX_ORCA="0")
        self.assertFalse(any(a.startswith("ccbox.orca.terminal=") or
                             ",target=/usr/local/bin/orca," in a or
                             ",source=" + str(ROOT / "orca/shim") + "," in a for a in plan))
        self.assertNotIn("--cidfile", plan)
        self.assertIn(f"type=bind,source={self.project},target={self.project}", plan)

    def test_protected_mounts(self):
        for d in (".ssh", ".config", ".docker", ".claude", ".codex", ".gemini", ".cursor", ".aws"):
            p = self.home / d
            p.mkdir()
            self.rejected("-r", p)
        for p in ("/", "/tmp", self.home, ROOT, ROOT / "orca"):
            self.rejected("-w", p)
        link = self.project / "linked"
        link.symlink_to(self.home / ".ssh")
        self.rejected("-w", link)

    def test_worktree_pins_and_pointers(self):
        child = self.worktree()
        sibling = self.root / "other"
        self.git("worktree", "add", "--detach", "-q", str(sibling))
        common = self.project / ".git"
        admin = common / "worktrees" / child.name
        plan = self.plan(cwd=child)
        for p in (self.project, sibling, common / "hooks", common / "config", common / "worktrees",
                  common / "config.worktree", admin / "config.worktree", admin / "commondir", child / ".git"):
            self.assertTrue(any(a.endswith(f"target={p},readonly") for a in plan), p)
        for p in (child, common, admin):
            self.assertIn(f"type=bind,source={p},target={p}", plan)
        (admin / "gitdir").write_text(str(sibling / ".git"))
        self.rejected(cwd=child)

    def test_unregistered_temp_marker_cannot_appoint_or_revoke(self):
        d = self.home / "ccbox-orca.fixture"
        d.mkdir()
        (d / "pid").write_text(str(os.getpid()))
        (d / "info").write_text("codex\nproject\nterm_fixture\n12-01 12:00\n")
        result = self.invoke("lead", "1", CCBOX_DRYRUN="")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((d / "lead").exists())
        (d / "lead").touch()
        for options in [("--off", "1"), ("--off",)]:
            self.invoke("lead", *options, CCBOX_DRYRUN="")
            self.assertTrue((d / "lead").exists())

    def test_dryrun_never_contacts_daemon_or_changes_role(self):
        self.plan("uninstall", stdin="y\ny\n")
        self.plan("stop", "--all")
        self.plan("build", "--no-cache")
        d = self.home / "ccbox-orca.fixture"
        d.mkdir()
        (d / "info").write_text("agent\nproject\nterm\ndate\n")
        (d / "pid").write_text(str(os.getpid()))
        self.plan("lead", "1")
        self.assertFalse((d / "lead").exists())
        (d / "lead").touch()
        self.plan("lead", "--off")
        self.assertTrue((d / "lead").exists())

    def test_protect_modules_and_git_overlays(self):
        child = self.worktree()
        common = self.project / ".git"
        nested = common / "hooks" / "nested"
        nested.mkdir(parents=True)
        for path in [ROOT / "lib", ROOT / "image/bin", ROOT / "orca/lib", ROOT / "tools", ROOT / "tests",
                     common / "hooks", nested, common / "worktrees"]:
            self.rejected("-w", path, cwd=child)
        self.plan("-r", nested, cwd=child)
        newline = self.root / "name\nother"
        newline.mkdir()
        self.rejected("-w", newline)
        self.plan(CDPATH=str(self.root))

    def test_mocked_docker_readiness_and_front_process(self):
        # Exercise the real launch path, including exec, with disposable binaries.
        install = self.root / "install"
        shutil.copytree(ROOT / "lib", install / "lib")
        shutil.copytree(ROOT / "orca", install / "orca", ignore=shutil.ignore_patterns("as", "log"))
        exe = install / "ccbox"
        shutil.copy2(ROOT / "ccbox", exe)
        (self.bin / "docker").write_text("""#!/bin/bash
[ -z "${CCBOX_TEST_TOKEN+x}" ] || exit 92
echo "$0 $*" >> "$HOME/calls"
case "$1 $2" in
  "info "|"network create"|"volume create"|"run --rm") exit 0 ;;
  "image inspect") echo "${FAKE_AGENTS:-claude codex agy cursor}" ;;
  "network inspect"|"volume inspect") exit 1 ;;
  *) exit 98 ;;
esac
""")
        for agent in ("claude", "agy", "codex", "cursor"):
            self.calls.write_text("")
            r = self.invoke("--agent", agent, "--", "--model", "demo", exe=exe,
                            CCBOX_DRYRUN="", ORCA_TERMINAL_HANDLE="term_test", CCBOX_ORCA="0")
            self.assertEqual(r.returncode, 0, r.stderr)
            calls = self.calls.read_text()
            binary = "cursor-agent" if agent == "cursor" else agent
            self.assertIn("com.docker.network.bridge.enable_icc=false ccbox-net", calls)
            self.assertIn("volume create --label ccbox=1 ccbox-", calls)
            self.assertIn(f"/as/{binary} run --rm", calls)
            self.assertIn(f"ccbox:latest {binary} --model demo", calls)
            self.assertNotIn("target=/usr/local/bin/orca", calls)
        self.calls.write_text("")
        r = self.invoke("--agent", "codex", exe=exe, CCBOX_DRYRUN="", FAKE_AGENTS="claude")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("run --rm", self.calls.read_text())

    def test_shell_connects_to_private_relay(self):
        install = self.root / "integration"
        shutil.copytree(ROOT / "lib", install / "lib")
        shutil.copytree(ROOT / "orca", install / "orca", ignore=shutil.ignore_patterns("as", "log"))
        exe = install / "ccbox"
        shutil.copy2(ROOT / "ccbox", exe)
        (self.bin / "docker").write_text("""#!/bin/bash
case "$1 $2" in
  "info "|"network inspect"|"volume inspect"|"image inspect") exit 0 ;;
  "container inspect") echo running ;;
  "exec -i") exec /bin/bash "$SHIM" __relay ;;
  "run --rm")
    while [ "$#" -gt 1 ] && [ "$1" != --cidfile ]; do shift; done
    [ "$1" = --cidfile ] || exit 97
    printf '%064d\\n' 1 > "$2"
    exec /bin/bash "$SHIM" orchestration check ;;
  *) exit 98 ;;
esac
""")
        (self.bin / "orca").write_text("""#!/bin/bash
[ -z "$ORCA_ENVIRONMENT" ] && [ "$ORCA_TERMINAL_HANDLE" = term_demo ] || exit 97
echo "fixture $*"
""")
        r = self.invoke("shell", "--", "privateText", "--model", "demo", exe=exe,
                        CCBOX_DRYRUN="", ORCA_TERMINAL_HANDLE="term_demo", ORCA_ENVIRONMENT="remote",
                        SHIM=str(install / "orca/shim"), CCBOX_ORCA_DIR=str(self.home / "relay"),
                        CCBOX_ORCA_WAIT_READY="5", CCBOX_ORCA_WAIT_REPLY="5")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("fixture orchestration check", r.stdout)
        log = (install / "orca/log/bridge.log").read_text()
        self.assertNotIn("privateText", log)
        self.assertIn("--model demo", log)
        self.assertFalse(list(self.home.glob("ccbox-orca.*")))

    def test_help_and_plain_install_without_orca(self):
        install = self.root / "no integration"
        shutil.copytree(ROOT / "lib", install / "lib")
        exe = install / "ccbox"
        shutil.copy2(ROOT / "ccbox", exe)
        for flag in ("help", "-h", "--help"):
            self.assertIn("--agent", self.invoke(flag, exe=exe).stdout)
        self.assertEqual(self.plan(exe=exe)[-1], "claude")
        (install / "lib/maintenance_mounts.py").write_text("raise SystemExit(2)\n")
        result = self.invoke(exe=exe)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("/usr/bin/python3", result.stderr)
        self.assertNotIn("docker run", result.stdout)
        (install / "lib/config.sh").unlink()
        self.rejected(exe=exe)

    def test_new_consent_wording_without_changing_claude_arguments(self):
        preview=self.invoke("login","--isolated","--agent","claude")
        self.assertEqual(preview.returncode,0)
        self.assertIn("跳过逐项审批",preview.stderr)
        self.assertIn("默认不自动连接",preview.stderr)
        self.assertIn("/rc 或 /remote-control",preview.stderr)
        self.assertNotIn("都选同意",preview.stderr)
        service=self.invoke("serve","--isolated","--agent","claude")
        self.assertEqual(service.returncode,0)
        self.assertIn("允许远程操作项目",service.stderr)
        self.assertIn("按需要决定",service.stderr)
        self.assertNotIn("都回答",service.stderr)
        argv=docker_argv(service.stdout)
        self.assertIn("remote-control",argv)
        self.assertIn("bypassPermissions",argv)
        for extra in ({},{"ORCA_TERMINAL_HANDLE":"term_review","CCBOX_ORCA":"1"}):
            args=self.plan("--isolated","--agent","claude","--","--model","sonnet",**extra)
            self.assertEqual(args[-3:],["claude","--model","sonnet"])
            self.assertFalse(any("remote-control" in s or "remoteControlAtStartup" in s
                                 or s in ("--rc","/rc","/remote-control") for s in args))
        for opt in ("/rc","/remote-control"):
            self.assertEqual(self.plan("--isolated","--agent","claude","--",opt)[-2:],["claude",opt])
        self.assertFalse(self.calls.exists())

    def test_baseline(self):
        # Only execute the CLI from the reviewed, immutable baseline. Stub the
        # two executable files that dry-run checks with -x but never invokes.
        fixture = ROOT / "tests/fixtures/initial.shell"
        self.assertFalse(fixture.is_symlink())
        data = fixture.read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), "d4e4ceb80735139fe1e0ade5c8fff548b4ff232a2f136ca866a9edf93380461e")
        old = self.root / "before"
        (old / "orca").mkdir(parents=True)
        (old / "ccbox").write_bytes(data)
        (old / "ccbox").chmod(0o700)
        for name in ("shim", "bridge"):
            (old / "orca" / name).touch(mode=0o700)
        child = self.worktree()
        plain = self.root / "plain"
        plain.mkdir()
        cases = [
            ([], {}), (["--", "-r", "foo bar", "--", "stop"], {}), (["-c"], {}),
            (["shell", "--", "-lc", "true"], {}), (["--strict", "shell"], {}),
            (["serve"], {}), (["attach"], {}), (["logs"], {}), (["ps"], {}),
            (["--isolated", "login"], {}), (["--resume"], {"CCBOX_CLAUDE_TRUST": "0"}),
            (["--agent=codex", "-c", "a=b"], {"CCBOX_CPUS": "2", "CCBOX_MEMORY": "1g", "CCBOX_PIDS": "55"}),
            (["--agent", "cursor-agent", "--", "--force"], {"ORCA_TERMINAL_HANDLE": "term_1"}),
            (["--lead", "--agent", "antigravity"], {"ORCA_TERMINAL_HANDLE": "term_2"}),
            (["--strict"], {"ORCA_TERMINAL_HANDLE": "term_3"}),
            (["-r", self.bin, "-w", self.bin], {}), (["login", "--", "custom"], {"CCBOX_AGENT": "agy"}),
            (["stop"], {}), (["--agent", "codex", "serve"], {}), (["--agent", "bad"], {}),
        ]
        for agent in ("claude", "codex", "agy", "cursor"):
            cases += [(["--agent", agent, "login"], {}), (["--isolated", "--agent", agent], {})]
        for cwd in (plain, self.project, child):
            for args, env in cases:
                with self.subTest(cwd=cwd.name, args=args):
                    before = self.invoke(*args, cwd=cwd, exe=old / "ccbox", baseline=True, **env)
                    after = self.invoke(*args, cwd=cwd, **env)
                    self.assertEqual(after.returncode, before.returncode)
                    def normalize(text):
                        return text.replace(str(old) + "/", str(ROOT) + "/")

                    # Only four consent lines differ. Still compare all Docker
                    # arguments and the complete expected text on every path.
                    expected = normalize(before.stderr)
                    if "login" in args:
                        expected=expected.replace("再把网页上显示的代码粘回这里。问到 bypass 模式和 Enable Remote Control 都选同意 / y。",
                            "仅把代码粘回自己的登录终端。此镜像默认 bypassPermissions，会跳过逐项审批。只在已核实的环境中继续。")
                        expected=expected.replace("登录好以后输入 /exit 退出。",
                            "目录信任和 Remote Control 请分别决定。新配置默认不自动连接，可用 /rc 或 /remote-control 主动开启。登录好后用 /exit 退出。")
                    if args == ["serve"]:
                        expected=re.sub(r"启动后台服务 (ccbox-serve-[^。\n]+)。如果问到信任目录或 Enable Remote Control，都回答 y。",
                            r"你已选择 Remote Control 后台服务 \1。它允许远程操作项目并使用 bypassPermissions，容器可自动重启。",expected)
                        expected=expected.replace("看到连接信息后按 Ctrl-] 两次转到后台（别按 Ctrl-C，那会让它重启）。",
                            "信任目录和远程访问请分别核实，按需要决定。要保留连接，可按 Ctrl-] 两次转入后台。结束服务请用 ccbox stop。")
                    self.assertEqual(after.stderr,expected)
                    if before.stdout.startswith("docker ") and after.stdout != normalize(before.stdout):
                        self.assertEqual(docker_argv(after.stdout),
                                         [normalize(arg) for arg in docker_argv(before.stdout)])
                    else:
                        self.assertEqual(after.stdout, normalize(before.stdout))
        self.assertFalse(self.calls.exists())
        print(f"CLI baseline {BASE[:7]}: {len(cases)*3} comparisons")


if __name__ == "__main__":
    unittest.main()
