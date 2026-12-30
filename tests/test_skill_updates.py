"""技能更新的命令行行为；仓库、技能副本与审阅数据均为合成环境。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest import mock

_POSIX_AUTO_UPDATE = unittest.skipIf(os.name == "nt", "Windows 首期不执行自动原地更新")


ROOT = Path(__file__).resolve().parents[1]
SKILL = "annotation-everything"
EVAL_SKILL_ENTRIES = (
    "evals/align-navigation-visual-external/files/installed-skills/synthetic-brief-kit/SKILL.md",
    "evals/generate-method-specified/files/installed-skills/synthetic-brief-kit/SKILL.md",
    "evals/generate-method-external-gaps/files/installed-skills/synthetic-brief-lite/SKILL.md",
    "evals/english-apply-and-stop/files/installed-skills/synthetic-script-scope/SKILL.md",
)
sys.path.insert(0, str(ROOT))
import host_isolation  # noqa: E402

host_isolation.require_for_module(__name__)


class SkillUpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ae-update-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.repo = self.root / "source"
        self.remote = self.root / "remote.git"
        self.skills = self.root / "custom-skills"
        self.copy = self.skills / SKILL
        self.env = {
            **os.environ,
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "LOCALAPPDATA": str(self.home / "AppData" / "Local"),
            "AE_HOME": str(self.home / "ledger"),
            "XDG_DATA_HOME": str(self.home / "data"),
            "CODEX_HOME": str(self.home / ".codex"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            # 提交和本地推送触发的后台维护可能在临时目录清理时仍写入 .git。
            # 安装器、更新器和它们启动的 Git 子进程也须继承同一设置。
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "maintenance.auto",
            "GIT_CONFIG_VALUE_0": "false",
            "GIT_TERMINAL_PROMPT": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        self.can_symlink = self._probe_symlink()
        self.git("init", "--bare", str(self.remote))
        self.repo.mkdir()
        self.git("init", str(self.repo))
        self.git("-C", str(self.repo), "config", "user.name", "Synthetic Test")
        self.git("-C", str(self.repo), "config", "user.email", "test@example.invalid")
        shutil.copy2(ROOT / "ae.py", self.repo / "ae.py")
        (self.repo / ".gitignore").write_text("ignored-data.txt\n", encoding="utf-8")
        shutil.copytree(
            ROOT / "skill" / SKILL,
            self.repo / "skill" / SKILL,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"),
        )
        self.git("-C", str(self.repo), "remote", "add", "origin", str(self.remote))
        self.publish("0.9.0")
        link_args = ("--link", "codex") if self.can_symlink else ()
        installed = self.run_command(self.repo / "ae.py", "install", "--target", str(self.skills), *link_args)
        self.assertEqual(installed.returncode, 0, installed.stdout + installed.stderr)

    def test_synthetic_git_disables_background_maintenance(self):
        for path in (self.repo, self.remote):
            with self.subTest(repo=path.name):
                setting = self.git("-C", str(path), "config", "--bool", "--get", "maintenance.auto")
                self.assertEqual(setting.stdout.strip(), "false")

    def _probe_symlink(self) -> bool:
        if os.name != "nt":
            return True
        src, dst = self.root / "_sym_src", self.root / "_sym_dst"
        src.mkdir(exist_ok=True)
        try:
            os.symlink(str(src), str(dst), target_is_directory=True)
        except OSError:
            return False
        dst.unlink()
        return True

    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", *args], env=self.env, capture_output=True, text=True, check=True
        )

    def run_command(self, script, *args):
        return subprocess.run(
            [sys.executable, str(script), *args], env=self.env, capture_output=True, text=True, timeout=45
        )

    def publish(self, version):
        serve = self.repo / "skill" / SKILL / "scripts" / "serve.py"
        content = serve.read_text(encoding="utf-8")
        import re

        content = re.sub(r'^VERSION = "[^"]+"', f'VERSION = "{version}"', content, flags=re.M)
        serve.write_text(content, encoding="utf-8")
        (self.repo / "skill" / SKILL / "release-marker.txt").write_text(version, encoding="utf-8")
        self.git("-C", str(self.repo), "add", ".")
        self.git("-C", str(self.repo), "commit", "-m", f"Release {version}")
        self.git("-C", str(self.repo), "tag", "-a", f"v{version}", "-m", f"Release {version}")
        self.git("-C", str(self.repo), "push", "origin", "HEAD", "--tags")

    @_POSIX_AUTO_UPDATE
    def test_auto_installs_new_release_and_preserves_link_and_review_data(self):
        review = self.home / "ledger" / "reviews.json"
        review.parent.mkdir(parents=True)
        review.write_text('{"reviews": {"synthetic": "keep"}}', encoding="utf-8")
        self.publish("0.10.0")
        work = self.repo / "local-work.txt"
        work.write_text("unfinished work", encoding="utf-8")
        source_head = self.git("-C", str(self.repo), "rev-parse", "HEAD").stdout

        result = self.run_command(self.copy / "scripts" / "update.py", "auto")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("0.10.0", result.stdout)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.10.0")
        record = json.loads((self.copy / ".install-record.json").read_text(encoding="utf-8"))
        self.assertEqual(record["version"], "0.10.0")
        link = self.home / ".codex" / "skills" / SKILL
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.resolve(), self.copy.resolve())
        self.assertEqual(json.loads(review.read_text(encoding="utf-8")), {"reviews": {"synthetic": "keep"}})
        self.assertEqual(work.read_text(encoding="utf-8"), "unfinished work")
        self.assertEqual(self.git("-C", str(self.repo), "rev-parse", "HEAD").stdout, source_head)
        doctor = self.run_command(self.repo / "ae.py", "doctor", "--target", str(self.skills), "--json")
        checked = json.loads(doctor.stdout)["results"]
        self.assertTrue(
            all(
                item["status"] == "pass"
                for item in checked
                if item["code"] in ("skill-copy-sync", "skill-copy-version", "skill-links")
            ),
            doctor.stdout + doctor.stderr,
        )

    def test_check_reports_a_release_without_installing_it(self):
        self.publish("0.10.0")
        result = self.run_command(self.copy / "scripts" / "update.py", "check", "--locale", "en")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("0.10.0", result.stdout)
        self.assertIn("0.9.0", result.stdout)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.9.0")

    @_POSIX_AUTO_UPDATE
    def test_installed_skill_entry_runs_auto_check_and_explains_reload(self):
        self.publish("0.10.0")
        entry = (self.copy / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn('python3 "$S/update.py" auto --locale LANG', entry)
        self.assertIn("reload this `SKILL.md`", entry)
        result = subprocess.run(
            ["sh", "-c", 'python3 "$S/update.py" auto --locale en'],
            env={**self.env, "S": str(self.copy / "scripts")},
            capture_output=True,
            text=True,
            timeout=45,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("0.10.0", result.stdout)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.10.0")

    @_POSIX_AUTO_UPDATE
    def test_auto_preserves_local_changes_and_reports_available_update(self):
        self.publish("0.10.0")
        local = self.copy / "local-notes.txt"
        local.write_text("keep local changes", encoding="utf-8")
        result = self.run_command(self.copy / "scripts" / "update.py", "auto", "--locale", "en")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("local changes", result.stderr)
        self.assertEqual(local.read_text(encoding="utf-8"), "keep local changes")
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.9.0")

    def _load_manifest(self):
        spec = importlib.util.spec_from_file_location(
            f"ae_update_cm_{uuid.uuid4().hex}", self.copy / "scripts" / "content_manifest.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def _write_legacy_evals_state(self) -> dict:
        """在副本里放回旧版安装的 evals/ 与含 evals/ 键的 tree（运行新 update.py）。"""
        source_evals = self.repo / "skill" / SKILL / "evals"
        shutil.copytree(source_evals, self.copy / "evals", dirs_exist_ok=True)
        record_path = self.copy / ".install-record.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["tree"] = self._load_manifest().snapshot(self.copy, include_evals=True)
        record_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.assertTrue((self.copy / "evals").is_dir())
        self.assertTrue(any(key == "evals" or key.startswith("evals/") for key in record["tree"]))
        return record

    def _assert_updated_clean(self, expected_version: str):
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), expected_version)
        self.assertFalse((self.copy / "evals").exists(), "更新后正式副本不含 evals/")
        skill_md = sorted(p.relative_to(self.copy).as_posix() for p in self.copy.rglob("SKILL.md"))
        self.assertEqual(skill_md, ["SKILL.md"], "更新后副本递归枚举 SKILL.md 只有正式根入口")
        for rel in EVAL_SKILL_ENTRIES:
            self.assertFalse((self.copy / rel).exists(), f"副本不含评测入口 {rel}")
        record = json.loads((self.copy / ".install-record.json").read_text(encoding="utf-8"))
        self.assertEqual(record["version"], expected_version)
        self.assertFalse(any(k == "evals" or k.startswith("evals/") for k in record["tree"]))
        cm = self._load_manifest()
        self.assertEqual(cm.missing_required(self.copy), [])
        self.assertTrue(cm.matches_installed_tree(self.copy, record["tree"]))
        source_root = self.repo / "skill" / SKILL
        self.assertTrue((source_root / "evals").is_dir(), "源码仓库 evals/ 保留")
        for rel in EVAL_SKILL_ENTRIES:
            self.assertTrue((source_root / rel).is_file(), f"源码评测样例 {rel} 保留")

    @_POSIX_AUTO_UPDATE
    def test_auto_update_excludes_evals_from_tracked_release(self):
        tracked = self.git("-C", str(self.repo), "ls-files", f"skill/{SKILL}/evals").stdout.splitlines()
        self.assertTrue(tracked, "合成 release 的 git ls-files 确实跟踪 evals/ 文件")
        nested = self.repo / "skill" / SKILL / "references" / "evals" / "keep.txt"
        nested.parent.mkdir(parents=True)
        nested.write_text("nested keep", encoding="utf-8")
        self.publish("0.10.0")

        result = self.run_command(self.copy / "scripts" / "update.py", "auto", "--locale", "en")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("0.10.0", result.stdout)
        self._assert_updated_clean("0.10.0")
        self.assertEqual((self.copy / "references" / "evals" / "keep.txt").read_text(encoding="utf-8"), "nested keep")

    @_POSIX_AUTO_UPDATE
    def test_missing_tree_uses_source_scope_of_current_copy(self):
        record_path = self.copy / ".install-record.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record.pop("tree")
        record_path.write_text(json.dumps(record), encoding="utf-8")
        # 旧记录没有 tree 时，来源检出仍须对应本地安装版本。
        self.publish("0.10.0")
        self.git("-C", str(self.repo), "checkout", "--detach", "v0.9.0")
        result = self.run_command(self.copy / "scripts" / "update.py", "now", "--locale", "en")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self._assert_updated_clean("0.10.0")

    @_POSIX_AUTO_UPDATE
    def test_auto_update_from_legacy_evals_record_retires_unmodified_samples(self):
        self._write_legacy_evals_state()
        future = self.repo / "skill" / SKILL / "evals" / "future-release-case" / "SKILL.md"
        future.parent.mkdir(parents=True)
        future.write_text("future eval skill", encoding="utf-8")
        self.publish("0.10.0")

        result = self.run_command(self.copy / "scripts" / "update.py", "now", "--locale", "en")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("0.10.0", result.stdout)
        self.assertEqual(result.stderr, "", "旧样例未修改时更新与交换后自校验均不误报")
        self._assert_updated_clean("0.10.0")
        self.assertTrue(future.is_file(), "release 来源里的新增评测仍留在仓库")

    @_POSIX_AUTO_UPDATE
    def test_auto_update_protects_modified_or_unknown_legacy_evals(self):
        self._write_legacy_evals_state()
        self.publish("0.10.0")
        sample = self.copy / "evals" / "discovery-cases.json"
        original = sample.read_bytes()

        sample.write_bytes(original + b"\nuser modified eval\n")
        result = self.run_command(self.copy / "scripts" / "update.py", "now", "--locale", "en")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("local changes", result.stderr)
        self.assertEqual(sample.read_bytes(), original + b"\nuser modified eval\n", "本地改过的旧样例不静默清除")
        self.assertTrue((self.copy / "evals").is_dir())
        sample.write_bytes(original)

        unknown = self.copy / "evals" / "user-extra" / "SKILL.md"
        unknown.parent.mkdir(parents=True)
        unknown.write_text("user extra skill", encoding="utf-8")
        result = self.run_command(self.copy / "scripts" / "update.py", "now", "--locale", "en")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("local changes", result.stderr)
        self.assertEqual(unknown.read_text(encoding="utf-8"), "user extra skill", "evals 下未知文件保留")
        record = json.loads((self.copy / ".install-record.json").read_text(encoding="utf-8"))
        self.assertEqual(record["version"], "0.9.0")

    @_POSIX_AUTO_UPDATE
    def test_auto_update_blocks_unexpected_evals_added_to_new_install(self):
        extra = self.copy / "evals" / "local-only.txt"
        extra.parent.mkdir()
        extra.write_text("keep local eval file", encoding="utf-8")
        self.publish("0.10.0")

        result = self.run_command(self.copy / "scripts" / "update.py", "now", "--locale", "en")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("local changes", result.stderr)
        self.assertEqual(extra.read_text(encoding="utf-8"), "keep local eval file")
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.9.0")

    @_POSIX_AUTO_UPDATE
    def test_auto_offline_keeps_installed_version_and_does_not_block_work(self):
        self.git("-C", str(self.repo), "remote", "set-url", "origin", str(self.root / "missing.git"))
        result = self.run_command(self.copy / "scripts" / "update.py", "auto", "--locale", "en")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("keeping the current version", result.stderr)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.9.0")

    @_POSIX_AUTO_UPDATE
    def test_auto_rejects_a_tag_with_the_wrong_bundled_version(self):
        self.publish("0.9.1")
        self.git("-C", str(self.repo), "tag", "-a", "v9.0.0", "-m", "invalid release")
        self.git("-C", str(self.repo), "push", "origin", "v9.0.0")
        result = self.run_command(self.copy / "scripts" / "update.py", "auto", "--locale", "en")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("do not match", result.stderr)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.9.0")

    def check_missing_runtime(self, name):
        before = (self.copy / ".install-record.json").read_bytes()
        source = self.repo / "skill" / SKILL / "scripts" / name
        script = source.read_bytes()
        source.unlink()
        self.publish("0.10.0")
        result = self.run_command(self.copy / "scripts" / "update.py", "auto", "--locale", "en")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("do not match", result.stderr)
        self.assertEqual((self.copy / ".install-record.json").read_bytes(), before)
        self.assertEqual((self.copy / "scripts" / name).read_bytes(), script)

    @_POSIX_AUTO_UPDATE
    def test_auto_rejects_incomplete_notes_runtime(self):
        self.check_missing_runtime("report_freshness.py")

    @_POSIX_AUTO_UPDATE
    def test_auto_rejects_missing_viewer_template(self):
        self.check_missing_runtime("viewer_template.html")

    @_POSIX_AUTO_UPDATE
    def test_auto_rejects_missing_skill_scanner(self):
        self.check_missing_runtime("skill_sources.py")

    @_POSIX_AUTO_UPDATE
    def test_auto_rejects_missing_listener(self):
        self.check_missing_runtime("listener.py")

    @_POSIX_AUTO_UPDATE
    def test_auto_rejects_a_release_missing_a_module_update_imports(self):
        self.git("-C", str(self.repo), "rm", "--quiet", f"skill/{SKILL}/scripts/fsutil.py")
        self.publish("0.10.0")
        result = self.run_command(self.copy / "scripts" / "update.py", "auto", "--locale", "en")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("do not match", result.stderr)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.9.0")
        self.assertTrue((self.copy / "scripts" / "fsutil.py").is_file())

    @_POSIX_AUTO_UPDATE
    def test_auto_rejects_a_release_missing_the_overview_runtime(self):
        self.git("-C", str(self.repo), "rm", "--quiet", f"skill/{SKILL}/scripts/review_overview.py")
        self.publish("0.10.0")
        result = self.run_command(self.copy / "scripts" / "update.py", "auto", "--locale", "en")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("do not match", result.stderr)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.9.0")
        self.assertTrue((self.copy / "scripts" / "review_overview.py").is_file())

    @_POSIX_AUTO_UPDATE
    def test_auto_rejects_a_release_missing_the_stop_runtime(self):
        self.git("-C", str(self.repo), "rm", "--quiet", f"skill/{SKILL}/scripts/review_stop.py")
        self.publish("0.10.0")
        result = self.run_command(self.copy / "scripts" / "update.py", "auto", "--locale", "en")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("do not match", result.stderr)
        self.assertEqual((self.copy / "release-marker.txt").read_text(), "0.9.0")
        self.assertTrue((self.copy / "scripts" / "review_stop.py").is_file())

    @_POSIX_AUTO_UPDATE
    def test_daily_limit_does_not_prevent_manual_update(self):
        first = self.run_command(self.copy / "scripts" / "update.py", "auto")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.publish("0.10.0")
        second = self.run_command(self.copy / "scripts" / "update.py", "auto")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.9.0")
        manual = self.run_command(self.copy / "scripts" / "update.py", "now")
        self.assertEqual(manual.returncode, 0, manual.stdout + manual.stderr)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.10.0")

    @_POSIX_AUTO_UPDATE
    def test_auto_does_not_downgrade_or_install_prereleases(self):
        self.git("-C", str(self.repo), "tag", "v9.0.0-rc.1")
        self.git("-C", str(self.repo), "push", "origin", "v9.0.0-rc.1")
        result = self.run_command(self.copy / "scripts" / "update.py", "auto")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.9.0")

    def test_opt_out_disables_auto_without_disabling_manual_check(self):
        self.publish("0.10.0")
        self.env["AE_AUTO_UPDATE"] = "0"
        auto = self.run_command(self.copy / "scripts" / "update.py", "auto")
        check = self.run_command(self.copy / "scripts" / "update.py", "check", "--locale", "en")
        self.assertEqual(auto.returncode, 0, auto.stdout + auto.stderr)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.9.0")
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertIn("0.10.0", check.stdout)

    def test_update_help_and_errors_follow_the_chosen_language(self):
        script = self.copy / "scripts" / "update.py"
        chinese = self.run_command(script, "--help", "--locale", "zh-CN")
        english = self.run_command(script, "--help", "--locale", "en")
        invalid = self.run_command(script, "unknown", "--locale", "zh-CN")
        self.assertEqual(chinese.returncode, 0, chinese.stdout + chinese.stderr)
        self.assertIn("检查并更新", chinese.stdout)
        self.assertEqual(english.returncode, 0, english.stdout + english.stderr)
        self.assertIn("Check and update", english.stdout)
        self.assertEqual(invalid.returncode, 2)
        self.assertIn("未知的更新模式", invalid.stderr)

    def test_notes_restart_preserves_python_isolation_options(self):
        site = self.root / "untrusted-site"
        site.mkdir()
        marker = self.root / "unexpected-sitecustomize"
        (site / "sitecustomize.py").write_text(
            "import os, pathlib\npathlib.Path(os.environ['SITE_MARKER']).write_text('ran')\n"
        )
        env = {**self.env, "PYTHONPATH": str(site), "SITE_MARKER": str(marker)}
        script = str(self.copy / "scripts" / "notes.py")
        fallback = "import runpy, sys; sys.orig_argv = None; sys.argv = [sys.argv[1], '--help']; runpy.run_path(sys.argv[0], run_name='__main__')"
        for command in ([sys.executable, "-I", script, "--help"], [sys.executable, "-I", "-c", fallback, script]):
            with self.subTest(command=command[:3]):
                result = subprocess.run(
                    command, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(marker.exists(), "restarting notes.py must preserve -I")

    def test_configure_stdio_reconfigures_text_streams_to_utf8(self):
        import io

        scripts_dir = str(self.copy / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import fsutil

        out = io.TextIOWrapper(io.BytesIO(), encoding="ascii", errors="strict")
        err = io.TextIOWrapper(io.BytesIO(), encoding="ascii", errors="strict")
        string_stream = io.StringIO()
        with mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", err):
            fsutil.configure_stdio()
            print("中文输出", file=sys.stdout, flush=True)
            print("中文错误", file=sys.stderr, flush=True)
        self.assertEqual(out.encoding.lower(), "utf-8")
        self.assertEqual(err.encoding.lower(), "utf-8")
        with mock.patch.object(sys, "stdout", string_stream), mock.patch.object(sys, "stderr", string_stream):
            fsutil.configure_stdio()

    @_POSIX_AUTO_UPDATE
    def test_failed_atomic_exchange_keeps_previous_copy(self):
        self.publish("0.10.0")
        runner = """
import sys
sys.path.insert(0, sys.argv[1])
import update
def exchange(*_):
    raise OSError('synthetic filesystem failure')
update.exchange_directories = exchange
sys.exit(update.main(['now', '--locale', 'en']))
"""
        result = subprocess.run(
            [sys.executable, "-c", runner, str(self.copy / "scripts")],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("did not complete", result.stderr)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.9.0")
        self.assertTrue((self.home / ".codex" / "skills" / SKILL).is_symlink())

    @_POSIX_AUTO_UPDATE
    def test_process_killed_after_atomic_exchange_leaves_new_copy_available(self):
        self.publish("0.10.0")
        runner = """
import os, signal, sys
sys.path.insert(0, sys.argv[1])
import update
exchange = update.exchange_directories
def exchange_then_stop(*args):
    exchange(*args)
    os.kill(os.getpid(), signal.SIGKILL)
update.exchange_directories = exchange_then_stop
sys.exit(update.main(['now', '--locale', 'en']))
"""
        result = subprocess.run(
            [sys.executable, "-c", runner, str(self.copy / "scripts")],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        self.assertEqual(result.returncode, -signal.SIGKILL, result.stdout + result.stderr)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.10.0")
        self.assertTrue((self.home / ".codex" / "skills" / SKILL / "SKILL.md").is_file())

    @_POSIX_AUTO_UPDATE
    def test_local_directories_links_and_nested_records_are_not_deleted(self):
        self.publish("0.10.0")
        (self.copy / "empty-dir").mkdir()
        (self.copy / "custom").mkdir()
        (self.copy / "custom" / ".install-record.json").write_text("keep", encoding="utf-8")
        os.symlink(str(self.root), self.copy / "directory-link")
        result = self.run_command(self.copy / "scripts" / "update.py", "auto", "--locale", "en")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("local changes", result.stderr)
        self.assertTrue((self.copy / "empty-dir").is_dir())
        self.assertTrue((self.copy / "directory-link").is_symlink())
        self.assertEqual((self.copy / "custom" / ".install-record.json").read_text(), "keep")

    @_POSIX_AUTO_UPDATE
    def test_local_permission_change_is_not_overwritten(self):
        self.publish("0.10.0")
        marker = self.copy / "release-marker.txt"
        marker.chmod(marker.stat().st_mode ^ 0o100)
        mode = marker.stat().st_mode
        result = self.run_command(self.copy / "scripts" / "update.py", "auto", "--locale", "en")
        self.assertIn("local changes", result.stderr)
        self.assertEqual(marker.stat().st_mode, mode)
        self.assertEqual(marker.read_text(encoding="utf-8"), "0.9.0")

    @_POSIX_AUTO_UPDATE
    def test_skill_root_permission_change_is_not_overwritten(self):
        self.publish("0.10.0")
        self.copy.chmod(self.copy.stat().st_mode ^ 0o010)
        mode = self.copy.stat().st_mode
        result = self.run_command(self.copy / "scripts" / "update.py", "auto", "--locale", "en")
        self.assertIn("local changes", result.stderr)
        self.assertEqual(self.copy.stat().st_mode, mode)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.9.0")

    @_POSIX_AUTO_UPDATE
    def test_update_keeps_a_private_skill_root_private(self):
        (self.repo / "skill" / SKILL).chmod(0o700)
        installed = self.run_command(self.repo / "ae.py", "install", "--target", str(self.skills))
        self.assertEqual(installed.returncode, 0, installed.stdout + installed.stderr)
        self.publish("0.10.0")
        result = self.run_command(self.copy / "scripts" / "update.py", "now", "--locale", "en")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.copy.stat().st_mode & 0o777, 0o700)

    @_POSIX_AUTO_UPDATE
    def test_concurrent_edit_during_exchange_is_backed_up_and_reported(self):
        self.assert_concurrent_edit_reported("late-change.txt")

    @_POSIX_AUTO_UPDATE
    def test_concurrent_edit_to_retiring_evals_is_backed_up_and_reported(self):
        self._write_legacy_evals_state()
        self.assert_concurrent_edit_reported("evals/discovery-cases.json")

    def assert_concurrent_edit_reported(self, relative):
        self.publish("0.10.0")
        runner = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import update
exchange = update.exchange_directories
def exchange_with_edit(old, new):
    (Path(old) / sys.argv[2]).write_text('keep this change')
    exchange(old, new)
update.exchange_directories = exchange_with_edit
sys.exit(update.main(['now', '--locale', 'en']))
"""
        result = subprocess.run(
            [sys.executable, "-c", runner, str(self.copy / "scripts"), relative],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Updated annotation-everything", result.stdout)
        self.assertIn("changed while updating", result.stderr)
        backup = list(self.skills.glob(f".ae-update-*/annotation-everything/{relative}"))
        self.assertEqual(len(backup), 1, result.stderr)
        self.assertEqual(backup[0].read_text(), "keep this change")

    @_POSIX_AUTO_UPDATE
    def test_unreadable_previous_copy_after_exchange_still_reports_update(self):
        self.publish("0.10.0")
        runner = """
import sys
sys.path.insert(0, sys.argv[1])
import update
exchange = update.exchange_directories
snapshot = update.content_manifest.snapshot
swapped = False
def exchange_then_mark(*args):
    global swapped
    exchange(*args)
    swapped = True
def read_tree(path, **kwargs):
    if swapped:
        raise PermissionError('synthetic read failure')
    return snapshot(path, **kwargs)
update.exchange_directories = exchange_then_mark
update.content_manifest.snapshot = read_tree
sys.exit(update.main(['now', '--locale', 'en']))
"""
        result = subprocess.run(
            [sys.executable, "-c", runner, str(self.copy / "scripts")],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Updated annotation-everything", result.stdout)
        self.assertIn("previous copy changed", result.stderr)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.10.0")
        self.assertTrue(list(self.skills.glob(".ae-update-*/annotation-everything/release-marker.txt")))

    @_POSIX_AUTO_UPDATE
    def test_install_target_can_equal_xdg_data_home(self):
        target = Path(self.env["XDG_DATA_HOME"])
        installed = self.run_command(self.repo / "ae.py", "install", "--target", str(target))
        self.assertEqual(installed.returncode, 0, installed.stdout + installed.stderr)
        other_copy = target / SKILL
        self.publish("0.10.0")
        result = self.run_command(other_copy / "scripts" / "update.py", "now", "--locale", "en")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((other_copy / "release-marker.txt").read_text(encoding="utf-8"), "0.10.0")
        doctor = self.run_command(self.repo / "ae.py", "doctor", "--target", str(target), "--json")
        checks = json.loads(doctor.stdout)["results"]
        self.assertEqual(next(c["status"] for c in checks if c["code"] == "skill-copy-sync"), "pass")

    @_POSIX_AUTO_UPDATE
    def test_legacy_process_in_a_path_with_spaces_defers_update(self):
        target = self.root / "custom skills with spaces"
        installed = self.run_command(self.repo / "ae.py", "install", "--target", str(target))
        self.assertEqual(installed.returncode, 0, installed.stdout + installed.stderr)
        copy = target / SKILL
        self.publish("0.10.0")
        script = copy / "scripts" / "serve.py"
        original = script.read_bytes()
        marker = self.root / "legacy-ready"
        script.write_text("import pathlib, sys, time\npathlib.Path(sys.argv[1]).write_text('ready')\ntime.sleep(30)\n")
        process = subprocess.Popen(
            [sys.executable, str(script), str(marker)],
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: process.poll() is None and process.kill())
        deadline = time.monotonic() + 10
        while not marker.exists() and time.monotonic() < deadline:
            if process.poll() is not None:
                self.fail("synthetic legacy service exited before it was ready")
            time.sleep(0.05)
        self.assertTrue(marker.exists())
        script.write_bytes(original)
        result = self.run_command(copy / "scripts" / "update.py", "auto", "--locale", "en")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("running", result.stderr)
        self.assertEqual((copy / "release-marker.txt").read_text(encoding="utf-8"), "0.9.0")
        process.terminate()
        process.wait(timeout=10)

    @_POSIX_AUTO_UPDATE
    def test_unrelated_relative_serve_script_does_not_block_update(self):
        self.publish("0.10.0")
        other = self.root / "unrelated"
        other.mkdir()
        marker = self.root / "unrelated-ready"
        (other / "serve.py").write_text(
            "import pathlib, sys, time\npathlib.Path(sys.argv[1]).write_text('ready')\ntime.sleep(30)\n"
        )
        process = subprocess.Popen(
            [sys.executable, "serve.py", str(marker)],
            cwd=other,
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: process.poll() is None and process.kill())
        deadline = time.monotonic() + 10
        while not marker.exists() and time.monotonic() < deadline:
            if process.poll() is not None:
                self.fail("synthetic unrelated service exited before it was ready")
            time.sleep(0.05)
        self.assertTrue(marker.exists())
        result = self.run_command(self.copy / "scripts" / "update.py", "now", "--locale", "en")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.10.0")
        process.terminate()
        process.wait(timeout=10)

    @_POSIX_AUTO_UPDATE
    def test_ignored_files_in_previous_cache_are_not_installed_or_deleted(self):
        self.publish("0.10.0")
        local = self.copy / "local.txt"
        local.write_text("local", encoding="utf-8")
        first = self.run_command(self.copy / "scripts" / "update.py", "auto", "--locale", "en")
        self.assertIn("local changes", first.stderr)
        cache_root = Path(self.env["XDG_DATA_HOME"]) / SKILL / "updates"
        old_cache = next(cache_root.glob("*/release-*/skill/annotation-everything"))
        ignored = old_cache / "ignored-data.txt"
        ignored.write_text("keep", encoding="utf-8")
        local.unlink()
        result = self.run_command(self.copy / "scripts" / "update.py", "now", "--locale", "en")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.copy / "ignored-data.txt").exists())
        self.assertEqual(ignored.read_text(encoding="utf-8"), "keep")

    @_POSIX_AUTO_UPDATE
    def test_running_service_defers_update_until_it_stops(self):
        self.publish("0.10.0")
        review = self.root / "review"
        review.mkdir()
        (review / "index.html").write_text("<title>Synthetic</title>", encoding="utf-8")
        (review / "review.json").write_text("{}", encoding="utf-8")  # 无标识：不会登记到台账
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        server_env = {**self.env, "AE_HOME": str(self.home / "other-ledger")}
        server = subprocess.Popen(
            [sys.executable, str(self.copy / "scripts" / "serve.py"), str(review), "--port", str(port), "--no-open"],
            env=server_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: server.poll() is None and server.kill())
        deadline = time.monotonic() + 10
        while not (review / ".annotation-server.json").exists() and time.monotonic() < deadline:
            if server.poll() is not None:
                self.fail("synthetic review server exited before it was ready")
            time.sleep(0.05)
        self.assertTrue((review / ".annotation-server.json").is_file())
        result = self.run_command(self.copy / "scripts" / "update.py", "auto", "--locale", "en")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("running", result.stderr)
        self.assertIsNone(server.poll(), "the existing review server stays running")
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.9.0")
        server.terminate()
        server.wait(timeout=10)
        manual = self.run_command(self.copy / "scripts" / "update.py", "now", "--locale", "en")
        self.assertEqual(manual.returncode, 0, manual.stdout + manual.stderr)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.10.0")

    @_POSIX_AUTO_UPDATE
    def test_waiter_with_different_ledger_defers_update(self):
        self.publish("0.10.0")
        review = self.root / "waiting-review"
        review.mkdir()
        (review / "review.json").write_text('{"reviewId":"0123456789abcdef"}', encoding="utf-8")
        wait_env = {**self.env, "AE_HOME": str(self.home / "other-ledger")}
        waiter = subprocess.Popen(
            [sys.executable, str(self.copy / "scripts" / "notes.py"), "wait", str(review), "--timeout", "30"],
            env=wait_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: waiter.poll() is None and waiter.kill())
        deadline = time.monotonic() + 10
        while not list(review.glob(".annotation-wait.*.json")) and time.monotonic() < deadline:
            if waiter.poll() is not None:
                self.fail("synthetic waiter exited before it was ready")
            time.sleep(0.05)
        self.assertTrue(list(review.glob(".annotation-wait.*.json")))
        result = self.run_command(self.copy / "scripts" / "update.py", "auto", "--locale", "en")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("annotation process is running", result.stderr)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.9.0")
        waiter.terminate()
        waiter.wait(timeout=10)

    @_POSIX_AUTO_UPDATE
    def test_service_started_during_exchange_refuses_stale_code(self):
        self.publish("0.10.0")
        ready = self.root / "exchange-ready"
        resume = self.root / "exchange-resume"
        server_ready = self.root / "server-imported"
        review = self.root / "review-during-update"
        review.mkdir()
        (review / "index.html").write_text("<title>Synthetic</title>", encoding="utf-8")
        (review / "review.json").write_text("{}", encoding="utf-8")
        update_runner = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import update
exchange = update.exchange_directories
def delayed_exchange(*args):
    Path(sys.argv[2]).write_text('ready')
    deadline = time.monotonic() + 10
    while not Path(sys.argv[3]).exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    exchange(*args)
update.exchange_directories = delayed_exchange
sys.exit(update.main(['now', '--locale', 'en']))
"""
        updater = subprocess.Popen(
            [sys.executable, "-c", update_runner, str(self.copy / "scripts"), str(ready), str(resume)],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(lambda: updater.poll() is None and updater.kill())
        deadline = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < deadline:
            if updater.poll() is not None:
                self.fail("updater exited before the exchange boundary")
            time.sleep(0.05)
        self.assertTrue(ready.exists())
        serve_runner = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import serve
Path(sys.argv[2]).write_text('ready')
sys.exit(serve.serve(Path(sys.argv[3]), None, False, False, locale='en'))
"""
        server = subprocess.Popen(
            [sys.executable, "-c", serve_runner, str(self.copy / "scripts"), str(server_ready), str(review)],
            env={**self.env, "AE_HOME": str(self.root / "other-home")},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(lambda: server.poll() is None and server.kill())
        deadline = time.monotonic() + 10
        while not server_ready.exists() and time.monotonic() < deadline:
            if server.poll() is not None:
                self.fail("synthetic server exited before it imported its code")
            time.sleep(0.05)
        self.assertTrue(server_ready.exists())
        resume.write_text("go", encoding="utf-8")
        out, err = updater.communicate(timeout=15)
        self.assertEqual(updater.returncode, 0, out + err)
        out, err = server.communicate(timeout=15)
        self.assertEqual(server.returncode, 6, out + err)
        self.assertIn("skill was just updated", err)

    @_POSIX_AUTO_UPDATE
    def test_notes_started_during_exchange_reloads_the_new_code(self):
        notes_source = self.repo / "skill" / SKILL / "scripts" / "notes.py"
        source = notes_source.read_text(encoding="utf-8")
        notes_source.write_text(
            source.replace("def main(argv:", "print('NEW-NOTES-CODE-LOADED', file=sys.stderr)\ndef main(argv:", 1),
            encoding="utf-8",
        )
        self.publish("0.10.0")
        exchange_ready = self.root / "notes-exchange-ready"
        exchange_resume = self.root / "notes-exchange-resume"
        compiled = self.root / "old-notes-compiled"
        updater_code = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import update
exchange = update.exchange_directories
def delayed_exchange(*args):
    Path(sys.argv[2]).write_text('ready')
    deadline = time.monotonic() + 10
    while not Path(sys.argv[3]).exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    exchange(*args)
update.exchange_directories = delayed_exchange
sys.exit(update.main(['now', '--locale', 'en']))
"""
        updater = subprocess.Popen(
            [sys.executable, "-c", updater_code, str(self.copy / "scripts"), str(exchange_ready), str(exchange_resume)],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(lambda: updater.poll() is None and updater.kill())
        deadline = time.monotonic() + 10
        while not exchange_ready.exists() and time.monotonic() < deadline:
            if updater.poll() is not None:
                self.fail("updater exited before the exchange boundary")
            time.sleep(0.05)
        self.assertTrue(exchange_ready.exists())
        notes_code = """
import sys
from pathlib import Path
script, ready = sys.argv[1:]
code = compile(Path(script).read_text(), script, 'exec')
Path(ready).write_text('compiled')
sys.argv = [script, '--help']
exec(code, {'__name__': '__main__', '__file__': script})
"""
        notes = subprocess.Popen(
            [sys.executable, "-c", notes_code, str(self.copy / "scripts" / "notes.py"), str(compiled)],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(lambda: notes.poll() is None and notes.kill())
        deadline = time.monotonic() + 10
        while not compiled.exists() and time.monotonic() < deadline:
            if notes.poll() is not None:
                self.fail("synthetic notes command exited before compiling old code")
            time.sleep(0.05)
        self.assertTrue(compiled.exists())
        exchange_resume.write_text("go", encoding="utf-8")
        out, err = updater.communicate(timeout=15)
        self.assertEqual(updater.returncode, 0, out + err)
        out, err = notes.communicate(timeout=15)
        self.assertEqual(notes.returncode, 0, out + err)
        self.assertIn("NEW-NOTES-CODE-LOADED", err)

    @_POSIX_AUTO_UPDATE
    def test_running_review_service_defers_update(self):
        """台账里登记的审阅有活着的服务（状态文件 + 台账条目）时推迟替换。"""
        self.publish("0.10.0")
        review = self.root / "review-running"
        review.mkdir()
        (review / "index.html").write_text("<title>Synthetic</title>", encoding="utf-8")
        (review / "review.json").write_text(json.dumps({"app": SKILL, "reviewId": "a" * 16}), encoding="utf-8")
        ledger_file = self.home / "ledger" / "reviews.json"
        ledger_file.parent.mkdir(parents=True, exist_ok=True)
        ledger_file.write_text(
            json.dumps({"version": 1, "reviews": {"a" * 16: {"dir": str(review), "port": 8765}}}), encoding="utf-8"
        )
        (review / ".annotation-server.json").write_text(
            json.dumps({"app": SKILL, "version": "0.9.0", "pid": os.getpid(), "port": 8765, "dir": str(review)}),
            encoding="utf-8",
        )
        result = self.run_command(self.copy / "scripts" / "update.py", "now", "--locale", "en")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("review server or annotation process is running", result.stderr)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.9.0")

    @_POSIX_AUTO_UPDATE
    def test_cache_lock_reports_busy_and_auto_stays_silent(self):
        # 更新器按解析后的副本路径算缓存目录，测试也要用解析后的路径才算到同一把锁
        cache = (
            Path(self.env["XDG_DATA_HOME"])
            / SKILL
            / "updates"
            / hashlib.sha256(os.fsencode(str(self.copy.resolve()))).hexdigest()[:24]
        )
        cache.mkdir(parents=True, exist_ok=True)
        sys.path.insert(0, str(self.copy / "scripts"))
        import fsutil

        with fsutil.flocked(cache / "lock", exclusive=True):
            busy = self.run_command(self.copy / "scripts" / "update.py", "now", "--locale", "en")
            self.assertEqual(busy.returncode, 0, busy.stdout + busy.stderr)
            self.assertIn("Another update check is in progress.", busy.stdout)
            auto = self.run_command(self.copy / "scripts" / "update.py", "auto", "--locale", "en")
            self.assertEqual(auto.returncode, 0, auto.stdout + auto.stderr)
            self.assertEqual(auto.stdout + auto.stderr, "", "auto 模式只静默返回")
        after = self.run_command(self.copy / "scripts" / "update.py", "check", "--locale", "en")
        self.assertEqual(after.returncode, 0, after.stdout + after.stderr)
        self.assertIn("0.9.0", after.stdout, "锁释放后照常检查")

    @_POSIX_AUTO_UPDATE
    def test_update_refuses_when_the_update_lock_is_a_symlink(self):
        self.publish("0.10.0")
        # 协调锁在技能副本的上级目录（与 copy_tracked_skill 的内容指纹无关）
        lock = self.copy.parent / ".annotation-everything-update.lock"
        target = self.root / "lock-target"
        target.write_text("", encoding="utf-8")
        lock.symlink_to(target)
        result = self.run_command(self.copy / "scripts" / "update.py", "now", "--locale", "en")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Could not verify review server status", result.stderr)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.9.0")
        self.assertEqual(target.read_text(encoding="utf-8"), "", "没有锁符号链接指向的文件")

    def _import_repo_update(self):
        scripts_dir = str(ROOT / "skill" / SKILL / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import update

        return update

    def test_windows_update_storage_uses_localappdata_when_xdg_unset(self):
        update = self._import_repo_update()

        local_app = self.home / "AppData" / "Local"
        with (
            mock.patch.object(update.fsutil, "is_windows", return_value=True),
            mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local_app)}, clear=False),
        ):
            os.environ.pop("XDG_DATA_HOME", None)
            path = update.update_storage(self.copy)
        self.assertTrue(path.is_relative_to(local_app.resolve()), path)

    def test_windows_has_legacy_process_detects_exe_and_reports_enum_failure(self):
        update = self._import_repo_update()

        record = json.loads((self.copy / ".install-record.json").read_text(encoding="utf-8"))
        serve_path = self.copy / "scripts" / "serve.py"
        with (
            mock.patch.object(update.fsutil, "is_windows", return_value=True),
            mock.patch.object(
                update, "_list_processes", return_value=[(101, ""), (202, f'python.exe "{serve_path}" "r"')]
            ),
        ):
            self.assertTrue(update.has_legacy_process(self.copy, record))

        with (
            mock.patch.object(update.fsutil, "is_windows", return_value=True),
            mock.patch.object(
                update, "_list_processes", side_effect=update.UpdateError("cli.update.cannotVerifyServices")
            ),
        ):
            with self.assertRaises(update.UpdateError) as caught:
                update.has_legacy_process(self.copy, record)
            self.assertEqual(caught.exception.key, "cli.update.cannotVerifyServices")

    def test_has_running_review_detects_overview_home(self):
        update = self._import_repo_update()

        status_path = self.home / "ledger" / ".overview-home-status.json"
        status_path.parent.mkdir(parents=True, exist_ok=True)
        status_path.write_text(json.dumps({"app": SKILL, "pid": os.getpid()}), encoding="utf-8")
        with mock.patch.dict(os.environ, self.env):
            self.assertTrue(update.has_running_review())

    def test_windows_check_mode_points_to_manual_upgrade(self):
        self.publish("0.10.0")
        runner = (
            "import sys, unittest.mock\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import update\n"
            "with unittest.mock.patch.object(update.fsutil, 'is_windows', return_value=True):\n"
            "    sys.exit(update.main(['check', '--locale', 'en']))\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", runner, str(self.copy / "scripts")],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("0.10.0", result.stdout)
        self.assertIn("ae.py upgrade", result.stdout)
        self.assertEqual((self.copy / "release-marker.txt").read_text(encoding="utf-8"), "0.9.0")

    def test_windows_process_cwd_configures_ctypes_argtypes_and_restype(self):
        import ctypes
        from ctypes import wintypes

        update = self._import_repo_update()
        expected = {
            "OpenProcess": ([wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
            "IsWow64Process": ([wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)], wintypes.BOOL),
            "ReadProcessMemory": (
                [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)],
                wintypes.BOOL,
            ),
            "CloseHandle": ([wintypes.HANDLE], wintypes.BOOL),
            "NtQueryInformationProcess": (
                [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)],
                ctypes.c_long,
            ),
        }

        class CheckedFn:
            def __init__(self, name, impl):
                self.name = name
                self.impl = impl
                self.argtypes = None
                self.restype = None

            def __call__(self, *args):
                exp_args, exp_res = expected[self.name]
                if self.argtypes != exp_args or self.restype != exp_res:
                    raise AssertionError(f"{self.name} 缺少精确 argtypes/restype: {self.argtypes!r}, {self.restype!r}")
                return self.impl(*args)

        closed = []
        high_handle = (1 << 40) + 0x42
        cwd_bytes = "D:\\synthetic\\cwd".encode("utf-16-le")

        def fake_read_mem(_h, addr, out_buf, size, read_ptr):
            raw_addr = addr.value if hasattr(addr, "value") else addr
            if raw_addr == 0x10020:
                out_buf._obj.value = 0x20000
                read_ptr._obj.value = 8
            elif raw_addr == 0x20038:
                out_buf._obj.Length = len(cwd_bytes)
                out_buf._obj.MaximumLength = len(cwd_bytes)
                out_buf._obj.Buffer = 0x30000
                read_ptr._obj.value = size
            elif raw_addr == 0x30000:
                ctypes.memmove(out_buf, cwd_bytes, len(cwd_bytes))
                read_ptr._obj.value = len(cwd_bytes)
            else:
                return 0
            return 1

        def fake_nt_query(_h, _cls, out_pbi, size, ret_len):
            out_pbi._obj.PebBaseAddress = 0x10000
            ret_len._obj.value = size
            return 0

        class FakeKernel32:
            OpenProcess = CheckedFn("OpenProcess", lambda *_a: high_handle)
            IsWow64Process = CheckedFn("IsWow64Process", lambda _h, _p: 1)
            ReadProcessMemory = CheckedFn("ReadProcessMemory", fake_read_mem)
            CloseHandle = CheckedFn("CloseHandle", lambda h: closed.append(h) or 1)

        class FakeNtdll:
            NtQueryInformationProcess = CheckedFn("NtQueryInformationProcess", fake_nt_query)

        def fake_windll(name, use_last_error=False):
            return FakeKernel32() if name == "kernel32" else FakeNtdll()

        with mock.patch.object(ctypes, "WinDLL", side_effect=fake_windll, create=True):
            self.assertEqual(update._windows_process_cwd(999999), "D:\\synthetic\\cwd")
        self.assertEqual(closed, [high_handle])

    def test_update_uses_fsutil_is_windows(self):
        update = self._import_repo_update()
        self.assertFalse(hasattr(update, "_is_windows"))


if __name__ == "__main__":
    unittest.main()
