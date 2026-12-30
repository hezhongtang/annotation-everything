"""ae.py --target 的测试：技能副本装到指定目录，doctor / repair / uninstall 对其同样生效。

均为合成环境：HOME、CLAUDE_SKILLS_DIR、CODEX_HOME 与审阅台账（AE_HOME）全部指向临时目录，
绝不触碰真实家目录。CLI 用例子进程运行 ae.py；单元用例直接导入 ae。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
AE = ROOT / "ae.py"
SKILL_SRC = ROOT / "skill" / "annotation-everything"
sys.path.insert(0, str(ROOT))

import host_isolation  # noqa: E402

# 直接跑 unittest 的旧入口与 verify.py 共用同一隔离协议：--target 的 doctor 走真实全机进程视图
host_isolation.require_for_module(__name__)

import ae  # noqa: E402

RECORD_NAME = ae.RECORD_NAME
SKILL = "annotation-everything"
EVAL_SKILL_ENTRIES = (
    "evals/align-navigation-visual-external/files/installed-skills/synthetic-brief-kit/SKILL.md",
    "evals/generate-method-specified/files/installed-skills/synthetic-brief-kit/SKILL.md",
    "evals/generate-method-external-gaps/files/installed-skills/synthetic-brief-lite/SKILL.md",
    "evals/english-apply-and-stop/files/installed-skills/synthetic-script-scope/SKILL.md",
)


def content_manifest_module():
    spec = importlib.util.spec_from_file_location(
        "ae_target_content_manifest", SKILL_SRC / "scripts" / "content_manifest.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def has_eval_tree_keys(tree: dict) -> bool:
    return any(key == "evals" or key.startswith("evals/") for key in tree)


def snapshot(root: Path) -> dict:
    """目录内容快照：相对路径 -> 内容哈希；排除安装记录、缓存与顶层 evals/。"""
    entries = {}
    for path in sorted(root.rglob("*")):
        if path.is_dir():
            continue
        rel = path.relative_to(root).as_posix()
        if (
            rel == RECORD_NAME
            or rel == "evals"
            or rel.startswith("evals/")
            or "__pycache__" in path.parts
            or rel.endswith((".pyc", ".DS_Store"))
        ):
            continue
        entries[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return entries


class TargetCliTests(unittest.TestCase):
    """命令行行为：子进程运行 ae.py，环境全部指向临时目录。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ae-target-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.skills = self.home / ".claude" / "skills"
        self.target = self.root / "custom-skills"
        self.env = {
            **os.environ,
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "CLAUDE_SKILLS_DIR": str(self.skills),
            "CODEX_HOME": str(self.home / ".codex"),
            "AE_HOME": str(self.root / "ledger"),  # 运行状态检查读台账：指向临时目录
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def run_ae(self, *args):
        return subprocess.run(
            [sys.executable, str(AE), *args], cwd=self.home, env=self.env, capture_output=True, text=True, timeout=120
        )

    @property
    def default_copy(self) -> Path:
        return self.skills / SKILL

    @property
    def target_copy(self) -> Path:
        return self.target / SKILL

    def install_at_target(self, *extra):
        p = self.run_ae("install", "--target", str(self.target), *extra)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def doctor_json(self, *extra):
        p = self.run_ae("doctor", "--json", *extra)
        return p, json.loads(p.stdout)

    @staticmethod
    def install_results(doc) -> list:
        return [r for r in doc["results"] if r["category_id"] == "install"]

    def test_install_target_copies_skill_into_custom_dir(self):
        self.install_at_target()
        self.assertTrue((self.target_copy / "SKILL.md").is_file(), "副本应装到 --target 目录")
        self.assertTrue((self.target_copy / "scripts" / "serve.py").is_file())
        self.assertFalse((self.target_copy / "evals").exists(), "--target 副本也不含顶层 evals/")
        self.assertTrue((SKILL_SRC / "evals").is_dir(), "源码 evals/ 保留")
        self.assertEqual(snapshot(self.target_copy), snapshot(SKILL_SRC), "除顶层 evals/ 外副本内容与技能本体一致")
        self.assertFalse(self.default_copy.exists(), "缺省位置不应被写入")

    def test_install_target_excludes_evals_and_records_distribution_tree(self):
        self.install_at_target()
        self.assertFalse((self.target_copy / "evals").exists())
        skill_md = sorted(p.relative_to(self.target_copy).as_posix() for p in self.target_copy.rglob("SKILL.md"))
        self.assertEqual(skill_md, ["SKILL.md"])
        for rel in EVAL_SKILL_ENTRIES:
            self.assertFalse((self.target_copy / rel).exists(), f"--target 副本不含 {rel}")
            self.assertTrue((SKILL_SRC / rel).is_file(), f"源码保留 {rel}")
        record = json.loads((self.target_copy / RECORD_NAME).read_text(encoding="utf-8"))
        self.assertFalse(has_eval_tree_keys(record["tree"]))
        cm = content_manifest_module()
        self.assertEqual(cm.missing_required(self.target_copy), [])
        self.assertTrue(cm.matches_installed_tree(self.target_copy, record["tree"]))
        self.assertTrue((SKILL_SRC / "evals" / "discovery-cases.json").is_file(), "仓库内评测仍可访问源码模拟技能")

    def test_target_repair_removes_legacy_evals_without_false_drift(self):
        self.target_copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(SKILL_SRC, self.target_copy, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
        cm = content_manifest_module()
        record = {
            "repo": str(ROOT),
            "commit": "0" * 40,
            "version": ae.read_version(ROOT),
            "installed_at": "2026-12-01T00:00:00+00:00",
            "links": [],
            "tree": cm.snapshot(self.target_copy, include_evals=True),
        }
        (self.target_copy / RECORD_NAME).write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        self.assertTrue((self.target_copy / "evals").is_dir())

        _, before = self.doctor_json("--target", str(self.target))
        sync = next(r for r in before["results"] if r["code"] == "skill-copy-sync")
        self.assertEqual(sync["status"], "pass", "doctor 比对不因旧副本残留 evals/ 误报漂移")
        version = next(r for r in before["results"] if r["code"] == "skill-copy-version")
        self.assertEqual(version["status"], "pass", "同版本旧安装也可通过 repair 移除样例")

        p = self.run_ae("repair", "--target", str(self.target))
        self.assertIn(p.returncode, (0, 1), p.stdout + p.stderr)
        self.assertFalse((self.target_copy / "evals").exists(), "repair 重新同步后旧样例退出且不再复制")
        after_record = json.loads((self.target_copy / RECORD_NAME).read_text(encoding="utf-8"))
        self.assertFalse(has_eval_tree_keys(after_record["tree"]))
        self.assertEqual(cm.missing_required(self.target_copy), [])
        _, after = self.doctor_json("--target", str(self.target))
        install_items = self.install_results(after)
        self.assertTrue(all(r["status"] == "pass" for r in install_items), after)

    def test_install_target_writes_record(self):
        self.install_at_target()
        record = json.loads((self.target_copy / RECORD_NAME).read_text(encoding="utf-8"))
        self.assertEqual(record["repo"], str(ROOT))
        self.assertEqual(record["links"], [])

    def test_install_target_wins_over_claude_skills_dir(self):
        self.install_at_target()
        self.assertTrue(self.target_copy.is_dir(), "--target 显式指定时优先于 CLAUDE_SKILLS_DIR")
        self.assertFalse(self.default_copy.exists())

    def test_doctor_passes_at_target_after_install(self):
        self.install_at_target()
        p, doc = self.doctor_json("--target", str(self.target))
        install_items = self.install_results(doc)
        self.assertTrue(install_items, doc["results"])
        self.assertTrue(all(r["level"] == "通过" for r in install_items), doc["results"])

    def test_doctor_without_target_still_checks_default_location(self):
        self.install_at_target()
        p, doc = self.doctor_json()
        failing = [r["code"] for r in self.install_results(doc) if r["level"] == "失败"]
        self.assertEqual(failing, ["skill-copy-present"], "缺省位置没有副本，应如实报告")

    def test_doctor_missing_copy_fix_command_includes_target(self):
        p, doc = self.doctor_json("--target", str(self.target))
        failing = {r["code"]: r for r in self.install_results(doc) if r["level"] == "失败"}
        self.assertEqual(list(failing), ["skill-copy-present"])
        self.assertIn("--target", failing["skill-copy-present"]["fix_command"])
        self.assertIn(str(self.target), failing["skill-copy-present"]["fix_command"])

    def test_doctor_version_differs_fix_command_includes_target(self):
        self.install_at_target()
        record_path = self.target_copy / RECORD_NAME
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["version"] = "0.0.1"
        record_path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        p, doc = self.doctor_json("--target", str(self.target))
        failing = {r["code"]: r for r in self.install_results(doc) if r["level"] == "失败"}
        self.assertEqual(list(failing), ["skill-copy-version"])
        self.assertIn("--target", failing["skill-copy-version"]["fix_command"])
        self.assertIn(str(self.target), failing["skill-copy-version"]["fix_command"])

    def test_repair_resyncs_copy_at_target(self):
        self.install_at_target()
        (self.target_copy / "手工改动.txt").write_text("多余文件", encoding="utf-8")
        _, before = self.doctor_json("--target", str(self.target))
        self.assertNotIn("git-hooks", {r["code"] for r in before["results"]})
        p = self.run_ae("repair", "--target", str(self.target))
        self.assertIn(p.returncode, (0, 1), p.stdout + p.stderr)
        self.assertEqual(snapshot(self.target_copy), snapshot(SKILL_SRC), "repair 应重新同步自定义位置的副本")
        p2, doc2 = self.doctor_json("--target", str(self.target))
        self.assertTrue(all(r["level"] == "通过" for r in self.install_results(doc2)), doc2["results"])

    def test_uninstall_removes_copy_and_links_at_target(self):
        try:
            probe_src = self.root / "probe-src"
            probe_src.mkdir()
            os.symlink(str(probe_src), str(self.root / "probe-link"), target_is_directory=True)
        except OSError:
            self.skipTest("当前 Windows 账户无符号链接权限；--target 直接安装无需链接")
        self.install_at_target("--link", "codex")
        codex_link = self.home / ".codex" / "skills" / SKILL
        self.assertTrue(codex_link.is_symlink(), "内置 --link 指向自定义位置的副本")
        self.assertEqual(os.path.realpath(str(codex_link)), str(self.target_copy.resolve()))
        p = self.run_ae("uninstall", "--target", str(self.target))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(self.target_copy.exists(), "自定义位置的副本应删除")
        self.assertFalse(codex_link.exists(), "指向它的链接应删除")

    def test_uninstall_target_without_install_is_hint_only(self):
        p = self.run_ae("uninstall", "--target", str(self.target))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("未安装", p.stdout)

    def test_install_target_overlapping_source_is_refused(self):
        p = self.run_ae("install", "--target", str(ROOT / "skill"))
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertFalse(self.default_copy.exists(), "拒绝时不应改写缺省位置")


class TargetUnitTests(unittest.TestCase):
    """单元行为：副本位置解析、修复命令、--target 进入体检上下文与 serve.py 识别。"""

    KEYS = ("HOME", "USERPROFILE", "CLAUDE_SKILLS_DIR", "CODEX_HOME")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ae-target-unit-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self._saved = {key: os.environ.get(key) for key in self.KEYS}
        os.environ.update(
            {
                "HOME": str(self.home),
                "USERPROFILE": str(self.home),
                "CLAUDE_SKILLS_DIR": str(self.home / ".claude" / "skills"),
                "CODEX_HOME": str(self.home / ".codex"),
            }
        )

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_resolve_copy_dir_default_and_custom(self):
        self.assertEqual(
            ae.resolve_copy_dir(None),
            self.home / ".claude" / "skills" / SKILL,
            "缺省走 CLAUDE_SKILLS_DIR 或 ~/.claude/skills",
        )
        custom = self.root / "anywhere"
        self.assertEqual(ae.resolve_copy_dir(custom), custom / SKILL)

    def test_resolve_copy_dir_expands_user(self):
        self.assertEqual(ae.resolve_copy_dir("~/ae-target-fixture"), self.home / "ae-target-fixture" / SKILL)

    def test_install_fix_appends_target_only_when_given(self):
        py = ae._python_cli()
        self.assertEqual(ae.install_fix(None), f"{py} ae.py install")
        repo = Path("/repo")
        self.assertEqual(ae.install_fix(repo), f"{py} {ae._quote_cli(str(repo / 'ae.py'))} install")
        target = Path("/dir with space")
        self.assertEqual(
            ae.install_fix(repo, target),
            f"{py} {ae._quote_cli(str(repo / 'ae.py'))} install --target {ae._quote_cli(str(target))}",
        )

    def test_install_fix_preserves_script_and_target_shell_arguments(self):
        repo = self.root / "repo with space & 'quote'"
        target = self.root / "target with space"
        tokens = (
            ae.command_tokens(ae.install_fix(repo, target))
            if os.name == "nt"
            else shlex.split(ae.install_fix(repo, target))
        )
        self.assertEqual(tokens, [ae._python_cli(), str(repo / "ae.py"), "install", "--target", str(target)])

    def test_orphan_fix_command_preserves_custom_target(self):
        target = self.root / "custom target"
        copy = target / SKILL
        scripts = copy / "scripts"
        scripts.mkdir(parents=True)
        serve = scripts / "serve.py"
        serve.write_text("# 合成脚本\n", encoding="utf-8")
        command = (
            subprocess.list2cmdline([sys.executable, str(serve), str(self.root / "missing-review")])
            if os.name == "nt"
            else shlex.join(["python3", str(serve), str(self.root / "missing-review")])
        )
        ctx = ae.DoctorContext(
            skill_copy=copy,
            target=target,
            repo=ROOT,
            record=None,
            ledger_home=self.root / "ledger",
            process_lister=lambda: [(424242, command)],
            port_probe=lambda port: None,
        )
        with (
            patch.object(ae, "served_review_dir", return_value=None),
            patch.object(ae, "server_port_of", return_value=None),
        ):
            result = ae.check_orphan_servers(ctx)
        self.assertEqual(result.level, ae.LEVEL_FAIL)
        tokens = ae.command_tokens(result.fix_command) if os.name == "nt" else shlex.split(result.fix_command)
        args = ae.build_parser().parse_args(tokens[2:])
        self.assertTrue(args.stop_orphans)
        self.assertEqual(ae.resolve_copy_dir(args.target), copy)

    def test_target_reaches_copy_check_fix_commands(self):
        target = self.root / "custom"
        ctx = ae.DoctorContext(skill_copy=target / SKILL, repo=ROOT, record=None, target=target)
        result = ae.check_copy_present(ctx)
        self.assertEqual(result.level, ae.LEVEL_FAIL)
        self.assertIn("--target", result.fix_command)
        self.assertIn(str(target), result.fix_command)

    def test_serve_script_index_trusts_extra_copy(self):
        custom_scripts = self.root / "custom" / SKILL / "scripts"
        custom_scripts.mkdir(parents=True)
        serve = custom_scripts / "serve.py"
        serve.write_text("# 合成脚本\n", encoding="utf-8")
        cmdline = f"python3 {serve} /review"
        self.assertIsNone(ae.serve_script_index(cmdline), "缺省不信任自定义副本的 serve.py")
        self.assertEqual(ae.serve_script_index(cmdline, extra_copy=custom_scripts.parent), 1)
        self.assertIsNone(ae.serve_script_index(cmdline, extra_copy=self.root / "other"), "别的目录仍不信任")

    def test_running_servers_with_extra_copy(self):
        custom_scripts = self.root / "custom" / SKILL / "scripts"
        custom_scripts.mkdir(parents=True)
        serve = custom_scripts / "serve.py"
        serve.write_text("# 合成脚本\n", encoding="utf-8")
        cmdline = f"python3 {serve} /review"
        fake = [(4321, cmdline)]
        self.assertEqual(ae.running_servers(lister=lambda: fake, extra_copy=custom_scripts.parent), fake)
        self.assertEqual(ae.running_servers(lister=lambda: fake), [], "缺省不把自定义副本的 serve.py 当本工具进程")

    def test_windows_fix_commands_and_exe_command_tokens(self):
        from pathlib import PureWindowsPath

        with patch.object(ae, "_is_windows", return_value=True, create=True):
            fix = ae.install_fix(PureWindowsPath(r"C:\repo with space\ae"), PureWindowsPath(r"D:\中文 用户\skills"))
            self.assertTrue(fix.startswith("python "), fix)
            self.assertIn("--target ", fix)
            self.assertIn(r'"D:\中文 用户\skills"', fix)
            link_fix = ae.install_link_fix(PureWindowsPath(r"C:\repo\ae"), ["codex"], PureWindowsPath(r"D:\my dir"))
            self.assertTrue(link_fix.startswith("python "), link_fix)
            self.assertIn("--link codex", link_fix)

            custom_scripts = self.root / "custom win" / SKILL / "scripts"
            custom_scripts.mkdir(parents=True)
            serve = custom_scripts / "serve.py"
            serve.write_text("# 合成脚本\n", encoding="utf-8")
            win_cmd = f'"C:\\Python312\\python.exe" "{serve}" "D:\\审阅 目录\\r1"'
            tokens = ae.command_tokens(win_cmd)
            self.assertEqual(tokens[0], r"C:\Python312\python.exe")
            self.assertEqual(tokens[1], str(serve))
            self.assertEqual(ae.serve_script_index(win_cmd, extra_copy=custom_scripts.parent), 1)


if __name__ == "__main__":
    unittest.main()
