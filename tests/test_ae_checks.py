"""ae.py 检查项函数的测试：直接导入，构造状态，断言返回记录的级别与修复命令。"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import ae  # noqa: E402

PASS, WARN, FAIL = ae.LEVEL_PASS, ae.LEVEL_WARN, ae.LEVEL_FAIL
FIX_INSTALL = "ae.py install"


def make_repo(root: Path, version: str = "9.9.9") -> Path:
    """构造一个带最小技能本体的合成仓库。"""
    skill = root / "skill" / "annotation-everything"
    (skill / "scripts").mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: annotation-everything\n---\n合成技能\n", encoding="utf-8")
    (skill / "scripts" / "serve.py").write_text(f'VERSION = "{version}"\n', encoding="utf-8")
    return root


class CheckFunctionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ae-check-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = make_repo(self.root / "repo")
        self.copy = self.root / "skills" / "annotation-everything"
        self.record = {
            "repo": str(self.repo),
            "commit": "0" * 40,
            "version": "9.9.9",
            "installed_at": "2026-10-29T00:00:00+08:00",
            "links": [],
        }

    def install_copy(self):
        ae.copy_skill(self.repo / "skill" / "annotation-everything", self.copy)
        (self.copy / ae.RECORD_NAME).write_text(json.dumps(self.record), encoding="utf-8")

    def ctx(self, **overrides):
        values = {"skill_copy": self.copy, "repo": self.repo, "record": self.record}
        values.update(overrides)
        return ae.DoctorContext(**values)

    def assert_fix_install(self, fix_command: str):
        tokens = ae.command_tokens(fix_command)
        self.assertGreaterEqual(len(tokens), 3, fix_command)
        self.assertEqual(Path(tokens[1]).name, "ae.py", fix_command)
        self.assertEqual(tokens[2:], ["install"], fix_command)
        if os.name != "nt":
            self.assertTrue(fix_command.rstrip().endswith(FIX_INSTALL), fix_command)

    def test_python_version_passes_on_modern_interpreter(self):
        self.assertEqual(ae.check_python(self.ctx()).level, PASS)

    def test_copy_present_fails_without_fix_when_missing(self):
        result = ae.check_copy_present(self.ctx())
        self.assertEqual(result.level, FAIL)
        self.assert_fix_install(result.fix_command)
        self.assertEqual(result.code, "skill-copy-present")
        self.assertEqual(result.category, "安装状态")

    def test_copy_present_passes_when_installed(self):
        self.install_copy()
        self.assertEqual(ae.check_copy_present(self.ctx()).level, PASS)

    def test_copy_sync_passes_when_identical(self):
        self.install_copy()
        self.assertEqual(ae.check_copy_sync(self.ctx()).level, PASS)

    def test_copy_sync_fails_on_local_modification_with_fix(self):
        self.install_copy()
        (self.copy / "SKILL.md").write_text("手工改动", encoding="utf-8")
        result = ae.check_copy_sync(self.ctx())
        self.assertEqual(result.level, FAIL)
        self.assertEqual(result.code, "skill-copy-sync")
        self.assert_fix_install(result.fix_command)

    def test_copy_sync_fails_on_extra_file_in_copy(self):
        self.install_copy()
        (self.copy / "手工.txt").write_text("多余文件", encoding="utf-8")
        self.assertEqual(ae.check_copy_sync(self.ctx()).level, FAIL)

    def test_copy_sync_skips_comparison_when_copy_missing(self):
        self.assertEqual(ae.check_copy_sync(self.ctx(skill_copy=self.root / "nope")).level, WARN)

    def test_copy_sync_skips_comparison_when_repo_unavailable(self):
        self.install_copy()
        self.assertEqual(ae.check_copy_sync(self.ctx(repo=None)).level, WARN)

    def test_copy_sync_ignores_cache_and_record_files(self):
        self.install_copy()
        cache = self.copy / "scripts" / "__pycache__"
        cache.mkdir()
        (cache / "serve.pyc").write_bytes(b"bytecode")
        (self.copy / "scripts" / ".DS_Store").write_bytes(b"junk")
        self.assertEqual(ae.check_copy_sync(self.ctx()).level, PASS)

    def test_copy_version_passes_when_record_matches_repo(self):
        self.install_copy()
        self.assertEqual(ae.check_copy_version(self.ctx()).level, PASS)

    def test_copy_version_fails_when_repo_upgraded(self):
        self.install_copy()
        result = ae.check_copy_version(self.ctx(record={**self.record, "version": "0.1.0"}))
        self.assertEqual(result.level, FAIL)
        self.assertEqual(result.code, "skill-copy-version")
        self.assert_fix_install(result.fix_command)

    def test_copy_version_skips_comparison_without_record_or_repo(self):
        self.install_copy()
        self.assertEqual(ae.check_copy_version(self.ctx(record=None)).level, WARN)
        self.assertEqual(ae.check_copy_version(self.ctx(repo=None)).level, WARN)

    def run_maintenance(self, command, *args, expected=0):
        env = {
            "HOME": str(self.root),
            "USERPROFILE": str(self.root),
            "AE_HOME": str(self.root / "ledger"),
            "CODEX_HOME": str(self.root / "codex"),
            "CLAUDE_SKILLS_DIR": str(self.root / "default"),
            "PATH": str(self.root / "empty"),
        }
        self.addCleanup(ae.set_locale, ae.current_locale())
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, env), patch.object(ae, "list_processes", return_value=[]):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = ae.main([command, *args, "--target", str(self.copy.parent), "--locale", "en"])
        self.assertEqual(code, expected, out.getvalue() + err.getvalue())
        if command == "doctor":
            doc = json.loads(out.getvalue())
            if expected == 2:
                return doc
            return {item["code"]: item for item in doc["results"]}
        return out.getvalue() + err.getvalue()

    def test_doctor_exit_codes_and_preview_do_not_change_the_target(self):
        missing = self.run_maintenance("doctor", "--json", expected=1)
        self.assertEqual(missing["skill-copy-present"]["status"], "fail")
        self.assertEqual(missing["skill-copy-sync"]["status"], "warn")
        self.assertIn(str(self.copy.parent), missing["skill-copy-present"]["fix_command"])
        self.run_maintenance("install")
        ok = self.run_maintenance("doctor", "--json")
        self.assertEqual(ok["skill-copy-sync"]["status"], "pass")
        if os.name != "nt":  # Windows 还会在系统约定位置查工具
            self.assertEqual(ok["pdffonts"]["status"], "warn")
        extra = self.copy / "local-file.txt"
        extra.write_bytes(b"local-only")
        self.assertEqual(self.run_maintenance("doctor", "--json", expected=1)["skill-copy-sync"]["status"], "fail")
        self.run_maintenance("repair", "--dry-run", expected=1)
        self.assertEqual(extra.read_bytes(), b"local-only")
        (self.copy / ae.RECORD_NAME).write_bytes(b"{")
        self.assertIn("error", self.run_maintenance("doctor", "--json", expected=2))

    def test_doctor_distinguishes_current_source_from_another_intact_installation(self):
        self.run_maintenance("install")
        self.assertEqual(self.run_maintenance("doctor", "--json")["skill-copy-source"]["status"], "pass")
        other = self.root / "release"
        shutil.copytree(self.copy, other / ae.SKILL_SRC)
        for skill in (other / ae.SKILL_SRC, self.copy):
            (skill / "SKILL.md").write_text("另一份同版本的检出", encoding="utf-8")
        path = self.copy / ae.RECORD_NAME
        record = json.loads(path.read_text(encoding="utf-8"))
        record["repo"] = str(other)
        path.write_text(json.dumps(record), encoding="utf-8")
        checks = self.run_maintenance("doctor", "--json")
        self.assertEqual(checks["skill-copy-sync"]["status"], "pass")  # 与登记的来源一致
        self.assertEqual(checks["skill-copy-source"]["status"], "warn")
        self.assertIn("doctor", checks["skill-copy-source"]["message"])
        self.assertIn(str(self.copy.parent), checks["skill-copy-source"]["message"])
        self.run_maintenance("install")
        path.unlink()
        missing = self.run_maintenance("doctor", "--json")
        self.assertEqual(missing["skill-copy-version"]["status"], "warn")
        self.assertEqual(missing["skill-copy-source"]["status"], "warn")
        self.assertFalse(path.exists())
        self.assertFalse((self.root / "default").exists())

    def test_upgrade_preserves_working_copy_when_source_lacks_a_required_script(self):
        self.run_maintenance("install")
        self.run_maintenance("doctor", "--json")
        before = (self.copy / ae.RECORD_NAME).read_bytes()
        old = json.loads(before)["version"]
        other = self.root / "candidate"
        shutil.copytree(self.copy, other / ae.SKILL_SRC)
        serve = other / ae.SERVE_PY
        serve.write_text(serve.read_text(encoding="utf-8").replace(old, "99.1.2"), encoding="utf-8")
        with patch.object(ae, "__file__", str(other / "ae.py")):
            for name in (
                "scripts/review_stop.py",
                "scripts/notes.py",
                "scripts/listener.py",
                "scripts/report_freshness.py",
                "scripts/viewer_template.html",
                "scripts/skill_sources.py",
                "scripts/pptx_build.py",
                "scripts/pptx_powerpoint.py",
                "scripts/pptx_render.py",
                "word-taskpane/word-evidence.js",
                "references/protocol.md",
                "references/workflow.en.md",
                "references/workflow.zh-CN.md",
                "references/report-base.css",
            ):
                required = other / ae.SKILL_SRC / name
                script = required.read_bytes()
                required.unlink()
                error = self.run_maintenance("upgrade", expected=1)
                for value in (old, "99.1.2", required.name, str(self.copy)):
                    self.assertIn(value, error)
                self.assertEqual((self.copy / ae.RECORD_NAME).read_bytes(), before)
                self.assertEqual((self.copy / name).read_bytes(), script)
                self.assertFalse(required.exists())
                required.write_bytes(script)
            self.run_maintenance("upgrade")
            self.assertEqual(json.loads((self.copy / ae.RECORD_NAME).read_bytes())["version"], "99.1.2")

    def test_check_result_fields(self):
        result = ae.check_python(self.ctx())
        self.assertEqual(
            {f.name for f in __import__("dataclasses").fields(result)},
            {"code", "category", "level", "message", "fix_command"},
        )


class OverviewHomeDoctorTests(unittest.TestCase):
    """体检跳过总览首页：首页进程不进审阅服务计数，也不算孤儿审阅。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ae-home-doctor-")
        self.addCleanup(self.temp.cleanup)
        self.ae_home = Path(self.temp.name) / "ledger"
        self.ae_home.mkdir(parents=True)
        (self.ae_home / "reviews.json").write_text(json.dumps({"version": 1, "reviews": {}}), encoding="utf-8")
        self.serve = ROOT / "skill" / "annotation-everything" / "scripts" / "serve.py"
        self.home_line = f"python3 {self.serve} overview --no-open"

    def ctx(self, lister):
        return ae.DoctorContext(
            skill_copy=Path(self.temp.name) / "copy",
            repo=None,
            record=None,
            ledger_home=self.ae_home,
            process_lister=lister,
            port_probe=lambda port: None,
        )

    def test_find_orphan_servers_skips_overview_home(self):
        self.assertEqual(
            ae.find_orphan_servers({}, lambda: [(99, self.home_line)], probe=lambda port: None),
            [],
            "总览首页不是孤儿审阅，孤儿修复也不该碰它",
        )

    def test_check_orphan_servers_skips_overview_home_in_count(self):
        result = ae.check_orphan_servers(self.ctx(lambda: [(99, self.home_line)]))
        self.assertEqual(result.level, PASS, result.message)
        self.assertNotIn("99", result.message, "首页进程不进审阅服务计数")


if __name__ == "__main__":
    unittest.main()
