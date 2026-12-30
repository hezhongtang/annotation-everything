"""ae.py 命令行的外部行为测试；技能与仓库均为合成环境，绝不触碰真实家目录。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import host_isolation  # noqa: E402

# 直接跑 unittest 的旧入口与 verify.py 共用同一隔离协议：doctor / uninstall 读真实全机进程视图
host_isolation.require_for_module(__name__)

AE = ROOT / "ae.py"
SKILL_SRC = ROOT / "skill" / "annotation-everything"
SERVE_PY = SKILL_SRC / "scripts" / "serve.py"
RECORD_NAME = ".install-record.json"
EVAL_SKILL_ENTRIES = (
    "evals/align-navigation-visual-external/files/installed-skills/synthetic-brief-kit/SKILL.md",
    "evals/generate-method-specified/files/installed-skills/synthetic-brief-kit/SKILL.md",
    "evals/generate-method-external-gaps/files/installed-skills/synthetic-brief-lite/SKILL.md",
    "evals/english-apply-and-stop/files/installed-skills/synthetic-script-scope/SKILL.md",
)


def content_manifest_module():
    spec = importlib.util.spec_from_file_location(
        "ae_test_content_manifest", SKILL_SRC / "scripts" / "content_manifest.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def has_eval_tree_keys(tree: dict) -> bool:
    return any(key == "evals" or key.startswith("evals/") for key in tree)


def can_symlink() -> bool:
    probe = Path(tempfile.mkdtemp(prefix="ae-sym-probe-"))
    try:
        target = probe / "target"
        target.mkdir()
        link = probe / "link"
        os.symlink(str(target), str(link), target_is_directory=True)
        return True
    except OSError:
        return False
    finally:
        shutil.rmtree(probe, ignore_errors=True)


def read_version():
    text = SERVE_PY.read_text(encoding="utf-8")
    match = re.search(r'^VERSION = "([^"]+)"', text, re.M)
    if not match:
        raise AssertionError("serve.py 里找不到 VERSION 常量")
    return match.group(1)


def snapshot(root: Path):
    """目录内容快照：相对路径 -> 内容哈希；排除安装记录、缓存与不随安装分发的顶层 evals/。"""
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


class AeCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ae-cli-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.skills = self.home / ".claude" / "skills"
        self.env = {
            **os.environ,
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "CLAUDE_SKILLS_DIR": str(self.skills),
            "CODEX_HOME": str(self.home / ".codex"),  # 体检会看 $CODEX_HOME/skills，不能落到真实目录
            "AE_HOME": str(self.root / "ledger"),  # 运行状态检查读台账：指向临时目录，不碰真实台账
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def run_ae(self, *args: str):
        return subprocess.run(
            [sys.executable, str(AE), *args], env=self.env, capture_output=True, text=True, timeout=60
        )

    @property
    def copy_dir(self) -> Path:
        return self.skills / "annotation-everything"

    def test_install_copies_skill_into_claude_skills_dir(self):
        p = self.run_ae("install")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue((self.copy_dir / "SKILL.md").is_file(), "副本里有 SKILL.md")
        self.assertTrue((self.copy_dir / "scripts" / "serve.py").is_file(), "副本里有 serve.py")
        self.assertFalse((self.copy_dir / "evals").exists(), "正式安装副本不含顶层 evals/")
        self.assertTrue((SKILL_SRC / "evals" / "build-review-page" / "prompt.md").is_file(), "源码 evals/ 原样保留")
        self.assertEqual(snapshot(self.copy_dir), snapshot(SKILL_SRC), "除顶层 evals/ 外副本内容与技能本体一致")

    def test_install_excludes_evals_entries_and_records_distribution_tree(self):
        link_args = ("--link", "codex") if can_symlink() else ()
        p = self.run_ae("install", *link_args)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse((self.copy_dir / "evals").exists())
        skill_md = sorted(path.relative_to(self.copy_dir).as_posix() for path in self.copy_dir.rglob("SKILL.md"))
        self.assertEqual(skill_md, ["SKILL.md"], "安装副本递归枚举 SKILL.md 只找到正式根入口")
        for rel in EVAL_SKILL_ENTRIES:
            self.assertFalse((self.copy_dir / rel).exists(), f"副本不含评测入口 {rel}")
            self.assertTrue((SKILL_SRC / rel).is_file(), f"源码仍保留评测入口 {rel}")

        record = json.loads((self.copy_dir / RECORD_NAME).read_text(encoding="utf-8"))
        self.assertIsInstance(record["tree"], dict)
        self.assertFalse(has_eval_tree_keys(record["tree"]), "安装记录 tree 不登记 evals/")
        cm = content_manifest_module()
        self.assertEqual(record["tree"], cm.snapshot(self.copy_dir))
        self.assertTrue(cm.matches_installed_tree(self.copy_dir, record["tree"]))
        self.assertEqual(cm.missing_required(self.copy_dir), [], "运行时必需文件完整")

        # 直接对源码 evals/ 目录或源码技能根做 include_evals 快照，仍能看到评测样例。
        self.assertIn("discovery-cases.json", cm.snapshot(SKILL_SRC / "evals"))
        source_tree = cm.snapshot(SKILL_SRC, include_evals=True)
        self.assertTrue(has_eval_tree_keys(source_tree))
        cases = json.loads((SKILL_SRC / "evals" / "discovery-cases.json").read_text(encoding="utf-8"))["cases"]
        self.assertTrue(cases, "仓库内评测仍能访问源码 evals/ 与模拟技能配置")

        if link_args:
            link = self.home / ".codex" / "skills" / "annotation-everything"
            self.assertTrue(link.is_symlink())
            self.assertEqual(link.resolve(), self.copy_dir.resolve())
            self.assertTrue((link / "SKILL.md").is_file(), "软链接仍能定位父技能 SKILL.md")

        _, doc = self.doctor_json()
        install = [r for r in doc["results"] if r["category_id"] == "install"]
        self.assertTrue(install and all(r["status"] == "pass" for r in install), install)

    def test_installed_language_guides_and_their_links_are_complete(self):
        """安装副本能按语言找到操作说明，说明里的本地引用也必须随安装交付。"""
        p = self.run_ae("install")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        pending = [self.copy_dir / "SKILL.md"]
        visited = set()
        while pending:
            path = pending.pop()
            if path in visited:
                continue
            self.assertTrue(path.is_file(), f"安装副本缺少引用文件：{path}")
            visited.add(path)
            text = path.read_text(encoding="utf-8")
            for target in re.findall(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]*)?\)", text):
                if "://" not in target and target.endswith(".md"):
                    linked = (path.parent / target).resolve()
                    self.assertTrue(linked.is_relative_to(self.copy_dir.resolve()))
                    pending.append(linked)
        self.assertTrue(any(p.name == "workflow.en.md" for p in visited), "英文流程可从技能入口到达")
        self.assertTrue(any(p.name == "workflow.zh-CN.md" for p in visited), "中文流程可从技能入口到达")

    def test_install_skips_cache_files(self):
        cache = SKILL_SRC / "scripts" / "__pycache__"
        cache.mkdir(exist_ok=True)
        (cache / "serve.cpython-312.pyc").write_bytes(b"stale bytecode")
        marker = SKILL_SRC / "scripts" / ".DS_Store"
        marker.write_bytes(b"junk")
        self.addCleanup(marker.unlink)
        self.addCleanup(lambda: _rmtree(cache))
        p = self.run_ae("install")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse((self.copy_dir / "scripts" / "__pycache__").exists(), "不复制 __pycache__")
        self.assertFalse(list(self.copy_dir.rglob("*.pyc")), "不复制 .pyc")
        self.assertFalse(list(self.copy_dir.rglob(".DS_Store")), "不复制 .DS_Store")

    def test_install_is_idempotent(self):
        self.assertEqual(self.run_ae("install").returncode, 0)
        first = snapshot(self.copy_dir)
        (self.copy_dir / "extra.txt").write_text("手工改动", encoding="utf-8")
        (self.copy_dir / "SKILL.md").write_text("手工覆盖", encoding="utf-8")
        p = self.run_ae("install")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(snapshot(self.copy_dir), first, "重复安装后副本与首次一致")

    def test_install_writes_record(self):
        p = self.run_ae("install")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = json.loads((self.copy_dir / RECORD_NAME).read_text(encoding="utf-8"))
        self.assertEqual(record["repo"], str(ROOT))
        self.assertRegex(record["commit"], r"^[0-9a-f]{40}$")
        self.assertEqual(record["version"], read_version())
        self.assertEqual(record["links"], [])
        self.assertRegex(record["installed_at"], r"^\d{4}-\d{2}-\d{2}T")

    def test_missing_subcommand_is_command_error(self):
        p = self.run_ae()
        self.assertEqual(p.returncode, 2)
        p = self.run_ae("no-such-subcommand")
        self.assertEqual(p.returncode, 2)

    def doctor_json(self, *extra):
        p = self.run_ae("doctor", "--json", *extra)
        return p, json.loads(p.stdout)

    def test_doctor_passes_after_install(self):
        self.assertEqual(self.run_ae("install").returncode, 0)
        p, doc = self.doctor_json()
        install = [r for r in doc["results"] if r["category"] == "安装状态"]
        self.assertTrue(install and all(r["level"] == "通过" for r in install), doc["results"])
        self.assertTrue(any(r["category"] == "运行状态" for r in doc["results"]), "体检包含运行状态检查")
        # 退出码还取决于本机真实运行状态（可能有残留服务），这里只断言安装状态全部通过

    def test_doctor_fails_when_copy_missing(self):
        p, doc = self.doctor_json()
        self.assertEqual(p.returncode, 1)
        failing = [r for r in doc["results"] if r["level"] == "失败" and r["category"] == "安装状态"]
        self.assertEqual([r["code"] for r in failing], ["skill-copy-present"])
        self.assertIn("ae.py install", failing[0]["fix_command"])

    def test_doctor_fails_when_copy_modified(self):
        self.assertEqual(self.run_ae("install").returncode, 0)
        (self.copy_dir / "手工改动.txt").write_text("多余文件", encoding="utf-8")
        p, doc = self.doctor_json()
        self.assertEqual(p.returncode, 1)
        failing = {r["code"]: r for r in doc["results"] if r["level"] == "失败"}
        self.assertIn("skill-copy-sync", failing)
        self.assertIn("ae.py install", failing["skill-copy-sync"]["fix_command"])

    def test_doctor_fails_when_record_version_differs_from_repo(self):
        self.assertEqual(self.run_ae("install").returncode, 0)
        record_path = self.copy_dir / RECORD_NAME
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["version"] = "0.0.1"
        record_path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        p, doc = self.doctor_json()
        self.assertEqual(p.returncode, 1)
        failing = {r["code"]: r for r in doc["results"] if r["level"] == "失败" and r["category"] == "安装状态"}
        self.assertEqual(list(failing), ["skill-copy-version"])
        self.assertIn("ae.py install", failing["skill-copy-version"]["fix_command"])

    def test_doctor_json_structure(self):
        self.assertEqual(self.run_ae("install").returncode, 0)
        p, doc = self.doctor_json()
        self.assertIn(p.returncode, (0, 1))  # 退出码取决于本机真实运行状态，结构则恒定
        for r in doc["results"]:
            # 旧消费者读的五个键原样保留；status / category_id 是 #33 新增的语言无关判定字段
            self.assertEqual(
                set(r) - {"status", "category_id"}, {"code", "category", "level", "message", "fix_command"}
            )
            self.assertIn(r["status"], ("pass", "warn", "fail"))
            self.assertIn(r["category_id"], ("install", "tools", "dev", "runtime"))
        self.assertEqual(set(doc["summary"]), {"pass", "warn", "fail"})

    def test_doctor_text_output_groups_by_category(self):
        self.assertEqual(self.run_ae("install").returncode, 0)
        p = self.run_ae("doctor")
        self.assertIn(p.returncode, (0, 1))  # 退出码取决于本机真实运行状态
        self.assertIn("安装状态", p.stdout)
        self.assertIn("运行状态", p.stdout)
        self.assertIn("汇总", p.stdout)

    def test_install_and_doctor_with_chinese_and_space_target_path(self):
        target = self.root / "中文 用户名" / "技能 目标"
        p = self.run_ae("install", "--target", str(target))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        copy = target / "annotation-everything"
        self.assertTrue((copy / "SKILL.md").is_file())
        d, doc = self.doctor_json("--target", str(target))
        install = [r for r in doc["results"] if r["category_id"] == "install"]
        self.assertTrue(install and all(r["status"] == "pass" for r in install), doc["results"])


def _rmtree(path: Path):
    import shutil

    shutil.rmtree(path, ignore_errors=True)


class WindowsUpdateNoticeTests(unittest.TestCase):
    """Windows 首期不执行自动原地更新：auto 不阻断且提示手动维护，now 明确说明手动路径。"""

    def test_windows_auto_update_is_non_blocking_and_points_to_manual_install(self):
        import contextlib
        import io
        import unittest.mock

        sys.path.insert(0, str(SKILL_SRC / "scripts"))
        import update

        for locale, needle in (("zh-CN", "手动"), ("en", "manual")):
            out, err = io.StringIO(), io.StringIO()
            with (
                unittest.mock.patch.object(update.fsutil, "is_windows", return_value=True),
                unittest.mock.patch("update.has_legacy_process", side_effect=AssertionError("should not run ps")),
                unittest.mock.patch("update.exchange_directories", side_effect=AssertionError("should not swap")),
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
            ):
                code = update.main(["auto", "--locale", locale])
            self.assertEqual(code, 0, out.getvalue() + err.getvalue())
            self.assertEqual(err.getvalue(), "")
            self.assertIn(needle, out.getvalue().lower() if locale == "en" else out.getvalue())
            self.assertIn("ae.py install", out.getvalue())

        out_quiet, err_quiet = io.StringIO(), io.StringIO()
        with (
            unittest.mock.patch.dict(os.environ, {"AE_AUTO_UPDATE": "0"}),
            unittest.mock.patch.object(update.fsutil, "is_windows", return_value=True),
            contextlib.redirect_stdout(out_quiet),
            contextlib.redirect_stderr(err_quiet),
        ):
            code = update.main(["auto", "--locale", "en"])
        self.assertEqual(code, 0)
        self.assertEqual(out_quiet.getvalue() + err_quiet.getvalue(), "")

        out_now, err_now = io.StringIO(), io.StringIO()
        with (
            unittest.mock.patch.object(update.fsutil, "is_windows", return_value=True),
            unittest.mock.patch("update.has_legacy_process", side_effect=AssertionError("should not run ps")),
            contextlib.redirect_stdout(out_now),
            contextlib.redirect_stderr(err_now),
        ):
            code_now = update.main(["now", "--locale", "en"])
        self.assertEqual(code_now, 1)
        self.assertIn("manual", err_now.getvalue().lower())
        self.assertIn("ae.py install", err_now.getvalue())


class AeUpgradeTests(unittest.TestCase):
    """ae.py upgrade 的手动升级契约：前置安全检查、拒绝不破坏旧副本、可恢复替换与数据保留。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ae-upgrade-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.skills = self.home / ".claude" / "skills"
        self.ledger = self.root / "ledger"
        self.repo = self.root / "repo"
        import shutil

        shutil.copy2(AE, self.repo / "ae.py") if (self.repo.mkdir(), True) else None
        shutil.copytree(
            SKILL_SRC,
            self.repo / "skill" / "annotation-everything",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"),
        )
        self.env = {
            **os.environ,
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "CLAUDE_SKILLS_DIR": str(self.skills),
            "CODEX_HOME": str(self.home / ".codex"),
            "AE_HOME": str(self.ledger),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        self.copy = self.skills / "annotation-everything"

    def run_repo_ae(self, *args: str):
        return subprocess.run(
            [sys.executable, str(self.repo / "ae.py"), *args], env=self.env, capture_output=True, text=True, timeout=60
        )

    def bump_repo_version(self, version: str = "9.9.9") -> None:
        serve = self.repo / "skill" / "annotation-everything" / "scripts" / "serve.py"
        text = serve.read_text(encoding="utf-8")
        serve.write_text(re.sub(r'^VERSION = "[^"]+"', f'VERSION = "{version}"', text, flags=re.M), encoding="utf-8")
        (self.repo / "skill" / "annotation-everything" / "upgrade-marker.txt").write_text(version, encoding="utf-8")

    def write_legacy_install(self) -> dict:
        """构造旧版安装状态：副本磁盘含 evals/，安装记录 tree 也含 evals/ 键。"""
        import ae

        src = self.repo / "skill" / "annotation-everything"
        if self.copy.exists():
            shutil.rmtree(self.copy)
        shutil.copytree(src, self.copy, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
        record = {
            "repo": str(self.repo),
            "commit": "0" * 40,
            "version": ae.read_version(self.repo),
            "installed_at": "2026-12-01T00:00:00+00:00",
            "links": [],
            "tree": content_manifest_module().snapshot(self.copy, include_evals=True),
        }
        (self.copy / RECORD_NAME).write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        self.assertTrue((self.copy / "evals").is_dir())
        self.assertTrue(has_eval_tree_keys(record["tree"]))
        return record

    def assert_install_clean(self):
        self.assertFalse((self.copy / "evals").exists(), "升级/重装/修复后副本不再含 evals/")
        skill_md = sorted(p.relative_to(self.copy).as_posix() for p in self.copy.rglob("SKILL.md"))
        self.assertEqual(skill_md, ["SKILL.md"])
        record = json.loads((self.copy / RECORD_NAME).read_text(encoding="utf-8"))
        self.assertFalse(has_eval_tree_keys(record["tree"]))
        cm = content_manifest_module()
        self.assertEqual(cm.missing_required(self.copy), [])
        self.assertTrue(cm.matches_installed_tree(self.copy, record["tree"]))
        p = self.run_repo_ae("doctor", "--json", "--locale", "zh-CN")
        install = [r for r in json.loads(p.stdout)["results"] if r["category_id"] == "install"]
        self.assertTrue(install and all(r["status"] == "pass" for r in install), install)

    def test_upgrade_from_legacy_evals_copy_retires_samples_and_keeps_nested_dirs(self):
        legacy = self.write_legacy_install()
        src = self.repo / "skill" / "annotation-everything"
        # 升级来源新增评测场景不应装入副本；嵌套同名 evals 目录属于运行时资源，应照常复制。
        future = src / "evals" / "future-scenario" / "files" / "SKILL.md"
        future.parent.mkdir(parents=True)
        future.write_text("synthetic future eval skill", encoding="utf-8")
        nested = src / "references" / "evals" / "keep.txt"
        nested.parent.mkdir(parents=True)
        nested.write_text("nested runtime evals dir", encoding="utf-8")
        self.bump_repo_version("9.9.9")

        link_args = ("--link", "codex") if can_symlink() else ()
        p = self.run_repo_ae("upgrade", "--locale", "en", *link_args)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual((self.copy / "upgrade-marker.txt").read_text(encoding="utf-8"), "9.9.9")
        self.assert_install_clean()
        self.assertEqual(
            (self.copy / "references" / "evals" / "keep.txt").read_text(encoding="utf-8"), "nested runtime evals dir"
        )
        record = json.loads((self.copy / RECORD_NAME).read_text(encoding="utf-8"))
        self.assertIn("references/evals/keep.txt", record["tree"])
        self.assertNotEqual(record["tree"], legacy["tree"])
        self.assertTrue(future.is_file(), "源码树新增评测样例不被改动")
        self.assertTrue((src / "evals" / "discovery-cases.json").is_file())
        if link_args:
            link = self.home / ".codex" / "skills" / "annotation-everything"
            self.assertTrue(link.is_symlink())
            self.assertEqual(link.resolve(), self.copy.resolve())
            self.assertTrue((link / "SKILL.md").is_file())

    def test_upgrade_from_legacy_evals_copy_blocks_modified_or_unknown_evals(self):
        legacy = self.write_legacy_install()
        sample = self.copy / "evals" / "discovery-cases.json"
        original = sample.read_bytes()
        self.bump_repo_version("9.9.9")

        sample.write_bytes(original + b"\nlocally edited\n")
        p = self.run_repo_ae("upgrade", "--locale", "en")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("local", p.stderr.lower())
        self.assertEqual(sample.read_bytes(), original + b"\nlocally edited\n", "被改过的旧样例不静默覆盖")
        self.assertTrue((self.copy / "evals").is_dir())
        sample.write_bytes(original)

        unknown = self.copy / "evals" / "user-kept" / "SKILL.md"
        unknown.parent.mkdir(parents=True)
        unknown.write_text("user unknown skill", encoding="utf-8")
        p = self.run_repo_ae("upgrade", "--locale", "en")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("local", p.stderr.lower())
        self.assertEqual(unknown.read_text(encoding="utf-8"), "user unknown skill", "evals 下未知文件不静默清除")
        shutil.rmtree(unknown.parent)

        sample.unlink()
        p = self.run_repo_ae("upgrade", "--locale", "en")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("local", p.stderr.lower())
        self.assertFalse(sample.exists(), "本地删除受管理样例同样按本地改动拦截")
        self.assertEqual(
            json.loads((self.copy / RECORD_NAME).read_text(encoding="utf-8"))["version"], legacy["version"]
        )
        self.assertFalse((self.copy / "upgrade-marker.txt").exists())

    def test_reinstall_from_legacy_evals_copy_removes_samples(self):
        self.write_legacy_install()
        self.bump_repo_version("9.9.8")
        p = self.run_repo_ae("install")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assert_install_clean()

    def test_reinstall_and_repair_do_not_remove_unverified_evals(self):
        self.write_legacy_install()
        self.bump_repo_version("9.9.9")
        sample = self.copy / "evals" / "discovery-cases.json"
        original = sample.read_bytes()
        for path in (sample, sample.parent / "unknown.md"):
            with self.subTest(entry=path.name):
                path.write_bytes(b"local edits")
                for operation in ("install", "repair"):
                    result = self.run_repo_ae(operation, "--locale", "en")
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("evals", result.stderr)
                    self.assertEqual(path.read_bytes(), b"local edits")
                    self.assertFalse((self.copy / "upgrade-marker.txt").exists())
                sample.write_bytes(original)

    def test_upgrade_blocks_unexpected_evals_added_to_new_record_copy(self):
        self.assertEqual(self.run_repo_ae("install").returncode, 0)
        extra = self.copy / "evals" / "local-note.txt"
        extra.parent.mkdir()
        extra.write_text("unexpected local file", encoding="utf-8")
        self.bump_repo_version("9.9.9")
        p = self.run_repo_ae("upgrade", "--locale", "en")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("local", p.stderr.lower())
        self.assertEqual(extra.read_text(encoding="utf-8"), "unexpected local file")

    def test_upgrade_updates_clean_copy_and_preserves_review_and_ledger_data(self):
        self.assertEqual(self.run_repo_ae("install", "--locale", "en").returncode, 0)
        review_dir = self.root / "synthetic-review"
        review_dir.mkdir()
        (review_dir / "notes.json").write_text('{"notes": [{"id": "n1", "text": "keep"}]}', encoding="utf-8")
        (review_dir / ".agent-binding.json").write_text('{"bindingId": "b1", "adapter": "wait"}', encoding="utf-8")
        self.ledger.mkdir(parents=True, exist_ok=True)
        ledger_file = self.ledger / "reviews.json"
        ledger_file.write_text(
            json.dumps({"version": 1, "reviews": {"0123456789abcdef": {"dir": str(review_dir), "port": 8805}}}),
            encoding="utf-8",
        )

        self.bump_repo_version("9.9.9")
        p = self.run_repo_ae("upgrade", "--locale", "en")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual((self.copy / "upgrade-marker.txt").read_text(encoding="utf-8"), "9.9.9")
        record = json.loads((self.copy / RECORD_NAME).read_text(encoding="utf-8"))
        self.assertEqual(record["version"], "9.9.9")
        self.assertEqual(json.loads((review_dir / "notes.json").read_text(encoding="utf-8"))["notes"][0]["id"], "n1")
        self.assertEqual(
            json.loads((review_dir / ".agent-binding.json").read_text(encoding="utf-8"))["bindingId"], "b1"
        )
        self.assertEqual(
            json.loads(ledger_file.read_text(encoding="utf-8"))["reviews"]["0123456789abcdef"]["port"], 8805
        )

    def test_upgrade_refuses_when_local_modifications_exist_without_touching_copy(self):
        self.assertEqual(self.run_repo_ae("install").returncode, 0)
        (self.copy / "local-custom.txt").write_text("do not overwrite", encoding="utf-8")
        self.bump_repo_version("9.9.9")
        p = self.run_repo_ae("upgrade", "--locale", "en")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("local", p.stderr.lower())
        self.assertEqual((self.copy / "local-custom.txt").read_text(encoding="utf-8"), "do not overwrite")
        self.assertFalse((self.copy / "upgrade-marker.txt").exists())

    def test_upgrade_refuses_when_overview_or_enumeration_unsafe_and_recovers_on_swap_failure(self):
        import contextlib
        import io
        import unittest.mock

        self.assertEqual(self.run_repo_ae("install").returncode, 0)
        self.bump_repo_version("9.9.9")
        old_version = json.loads((self.copy / RECORD_NAME).read_text(encoding="utf-8"))["version"]

        sys.path.insert(0, str(self.root / "unused"))
        import ae

        self.addCleanup(ae.set_locale, ae.current_locale())

        with (
            unittest.mock.patch.dict(os.environ, self.env),
            unittest.mock.patch.object(ae, "__file__", str(self.repo / "ae.py")),
            unittest.mock.patch.object(ae, "list_processes", side_effect=ae.ProcessEnumerationError("denied")),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            code = ae.main(["upgrade", "--locale", "en"])
        self.assertEqual(code, 1)
        self.assertIn("denied", err.getvalue())
        self.assertFalse((self.copy / "upgrade-marker.txt").exists())

        # 模拟移入新版时失败：自动回滚保留旧副本，不报告半更新为完成
        real_replace = ae.os.replace
        calls = 0

        def fail_second_replace(src, dst):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise PermissionError("file in use")
            return real_replace(src, dst)

        with (
            unittest.mock.patch.dict(os.environ, self.env),
            unittest.mock.patch.object(ae, "__file__", str(self.repo / "ae.py")),
            unittest.mock.patch.object(ae, "list_processes", return_value=[]),
            unittest.mock.patch.object(ae.os, "replace", side_effect=fail_second_replace),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            code = ae.main(["upgrade", "--locale", "en"])
        self.assertEqual(code, 1)
        self.assertFalse((self.copy / "upgrade-marker.txt").exists(), "失败回滚后不得留半更新版本")
        self.assertEqual(json.loads((self.copy / RECORD_NAME).read_text(encoding="utf-8"))["version"], old_version)

        # 模拟运行中审阅服务/总览首页拒绝升级（不碰旧副本）
        self.ledger.mkdir(parents=True, exist_ok=True)
        (self.ledger / ".overview-home-status.json").write_text(
            json.dumps({"app": "annotation-everything", "pid": os.getpid()}), encoding="utf-8"
        )
        with (
            unittest.mock.patch.dict(os.environ, self.env),
            unittest.mock.patch.object(ae, "__file__", str(self.repo / "ae.py")),
            unittest.mock.patch.object(ae, "list_processes", return_value=[]),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            code = ae.main(["upgrade", "--locale", "en"])
        self.assertEqual(code, 1)
        self.assertIn("overview-home", err.getvalue())
        self.assertFalse((self.copy / "upgrade-marker.txt").exists())
        (self.ledger / ".overview-home-status.json").unlink()

        # 模拟旧副本被占用导致第一步移动失败：旧副本原样保留，不留下半更新
        with (
            unittest.mock.patch.dict(os.environ, self.env),
            unittest.mock.patch.object(ae, "__file__", str(self.repo / "ae.py")),
            unittest.mock.patch.object(ae, "list_processes", return_value=[]),
            unittest.mock.patch.object(ae.os, "replace", side_effect=PermissionError("locked by explorer")),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            code = ae.main(["upgrade", "--locale", "en"])
        self.assertEqual(code, 1)
        self.assertIn("locked", err.getvalue().lower())
        self.assertFalse((self.copy / "upgrade-marker.txt").exists())
        self.assertEqual(json.loads((self.copy / RECORD_NAME).read_text(encoding="utf-8"))["version"], old_version)

    def test_upgrade_rolls_back_when_post_install_verification_fails(self):
        import contextlib
        import io
        import unittest.mock

        self.assertEqual(self.run_repo_ae("install").returncode, 0)
        self.bump_repo_version("9.9.9")
        old_version = json.loads((self.copy / RECORD_NAME).read_text(encoding="utf-8"))["version"]

        import ae

        self.addCleanup(ae.set_locale, ae.current_locale())
        real_replace = ae.os.replace

        def corrupt_after_swap(src, dst):
            real_replace(src, dst)
            if ".ae-upgrade-stage-" in str(src) and Path(src).name == "annotation-everything":
                (Path(dst) / "SKILL.md").unlink()

        with (
            unittest.mock.patch.dict(os.environ, self.env),
            unittest.mock.patch.object(ae, "__file__", str(self.repo / "ae.py")),
            unittest.mock.patch.object(ae, "list_processes", return_value=[]),
            unittest.mock.patch.object(ae.os, "replace", side_effect=corrupt_after_swap),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = ae.main(["upgrade", "--locale", "en"])
        self.assertNotEqual(code, 0)
        self.assertTrue((self.copy / "SKILL.md").is_file(), "后置校验失败后必须回滚旧副本")
        self.assertFalse((self.copy / "upgrade-marker.txt").exists(), "不得留下失败的新版文件")
        self.assertEqual(json.loads((self.copy / RECORD_NAME).read_text(encoding="utf-8"))["version"], old_version)


if __name__ == "__main__":
    unittest.main()
