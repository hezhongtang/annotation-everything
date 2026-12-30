"""统一验证入口（verify.py）的外部行为测试：命令行、退出码、结构化记录与子进程生命周期。

每个用例都跑在合成仓库里（临时目录 + git init + 合成测试程序 + 合成 uv），
不碰真实仓库内容、不启动真实浏览器、不读取任何真实审阅材料。
只验证命令行边界与落盘证据，不绑定入口内部的模块拆分。对应 issue #50。
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERIFY = ROOT / "verify.py"
sys.path.insert(0, str(ROOT))
from verify_selection import STRATEGY_VERSION

DOC_FIXTURES = json.loads((ROOT / "fixtures" / "verify-doc-allowlist.json").read_text(encoding="utf-8"))

# 合成 uv：剥掉 run --no-project --with <依赖> 与 tool run --from <包>，直接执行剩下的命令
# （浏览器依赖仍只在真入口里导入；ruff 按环境变量合成通过 / 失败，不依赖真实 ruff）
UV_STUB = """#!/usr/bin/env python3
import os
import signal
import subprocess
import sys

args = sys.argv[1:]
index = 0
while index < len(args):
    token = args[index]
    if token in ("run", "--no-project", "tool"):
        index += 1
    elif token in ("--with", "--from"):
        index += 2
    else:
        break
if args[:3] == ["tool", "run", "--from"] and args[index] == "python":
    import json
    from pathlib import Path

    cache = os.environ.get("SYNTH_UV_CACHE")
    if cache == "denied" or (cache == "once" and os.environ.get("UV_CACHE_DIR") == "denied"):
        print("error: Failed to initialize cache at <cache>", file=sys.stderr)
        print("  Caused by: Permission denied (os error 13)", file=sys.stderr)
        sys.exit(2)
    if cache == "other":
        print("error: cannot resolve tool", file=sys.stderr)
        sys.exit(2)
    path = Path(__file__).with_name("ruff.cmd" if os.name == "nt" else "ruff")
    if cache == "fake_success":
        print("2/2 通过")
    else:
        version = "0.0.0" if cache == "wrong_version" else args[3].split("==")[1]
        print(json.dumps([version, str(path)]))
    sys.exit(0)
if args[index] == "python":
    args[index] = sys.executable
if os.name == "nt":
    for name in ("SIGINT", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, signal.SIG_IGN)
            except (OSError, ValueError):
                pass
    proc = subprocess.Popen(args[index:])
    sys.exit(proc.wait())
os.execvp(args[index], args[index:])
"""

RUFF_STUB = """#!/usr/bin/env python3
import os
import sys

args = sys.argv[1:]
if os.environ.get("SYNTH_RUFF_ERROR") == args[0]:
    sys.exit(2)
if args == ["check", "."]:
    failed = int(os.environ.get("SYNTH_RUFF_CHECK_FAILED", os.environ.get("SYNTH_RUFF_FAILED", "0")))
    if failed:
        print("synth.py:1:1: F401 合成未使用的导入")
        print("Found %d error." % failed)
    else:
        print("All checks passed!")
    sys.exit(1 if failed else 0)
if args == ["format", "--check", "."]:
    failed = int(os.environ.get("SYNTH_RUFF_FORMAT_FAILED", "0"))
    if failed:
        print("Would reformat: synth.py")
        print("%d file would be reformatted" % failed)
    else:
        print("1 file already formatted")
    sys.exit(1 if failed else 0)
sys.exit(64)
"""

# 合成服务安全自检：输出与真自检一致的逐项判定和摘要，退出码由 SYNTH_SERVE_FAILED 决定
SERVE_STUB = """#!/usr/bin/env python3
import os
import sys

total = int(os.environ.get("SYNTH_SERVE_TOTAL", "3"))
failed = int(os.environ.get("SYNTH_SERVE_FAILED", "0"))
for index in range(total - failed):
    print("PASS  合成自检项 %d" % index)
for index in range(failed):
    print("FAIL  合成自检项 %d" % (total - failed + index))
print("\\n%d/%d 通过" % (total - failed, total))
sys.exit(1 if failed else 0)
"""

# 合成浏览器入口：打印与 tests/e2e_browser.py 相同的 PASS / FAIL 行与摘要。
# 需要观察执行时长的用例通过 SYNTH_BROWSER_SECONDS 设置等待时间。
BROWSER_STUB = """#!/usr/bin/env python3
import os
import sys
import time

total = int(os.environ.get("SYNTH_BROWSER_TOTAL", "3"))
failed = int(os.environ.get("SYNTH_BROWSER_FAILED", "0"))
seconds = float(os.environ.get("SYNTH_BROWSER_SECONDS", "0"))
deadline = time.monotonic() + seconds
while time.monotonic() < deadline:
    time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
for index in range(total - failed):
    print("PASS  合成场景 %d" % index)
for index in range(failed):
    print("FAIL  合成场景 %d" % (total - failed + index))
print("\\n%d/%d 通过" % (total - failed, total))
sys.exit(1 if failed else 0)
"""

# 合成浏览器入口（场景化）：在「N/M 通过」后再打一行 AE-SCENARIOS 摘要，
# 与 tests/e2e_browser.py 的场景执行清单同一格式（issue #53）
BROWSER_SCENARIO_STUB = """#!/usr/bin/env python3
import json
import os
import sys
import time

STATUS = os.environ.get("SYNTH_SCENARIO_STATUS", "passed")
if STATUS == "interrupted":
    # 中断形态：当前场景记 interrupted（保留已执行的检查），其后记 not_run，进程以 130 退出
    scenarios = [
        {"id": "skill-search", "status": "passed", "total": 2},
        {"id": "server-mode", "status": "interrupted", "total": 1},
        {"id": "css-fidelity", "status": "not_run", "total": 0},
    ]
else:
    scenarios = [
        {"id": "skill-search", "status": "passed", "total": 2},
        {"id": "server-mode", "status": STATUS, "total": 2},
    ]
records = []
passed_total = 0
for scenario in scenarios:
    started = time.time()
    time.sleep(0.05)
    failed = scenario["status"] == "failed"
    print("=== 场景 %s ===" % scenario["id"])
    for index in range(scenario["total"]):
        print("%s  合成检查 %s-%d" % ("FAIL" if failed else "PASS", scenario["id"], index))
    checks = {"total": scenario["total"],
              "passed": 0 if failed else scenario["total"],
              "failed": scenario["total"] if failed else 0}
    passed_total += checks["passed"]
    records.append({"id": scenario["id"], "status": scenario["status"], "checks": checks,
                    "started_at": "2026-10-31T00:00:00+00:00",
                    "ended_at": "2026-10-31T00:00:01+00:00",
                    "seconds": round(time.time() - started, 6)})
total = sum(item["checks"]["total"] for item in records)
print("\\n%d/%d 通过" % (passed_total, total))
print("AE-SCENARIOS: " + json.dumps({
    "mode": "partial", "source": "--only",
    "plan": [item["id"] for item in records], "scenarios": records}, ensure_ascii=False))
if STATUS == "interrupted":
    sys.exit(130)
sys.exit(0 if passed_total == total else 1)
"""

UNIT_PASS = """import unittest


class AlphaTests(unittest.TestCase):
    def test_alpha_ok(self):
        self.assertEqual(1 + 1, 2)

    def test_alpha_also_ok(self):
        self.assertIn("a", "cat")


class BetaTests(unittest.TestCase):
    def test_beta_ok(self):
        self.assertGreater(3, 2)
"""

# 合成版全局词典一致性契约：真实仓库里这一检查在 tests/test_i18n_catalog_contract.py，
# unit-related 组固定附带它（issue #51）。合成版检查合成仓库自己的 locales/。
CONTRACT_MODULE = """import json
import unittest
from pathlib import Path

LOCALES = Path(__file__).resolve().parents[1] / "locales"


class RepoCatalogContractTests(unittest.TestCase):
    def test_shipped_catalogs_stay_consistent(self):
        zh = json.loads((LOCALES / "zh-CN.json").read_text(encoding="utf-8"))
        en = json.loads((LOCALES / "en.json").read_text(encoding="utf-8"))
        missing = sorted(set(zh) - set(en)) + sorted(set(en) - set(zh))
        self.assertEqual(missing, [], "合成词典 key 必须一致")
"""


def read_record(artifact_dir: Path, run_id: str) -> dict:
    return json.loads((artifact_dir / "runs" / run_id / "record.json").read_text(encoding="utf-8"))


class SynthRepo:
    """合成仓库：自带 git 历史、合成测试程序与合成 uv；verify.py 用本仓库的副本运行。"""

    def __init__(self, root: Path, template: Path | None = None):
        self.path = root / "repo"
        if template is not None:
            # 每个用例仍有完整独立的工作树与 .git；仅复用不变的合成初始历史。
            shutil.copytree(template, self.path)
            return
        (self.path / "tests").mkdir(parents=True)
        (self.path / "skill" / "annotation-everything" / "scripts").mkdir(parents=True)
        (self.path / "bin").mkdir(parents=True)
        self.write("bin/uv", UV_STUB, executable=True)
        self.write("bin/ruff", RUFF_STUB, executable=True)
        if os.name == "nt":
            self.write("bin/ruff_stub.py", RUFF_STUB)
            self.write("bin/ruff.cmd", f'@echo off\r\n"{sys.executable}" "%~dp0ruff_stub.py" %*\r\n')
            self.write("bin/uv_stub.py", UV_STUB)
            self.write("bin/uv.cmd", f'@echo off\r\n"{sys.executable}" "%~dp0uv_stub.py" %*\r\n')
        self.write(".gitignore", ".verify/\n__pycache__/\n*.pyc\n*.log\n")
        self.write("README.md", "# 合成仓库\n")
        self.write("tests/test_synth.py", UNIT_PASS)
        self.write("tests/test_i18n_catalog_contract.py", CONTRACT_MODULE)
        self.write("locales/zh-CN.json", '{"a": "甲"}\n')
        self.write("locales/en.json", '{"a": "A"}\n')
        self.write("tests/e2e_browser.py", BROWSER_STUB, executable=True)
        self.write("skill/annotation-everything/scripts/serve.py", SERVE_STUB, executable=True)
        shutil.copy2(VERIFY, self.path / "verify.py")
        shutil.copy2(ROOT / "host_isolation.py", self.path / "host_isolation.py")
        shutil.copy2(ROOT / "verify_selection.py", self.path / "verify_selection.py")
        shutil.copy2(ROOT / "verify_evidence.py", self.path / "verify_evidence.py")
        shutil.copy2(ROOT / "verify_report.py", self.path / "verify_report.py")
        shutil.copy2(ROOT / "verify_parallel.py", self.path / "verify_parallel.py")
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("-c", "user.name=synth", "-c", "user.email=synth@example.invalid", "commit", "-q", "-m", "合成基线")

    # -- 文件与 git -------------------------------------------------------
    def write(self, rel: str, text: str, executable: bool = False) -> Path:
        path = self.path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if executable:
            path.chmod(0o755)
        return path

    def git(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-c", "maintenance.auto=false", *args],
            cwd=self.path,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=self.git_env,
            timeout=60,
        )

    @property
    def git_env(self) -> dict:
        env = dict(os.environ)
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env["GIT_CONFIG_SYSTEM"] = os.devnull
        env["GIT_TERMINAL_PROMPT"] = "0"
        return env

    def commit_all(self, message: str) -> None:
        self.git("add", "-A")
        self.git("-c", "user.name=synth", "-c", "user.email=synth@example.invalid", "commit", "-q", "-m", message)

    # -- 运行入口 --------------------------------------------------------
    @property
    def artifact_dir(self) -> Path:
        return self.path / ".verify"

    def run_verify(
        self, *args: str, timeout: float = 120, extra_env: dict | None = None, cwd: Path | None = None
    ) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["PATH"] = f"{self.path / 'bin'}{os.pathsep}{env['PATH']}"
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env["GIT_CONFIG_SYSTEM"] = os.devnull
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["AE_VERIFY_SESSION"] = "synthetic-verification-session"
        env.pop("AE_VERIFY_DIR", None)
        env.pop("AE_LOCALE", None)
        # 合成仓库的隔离锁环境：宿主进程可能正持有真实资源锁（豁免变量会让合成入口
        # 全部借入、锁语义测不到），真实锁目录也可能被同机其他验证占用——测试行为
        # 不能依赖它们。AE_LOCK_DIR 必须无条件覆盖继承值：外层若已设它（且那里
        # host-state 正被占用），嵌套的合成 verify.py 会与宿主互等满超时上限。
        # IsolationLockTests 用 extra_env 指定自己的锁目录（extra_env 仍优先）。
        env.pop("AE_HELD_LOCKS", None)
        env["AE_LOCK_DIR"] = str(self.test_lock_dir)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [sys.executable, str((self.path / "verify.py").resolve()), *args],
            cwd=str(cwd or self.path),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )

    def latest_run_id(self) -> str:
        return json.loads((self.artifact_dir / "latest.json").read_text(encoding="utf-8"))["run_id"]

    def run_ids(self) -> list:
        return sorted(p.name for p in (self.artifact_dir / "runs").iterdir())


class VerifyEntryTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        template = tempfile.TemporaryDirectory(prefix="verify-entry-template-")
        cls.addClassCleanup(template.cleanup)
        cls.repo_template = SynthRepo(Path(template.name)).path

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="verify-entry-test-")
        self.addCleanup(self.temp.cleanup)
        # 本用例专属的隔离锁目录：合成入口的锁行为与宿主进程、同机其他验证互不相干
        lock_temp = tempfile.TemporaryDirectory(prefix="verify-entry-lock-")
        self.addCleanup(lock_temp.cleanup)
        self.test_lock_dir = Path(lock_temp.name)
        self.repo = SynthRepo(Path(self.temp.name), template=self.repo_template)
        self.repo.test_lock_dir = self.test_lock_dir

    def unit(self, body: str) -> None:
        self.repo.write("tests/test_synth.py", body)


class TextTrialEntryTests(VerifyEntryTestCase):
    def test_trial_plan_announces_fresh_execution(self):
        plan = self.repo.run_verify("plan", "text-trial", "--phase", "development", "--json")
        self.assertEqual(plan.returncode, 0, plan.stderr)
        self.assertTrue(json.loads(plan.stdout)["no_reuse"])

    def prepare_trial(self):
        for rel in ("verify_text.py", "verify_text_policy.py"):
            self.repo.write(rel, (ROOT / rel).read_text(encoding="utf-8"))
        self.repo.write("skill/annotation-everything/NOTICE", "sample\n")
        self.repo.write(
            "fixtures/verify-text-bytes.json",
            json.dumps({"skill/annotation-everything/NOTICE": hashlib.sha256(b"sample\n").hexdigest()}) + "\n",
        )
        for name, kind in [("web", "markdown"), ("config", "json")]:
            self.repo.write(
                f"verify_text_{name}.py",
                f"""
VERSION="example-1"
KINDS={{{kind!r}}}
def check(path,text,files,root):
    return []
""",
            )
        self.repo.git("add", "verify_text_web.py", "verify_text_config.py", "fixtures", "skill")
        self.repo.write("bin/.gitignore", "*\n")  # 合成工具不属于待检源码
        self.repo.write(
            "bin/ruff",
            RUFF_STUB.replace("sys.exit(64)", 'if "--output-format=json" in args: print("[]")'),
            executable=True,
        )

    def trial(self, expected):
        proc = self.repo.run_verify("run", "text-trial", "--phase", "development")
        self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
        folder = self.repo.artifact_dir / "runs" / self.repo.latest_run_id()
        result = json.loads((folder / "text-trial.json").read_bytes())
        self.assertEqual(result["complete"], expected == 0)
        return result

    def test_trial_counts_markdown_python_fences_for_ruff_format_only(self):
        self.prepare_trial()
        self.repo.write("docs/guide.md", "~~~Python\nx= 1\n~~~\n\n```` py\ny= 2\n````\n")
        self.repo.write("docs/example.md", "~~~~md\n```python\nx= 1\n```\n~~~~\n")
        self.repo.write("docs/regular.md", "```python\nx= 3\n```\n")
        self.repo.git("add", "docs")
        report = self.trial(0)
        steps = {r["step"]: r for r in report["steps"] if r["tool"] == "ruff"}
        count = report["coverage"]["python"]["executed"]
        self.assertEqual(steps["check"]["files"], count)
        self.assertEqual(steps["format"]["files"], count + 2)
        rows = {row["path"]: row["fragments"] for row in report["files"] if row.get("kind") == "markdown"}
        self.assertEqual(rows["docs/guide.md"], [{"kind": "python", "line": 1}, {"kind": "python", "line": 5}])
        self.assertEqual(rows["docs/example.md"], [])

    def test_trial_needs_the_modules_it_registers(self):
        self.prepare_trial()
        self.repo.write("page.html", "<p>example</p>\n")
        self.repo.git("add", "page.html")
        path = "verify_text_web.py"
        self.repo.git("rm", "--cached", "-f", path)
        failed = self.trial(1)
        self.assertTrue(any(i["path"] == "page.html" and i["severity"] == "blocked" for i in failed["issues"]))
        self.assertEqual(next(s for s in failed["steps"] if s["tool"] == "verify_text_web")["files"], 0)
        self.repo.git("add", path)
        self.trial(0)

    def test_trial_protected_inventory_detects_removed_unreadable_and_excluded_files(self):
        self.prepare_trial()
        name = "skill/annotation-everything/NOTICE"
        self.repo.git("rm", "--cached", "-f", name)
        removed = self.trial(1)
        self.assertIn("protected.missing", {row["rule"] for row in removed["issues"]})
        self.repo.git("add", name)
        (self.repo.path / name).write_bytes(b"\xff")
        unreadable = self.trial(1)
        self.assertIn("protected.unreadable", {row["rule"] for row in unreadable["issues"]})
        self.repo.write(".gitignore", name + "\n")
        self.repo.write(name, "private_content")
        excluded = self.trial(1)
        self.assertIn("protected.excluded", {row["rule"] for row in excluded["issues"]})
        self.assertNotIn("private_content", json.dumps(excluded))
        self.assertNotIn(name, json.dumps(excluded))
        self.repo.write(".gitignore", ".verify/\n*.log\n")
        self.repo.write(name, "sample\n")
        self.trial(0)

    def test_mixed_trial_reruns_even_when_lint_can_reuse(self):
        self.prepare_trial()
        args = ["run", "--group", "lint", "--group", "text-trial", "--phase", "development", "--json"]
        first = self.repo.run_verify(*args)
        self.assertEqual(first.returncode, 0, first.stderr)
        second = self.repo.run_verify(*args)
        self.assertEqual(second.returncode, 0, second.stderr)
        record = json.loads(second.stdout)
        self.assertEqual([item["outcome"] for item in record["groups"]], ["reused", "passed"])
        self.assertTrue((self.repo.artifact_dir / "runs" / record["run_id"] / "text-trial.json").is_file())
        report = self.repo.run_verify("report", "--latest")
        self.assertEqual(report.returncode, 0, report.stdout + report.stderr)

    def test_trial_diagnostics_and_tool_outage_leave_formal_groups_independent(self):
        self.prepare_trial()
        self.repo.write("README.md", "synthetic_warning")
        self.repo.write(
            "verify_text_web.py",
            """
VERSION = "example-1"
KINDS = {"markdown"}
def check(path, text, files, root):
    yield dict(rule="web.sample", line=1, severity="warning", message="示例提示")
""",
        )
        self.repo.git("add", "verify_text_web.py")
        for unavailable in (False, True):
            with self.subTest(unavailable=unavailable):
                extra = {"SYNTH_UV_CACHE": "other"} if unavailable else {}
                trial = self.repo.run_verify("run", "text-trial", "--phase", "ci", extra_env=extra)
                folder = self.repo.artifact_dir / "runs" / self.repo.latest_run_id()
                self.assertEqual(trial.returncode, int(unavailable), trial.stdout + trial.stderr)
                report = json.loads((folder / "text-trial.json").read_text(encoding="utf-8"))
                self.assertEqual(report["complete"], not unavailable)
                self.assertTrue(any(i["rule"] == "text.final-newline" for i in report["issues"]))
                self.assertTrue(
                    any(i["rule"] == "web.sample" and i["version"] == "example-1" for i in report["issues"])
                )
                self.assertNotIn("synthetic_warning", json.dumps(report))
                self.assertIn("text-trial.json", self.repo.run_verify("report", "--latest").stdout)
                if not unavailable:
                    (folder / "text-trial.json").write_text("{}", encoding="utf-8")
                    stale = self.repo.run_verify("report", "--latest")
                    self.assertNotEqual(stale.returncode, 0)
                    self.assertIn("试行清单", stale.stdout)
        formal = self.repo.run_verify("run", "lint", "--phase", "ci")
        self.assertEqual(formal.returncode, 0, formal.stdout + formal.stderr)
        for name in ("ci.yml", "release.yml"):
            self.assertNotIn("text-trial", (ROOT / ".github/workflows" / name).read_text(encoding="utf-8"))


class PlanTests(VerifyEntryTestCase):
    def test_plan_explains_every_group_and_command_without_running_tests(self):
        p = self.repo.run_verify("plan")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for name in ("unit", "unit-related", "browser", "serve-check", "lint", "text-trial", "all"):
            self.assertIn(name, p.stdout, f"plan 说明 {name}")
        self.assertIn("python3 -m unittest discover tests", p.stdout, "说明完整单元的等价命令")
        self.assertIn(
            "uv run --no-project --with playwright python tests/e2e_browser.py", p.stdout, "说明完整浏览器的等价命令"
        )
        self.assertIn("skill/annotation-everything/scripts/serve.py check", p.stdout, "说明服务安全自检")
        self.assertIn("等价命令：python3 verify.py _lint-runner", p.stdout)
        self.assertIn("ruff check + ruff format --check", p.stdout, "说明 lint 组包含静态检查与格式校验")
        self.assertFalse((self.repo.artifact_dir).exists(), "plan 不写任何记录")
        self.assertNotIn("test_alpha_ok", p.stdout, "plan 不执行测试")

    def test_plan_pops_the_leading_group_name_out_of_selectors(self):
        """R3：plan 与 run 一致，首个位置参数是组名时当组名用，不混进选择器展示。"""
        p = self.repo.run_verify("plan", "unit-related", "tests/test_synth.py", "--json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        plan = json.loads(p.stdout)
        self.assertEqual(plan["requested"], ["unit-related"], "组名要弹出到组请求里")
        unit_related = {group["name"]: group for group in plan["groups"]}["unit-related"]
        self.assertNotIn("unit-related", unit_related["command"], "组名不是选择器，不得出现在实际命令里")
        self.assertNotIn("unit-related", unit_related["equivalent"], "组名不得出现在等价命令里")
        text = self.repo.run_verify("plan", "unit-related", "tests/test_synth.py")
        self.assertEqual(text.returncode, 0, text.stdout + text.stderr)
        self.assertIn("python3 -m unittest tests/test_synth.py", text.stdout)
        self.assertNotIn("unittest unit-related", text.stdout, "组名不进等价命令")

    def test_plan_json_is_readable_and_marks_the_default_group(self):
        p = self.repo.run_verify("plan", "--json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        plan = json.loads(p.stdout)
        names = [group["name"] for group in plan["groups"]]
        self.assertEqual(names, ["unit", "unit-related", "browser", "serve-check", "lint", "text-trial", "all"])
        unit = plan["groups"][0]
        self.assertEqual(unit["counter"], "unittest")
        self.assertEqual(unit["granularity"], "case")
        self.assertEqual(unit["selectors"], False)
        browser = plan["groups"][2]
        self.assertEqual(browser["granularity"], "group", "浏览器未拆场景前按整组计时")
        self.assertEqual(plan["default_group"], "unit")


class PlanPurposeTests(VerifyEntryTestCase):
    def test_unit_related_purpose_does_not_advertise_directory_selectors(self):
        """R4：plan 不把「目录」说成 unit-related 受支持的选择器，与 onboarding 口径一致。"""
        p = self.repo.run_verify("plan")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("目录", p.stdout, "plan 不宣称支持目录选择器")
        plan = json.loads(self.repo.run_verify("plan", "--json").stdout)
        purpose = {group["name"]: group["purpose"] for group in plan["groups"]}["unit-related"]
        self.assertNotIn("目录", purpose)
        self.assertIn("用例", purpose)


class UnitRunTests(VerifyEntryTestCase):
    def test_successful_unit_run_records_counts_timing_and_evidence(self):
        p = self.repo.run_verify("run", "--phase", "development", "--issue", "50")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        run_id = self.repo.latest_run_id()
        record = read_record(self.repo.artifact_dir, run_id)
        self.assertEqual(record["schema"], "ae-verify-run/1")
        self.assertEqual(record["state"], "complete")
        self.assertEqual(record["result"]["outcome"], "passed")
        self.assertEqual(record["result"]["exit_status"], 0)
        self.assertEqual(record["context"]["issue"], 50)
        self.assertEqual(record["context"]["phase"], "development")
        counts = record["result"]["counts"]
        self.assertEqual(counts["cases"], 4)  # 3 个合成用例 + 自动发现的契约用例
        self.assertEqual(counts["passed"], 4)
        self.assertEqual(counts["failed"], 0)
        self.assertEqual(counts["skipped"], 0)
        group = record["groups"][0]
        self.assertEqual(group["name"], "unit")
        self.assertEqual(group["outcome"], "passed")
        self.assertEqual(len(group["cases"]), 4, "每个用例一条记录")
        for case in group["cases"]:
            self.assertIn("seconds", case)
            self.assertGreaterEqual(case["seconds"], 0.0)
            self.assertIn(
                case["status"], ("passed", "failed", "error", "skipped", "expected_failure", "unexpected_success")
            )
        # 用例耗时合计与墙钟分开陈述，不用累计值冒充等待时间
        timing = record["timing"]
        self.assertGreater(timing["wall_seconds"], 0)
        self.assertGreaterEqual(timing["case_seconds_total"], 0)
        self.assertIn("fixture_seconds_total", timing)
        self.assertLessEqual(timing["queue_seconds"], timing["wall_seconds"])
        self.assertEqual(record["evidence"]["integrity"], "ok")
        log = self.repo.artifact_dir / "runs" / run_id / "unit.log"
        self.assertTrue(log.is_file(), "保留子进程原始日志")
        self.assertIn("test_alpha_ok", log.read_text(encoding="utf-8"))

    def test_failing_unit_run_keeps_original_exit_status_and_evidence(self):
        self.unit(UNIT_PASS.replace("self.assertEqual(1 + 1, 2)", "self.assertEqual(1 + 1, 3)"))
        self.repo.commit_all("合成失败")
        p = self.repo.run_verify("run", "--group", "unit")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(record["result"]["outcome"], "failed")
        self.assertEqual(record["result"]["exit_status"], 1)
        self.assertEqual(record["result"]["counts"]["failed"], 1)
        case = {item["id"]: item for item in record["groups"][0]["cases"]}["test_synth.AlphaTests.test_alpha_ok"]
        self.assertEqual(case["status"], "failed")
        self.assertEqual(case["name"], "test_alpha_ok")
        self.assertTrue(case["message"], "失败用例留下可读信息")
        log = (self.repo.artifact_dir / "runs" / self.repo.latest_run_id() / "unit.log").read_text(encoding="utf-8")
        self.assertIn("FAILED", log, "原始日志保留断言失败")
        self.assertEqual(record["evidence"]["integrity"], "ok")


UNIT_SLOW = """import time
import unittest


class SlowTests(unittest.TestCase):
    def test_sleeps(self):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            time.sleep(0.05)
"""

UNIT_FIXTURE = """import time
import unittest


def setUpModule():
    time.sleep(0.3)


class SlowFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        time.sleep(0.4)

    def test_one(self):
        self.assertTrue(True)

    def test_two(self):
        self.assertTrue(True)


class OtherFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        time.sleep(0.3)

    def test_three(self):
        self.assertTrue(True)
"""

UNIT_SUBTEST = """import unittest


class SubTests(unittest.TestCase):
    def test_subtests(self):
        for index in range(3):
            with self.subTest(index=index):
                self.assertLess(index, 2)
"""

UNIT_SKIP = """import unittest


class SkipTests(unittest.TestCase):
    @unittest.skip("合成跳过")
    def test_skipped(self):
        self.assertTrue(False)
"""

UNIT_IMPORT_ERROR = "raise ImportError('合成导入错误')\n"

UNIT_HARD_EXIT = """import os
import unittest


class EscapeTests(unittest.TestCase):
    def test_leaves_without_reporting(self):
        os._exit(0)
"""

UNIT_CHANGES_INPUT = """import pathlib
import time
import unittest


class ChurnTests(unittest.TestCase):
    def test_writes_source_while_running(self):
        path = pathlib.Path(__file__).resolve().parents[1] / "README.md"
        path.write_text(path.read_text(encoding="utf-8") + "运行期改动\\n", encoding="utf-8")
        time.sleep(1.0)
        self.assertTrue(True)
"""


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _kill_pid(pid: int) -> None:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel32.TerminateProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.OpenProcess(0x0001, False, pid)
        if handle:
            try:
                kernel32.TerminateProcess(handle, 1)
            finally:
                kernel32.CloseHandle(handle)
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _send_interrupt(proc: subprocess.Popen) -> int:
    if os.name == "nt":
        proc.send_signal(signal.CTRL_BREAK_EVENT)
        return 128 + int(signal.SIGBREAK)
    proc.send_signal(signal.SIGTERM)
    return 128 + int(signal.SIGTERM)


class OutcomeTests(VerifyEntryTestCase):
    def outcome_of(self, *args: str, timeout: float = 120):
        p = self.repo.run_verify(*args, timeout=timeout)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        return p, record

    def test_import_error_is_reported_as_error_not_success(self):
        self.unit(UNIT_IMPORT_ERROR)
        self.repo.commit_all("合成导入错误")
        p, record = self.outcome_of("run", "--group", "unit")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(record["result"]["outcome"], "error")
        self.assertEqual(record["result"]["counts"]["errors"], 1)
        self.assertEqual(record["result"]["counts"]["cases"], 2)  # 导入错误 + 契约用例
        self.assertFalse(record["result"]["usable_as_evidence"])

    def test_subtest_failures_are_counted_apart_from_cases(self):
        self.unit(UNIT_SUBTEST)
        self.repo.commit_all("合成子测试")
        p, record = self.outcome_of("run", "--group", "unit")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        counts = record["result"]["counts"]
        self.assertEqual(counts["cases"], 2, "子测试失败不重复计成独立用例")
        self.assertEqual(counts["subtest_failures"], 1)
        self.assertEqual(counts["failed"], 1)
        self.assertEqual(record["result"]["outcome"], "failed")
        case = {item["id"]: item for item in record["groups"][0]["cases"]}["test_synth.SubTests.test_subtests"]
        self.assertEqual(case["subtest_failures"], 1)
        self.assertEqual(case["status"], "failed")

    def test_all_skipped_is_not_a_pass(self):
        self.unit(UNIT_SKIP)
        # 契约模块也要整个跳过，套件才是「全部跳过」
        self.repo.write("tests/test_i18n_catalog_contract.py", UNIT_SKIP)
        self.repo.commit_all("合成跳过")
        p, record = self.outcome_of("run", "--group", "unit")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(record["result"]["outcome"], "skipped")
        counts = record["result"]["counts"]
        self.assertEqual((counts["skipped"], counts["cases"]), (2, 2))
        self.assertFalse(record["result"]["usable_as_evidence"])
        self.assertTrue(any("跳过" in note for note in record["result"]["notes"] + [record["result"]["summary"]]))

    def test_empty_collection_is_not_a_pass(self):
        (self.repo.path / "tests" / "test_synth.py").unlink()
        (self.repo.path / "tests" / "test_i18n_catalog_contract.py").unlink()
        self.repo.commit_all("合成空集合")
        p, record = self.outcome_of("run", "--group", "unit")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(record["result"]["outcome"], "empty")
        self.assertEqual(record["result"]["counts"]["cases"], 0)
        self.assertFalse(record["result"]["usable_as_evidence"])

    def test_unit_shutdown_failure_after_passing_cases_invalidates_ci(self):
        self.unit(UNIT_PASS + "\nimport atexit, os\natexit.register(os._exit, 7)\n")
        self.repo.commit_all("合成单元用例全部通过但进程退出失败")
        p, record = self.outcome_of("run", "--group", "unit", "--group", "serve-check", "--phase", "ci")
        group = record["groups"][0]
        self.assertGreater(group["counts"]["passed"], 0)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(group["outcome"], "error")
        self.assertEqual(group["exit_status"], 7)
        self.assertFalse(record["result"]["usable_as_evidence"])
        self.assertEqual(self.repo.run_verify("report", "--latest", "--gate", "ci").returncode, 1)

    def test_child_that_escapes_the_runner_is_not_a_pass(self):
        self.unit(UNIT_HARD_EXIT)
        self.repo.commit_all("合成硬退出")
        p, record = self.outcome_of("run", "--group", "unit")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(record["result"]["outcome"], "error")
        self.assertIn("计时证据", record["groups"][0]["note"])
        self.assertFalse(record["result"]["usable_as_evidence"])

    def test_every_run_gets_a_unique_id(self):
        first, _ = self.outcome_of("run", "--group", "unit")
        second, _ = self.outcome_of("run", "--group", "unit")
        self.assertEqual((first.returncode, second.returncode), (0, 0))
        self.assertEqual(len(self.repo.run_ids()), 2)
        self.assertNotEqual(self.repo.run_ids()[0], self.repo.run_ids()[1])


class TimingAttributionTests(VerifyEntryTestCase):
    def test_class_and_module_overhead_is_not_charged_to_a_case(self):
        self.unit(UNIT_FIXTURE)
        self.repo.commit_all("合成 fixture 开销")
        p = self.repo.run_verify("run", "--group", "unit")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        run_id = self.repo.latest_run_id()
        record = read_record(self.repo.artifact_dir, run_id)
        timing = record["timing"]
        self.assertGreaterEqual(timing["fixture_seconds_total"], 0.95, "setUpModule 与两个 setUpClass 的耗时都要有归属")
        for case in record["groups"][0]["cases"]:
            self.assertLess(case["seconds"], 0.2, "用例自身很快，fixture 时间不能摊到它头上")
        self.assertLess(timing["case_seconds_total"], timing["fixture_seconds_total"])
        sidecar = json.loads((self.repo.artifact_dir / "runs" / run_id / "unit.cases.json").read_text(encoding="utf-8"))
        by_kind = sidecar["seconds"]["gap_by_kind"]
        # 契约模块按字母序先被发现，test_synth 的模块级准备落在「运行开始」或
        # 「模块边界」空隙里；两种空隙合计都要覆盖 setUpModule 的 0.3 秒
        self.assertGreaterEqual(
            by_kind.get("run-start", 0.0) + by_kind.get("class-boundary", 0.0),
            0.3,
            "模块级准备计入运行开始或模块边界空隙",
        )
        self.assertGreaterEqual(by_kind.get("class-boundary", 0.0), 0.3, "换类时的准备与清理计入边界空隙")
        self.assertLess(sidecar["seconds"]["unattributed"], 0.05, "同类相邻用例之间不应有大额未归属开销")
        self.assertAlmostEqual(
            sum(gap["seconds"] for gap in sidecar["gaps"]),
            sidecar["seconds"]["gap_total"],
            places=5,
            msg="空隙耗时不重复累计",
        )


class InputSnapshotTests(VerifyEntryTestCase):
    def test_input_changed_during_the_run_cannot_cover_the_final_input(self):
        self.unit(UNIT_CHANGES_INPUT)
        self.repo.commit_all("合成运行期改动")
        p = self.repo.run_verify("run", "--group", "unit")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertTrue(record["input"]["changed_during_run"])
        self.assertFalse(record["input"]["covers_final_input"])
        self.assertTrue(record["input"]["stale_reason"])
        self.assertNotEqual(record["input"]["fingerprint"], record["input"]["final_fingerprint"])
        self.assertFalse(record["result"]["usable_as_evidence"])
        report = self.repo.run_verify("report", "--run", record["run_id"])
        self.assertEqual(report.returncode, 1)
        self.assertIn("不能覆盖最终输入", report.stdout)

    def test_staged_unstaged_and_untracked_are_told_apart(self):
        self.repo.write("tests/test_extra.py", UNIT_PASS)
        self.repo.write("README.md", "# 合成仓库\n\n未暂存改动\n")
        self.repo.git("add", "tests/test_extra.py")
        p = self.repo.run_verify("run", "--group", "unit")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        at_start = record["input"]["at_start"]
        self.assertEqual(at_start["staged"], ["tests/test_extra.py"])
        self.assertEqual(at_start["unstaged"], ["README.md"])
        self.assertEqual(at_start["untracked"], [])
        self.assertEqual(at_start["counts"], {"staged": 1, "unstaged": 1, "untracked": 0})
        self.assertTrue(at_start["fingerprint"].startswith("sha256:"))
        self.assertEqual(record["input"]["changed_since_baseline"], ["README.md", "tests/test_extra.py"])


class ProcessLifecycleTests(VerifyEntryTestCase):
    def test_repeated_abort_preserves_time_spent_reaping_children(self):
        import verify

        ctx = verify.RunContext("cleanup-probe", self.repo.artifact_dir, None, sys.stdout, True)
        ctx.run_dir.mkdir(parents=True)
        popen_kwargs = (
            {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        )
        sig = signal.SIGBREAK if os.name == "nt" else signal.SIGTERM
        child = subprocess.Popen(
            [
                sys.executable,
                "-c",
                """import signal, sys, time
def cleanup(signum, frame):
    time.sleep(0.2)
    sys.exit(128 + signum)
for name in ("SIGTERM", "SIGBREAK"):
    s = getattr(signal, name, None)
    if s is not None:
        signal.signal(s, cleanup)
print("ready", flush=True)
deadline = time.monotonic() + 30
while time.monotonic() < deadline:
    time.sleep(0.05)
""",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **popen_kwargs,
        )
        self.addCleanup(_reap, child)
        self.assertEqual(child.stdout.readline().strip(), "ready")
        ctx.registry.register(child, "synthetic")
        ctx.abort(sig)
        first_cleanup = ctx.cleanup_seconds
        self.assertGreaterEqual(first_cleanup, 0.15, "第一次回收包含子进程的实际清理")
        self.assertEqual(child.returncode, 128 + sig)
        ctx.abort(sig)  # 外层收尾再次调用：已经没有活跃子进程
        self.assertGreaterEqual(ctx.cleanup_seconds, first_cleanup, "第二次空回收不得抹去已经发生的清理耗时")

    def test_group_timeout_reaps_the_child_and_reports_timeout(self):
        self.unit(UNIT_SLOW)
        self.repo.commit_all("合成超时")
        p = self.repo.run_verify("run", "--group", "unit", "--timeout", "1")
        self.assertEqual(p.returncode, 124, p.stdout + p.stderr)
        run_id = self.repo.latest_run_id()
        record = read_record(self.repo.artifact_dir, run_id)
        self.assertEqual(record["result"]["outcome"], "timeout")
        self.assertTrue(record["groups"][0]["timed_out"])
        children = json.loads((self.repo.artifact_dir / "runs" / run_id / "children.json").read_text(encoding="utf-8"))
        self.assertEqual(len(children), 1)
        self.assertTrue(children[0]["reaped"])
        deadline = time.time() + 5
        while time.time() < deadline and pid_alive(children[0]["pid"]):
            time.sleep(0.1)
        self.assertFalse(pid_alive(children[0]["pid"]), "超时后子进程被回收")

    def test_terminating_the_wrapper_reaps_only_its_own_children(self):
        self.unit(UNIT_SLOW)
        self.repo.commit_all("合成信号")
        env = dict(os.environ)
        env["PATH"] = "%s%s%s" % (self.repo.path / "bin", os.pathsep, env["PATH"])
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env.pop("AE_HELD_LOCKS", None)
        env["AE_LOCK_DIR"] = str(self.test_lock_dir)
        popen_kwargs = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
        wrapper = subprocess.Popen(
            [sys.executable, "verify.py", "run", "--group", "unit"],
            cwd=str(self.repo.path),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            **popen_kwargs,
        )
        run_id, children = self._wait_for_children()
        self.assertEqual(len(children), 1, "本次登记的子进程只有一个")
        child_pid = children[0]["pid"]
        decoy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        try:
            expected_code = _send_interrupt(wrapper)
            code = wrapper.wait(timeout=30)
            self.assertEqual(code, expected_code, "入口按 128+信号 退出")
            deadline = time.time() + 5
            while time.time() < deadline and pid_alive(child_pid):
                time.sleep(0.1)
            self.assertFalse(pid_alive(child_pid), "登记过的子进程被回收")
            self.assertTrue(pid_alive(decoy.pid), "没登记过的进程不动")
            record = read_record(self.repo.artifact_dir, run_id)
            self.assertEqual(record["state"], "aborted")
            self.assertEqual(record["result"]["outcome"], "interrupted")
            self.assertFalse(record["result"]["usable_as_evidence"])
            report = self.repo.run_verify("report", "--run", run_id)
            self.assertEqual(report.returncode, 1)
            self.assertIn("没有正常结束", report.stdout)
        finally:
            decoy.kill()
            decoy.wait()
            wrapper.stdout.close()

    def _wait_for_children(self, timeout: float = 20) -> tuple:
        """等入口把自己的子进程登记下来：latest.json 先写，children.json 后写。"""
        pointer = self.repo.artifact_dir / "latest.json"
        deadline = time.time() + timeout
        while time.time() < deadline:
            if pointer.is_file():
                try:
                    run_id = json.loads(pointer.read_text(encoding="utf-8"))["run_id"]
                except (OSError, ValueError, KeyError):
                    run_id = None
                children_path = self.repo.artifact_dir / "runs" / (run_id or "") / "children.json"
                if run_id and children_path.is_file():
                    try:
                        children = json.loads(children_path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        children = []
                    if children:
                        return run_id, children
            time.sleep(0.05)
        self.fail("入口没有登记子进程")


# 外部锁占用者：扮演另一检出里直跑 unittest / 浏览器入口的参与者（同样遵守协议），
# 或一个只持锁的合成占用者。绝不被入口停止。
LOCK_HOLDER = """
import sys, time
sys.path.insert(0, {root!r})
import host_isolation as hi
handle = hi.acquire([{resource!r}], timeout=30)
print("held", flush=True)
if {ready!r} is not None:
    from pathlib import Path
    deadline = time.monotonic() + 30
    while not Path({ready!r}).exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    if not Path({ready!r}).exists():
        raise RuntimeError("verification synchronization signal missing")
deadline = time.monotonic() + float({hold!r})
while time.monotonic() < deadline:
    time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
hi.release(handle)
"""


class IsolationLockTests(VerifyEntryTestCase):
    """issue #52：资源敏感组经 verify.py 与其他参与者共用同一隔离协议。

    锁等待单独计时、超时是明确非成功、纯逻辑组不被阻塞、并发敏感组串行且无假失败。
    """

    def setUp(self):
        super().setUp()
        lock_dir = tempfile.TemporaryDirectory(prefix="verify-lock-test-")
        self.addCleanup(lock_dir.cleanup)
        self.lock_root = Path(lock_dir.name)

    def lock_env(self, **extra) -> dict:
        env = {"AE_LOCK_DIR": str(self.lock_root)}
        env.update(extra)
        return env

    def _holder_env(self, lock_dir: Path | None = None) -> dict:
        # Windows 子进程需要 SYSTEMROOT / PATH 等基础系统变量才能正常加载运行库与 ctypes。
        env = dict(os.environ)
        env.pop("AE_HELD_LOCKS", None)
        env["PYTHONIOENCODING"] = "utf-8"
        env["AE_LOCK_DIR"] = str(lock_dir or self.lock_root)
        return env

    def start_holder(self, hold: float, resource: str = "host-state", ready: Path | None = None) -> subprocess.Popen:
        """合成占用者：持锁 sleep 后自行退出。放在仓库外的临时目录，不污染输入指纹。"""
        holder_dir = Path(tempfile.mkdtemp(prefix="verify-holder-"))
        self.addCleanup(shutil.rmtree, holder_dir, ignore_errors=True)
        script = holder_dir / "holder.py"
        script.write_text(
            LOCK_HOLDER.format(root=str(ROOT), resource=resource, hold=hold, ready=str(ready) if ready else None),
            encoding="utf-8",
        )
        proc = subprocess.Popen(
            [sys.executable, str(script)],
            env=self._holder_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(_reap, proc)
        self.assertEqual(proc.stdout.readline().strip(), "held", "占用者没拿到锁")
        return proc

    def test_plan_declares_isolation_resources_per_group(self):
        p = self.repo.run_verify("plan", "--json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        plan = json.loads(p.stdout)
        isolation = plan["isolation"]
        self.assertIn("host-state", isolation["resources"])
        self.assertEqual(isolation["resources"]["host-state"]["scope"], "machine-user")
        resources = {group["name"]: group["resources"] for group in plan["groups"]}
        self.assertEqual(resources["unit"], ["host-state"])
        self.assertEqual(resources["browser"], ["host-state"])
        self.assertEqual(resources["serve-check"], [], "纯静态自检不占用宿主机资源")
        text = self.repo.run_verify("plan").stdout
        self.assertIn("隔离", text, "文本计划要说明互斥与独立资源")

    def test_sensitive_group_waits_for_external_holder_and_records_wait(self):
        ready = Path(self.temp.name) / "entry-planned"
        holder = self.start_holder(hold=0.8, ready=ready)

        def release_after_planning():
            deadline = time.monotonic() + 15
            while not (self.repo.artifact_dir / "latest.json").exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            ready.write_text("planned")

        notifier = threading.Thread(target=release_after_planning)
        notifier.start()
        self.addCleanup(notifier.join, 20)
        p = self.repo.run_verify("run", "--group", "browser", extra_env=self.lock_env())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        group = record["groups"][0]
        self.assertEqual(group["outcome"], "passed")
        self.assertEqual(group["lock"]["resources"], ["host-state"])
        self.assertGreaterEqual(group["lock"]["wait_seconds"], 0.4, "锁等待被单独记录")
        self.assertGreaterEqual(record["timing"]["lock_wait_seconds"], 0.4)
        # 锁等待不摊进入口自身开销，也不摊进组执行耗时
        self.assertLess(
            record["timing"]["wrapper_seconds"],
            record["timing"]["wall_seconds"] - 0.4,
            "锁等待不应计入 wrapper_seconds",
        )
        self.assertAlmostEqual(
            record["timing"]["wall_seconds"],
            group["timing"]["child_seconds"]
            + record["timing"]["wrapper_seconds"]
            + record["timing"]["lock_wait_seconds"],
            delta=0.0001,
            msg="墙钟必须分别归属执行、入口与锁等待；不能按宿主速度猜执行上限",
        )
        self.assertGreaterEqual(record["timing"]["wrapper_seconds"], 0)
        self.assertTrue(record["environment"]["isolation"]["mechanism"])
        self.assertIn("锁等待", p.stdout, "报告文本要呈现锁等待")
        self.assertEqual(holder.wait(timeout=15), 0)

    def test_passed_group_requires_matching_lock_evidence(self):
        result = self.repo.run_verify("run", "--group", "browser", extra_env=self.lock_env())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        path = self.repo.artifact_dir / "runs" / self.repo.latest_run_id() / "record.json"
        original = path.read_bytes()
        for damage in ("missing", "resources", "wait", "held", "short"):
            with self.subTest(damage=damage):
                record = json.loads(original)
                group = record["groups"][0]
                if damage == "missing":
                    del group["lock"]
                elif damage == "resources":
                    group["lock"]["resources"] = []
                elif damage == "wait":
                    group["lock"]["wait_seconds"] = -1
                elif damage == "held":
                    del group["lock"]["held_seconds"]
                else:
                    group["lock"]["held_seconds"] = 0
                path.write_text(json.dumps(record), encoding="utf-8")
                report = self.repo.run_verify("report", "--latest", "--json")
                self.assertEqual(report.returncode, 1)
                checked = json.loads(report.stdout)
                self.assertFalse(checked["result"]["usable_as_evidence"])
                self.assertIn("锁", " ".join(checked["report_validation"]["problems"]))
        path.write_bytes(original)
        self.assertEqual(self.repo.run_verify("report", "--latest").returncode, 0)

    def test_lock_wait_timeout_is_failure_and_external_holder_survives(self):
        # 让合成占用者等到超时和存活断言都结束，避免子进程启动时间吃掉固定持锁窗口。
        release = Path(self.temp.name) / "timeout-observed"
        holder = self.start_holder(hold=0, ready=release)
        p = self.repo.run_verify("run", "--group", "browser", extra_env=self.lock_env(AE_LOCK_WAIT_SECONDS="0.3"))
        self.assertEqual(p.returncode, 124, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        group = record["groups"][0]
        self.assertEqual(group["outcome"], "timeout", "锁等待超时不是通过")
        self.assertIn("锁", group["note"])
        self.assertNotIn("}", group["note"], "超时 note 里不得有格式串杂散字符")
        self.assertIn("超过 0.3 秒", group["note"], "note 应写明等待的资源与上限")
        self.assertGreaterEqual(record["timing"]["lock_wait_seconds"], 0.25)
        self.assertFalse(record["result"]["usable_as_evidence"])
        self.assertEqual(record["result"]["counts"]["groups"], 1)
        self.assertIsNone(group["started_at"], "锁等待超时没有启动本组子进程")
        self.assertEqual(record["shadow"]["executed_groups"], [])
        self.assertFalse(record["shadow"]["coverage"]["browser"])
        self.assertIsNone(holder.poll(), "等待超时绝不停止外部占用者")
        release.touch()
        self.assertEqual(holder.wait(timeout=15), 0, "占用者按自己的节奏退出")
        self.assertEqual(group["lock"]["held_seconds"], 0.0)

        # 合法重试继续走原协议，旧记录不随新一轮通过而变成有效证据。
        timed_out_id = self.repo.latest_run_id()
        retry = self.repo.run_verify("run", "--group", "browser", extra_env=self.lock_env())
        self.assertEqual(retry.returncode, 0, retry.stdout + retry.stderr)
        retried = read_record(self.repo.artifact_dir, self.repo.latest_run_id())["groups"][0]
        self.assertEqual(retried["outcome"], "passed")
        self.assertIsNotNone(retried["started_at"])
        self.assertEqual(retried["lock"]["resources"], ["host-state"])
        self.assertGreater(retried["timing"]["child_seconds"], 0)
        self.assertGreaterEqual(retried["lock"]["held_seconds"], retried["timing"]["child_seconds"])
        self.assertIn("持锁 %s 秒" % retried["lock"]["held_seconds"], retry.stdout)
        self.assertEqual(self.repo.run_verify("report", "--run", timed_out_id).returncode, 1)

    def test_timeout_message_uses_limit_while_record_keeps_actual_wait(self):
        """调度延迟使实际等待越过上限时，提示上限与耗时记录不能混为一谈。"""
        module = self.repo.path / "host_isolation.py"
        module.write_text(
            module.read_text(encoding="utf-8")
            + """
def acquire(resources, timeout=None, env=None):
    raise LockTimeoutError("host-state", 0.45)
""",
            encoding="utf-8",
        )
        p = self.repo.run_verify("run", "--group", "browser", extra_env=self.lock_env(AE_LOCK_WAIT_SECONDS="0.3"))
        self.assertEqual(p.returncode, 124, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        group = record["groups"][0]
        self.assertIn("超过 0.3 秒", group["note"])
        self.assertEqual(group["lock"]["wait_seconds"], 0.45)

    def test_pure_logic_group_not_blocked_by_unrelated_lock(self):
        holder = self.start_holder(hold=1.5)
        started = time.monotonic()
        p = self.repo.run_verify("run", "unit-related", "tests/test_synth.py", extra_env=self.lock_env())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertLess(time.monotonic() - started, 1.4, "纯逻辑组被无关资源锁阻塞")
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        group = record["groups"][0]
        self.assertEqual(group["lock"]["resources"], [])
        self.assertEqual(record["timing"]["lock_wait_seconds"], 0.0)
        self.assertIsNone(holder.poll())

    def start_wrapper(self, group="browser") -> subprocess.Popen:
        env = dict(os.environ)
        env["PATH"] = "%s%s%s" % (self.repo.path / "bin", os.pathsep, env["PATH"])
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env.pop("AE_HELD_LOCKS", None)
        env.update(self.lock_env())
        popen_kwargs = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
        proc = subprocess.Popen(
            [sys.executable, "verify.py", "run", "--group", group, "--quiet"],
            cwd=str(self.repo.path),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            **popen_kwargs,
        )
        self.addCleanup(_reap, proc)
        return proc

    def wait_for_marker(self, path: Path) -> None:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if path.is_file():
                return
            time.sleep(0.01)
        self.fail("没有等到合成进程握手：%s" % path.name)

    def test_cancelled_lock_wait_keeps_elapsed_wait_and_does_not_start_group(self):
        holder = self.start_holder(hold=30)
        wrapper = self.start_wrapper(group="unit")
        self.wait_for_marker(self.repo.artifact_dir / "latest.json")
        # 外部占用者一直持锁，确保取消落在等待阶段，而不是产品执行阶段。
        time.sleep(0.3)
        expected_code = _send_interrupt(wrapper)
        output, _ = wrapper.communicate(timeout=15)
        self.assertEqual(wrapper.returncode, expected_code, output)
        run_id = self.repo.latest_run_id()
        record = read_record(self.repo.artifact_dir, run_id)
        group = record["groups"][0]
        self.assertEqual(record["state"], "aborted")
        self.assertEqual(group["outcome"], "interrupted")
        self.assertIn("等待共享资源 host-state", group["note"])
        self.assertIn("本组没有执行", group["note"])
        self.assertGreaterEqual(group["lock"]["wait_seconds"], 0.2)
        self.assertEqual(group["lock"]["held_seconds"], 0.0)
        self.assertEqual(record["timing"]["lock_wait_seconds"], group["lock"]["wait_seconds"])
        self.assertLess(record["timing"]["wrapper_seconds"], record["timing"]["wall_seconds"] - 0.2)
        self.assertFalse((self.repo.artifact_dir / "runs" / run_id / "unit.log").exists())
        self.assertIsNone(group["started_at"])
        self.assertEqual(record["shadow"]["executed_groups"], [])
        self.assertFalse(record["shadow"]["coverage"]["unit"])
        self.assertIsNone(holder.poll(), "等待者取消不得停止占用者")

    def test_interrupted_group_holds_lock_until_child_cleanup_finishes(self):
        import host_isolation as hi

        started = self.lock_root / "child-started"
        cleaning = self.lock_root / "child-cleaning"
        finished = self.lock_root / "allow-child-exit"
        self.repo.write(
            "tests/e2e_browser.py",
            """import signal, sys, time
from pathlib import Path

def cleanup(signum, frame):
    Path(%r).write_text("cleaning", encoding="utf-8")
    while not Path(%r).exists():
        time.sleep(0.01)
    print("1/1 通过", flush=True)
    sys.exit(128 + signum)

for _name in ("SIGTERM", "SIGBREAK"):
    _sig = getattr(signal, _name, None)
    if _sig is not None:
        signal.signal(_sig, cleanup)
Path(%r).write_text("started", encoding="utf-8")
deadline = time.monotonic() + 30
while time.monotonic() < deadline:
    time.sleep(0.05)
"""
            % (str(cleaning), str(finished), str(started)),
        )
        wrapper = self.start_wrapper()
        self.wait_for_marker(started)
        expected_code = _send_interrupt(wrapper)
        try:
            self.wait_for_marker(cleaning)
            with self.assertRaises(hi.LockTimeoutError, msg="旧组仍在清理时不得让后继进入临界区"):
                handle = hi.acquire(["host-state"], timeout=0.2, env=self.lock_env())
                hi.release(handle)
        finally:
            finished.write_text("exit", encoding="utf-8")
            output, _ = wrapper.communicate(timeout=15)
        self.assertEqual(wrapper.returncode, expected_code, output)
        handle = hi.acquire(["host-state"], timeout=0.2, env=self.lock_env())
        hi.release(handle)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(record["groups"][0]["outcome"], "interrupted")
        self.assertGreater(record["timing"]["cleanup_seconds"], 0)
        self.assertGreaterEqual(record["groups"][0]["lock"]["held_seconds"], record["timing"]["cleanup_seconds"])

    def test_concurrent_sensitive_groups_serialize_without_false_failure(self):
        env = dict(os.environ)
        env["PATH"] = "%s%s%s" % (self.repo.path / "bin", os.pathsep, env["PATH"])
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env["GIT_CONFIG_SYSTEM"] = os.devnull
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env.pop("AE_HELD_LOCKS", None)
        env.update(self.lock_env(SYNTH_BROWSER_SECONDS="1.0"))
        command = [sys.executable, "verify.py", "run", "--group", "browser", "--quiet"]
        first = subprocess.Popen(
            command,
            cwd=str(self.repo.path),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.addCleanup(_reap, first)
        second = subprocess.Popen(
            command,
            cwd=str(self.repo.path),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.addCleanup(_reap, second)
        self.assertEqual(first.wait(timeout=60), 0, "并发敏感组出现假失败（第一个）")
        self.assertEqual(second.wait(timeout=60), 0, "并发敏感组出现假失败（第二个）")
        records = [read_record(self.repo.artifact_dir, run_id) for run_id in self.repo.run_ids()]
        waits = [group["lock"]["wait_seconds"] for record in records for group in record["groups"]]
        self.assertGreaterEqual(max(waits), 0.3, "后到者应当等待先到者释放 host-state")

    def test_killed_wrapper_keeps_lock_in_running_group_until_it_exits(self):
        import host_isolation as hi

        started = self.lock_root / "surviving-child"
        finished = self.lock_root / "allow-surviving-child-exit"
        self.repo.write(
            "tests/e2e_browser.py",
            """import os, time
from pathlib import Path

Path(%r).write_text(str(os.getpid()), encoding="utf-8")
while not Path(%r).exists():
    time.sleep(0.01)
"""
            % (str(started), str(finished)),
        )
        wrapper = self.start_wrapper()
        self.wait_for_marker(started)
        child_pid = int(started.read_text(encoding="utf-8"))
        wrapper.kill()
        wrapper.wait(timeout=15)
        try:
            self.assertTrue(pid_alive(child_pid), "合成组仍运行，才能覆盖入口先退出的时序")
            with self.assertRaises(hi.LockTimeoutError, msg="入口被杀时，仍运行的组必须继续持有锁"):
                handle = hi.acquire(["host-state"], timeout=0.2, env=self.lock_env())
                hi.release(handle)
        finally:
            finished.write_text("exit", encoding="utf-8")
            deadline = time.monotonic() + 5
            while pid_alive(child_pid) and time.monotonic() < deadline:
                time.sleep(0.01)
            if pid_alive(child_pid):
                _kill_pid(child_pid)
        handle = hi.acquire(["host-state"], timeout=2, env=self.lock_env())
        hi.release(handle)

    def test_unit_group_holds_lock_while_its_children_run(self):
        """unit 组持锁期间子流程正常运行：组级持锁与子进程执行不互相阻塞。"""
        p = self.repo.run_verify("run", "--group", "unit", extra_env=self.lock_env())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        group = record["groups"][0]
        self.assertEqual(group["lock"]["resources"], ["host-state"])
        self.assertEqual(group["outcome"], "passed")

    def test_detour_relative_selector_still_maps_to_sensitive_module(self):
        """从仓库外 cwd 以 ../<repo>/tests/... 绕行相对路径指定敏感模块，资源判定不落空。"""
        self.repo.write("tests/test_ae_cli.py", UNIT_PASS)  # 名字命中敏感清单
        self.repo.commit_all("补敏感名字的合成模块")
        outside = self.repo.path.parent / "outside-cwd"
        outside.mkdir()
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        detour = os.path.relpath(self.repo.path / "tests" / "test_ae_cli.py", outside)
        self.assertTrue(detour.startswith(".."), "绕行路径应含 .. 段：%s" % detour)
        plan = self.repo.run_verify("plan", "--json", "unit-related", detour, cwd=outside)
        self.assertEqual(plan.returncode, 0, plan.stdout + plan.stderr)
        planned = {group["name"]: group["resources"] for group in json.loads(plan.stdout)["groups"]}
        self.assertEqual(planned["unit-related"], ["host-state"], "plan 阶段绕行相对路径没有归一到敏感模块")
        p = self.repo.run_verify("run", "unit-related", detour, cwd=outside, extra_env=self.lock_env())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        group = record["groups"][0]
        self.assertEqual(
            group["lock"]["resources"], ["host-state"], "绕行相对路径的选择器让组级资源判定落空（R5 回归）"
        )
        self.assertEqual(group["outcome"], "passed")

    def test_inherited_outer_lock_dir_does_not_make_synth_repo_wait(self):
        """外层环境带着别人的 AE_LOCK_DIR（那里 host-state 被占住）时不得被继承。

        run_env 若只 setdefault，合成入口会沿用外层锁目录，与外部占用者互等
        满超时上限（600 秒/组）；必须无条件覆盖成本用例专属目录。
        """
        hostile_dir = Path(tempfile.mkdtemp(prefix="verify-hostile-lock-"))
        self.addCleanup(shutil.rmtree, hostile_dir, ignore_errors=True)
        script = hostile_dir / "hostile-holder.py"
        script.write_text(
            LOCK_HOLDER.format(root=str(ROOT), resource="host-state", hold=45, ready=None), encoding="utf-8"
        )
        holder = subprocess.Popen(
            [sys.executable, str(script)],
            env=self._holder_env(hostile_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(_reap, holder)
        self.assertEqual(holder.stdout.readline().strip(), "held", "占用者没拿到锁")
        inherited = os.environ.get("AE_LOCK_DIR")
        try:
            os.environ["AE_LOCK_DIR"] = str(hostile_dir)
            started = time.monotonic()
            p = self.repo.run_verify("run", "--group", "unit", timeout=90)
        finally:
            if inherited is None:
                os.environ.pop("AE_LOCK_DIR", None)
            else:
                os.environ["AE_LOCK_DIR"] = inherited
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertLess(time.monotonic() - started, 30, "合成入口继承了外层 AE_LOCK_DIR，与外部占用者互等")
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(record["groups"][0]["lock"]["resources"], ["host-state"])


def _reap(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.kill()
    try:
        proc.communicate(timeout=10)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        pass


class SignalDuringFinalizeTests(VerifyEntryTestCase):
    """R1/R2：信号落在收尾段或组与组之间时，入口仍落最终记录、按 128+信号退出，
    已完整执行的组保留真实结果，只有没执行的组标 interrupted。"""

    def start_wrapper(self, *args: str, extra_env: dict | None = None, launcher: str | None = None) -> subprocess.Popen:
        env = dict(os.environ)
        env["PATH"] = "%s%s%s" % (self.repo.path / "bin", os.pathsep, env["PATH"])
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env.pop("AE_VERIFY_DIR", None)
        env.pop("AE_HELD_LOCKS", None)
        env.setdefault("AE_LOCK_DIR", str(self.test_lock_dir))
        if extra_env:
            env.update(extra_env)
        command = [sys.executable, "-c", launcher] if launcher else [sys.executable, "verify.py"]
        popen_kwargs = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
        return subprocess.Popen(
            [*command, *args],
            cwd=str(self.repo.path),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            **popen_kwargs,
        )

    def wait_latest_run(self, timeout: float = 30) -> str:
        pointer = self.repo.artifact_dir / "latest.json"
        deadline = time.time() + timeout
        while time.time() < deadline:
            if pointer.is_file():
                try:
                    return json.loads(pointer.read_text(encoding="utf-8"))["run_id"]
                except (OSError, ValueError, KeyError):
                    pass
            time.sleep(0.05)
        self.fail("入口没有写下 latest.json")

    def wait_children(self, run_id: str, count: int, timeout: float = 30) -> list:
        path = self.repo.artifact_dir / "runs" / run_id / "children.json"
        deadline = time.time() + timeout
        while time.time() < deadline:
            if path.is_file():
                try:
                    children = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    children = []
                if len(children) >= count:
                    return children
            time.sleep(0.05)
        self.fail("入口没有登记 %d 个子进程" % count)

    def index_entries(self) -> list:
        return [
            json.loads(line)
            for line in (self.repo.artifact_dir / "index.jsonl").read_text(encoding="utf-8").splitlines()
        ]

    def test_signal_during_finalize_seals_aborted_record(self):
        marker = Path(self.temp.name) / "finalize-ready"
        # reaped 只说明子进程结束，尚可能处于组证据收尾。明确在第二次输入快照
        # （整次运行收尾）握手，不用创建大量文件来赌不同平台上的耗时窗口。
        launcher = """import os
import signal
import sys
import time
from pathlib import Path
import verify

original_snapshot = verify.snapshot_input
snapshot_calls = 0
def snapshot_with_barrier():
    global snapshot_calls
    snapshot_calls += 1
    if snapshot_calls == 2:
        expected_sig = getattr(signal, "SIGBREAK", signal.SIGTERM) if os.name == "nt" else signal.SIGTERM
        assert callable(signal.getsignal(expected_sig))
        Path(os.environ["SYNTH_FINALIZE_READY"]).write_text("ready")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            time.sleep(0.05)
    return original_snapshot()

verify.snapshot_input = snapshot_with_barrier
sys.exit(verify.main())
"""
        wrapper = self.start_wrapper(
            "run", "--group", "unit", launcher=launcher, extra_env={"SYNTH_FINALIZE_READY": str(marker)}
        )
        self.addCleanup(_reap, wrapper)
        try:
            run_id = self.wait_latest_run()
            deadline = time.monotonic() + 10
            while not marker.exists() and wrapper.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(marker.exists(), "入口已进入最终输入快照，等待取消信号")
            expected_code = _send_interrupt(wrapper)  # 组已完成，信号落在收尾段
            output, _ = wrapper.communicate(timeout=15)
            code = wrapper.returncode
        finally:
            wrapper.stdout.close()
        self.assertEqual(code, expected_code, "入口按 128+信号 退出\n" + output)
        self.assertNotIn("Traceback", output, "收尾段被打断也不留裸 traceback")
        record = read_record(self.repo.artifact_dir, run_id)
        self.assertEqual(record["state"], "aborted", "最终记录落成 aborted，不停在 running")
        self.assertEqual(record["result"]["outcome"], "interrupted")
        self.assertEqual(record["result"]["exit_status"], expected_code)
        self.assertFalse(record["result"]["usable_as_evidence"])
        self.assertEqual(record["groups"][0]["outcome"], "passed", "已完成的组保留真实结果")
        self.assertEqual(record["shadow"]["run_outcome"], "interrupted", "收尾中断时影子结论必须与整次运行一致")
        self.assertFalse(record["shadow"]["usable_as_evidence"])
        self.assertIn(run_id, [entry["run_id"] for entry in self.index_entries()], "index.jsonl 记下这次运行")

    def test_first_signal_during_group_evidence_is_captured_not_ignored(self):
        """子进程已结束但组证据尚未交回时，首次取消不能被二次信号保护吞掉。"""
        wrapper_path = self.repo.path / "verify.py"
        source = wrapper_path.read_text(encoding="utf-8")
        boundary = "cleanup_guard.enter_context(capture_termination(result))"
        self.assertIn(boundary, source)
        source = source.replace(boundary, boundary + "\n                signal.raise_signal(signal.SIGTERM)", 1)
        wrapper_path.write_text(source, encoding="utf-8")
        self.repo.commit_all("合成组证据收尾首次取消")
        p = self.repo.run_verify("run", "--group", "unit", "--group", "serve-check")
        self.assertEqual(p.returncode, 143, p.stdout + p.stderr)
        run_id = self.repo.latest_run_id()
        record = read_record(self.repo.artifact_dir, run_id)
        self.assertEqual(record["state"], "aborted")
        self.assertEqual(record["result"]["outcome"], "interrupted")
        self.assertFalse(record["result"]["usable_as_evidence"])
        group = record["groups"][0]
        self.assertEqual(group["outcome"], "passed", "已完成组保留真实结果")
        self.assertEqual(group["counts"]["passed"], 4)
        self.assertEqual(record["groups"][1]["outcome"], "interrupted")
        self.assertIsNotNone(group["started_at"], "已执行的组有进程登记时间")
        self.assertIsNone(record["groups"][1]["started_at"], "取消后的计划组未启动")
        self.assertEqual(record["shadow"]["executed_groups"], ["unit"])
        self.assertEqual(record["shadow"]["coverage"], {"unit": True, "serve-check": False, "browser": False})
        children = json.loads((self.repo.artifact_dir / "runs" / run_id / "children.json").read_text())
        self.assertEqual(len(children), 1, "首次取消后不再启动后续组")
        self.assertTrue(children[0]["reaped"])

    def test_interrupt_between_groups_keeps_completed_group_results(self):
        wrapper = self.start_wrapper("run", "--group", "all", extra_env={"SYNTH_BROWSER_SECONDS": "30"})
        try:
            run_id = self.wait_latest_run()
            children = self.wait_children(run_id, 3)
            self.assertEqual([entry["group"] for entry in children], ["unit", "serve-check", "browser"])
            self.assertFalse(children[2]["reaped"], "browser 还在跑：前两组已完整执行")
            expected_code = _send_interrupt(wrapper)
            code = wrapper.wait(timeout=30)
            output = wrapper.stdout.read()
        finally:
            wrapper.stdout.close()
        self.assertEqual(code, expected_code, "入口按 128+信号 退出\n" + output)
        self.assertNotIn("Traceback", output)
        record = read_record(self.repo.artifact_dir, run_id)
        self.assertEqual(record["state"], "aborted")
        by_name = {group["name"]: group for group in record["groups"]}
        self.assertEqual(by_name["unit"]["outcome"], "passed", "第一组保留真实结果")
        self.assertEqual(by_name["unit"]["counts"]["cases"], 4)
        self.assertIsNotNone(by_name["unit"]["timing"].get("child_seconds"))
        self.assertEqual(by_name["serve-check"]["outcome"], "passed", "第二组保留真实结果")
        self.assertEqual(by_name["browser"]["outcome"], "interrupted", "未执行的组标 interrupted")
        self.assertIsNone(by_name["browser"]["counts"])
        self.assertIn("没有拿到执行结果", by_name["browser"]["note"])
        self.assertEqual(record["result"]["outcome"], "interrupted")
        self.assertIn(run_id, [entry["run_id"] for entry in self.index_entries()])


UNIT_MARKER = """import os
import pathlib
import unittest


class MarkerTests(unittest.TestCase):
    def test_writes_marker(self):
        pathlib.Path(os.environ["SYNTH_MARKER"]).write_text("跑过了", encoding="utf-8")
        self.assertTrue(True)
"""


def absolute_strings(value, found=None):
    """递归找出记录里所有像本机绝对路径的字符串。"""
    found = [] if found is None else found
    if isinstance(value, str):
        if value.startswith("/") or value.startswith("~/"):
            found.append(value)
    elif isinstance(value, dict):
        for item in value.values():
            absolute_strings(item, found)
    elif isinstance(value, list):
        for item in value:
            absolute_strings(item, found)
    return found


class OtherGroupTests(VerifyEntryTestCase):
    def test_browser_group_times_as_a_whole_and_reserves_scenario_slots(self):
        p = self.repo.run_verify("run", "--group", "browser", extra_env={"SYNTH_BROWSER_SECONDS": "0.2"})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        group = record["groups"][0]
        self.assertEqual(group["name"], "browser")
        self.assertEqual(group["outcome"], "passed")
        self.assertEqual(group["granularity"], "group", "未拆场景前按整组计时")
        self.assertEqual(group["scenarios"], [], "记录里给场景级计时留了位置")
        self.assertEqual(group["counts"], {"total": 3, "passed": 3, "failed": 0})
        self.assertGreaterEqual(group["timing"]["child_seconds"], 0.2)
        log = (self.repo.artifact_dir / "runs" / self.repo.latest_run_id() / "browser.log").read_text(encoding="utf-8")
        self.assertIn("PASS  合成场景 0", log)
        self.assertEqual(record["result"]["counts"]["checks"], 3)

    def test_browser_failure_keeps_the_exit_status(self):
        p = self.repo.run_verify("run", "--group", "browser", extra_env={"SYNTH_BROWSER_FAILED": "1"})
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(record["groups"][0]["outcome"], "failed")
        self.assertEqual(record["groups"][0]["counts"]["failed"], 1)

    def test_browser_timeout_is_reported_as_timeout(self):
        p = self.repo.run_verify(
            "run", "--group", "browser", "--timeout", "0.3", extra_env={"SYNTH_BROWSER_SECONDS": "8"}
        )
        self.assertEqual(p.returncode, 124, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(record["result"]["outcome"], "timeout")

    def test_serve_check_group_reports_counts_from_its_summary(self):
        p = self.repo.run_verify("run", "--group", "serve-check")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        group = record["groups"][0]
        self.assertEqual(group["outcome"], "passed")
        self.assertEqual(group["counts"], {"total": 3, "passed": 3, "failed": 0})
        self.assertEqual(group["granularity"], "group")
        self.assertIsNone(group["scenarios"], "非浏览器组不留场景字段")

    def test_serve_check_failure_is_not_a_pass(self):
        p = self.repo.run_verify("run", "--group", "serve-check", extra_env={"SYNTH_SERVE_FAILED": "2"})
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(record["groups"][0]["outcome"], "failed")
        self.assertEqual(record["groups"][0]["counts"], {"total": 3, "passed": 1, "failed": 2})

    def test_serve_check_without_any_check_is_not_a_pass(self):
        p = self.repo.run_verify("run", "--group", "serve-check", extra_env={"SYNTH_SERVE_TOTAL": "0"})
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(record["groups"][0]["outcome"], "empty")

    def test_serve_check_requires_consistent_results_even_on_zero_exit(self):
        path = "skill/annotation-everything/scripts/serve.py"
        for log in (
            "2/2 通过",
            "FAIL  origin\n1/1 passed",
            "PASS  host\n2/1 通过",
            "PASS  host\n1/1 通过（上次）",
        ):
            with self.subTest(log=log):
                self.repo.write(path, "print(%r)\n" % log)
                run = self.repo.run_verify("run", "serve-check", "--phase", "ci")
                self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
                record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
                self.assertEqual(record["groups"][0]["outcome"], "error")
                self.assertFalse(record["result"]["usable_as_evidence"])

        self.repo.write(path, "print('PASS  host\\n1/1 passed')\n")
        self.repo.commit_all("恢复合成自检")
        run = self.repo.run_verify("run", "--group", "unit", "--group", "serve-check", "--phase", "ci")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        check = self.repo.run_verify("report", "--latest", "--gate", "ci")
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)

        run_id = self.repo.latest_run_id()
        evidence = self.repo.artifact_dir / "runs" / run_id / "record.json"
        original = evidence.read_bytes()
        for damage in ("counts", "lock_timeout", "lock_shape", "lock_held"):
            with self.subTest(damage=damage):
                record = json.loads(original)
                if damage == "counts":
                    record["groups"][1]["counts"].update(total=2, passed=2)
                elif damage == "lock_timeout":
                    record["groups"][0]["lock"]["timeout"] = True
                elif damage == "lock_shape":
                    record["groups"][0]["lock"] = "broken"
                else:
                    record["groups"][0]["lock"]["held_seconds"] = -1
                evidence.write_text(json.dumps(record), encoding="utf-8")
                report = self.repo.run_verify("report", "--latest")
                self.assertEqual(report.returncode, 1)
                self.assertNotIn("Traceback", report.stderr)
                self.assertEqual(self.repo.run_verify("report", "--latest", "--gate", "ci").returncode, 1)
        evidence.write_bytes(original)
        self.assertEqual(self.repo.run_verify("report", "--latest", "--gate", "ci").returncode, 0)

    def test_all_runs_the_three_groups_in_order_under_one_record(self):
        p = self.repo.run_verify("run", "--group", "all", "--phase", "pr", "--pr", "50")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        run_id = self.repo.latest_run_id()
        record = read_record(self.repo.artifact_dir, run_id)
        self.assertEqual([group["name"] for group in record["groups"]], ["unit", "serve-check", "browser"])
        self.assertEqual(record["context"]["phase"], "pr")
        self.assertEqual(record["context"]["pr"], 50)
        self.assertEqual(record["result"]["counts"]["groups"], 3)
        self.assertEqual(record["result"]["counts"]["cases"], 4)
        self.assertEqual(record["result"]["counts"]["checks"], 6)
        self.assertTrue(record["result"]["usable_as_evidence"])
        for name in ("unit", "serve-check", "browser"):
            self.assertTrue((self.repo.artifact_dir / "runs" / run_id / ("%s.log" % name)).is_file())
        index = [
            json.loads(line)
            for line in (self.repo.artifact_dir / "index.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual(len(index), 1)
        self.assertEqual(index[0]["run_id"], run_id)
        self.assertEqual(index[0]["outcome"], "passed")


class LintVersionLockTests(unittest.TestCase):
    """lint 组锁定的 ruff 版本与 pyproject.toml 的声明必须逐字一致（issue #183）。"""

    def test_lint_runner_ruff_version_matches_pyproject_lock(self):
        import verify

        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        match = re.search(r'^required-version\s*=\s*"==([^"]+)"', text, re.MULTILINE)
        self.assertIsNotNone(match, 'pyproject.toml 必须以 required-version = "==x.y.z" 锁定 ruff 版本')
        self.assertEqual(
            verify.RUFF_VERSION, match.group(1), "verify.RUFF_VERSION 与 pyproject.toml 锁定的 ruff 版本必须完全一致"
        )

    def test_module_docstring_usage_tracks_ruff_version(self):
        # 顶部用法文档里的「uv tool run --from ruff==x.y.z」是第三处版本硬编码，
        # 无动态拼接，靠本断言防止升级时静默过期（issue #183）
        import verify

        doc = verify.__doc__ or ""
        self.assertIn(
            "uv tool run --from ruff==" + verify.RUFF_VERSION + " ruff check .",
            doc,
            "模块顶部用法文档里的 ruff check 版本必须与 RUFF_VERSION 同步更新",
        )
        self.assertIn(
            "uv tool run --from ruff==" + verify.RUFF_VERSION + " ruff format --check .",
            doc,
            "模块顶部用法文档里的 ruff format --check 版本必须与 RUFF_VERSION 同步更新",
        )


class LintGroupTests(VerifyEntryTestCase):
    """lint 组的命令启动、执行范围、结果记录与证据复用。"""

    def test_lint_cache_denied_is_not_a_ruff_finding(self):
        p = self.repo.run_verify(
            "run", "--group", "lint", "--no-reuse", "--json", extra_env={"SYNTH_UV_CACHE": "denied"}
        )
        self.assertEqual(p.returncode, 1, p.stderr)
        record = json.loads(p.stdout)
        group = record["groups"][0]
        self.assertEqual(group["outcome"], "error")
        self.assertEqual(group["counts"], {"total": 0, "passed": 0, "failed": 0})
        self.assertFalse(record["result"]["usable_as_evidence"])
        self.assertEqual([s["status"] for s in group["lint_steps"]], ["blocked", "blocked"])
        self.assertEqual([s["exit_status"] for s in group["lint_steps"]], [None, None])
        self.assertEqual([a["exit_status"] for a in group["lint_setup"]], [2, 2])
        report = self.repo.run_verify("report", "--run", record["run_id"])
        self.assertEqual(report.returncode, 1)
        self.assertIn("Ruff 未启动", report.stdout)
        self.assertNotIn("有用例失败", report.stdout)

    def test_ci_lint_summary_keeps_verified_failures_and_rejects_damaged_steps(self):
        cases = (
            ({"SYNTH_RUFF_CHECK_FAILED": "1"}, "failed", "passed"),
            ({"SYNTH_RUFF_FORMAT_FAILED": "1"}, "passed", "failed"),
            ({"SYNTH_UV_CACHE": "denied"}, "blocked", "blocked"),
        )
        for env, check, fmt in cases:
            with self.subTest(env=env):
                run = self.repo.run_verify("run", "lint", "--phase", "ci", extra_env=env)
                self.assertEqual(run.returncode, 1)
                command = ("report", "--latest", "--gate", "ci-lint")
                report = self.repo.run_verify(*command)
                self.assertEqual(report.returncode, 1)
                self.assertIn("Ruff check · " + check, report.stdout)
                self.assertIn("Ruff format · " + fmt, report.stdout)
                if check == "blocked":
                    self.assertIn("工具准备 2 · cache_denied", report.stdout)
                self.repo.write(".verify/runs/%s/lint.log" % self.repo.latest_run_id(), "broken")
                self.assertIn("Ruff 分步结果未知", self.repo.run_verify(*command).stdout)

    def test_lint_missing_uv_preserves_both_blocked_steps(self):
        p = self.repo.run_verify("run", "lint", "--no-reuse", "--json", extra_env={"PATH": self.temp.name})
        self.assertEqual(p.returncode, 1, p.stderr)
        record = json.loads(p.stdout)
        group = record["groups"][0]
        self.assertFalse(record["result"]["usable_as_evidence"])
        self.assertEqual([a["reason"] for a in group["lint_setup"]], ["uv_missing"])
        self.assertEqual(group["counts"], {"total": 0, "passed": 0, "failed": 0})
        self.assertEqual([s["started"] for s in group["lint_steps"]], [False, False])
        self.assertEqual([s["status"] for s in group["lint_steps"]], ["blocked", "blocked"])
        self.assertEqual([s["exit_status"] for s in group["lint_steps"]], [None, None])
        report = self.repo.run_verify("report", "--run", record["run_id"])
        self.assertEqual(report.returncode, 1)
        self.assertIn("uv_missing", report.stdout)

    def test_lint_run_rejects_success_with_only_one_step_and_recovers(self):
        # 只替换合成仓库的子执行器。先取正常记录，再让子进程漏报 format 且退出 0。
        args = ("run", "lint", "--no-reuse", "--json")
        baseline = self.repo.run_verify(*args)
        self.assertEqual(baseline.returncode, 0, baseline.stderr)
        group = json.loads(baseline.stdout)["groups"][0]
        partial = {"lint_setup": group["lint_setup"], "lint_steps": group["lint_steps"][:1]}
        original = (self.repo.path / "verify.py").read_text(encoding="utf-8")
        self.repo.write("entry.py", original)
        try:
            self.repo.write(
                "verify.py",
                """import sys
from pathlib import Path
import entry

if sys.argv[1:] == ["_lint-runner"]:
    print(%r)
    print("2/2 通过")
    print(%r)
    sys.exit(0)
entry.VERIFY_PY = Path(__file__).resolve()
sys.exit(entry.main())
"""
                % (group["lint_steps"][0]["diagnostic"]["section"], "AE-LINT: " + json.dumps(partial)),
            )
            failed = self.repo.run_verify(*args)
            self.assertEqual(failed.returncode, 1, failed.stderr)
            record = json.loads(failed.stdout)
            self.assertEqual(record["groups"][0]["outcome"], "error")
            self.assertFalse(record["result"]["usable_as_evidence"])
            self.assertIn("AE-LINT-EXEC-01", record["groups"][0]["note"])
            registry = self.repo.artifact_dir / "runs" / record["run_id"] / "children.json"
            self.assertEqual(json.loads(registry.read_text(encoding="utf-8"))[0]["exit_status"], 0)
            report = self.repo.run_verify("report", "--run", record["run_id"])
            self.assertEqual(report.returncode, 1)
        finally:
            self.repo.write("verify.py", original)
            (self.repo.path / "entry.py").unlink()
        restored = self.repo.run_verify(*args)
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertTrue(json.loads(restored.stdout)["result"]["usable_as_evidence"])

    def test_lint_retries_only_cache_permission_failure_once(self):
        args = ("run", "--group", "lint", "--no-reuse", "--json")
        recovered = self.repo.run_verify(*args, extra_env={"SYNTH_UV_CACHE": "once", "UV_CACHE_DIR": "denied"})
        self.assertEqual(recovered.returncode, 0, recovered.stdout + recovered.stderr)
        group = json.loads(recovered.stdout)["groups"][0]
        self.assertEqual([a["exit_status"] for a in group["lint_setup"]], [2, 0])
        self.assertEqual(group["lint_setup"][0]["reason"], "cache_denied")
        self.assertEqual([s["exit_status"] for s in group["lint_steps"]], [0, 0])
        other = self.repo.run_verify(*args, extra_env={"SYNTH_UV_CACHE": "other"})
        self.assertEqual(other.returncode, 1)
        group = json.loads(other.stdout)["groups"][0]
        self.assertEqual([a["exit_status"] for a in group["lint_setup"]], [2])
        self.assertEqual(group["counts"]["total"], 0)
        error = self.repo.run_verify(*args, extra_env={"SYNTH_RUFF_ERROR": "check", "SYNTH_RUFF_FORMAT_FAILED": "1"})
        self.assertEqual(error.returncode, 1)
        group = json.loads(error.stdout)["groups"][0]
        self.assertEqual(len(group["lint_setup"]), 1)
        self.assertEqual(group["outcome"], "error")
        self.assertEqual([s["status"] for s in group["lint_steps"]], ["error", "failed"])
        self.assertEqual(group["counts"], {"total": 2, "passed": 0, "failed": 1})

    def test_lint_rejects_false_tool_success_and_version_drift(self):
        for fake in ("fake_success", "wrong_version"):
            with self.subTest(fake=fake):
                p = self.repo.run_verify(
                    "run", "--group", "lint", "--no-reuse", "--json", extra_env={"SYNTH_UV_CACHE": fake}
                )
                self.assertEqual(p.returncode, 1, p.stdout)
                group = json.loads(p.stdout)["groups"][0]
                self.assertEqual([a["reason"] for a in group["lint_setup"]], ["invalid_environment"])
                self.assertEqual(group["counts"]["total"], 0)

    def test_lint_report_rejects_missing_steps_and_cannot_reuse(self):
        args = ("run", "--group", "lint", "--phase", "development", "--json")
        first = self.repo.run_verify(*args)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        for fault in ("missing_format", "wrong_count", "altered_exit"):
            with self.subTest(fault=fault):
                record = json.loads(first.stdout)
                group = record["groups"][0]
                if fault == "missing_format":
                    group["lint_steps"].pop()
                elif fault == "wrong_count":
                    group["counts"]["total"] = 1
                else:
                    group["lint_steps"][0]["exit_status"] = 1
                self.repo.write(".verify/runs/%s/record.json" % record["run_id"], json.dumps(record))
                report = self.repo.run_verify("report", "--run", record["run_id"], "--json")
                self.assertEqual(report.returncode, 1)
                self.assertFalse(json.loads(report.stdout)["result"]["usable_as_evidence"])
        fresh = self.repo.run_verify(*args)
        self.assertEqual(fresh.returncode, 0)
        self.assertEqual(json.loads(fresh.stdout)["groups"][0]["outcome"], "passed")

    def test_lint_history_separates_legacy_gaps_and_actual_attempts(self):
        args = ("run", "--group", "lint", "--no-reuse", "--json")
        legacy = json.loads(self.repo.run_verify(*args).stdout)
        legacy["wrapper_version"] = legacy["wrapper"]["version"] = 2
        legacy["groups"][0].pop("lint_steps")
        legacy["groups"][0].pop("lint_setup")
        path = self.repo.write(".verify/runs/%s/record.json" % legacy["run_id"], json.dumps(legacy))
        original = path.read_bytes()
        report = self.repo.run_verify("report", "--run", legacy["run_id"])
        self.assertEqual(report.returncode, 0, report.stdout)
        self.assertIn("分步结果未知", report.stdout)
        old = self.repo.run_verify("report", "--efficiency", "--json")
        stats = json.loads(old.stdout)["metrics"]["lint_steps"]
        for counts in stats.values():
            self.assertEqual(counts["unknown"], 1)
            self.assertIsNone(counts["failed"])
            self.assertIsNone(counts["executed"])
            self.assertIsNone(counts["execution_rate"])
            self.assertIsNone(counts["execution_seconds"])
        self.assertIn("无法统计", self.repo.run_verify("report", "--efficiency").stdout)
        for env in ({"SYNTH_UV_CACHE": "denied"}, {"SYNTH_RUFF_CHECK_FAILED": "1"}):
            self.assertEqual(self.repo.run_verify(*args, extra_env=env).returncode, 1)
        history = self.repo.run_verify("report", "--efficiency", "--json")
        self.assertEqual(history.returncode, 0, history.stdout)
        stats = json.loads(history.stdout)["metrics"]["lint_steps"]
        self.assertEqual(
            {k: stats["check"][k] for k in ("executed", "failed", "passed", "error", "blocked", "unknown")},
            {"executed": 1, "failed": 1, "passed": 0, "error": 0, "blocked": 1, "unknown": 1},
        )
        self.assertEqual(stats["format"]["passed"], 1)
        self.assertEqual(stats["format"]["failed"], 0)
        for counts in stats.values():
            self.assertEqual(counts["execution_rate"], 0.5)
            self.assertGreaterEqual(counts["execution_seconds"], 0)
        self.assertEqual(path.read_bytes(), original)
        with (self.repo.artifact_dir / "index.jsonl").open("a", encoding="utf-8") as index:
            index.write(json.dumps({"run_id": "missing-sample"}) + "\n")
        missing = self.repo.run_verify("report", "--efficiency", "--json")
        self.assertEqual(missing.returncode, 1)
        self.assertTrue(any("运行目录缺失" in gap["reason"] for gap in json.loads(missing.stdout)["gaps"]))

    def test_lint_timeout_and_mixed_failure_preserve_actual_steps(self):
        import contextlib
        import io
        from unittest import mock
        import verify

        cache_denied = subprocess.CompletedProcess(
            [], 2, stderr=b"error: Failed to initialize cache at <cache>\nPermission denied (os error 13)"
        )
        setup = subprocess.CompletedProcess([], 0, stdout=json.dumps([verify.RUFF_VERSION, str(ROOT / "ruff")]))
        scenarios = [
            ([cache_denied, subprocess.TimeoutExpired("uv", 15)], ["blocked", "blocked"], [None, None]),
            ([setup, subprocess.CompletedProcess([], 1), FileNotFoundError()], ["failed", "blocked"], [1, None]),
        ]
        for effects, statuses, codes in scenarios:
            output = io.StringIO()
            with (
                self.subTest(statuses=statuses),
                mock.patch.object(verify.subprocess, "run", side_effect=effects) as launch,
                contextlib.redirect_stdout(output),
                contextlib.redirect_stderr(output),
            ):
                self.assertEqual(verify.cmd_lint_runner([]), 1)
                self.assertEqual(launch.call_count, len(effects))
                result = verify.lint_evidence(output.getvalue())
                self.assertEqual([s["status"] for s in result["lint_steps"]], statuses)
                self.assertEqual([s["exit_status"] for s in result["lint_steps"]], codes)
                if effects[0] is cache_denied:
                    self.assertEqual(launch.call_args.kwargs["timeout"], 15)
                    self.assertEqual(result["lint_setup"][1]["reason"], "setup_timeout")

    def test_lint_runner_launches_resolved_windows_uv_cmd(self):
        import unittest.mock as mock
        import verify

        shim = r"C:\synth tools\uv.cmd"
        ruff = str(ROOT / "ruff.exe")
        setup = subprocess.CompletedProcess([], 0, stdout=json.dumps([verify.RUFF_VERSION, ruff]))
        ok = subprocess.CompletedProcess([], 0)
        with (
            mock.patch.object(verify.os, "name", "nt"),
            mock.patch.object(verify.shutil, "which", return_value=shim),
            mock.patch.object(verify.subprocess, "run", side_effect=[setup, ok, ok]) as launch,
        ):
            self.assertEqual(verify.cmd_lint_runner([]), 0)
        self.assertEqual(
            [call.args[0] for call in launch.call_args_list],
            [
                [
                    shim,
                    "tool",
                    "run",
                    "--from",
                    "ruff==" + verify.RUFF_VERSION,
                    "python",
                    "-I",
                    "-c",
                    verify.RUFF_PROBE,
                ],
                [ruff, "check", "."],
                [ruff, "format", "--check", "."],
            ],
        )

    def test_lint_group_run_records_contract_for_pass_and_fail_paths(self):
        # lint 是纯逻辑组，development 阶段默认可被证据复用引用；本测各路径都必须
        # 实际执行，统一 --no-reuse 强制重跑（复用语义由效率复用的既有契约覆盖）
        cases = [
            (
                "all-pass",
                {},
                0,
                "passed",
                {"total": 2, "passed": 2, "failed": 0},
                True,
                [
                    "=== lint 步骤 1/2：ruff check ===",
                    "All checks passed!",
                    "=== lint 步骤 2/2：ruff format --check ===",
                    "1 file already formatted",
                    "2/2 通过",
                ],
                ["lint 步骤 1/2 失败", "lint 步骤 2/2 失败"],
            ),
            (
                "check-only-failed",
                {"SYNTH_RUFF_CHECK_FAILED": "1"},
                1,
                "failed",
                {"total": 2, "passed": 1, "failed": 1},
                False,
                [
                    "1/2 通过",
                    "F401",
                    "lint 步骤 1/2 失败：ruff check",
                    "=== lint 步骤 2/2：ruff format --check ===",
                    "1 file already formatted",
                ],
                ["lint 步骤 2/2 失败"],
            ),
            (
                "format-only-failed",
                {"SYNTH_RUFF_FORMAT_FAILED": "1"},
                1,
                "failed",
                {"total": 2, "passed": 1, "failed": 1},
                False,
                [
                    "1/2 通过",
                    "All checks passed!",
                    "Would reformat: synth.py",
                    "lint 步骤 2/2 失败：ruff format --check",
                ],
                ["lint 步骤 1/2 失败"],
            ),
            (
                "both-failed",
                {"SYNTH_RUFF_CHECK_FAILED": "1", "SYNTH_RUFF_FORMAT_FAILED": "1"},
                1,
                "failed",
                {"total": 2, "passed": 0, "failed": 2},
                False,
                [
                    "0/2 通过",
                    "F401",
                    "lint 步骤 1/2 失败：ruff check",
                    "Would reformat: synth.py",
                    "lint 步骤 2/2 失败：ruff format --check",
                ],
                [],
            ),
        ]
        for (
            label,
            extra_env,
            expected_rc,
            expected_outcome,
            expected_counts,
            expected_usable,
            expected_in,
            expected_not_in,
        ) in cases:
            with self.subTest(case=label):
                p = self.repo.run_verify("run", "--group", "lint", "--no-reuse", extra_env=extra_env)
                self.assertEqual(p.returncode, expected_rc, p.stdout + p.stderr)
                record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
                group = record["groups"][0]
                self.assertEqual(group["name"], "lint")
                self.assertEqual(group["equivalent"], " ".join(group["command"]))
                self.assertEqual(group["outcome"], expected_outcome)
                self.assertEqual(group["granularity"], "group")
                self.assertIsNone(group["scenarios"], "非浏览器组不留场景字段")
                self.assertEqual(group["counts"], expected_counts)
                self.assertEqual(len(group["lint_setup"]), 1)
                self.assertEqual(
                    [(s["name"], s["exit_status"]) for s in group["lint_steps"]],
                    [
                        ("check", int(extra_env.get("SYNTH_RUFF_CHECK_FAILED", 0))),
                        ("format", int(extra_env.get("SYNTH_RUFF_FORMAT_FAILED", 0))),
                    ],
                )
                self.assertTrue(all(s["seconds"] >= 0 for s in group["lint_steps"]))
                self.assertEqual(record["result"]["counts"]["checks"], 2)
                self.assertEqual(record["result"]["usable_as_evidence"], expected_usable)
                log = (self.repo.artifact_dir / "runs" / self.repo.latest_run_id() / "lint.log").read_text(
                    encoding="utf-8"
                )
                for step in group["lint_steps"]:
                    self.assertIs(step["started"], True)
                    self.assertEqual(step["diagnostic"]["log"], "lint.log")
                    self.assertIn(step["diagnostic"]["section"], log)
                for fragment in expected_in:
                    self.assertIn(fragment, log, f"{label} 日志应包含 {fragment!r}")
                for fragment in expected_not_in:
                    self.assertNotIn(fragment, log, f"{label} 日志不应包含 {fragment!r}")

    def test_efficiency_guard_preserves_explicit_lint_alongside_full_gate(self):
        self.repo.write(
            ".verify/efficiency/selection-guard.json",
            json.dumps(
                {
                    "schema": "ae-verify-policy-guard/1",
                    "active": True,
                    "strategy_version": STRATEGY_VERSION,
                    "reason": "合成效率守卫",
                    "evidence": ["synthetic"],
                }
            ),
        )
        plan = self.repo.run_verify("plan", "--group", "lint", "--phase", "development", "--json")
        self.assertEqual(plan.returncode, 0, plan.stderr)
        planned = json.loads(plan.stdout)
        self.assertEqual(planned["selected"], ["unit", "serve-check", "browser", "lint"])
        self.assertGreaterEqual(planned["plan_seconds"], 0)
        self.assertTrue(planned["selection"]["policy_guard"]["active"])
        text = self.repo.run_verify("plan", "--group", "lint", "--phase", "development")
        self.assertIn("PR review", text.stdout)
        self.assertFalse((self.repo.artifact_dir / "runs").exists())
        result = self.repo.run_verify("run", "--group", "lint", "--json", extra_env={"SYNTH_RUFF_FAILED": "1"})
        self.assertEqual(result.returncode, 1, result.stderr)
        outcomes = {group["name"]: group["outcome"] for group in json.loads(result.stdout)["groups"]}
        self.assertEqual(outcomes, {"unit": "passed", "serve-check": "passed", "browser": "passed", "lint": "failed"})

    def test_lint_reuse_requires_identical_inputs_including_document_paths(self):
        args = ("run", "--group", "lint", "--group", "serve-check", "--phase", "development", "--json")
        self.repo.write("docs/assets/example.py", "value = 1\n")
        first = self.repo.run_verify(*args)
        self.assertEqual(first.returncode, 0, first.stderr)
        same = self.repo.run_verify(*args)
        self.assertEqual(same.returncode, 0, same.stderr)
        self.assertEqual([group["outcome"] for group in json.loads(same.stdout)["groups"]], ["reused", "reused"])

        self.repo.write("docs/assets/example.py", "import os\n")
        changed = self.repo.run_verify(*args, extra_env={"SYNTH_RUFF_FAILED": "1"})
        self.assertEqual(changed.returncode, 1, changed.stderr)
        outcomes = {group["name"]: group["outcome"] for group in json.loads(changed.stdout)["groups"]}
        self.assertEqual(outcomes, {"lint": "failed", "serve-check": "reused"})


class EfficiencyIntegrationTests(VerifyEntryTestCase):
    def test_reused_groups_need_no_local_log_but_missing_source_evidence_is_rejected(self):
        original = self.repo.run_verify("run", "--group", "serve-check", "--json")
        self.assertEqual(original.returncode, 0, original.stdout + original.stderr)
        source = json.loads(original.stdout)
        reused = self.repo.run_verify("run", "--group", "serve-check", "--phase", "review", "--json")
        self.assertEqual(reused.returncode, 0, reused.stdout + reused.stderr)
        reference = json.loads(reused.stdout)
        self.assertEqual(reference["groups"][0]["outcome"], "reused")
        self.assertEqual(reference["evidence"]["logs"], [])
        self.assertEqual(self.repo.run_verify("report", "--run", reference["run_id"]).returncode, 0)
        path = self.repo.artifact_dir / "runs" / source["run_id"] / "record.json"
        damaged = json.loads(path.read_text(encoding="utf-8"))
        del damaged["evidence"]
        path.write_text(json.dumps(damaged, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(self.repo.run_verify("report", "--run", reference["run_id"]).returncode, 1)
        retried = self.repo.run_verify("run", "--group", "serve-check", "--phase", "manual", "--json")
        self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
        self.assertEqual(json.loads(retried.stdout)["groups"][0]["outcome"], "passed")

    def test_guard_read_error_cannot_put_absolute_paths_in_the_run_record(self):
        self.repo.write(".verify/efficiency/selection-guard.json/placeholder", "synthetic")
        result = self.repo.run_verify("run", "unit-related", "tests/test_synth.py", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        record = json.loads(result.stdout)
        selection = json.dumps(record["context"]["selection"], ensure_ascii=False)
        self.assertNotIn(str(self.repo.artifact_dir), selection)
        self.assertTrue(record["context"]["selection"]["policy_guard"]["active"])

    def test_guard_paths_next_to_chinese_are_redacted_and_urls_are_preserved(self):
        paths = ["/Users/synthetic/private.json", "/private/synthetic/quoted.json", "/tmp/synthetic/spaced.json"]
        urls = ["https://example.invalid/review/49", "https://合成.invalid/审阅/49"]
        reason = '无法读取%s；引号"%s"；空格 %s；来源 %s %s' % (*paths, *urls)
        self.repo.write(
            ".verify/efficiency/selection-guard.json",
            json.dumps(
                {
                    "schema": "ae-verify-policy-guard/1",
                    "active": True,
                    "strategy_version": STRATEGY_VERSION,
                    "reason": reason,
                    "evidence": ["synthetic"],
                },
                ensure_ascii=False,
            ),
        )
        result = self.repo.run_verify("run", "unit-related", "tests/test_synth.py", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        record = json.loads(result.stdout)
        selection = json.dumps(record["context"]["selection"], ensure_ascii=False)
        for path in paths:
            self.assertNotIn(path, selection)
        for url in urls:
            self.assertIn(url, selection)
        self.assertTrue(record["context"]["selection"]["policy_guard"]["active"])

    def test_a_known_new_policy_version_replaces_an_older_guard(self):
        self.repo.write(
            ".verify/efficiency/selection-guard.json",
            json.dumps(
                {
                    "schema": "ae-verify-policy-guard/1",
                    "active": True,
                    "strategy_version": STRATEGY_VERSION,
                    "reason": "old reviewed policy",
                    "evidence": ["synthetic"],
                }
            ),
        )
        policy = (self.repo.path / "verify_selection.py").read_text(encoding="utf-8")
        upgraded = policy.replace(
            "STRATEGY_VERSION = %d" % STRATEGY_VERSION, "STRATEGY_VERSION = %d" % (STRATEGY_VERSION + 1)
        )
        self.assertNotEqual(upgraded, policy, "合成升级必须实际修改策略版本")
        self.repo.write("verify_selection.py", upgraded)
        self.repo.commit_all("合成受审查策略升级")
        result = self.repo.run_verify("plan", "--phase", "development", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(json.loads(result.stdout)["selection"]["policy_guard"]["active"])

    def test_uncertain_impact_expands_explicit_related_run_to_actual_full_gate(self):
        self.repo.write(
            ".verify/efficiency/selection-guard.json",
            json.dumps(
                {
                    "schema": "ae-verify-policy-guard/1",
                    "active": True,
                    "strategy_version": STRATEGY_VERSION,
                    "reason": "合成无法界定的影响",
                    "evidence": ["synthetic"],
                }
            ),
        )
        p = self.repo.run_verify("run", "unit-related", "tests/test_synth.py", "--json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = json.loads(p.stdout)
        self.assertEqual([item["name"] for item in record["groups"]], ["unit", "serve-check", "browser"])
        self.assertTrue(all(item["outcome"] == "passed" for item in record["groups"]))
        self.assertIn("扩大实际执行范围", " ".join(record["result"]["notes"]))


class BrowserScenarioTests(VerifyEntryTestCase):
    """issue #53：浏览器组从场景摘要行接入场景级记录。"""

    def use_scenario_browser(self) -> None:
        self.repo.write("tests/e2e_browser.py", BROWSER_SCENARIO_STUB, executable=True)
        self.repo.commit_all("换成带场景摘要的合成浏览器入口")

    def test_browser_runtime_versions_are_preserved_from_synthetic_log(self):
        metadata = {
            "schema": "ae-browser-environment/1",
            "browser": "chromium",
            "channel": "chrome",
            "version": "synthetic-130.0",
            "playwright": "synthetic-1.48",
        }
        stub = BROWSER_SCENARIO_STUB.replace(
            "import time", "import time\nprint('AE-BROWSER-ENV: ' + " + repr(json.dumps(metadata)) + ")"
        )
        self.repo.write("tests/e2e_browser.py", stub, executable=True)
        p = self.repo.run_verify("run", "--group", "browser")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(record["groups"][0]["browser_environment"], metadata)

    def test_browser_group_records_scenario_list_and_times(self):
        self.use_scenario_browser()
        p = self.repo.run_verify("run", "--group", "browser")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        group = record["groups"][0]
        self.assertEqual(group["granularity"], "scenario", "有场景摘要时按场景计时")
        scenarios = group["scenarios"]
        self.assertEqual([item["id"] for item in scenarios], ["skill-search", "server-mode"])
        for item in scenarios:
            self.assertEqual(item["status"], "passed")
            self.assertEqual(item["checks"], {"total": 2, "passed": 2, "failed": 0})
            self.assertIn("started_at", item)
            self.assertIn("ended_at", item)
            self.assertGreaterEqual(item["seconds"], 0.05)
        self.assertEqual(group["counts"], {"total": 4, "passed": 4, "failed": 0})
        self.assertIn("skill-search", p.stdout)
        self.assertIn("server-mode", p.stdout)
        self.assertIn("场景", p.stdout)

    def test_failing_scenario_is_identifiable_in_the_record(self):
        self.use_scenario_browser()
        p = self.repo.run_verify("run", "--group", "browser", extra_env={"SYNTH_SCENARIO_STATUS": "failed"})
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        group = record["groups"][0]
        self.assertEqual(group["outcome"], "failed")
        statuses = {item["id"]: item["status"] for item in group["scenarios"]}
        self.assertEqual(statuses, {"skill-search": "passed", "server-mode": "failed"})

    def test_browser_exit_130_is_interrupted_not_failed(self):
        """子进程以 130 自行退出（浏览器脚本的中断路径）时按中断归类，不冒充失败。"""
        self.use_scenario_browser()
        p = self.repo.run_verify("run", "--group", "browser", extra_env={"SYNTH_SCENARIO_STATUS": "interrupted"})
        self.assertEqual(p.returncode, 130, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        group = record["groups"][0]
        self.assertEqual(group["outcome"], "interrupted", p.stdout)
        self.assertEqual(group["exit_status"], 130)
        statuses = {item["id"]: item["status"] for item in group["scenarios"]}
        self.assertEqual(statuses, {"skill-search": "passed", "server-mode": "interrupted", "css-fidelity": "not_run"})
        self.assertFalse(record["result"]["usable_as_evidence"], "中断不能作为通过证据")

    def test_interrupting_wrapper_preserves_scenarios_and_finishes_child_cleanup(self):
        """真实中断父入口：日志流须留到子进程交出场景摘要，二次信号不打断回收。"""
        script = BROWSER_SCENARIO_STUB.replace(
            'STATUS = os.environ.get("SYNTH_SCENARIO_STATUS", "passed")',
            """from pathlib import Path
import signal

def cancel(signum, frame):
    raise KeyboardInterrupt

for _name in ("SIGTERM", "SIGBREAK"):
    _sig = getattr(signal, _name, None)
    if _sig is not None:
        signal.signal(_sig, cancel)
try:
    Path(os.environ["SYNTH_READY"]).write_text("ready")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        time.sleep(0.05)
except KeyboardInterrupt:
    Path(os.environ["SYNTH_CLEANING"]).write_text("cleaning")
    time.sleep(0.3)
    STATUS = "interrupted"
""",
        )
        self.repo.write("tests/e2e_browser.py", script, executable=True)
        self.repo.commit_all("合成父入口取消与场景摘要")
        cases = (
            [(signal.CTRL_BREAK_EVENT, signal.SIGBREAK)]
            if os.name == "nt"
            else [(signal.SIGINT, signal.SIGINT), (signal.SIGTERM, signal.SIGTERM)]
        )
        for send_sig, expected_sig in cases:
            with self.subTest(signum=expected_sig):
                ready = Path(self.temp.name) / ("ready-%s" % expected_sig)
                cleaning = Path(self.temp.name) / ("cleaning-%s" % expected_sig)
                env = dict(os.environ)
                env.update(
                    PATH=str(self.repo.path / "bin") + os.pathsep + env["PATH"],
                    PYTHONIOENCODING="utf-8",
                    SYNTH_READY=str(ready),
                    SYNTH_CLEANING=str(cleaning),
                    AE_LOCK_DIR=str(self.test_lock_dir),
                )
                env.pop("AE_HELD_LOCKS", None)
                popen_kwargs = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
                wrapper = subprocess.Popen(
                    [sys.executable, "verify.py", "run", "--group", "browser", "--group", "serve-check"],
                    cwd=self.repo.path,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    **popen_kwargs,
                )
                try:
                    deadline = time.monotonic() + 10
                    while not ready.exists() and wrapper.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue(ready.exists(), "浏览器子进程已就绪")
                    wrapper.send_signal(send_sig)
                    while not cleaning.exists() and wrapper.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue(cleaning.exists(), "子进程正在处理取消并准备摘要")
                    wrapper.send_signal(send_sig)
                    output, _ = wrapper.communicate(timeout=15)
                finally:
                    if wrapper.poll() is None:
                        wrapper.kill()
                        wrapper.wait()
                    wrapper.stdout.close()
                self.assertEqual(wrapper.returncode, 128 + expected_sig, output)
                run_id = self.repo.latest_run_id()
                record = read_record(self.repo.artifact_dir, run_id)
                self.assertEqual(record["state"], "aborted")
                group = record["groups"][0]
                self.assertEqual(group["outcome"], "interrupted")
                self.assertEqual(group["exit_status"], 128 + expected_sig)
                self.assertEqual(group["signal"], signal.Signals(expected_sig).name)
                self.assertEqual(group["granularity"], "scenario")
                self.assertEqual(group["counts"], {"total": 3, "passed": 3, "failed": 0})
                self.assertEqual(
                    {item["id"]: item["status"] for item in group["scenarios"]},
                    {"skill-search": "passed", "server-mode": "interrupted", "css-fidelity": "not_run"},
                )
                self.assertFalse(record["result"]["usable_as_evidence"])
                run_dir = self.repo.artifact_dir / "runs" / run_id
                self.assertIn("AE-SCENARIOS:", (run_dir / "browser.log").read_text(encoding="utf-8"))
                children = json.loads((run_dir / "children.json").read_text(encoding="utf-8"))
                self.assertEqual(len(children), 1, "取消后不再执行后续组")
                self.assertTrue(children[0]["reaped"])
                self.assertFalse(pid_alive(children[0]["pid"]))

    def test_signal_while_draining_log_keeps_completed_scenario_evidence(self):
        """子进程退出与读线程结束之间收到信号，也不能丢掉已输出的场景证据。"""
        self.use_scenario_browser()
        wrapper_path = self.repo.path / "verify.py"
        source = wrapper_path.read_text(encoding="utf-8")
        # 在合成入口的日志排空边界注入一次真实信号，避免依赖调度速度碰竞态。
        boundary = "_join_thread(reader, timeout=5)"
        self.assertIn(boundary, source)
        source = source.replace(boundary, "signal.raise_signal(signal.SIGINT)\n                " + boundary, 1)
        wrapper_path.write_text(source, encoding="utf-8")
        self.repo.commit_all("合成日志排空期间取消")
        p = self.repo.run_verify("run", "--group", "browser", "--group", "serve-check")
        self.assertEqual(p.returncode, 130, p.stdout + p.stderr)
        run_id = self.repo.latest_run_id()
        record = read_record(self.repo.artifact_dir, run_id)
        self.assertEqual(record["state"], "aborted")
        group = record["groups"][0]
        self.assertEqual(group["outcome"], "interrupted")
        self.assertEqual(group["counts"], {"total": 4, "passed": 4, "failed": 0})
        self.assertEqual([item["status"] for item in group["scenarios"]], ["passed", "passed"])
        self.assertFalse(record["result"]["usable_as_evidence"])
        children = json.loads((self.repo.artifact_dir / "runs" / run_id / "children.json").read_text())
        self.assertEqual(len(children), 1)
        self.assertTrue(children[0]["reaped"])


class RelatedUnitTests(VerifyEntryTestCase):
    def test_explicit_selector_runs_only_what_was_named(self):
        self.repo.write(
            "tests/test_other.py",
            """import unittest


class OtherTests(unittest.TestCase):
    def test_other(self):
        self.assertTrue(True)
""",
        )
        self.repo.commit_all("合成两个模块")
        p = self.repo.run_verify("run", "unit-related", "tests/test_synth.py")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(record["groups"][0]["name"], "unit-related")
        ids = [case["id"] for case in record["groups"][0]["cases"]]
        self.assertEqual(
            sorted(ids),
            [
                "test_i18n_catalog_contract.RepoCatalogContractTests.test_shipped_catalogs_stay_consistent",
                "test_synth.AlphaTests.test_alpha_also_ok",
                "test_synth.AlphaTests.test_alpha_ok",
                "test_synth.BetaTests.test_beta_ok",
            ],
        )
        self.assertNotIn("test_other.OtherTests.test_other", ids)
        self.assertEqual(record["context"]["selectors"], ["tests/test_synth.py"])

    def test_selector_without_unit_related_group_is_rejected(self):
        p = self.repo.run_verify("run", "--group", "unit", "tests/test_synth.py")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("只能配合", p.stderr)

    def test_unit_related_without_selectors_is_rejected(self):
        p = self.repo.run_verify("run", "--group", "unit-related")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("空集合", p.stderr)
        self.assertFalse((self.repo.artifact_dir).exists(), "入口自身失败不留下运行记录")

    def test_unknown_group_is_rejected(self):
        p = self.repo.run_verify("run", "--group", "nope")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("未知的验证组", p.stderr)

    def test_unknown_phase_is_rejected(self):
        p = self.repo.run_verify("run", "--group", "unit", "--phase", "whatever")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("开发阶段", p.stderr)

    def test_unknown_selector_is_an_error_not_a_pass(self):
        p = self.repo.run_verify("run", "unit-related", "tests/test_missing.py")
        self.assertNotEqual(p.returncode, 0)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(record["groups"][0]["outcome"], "error")


class RelatedContractTests(VerifyEntryTestCase):
    """unit-related 固定附带全局词典契约（issue #51）：去重后独立跑相关组也不丢全局保护。"""

    CONTRACT_ID = "test_i18n_catalog_contract.RepoCatalogContractTests.test_shipped_catalogs_stay_consistent"

    def test_unit_related_auto_includes_the_global_catalog_contract(self):
        p = self.repo.run_verify("run", "unit-related", "tests/test_synth.py")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(record["context"]["selectors"], ["tests/test_synth.py"], "记录保留调用方的原始选择器")
        self.assertEqual(
            record["context"]["selectors_effective"],
            ["tests/test_synth.py", "tests/test_i18n_catalog_contract.py"],
            "生效选择器要写明自动附带的契约模块",
        )
        ids = [case["id"] for case in record["groups"][0]["cases"]]
        self.assertIn(self.CONTRACT_ID, ids, "相关组自动执行全局词典契约")
        self.assertIn("test_synth.AlphaTests.test_alpha_ok", ids)

    def test_explicit_contract_selector_is_not_duplicated(self):
        p = self.repo.run_verify("run", "unit-related", "tests/test_i18n_catalog_contract.py")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        ids = [case["id"] for case in record["groups"][0]["cases"]]
        self.assertEqual(ids.count(self.CONTRACT_ID), 1, "契约只执行一次，不重复")
        self.assertEqual(record["context"]["selectors_effective"], ["tests/test_i18n_catalog_contract.py"])

    def test_method_selector_of_the_contract_module_is_not_duplicated(self):
        p = self.repo.run_verify(
            "run",
            "unit-related",
            "tests.test_i18n_catalog_contract.RepoCatalogContractTests.test_shipped_catalogs_stay_consistent",
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        ids = [case["id"] for case in record["groups"][0]["cases"]]
        # 点分选择器导入的模块名带 tests. 前缀，用方法后缀计数判断唯一
        contract_runs = [
            i for i in ids if i.endswith(".RepoCatalogContractTests.test_shipped_catalogs_stay_consistent")
        ]
        self.assertEqual(len(contract_runs), 1, "指到契约模块内部时也不能重复执行")

    def test_explicit_contract_selector_with_dot_slash_prefix_is_not_duplicated(self):
        """R1：./ 前缀写法与标准写法指向同一模块，去重按归一后的前缀判断。"""
        p = self.repo.run_verify("run", "unit-related", "./tests/test_i18n_catalog_contract.py")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(
            record["context"]["selectors_effective"],
            ["./tests/test_i18n_catalog_contract.py"],
            "./ 写法归一后不得再附带第二种写法的契约模块",
        )
        ids = [case["id"] for case in record["groups"][0]["cases"]]
        self.assertEqual(ids.count(self.CONTRACT_ID), 1, "契约只执行一次，不重复")

    def test_explicit_contract_selector_via_detour_relative_path_is_not_duplicated(self):
        """R1：绕行相对路径（../<repo>/tests/…，从仓库外 cwd 出发）也归一到同一前缀。"""
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        p = self.repo.run_verify("run", "unit-related", "../repo/tests/test_i18n_catalog_contract.py", cwd=outside)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(
            record["context"]["selectors_effective"],
            ["../repo/tests/test_i18n_catalog_contract.py"],
            "绕行写法归一后不得再附带契约模块的第二种写法",
        )
        ids = [case["id"] for case in record["groups"][0]["cases"]]
        self.assertEqual(ids.count(self.CONTRACT_ID), 1, "绕行写法也只执行一次契约")

    def test_missing_contract_module_fails_loudly_instead_of_silently(self):
        """契约模块被删时局部组必须报错：全局保护不能静默消失。"""
        (self.repo.path / "tests" / "test_i18n_catalog_contract.py").unlink()
        self.repo.commit_all("合成删除契约模块")
        p = self.repo.run_verify("run", "unit-related", "tests/test_synth.py")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(record["groups"][0]["outcome"], "error")

    def test_synthetic_inconsistent_catalog_fails_local_and_full_groups(self):
        """合成的不一致词典让局部组与完整组都失败，修复后都恢复通过。"""
        en = self.repo.path / "locales" / "en.json"
        original = en.read_text(encoding="utf-8")
        en.write_text('{"a": "A", "probe": "P"}\n', encoding="utf-8")
        try:
            local = self.repo.run_verify("run", "unit-related", "tests/test_synth.py")
            self.assertEqual(local.returncode, 1, local.stdout + local.stderr)
            record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
            by_id = {case["id"]: case for case in record["groups"][0]["cases"]}
            self.assertEqual(by_id[self.CONTRACT_ID]["status"], "failed", "局部组要发现词典不一致")
            self.assertEqual(
                by_id["test_synth.AlphaTests.test_alpha_ok"]["status"], "passed", "失败只来自词典契约，不连累指定模块"
            )
            full = self.repo.run_verify("run", "--group", "unit")
            self.assertEqual(full.returncode, 1, full.stdout + full.stderr)
            full_record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
            full_status = {case["id"]: case["status"] for case in full_record["groups"][0]["cases"]}
            self.assertEqual(full_status[self.CONTRACT_ID], "failed", "完整组同样发现词典不一致")
        finally:
            en.write_text(original, encoding="utf-8")
        local = self.repo.run_verify("run", "unit-related", "tests/test_synth.py")
        self.assertEqual(local.returncode, 0, local.stdout + local.stderr)
        full = self.repo.run_verify("run", "--group", "unit")
        self.assertEqual(full.returncode, 0, full.stdout + full.stderr)

    def test_plan_shows_the_auto_included_contract(self):
        p = self.repo.run_verify("plan", "--group", "unit-related", "tests/test_synth.py")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("test_i18n_catalog_contract", p.stdout, "plan 说明自动附带的契约模块")
        plan = json.loads(
            self.repo.run_verify("plan", "--group", "unit-related", "tests/test_synth.py", "--json").stdout
        )
        unit_related = {group["name"]: group for group in plan["groups"]}["unit-related"]
        self.assertEqual(unit_related["auto_included"], ["tests/test_i18n_catalog_contract.py"])
        plain = json.loads(self.repo.run_verify("plan", "--json").stdout)
        plain_related = {group["name"]: group for group in plain["groups"]}["unit-related"]
        self.assertEqual(plain_related["auto_included"], [], "没有选择器就没有自动附带")


class OutDirTests(VerifyEntryTestCase):
    """R3：相对 --out-dir 配合仓库外 cwd 时，主进程与子进程不能把证据写成分裂的两处。"""

    def test_relative_out_dir_from_outside_cwd_keeps_evidence_together(self):
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        artifacts = outside / "evidence-out"
        p = self.repo.run_verify("run", "--group", "unit", "--out-dir", "evidence-out", cwd=outside)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        run_id = json.loads((artifacts / "latest.json").read_text(encoding="utf-8"))["run_id"]
        record = read_record(artifacts, run_id)
        self.assertEqual(record["groups"][0]["outcome"], "passed", "通过的用例不被误判 error")
        self.assertEqual(record["evidence"]["integrity"], "ok")
        self.assertTrue((artifacts / "runs" / run_id / "unit.cases.json").is_file(), "计时证据与主进程写在同一处")
        status = self.repo.git("status", "--porcelain").stdout
        self.assertEqual(status, "", "仓库工作树不留下未忽略的产物目录")
        report = self.repo.run_verify("report", "--latest", "--out-dir", "evidence-out", cwd=outside)
        self.assertEqual(report.returncode, 0, report.stdout + report.stderr)
        self.assertIn(str((artifacts / "runs" / run_id).resolve()), report.stdout, "报告显示的记录目录与实际一致")


class WrapperFailureTests(VerifyEntryTestCase):
    def test_missing_dependency_is_reported_not_passed(self):
        p = self.repo.run_verify("run", "--group", "browser", extra_env={"PATH": "/usr/bin:/bin"})
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(record["groups"][0]["outcome"], "unavailable")
        self.assertIn("uv", record["groups"][0]["note"])
        self.assertIsNone(record["groups"][0]["started_at"])
        self.assertEqual(record["shadow"]["executed_groups"], [])
        self.assertFalse(record["shadow"]["coverage"]["browser"])
        self.assertFalse(record["result"]["usable_as_evidence"])

    def test_run_json_mode_prints_the_record_on_stdout(self):
        p = self.repo.run_verify("run", "--group", "unit", "--json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = json.loads(p.stdout)
        self.assertEqual(record["schema"], "ae-verify-run/1")
        self.assertEqual(record["state"], "complete")
        self.assertEqual(record["result"]["outcome"], "passed")

    def test_record_keeps_no_local_absolute_paths(self):
        p = self.repo.run_verify("run", "--group", "all", "--issue", "50")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(absolute_strings(record), [], "记录里不落本机绝对路径")

    def test_missing_subcommand_is_a_wrapper_error(self):
        p = self.repo.run_verify()
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("缺子命令", p.stderr)

    def test_unwritable_artifact_dir_is_a_wrapper_error_not_a_pass(self):
        blocker = Path(self.temp.name) / "blocker"
        blocker.write_text("x", encoding="utf-8")
        p = self.repo.run_verify("run", "--group", "unit", "--out-dir", str(blocker))
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("写不了验证记录", p.stderr)

    def test_index_write_failure_is_reported_without_changing_the_verdict(self):
        first = self.repo.run_verify("run", "--group", "unit")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        index = self.repo.artifact_dir / "index.jsonl"
        index.unlink()
        index.mkdir()
        p = self.repo.run_verify("run", "--group", "unit")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(record["result"]["outcome"], "passed")
        self.assertTrue(
            any("索引追加失败" in note for note in record["result"]["notes"]), "元数据写入失败要写进记录，不静默"
        )


class ReportTests(VerifyEntryTestCase):
    def prepare(self, *args: str, **kwargs):
        p = self.repo.run_verify(*args, **kwargs)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return read_record(self.repo.artifact_dir, self.repo.latest_run_id())

    @unittest.skipIf(os.name == "nt", "正式作业运行在 Linux Bash")
    def test_ci_job_rejects_passed_groups_with_invalid_inputs(self):
        import textwrap

        ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8").split("  lint:\n")[0]
        gate = next(step for step in ci.split("      - name: ") if "--gate ci " in step)
        shell = textwrap.dedent(gate.split("run: |\n", 1)[1]).replace("${{ matrix.python-version }}", "3.12")
        record = self.prepare("run", "--group", "unit", "--group", "serve-check", "--phase", "ci")
        path = self.repo.artifact_dir / "runs" / record["run_id"] / "record.json"
        self.assertTrue(all(row["outcome"] == "passed" for row in record["groups"]))
        env = dict(self.repo.git_env, GITHUB_STEP_SUMMARY=str(Path(self.temp.name) / "summary"))
        env.pop("AE_VERIFY_DIR", None)
        for valid in (True, False):
            record["result"]["usable_as_evidence"] = valid
            record["input"]["covers_final_input"] = valid
            path.write_text(json.dumps(record), encoding="utf-8")
            step = subprocess.run(["bash", "-e", "-c", shell], env=env, cwd=self.repo.path, capture_output=True)
            self.assertEqual(step.returncode, int(not valid), step.stderr)
        self.assertNotIn("continue-on-error: true", gate)
        self.assertNotIn("--efficiency", gate)

    def test_report_rejects_other_groups_logs_and_malformed_nested_fields(self):
        record = self.prepare("run", "--group", "unit", "--group", "serve-check", "--phase", "ci")
        path = self.repo.artifact_dir / "runs" / record["run_id"] / "record.json"
        for key in ("logs", "input", "result", "commit", "context"):
            with self.subTest(key=key):
                broken = json.loads(json.dumps(record))
                if key == "logs":
                    logs = broken["evidence"]["logs"]
                    logs[0] = dict(logs[1], group="unit")
                else:
                    broken[key] = ["invalid"]
                path.write_text(json.dumps(broken), encoding="utf-8")
                report = self.repo.run_verify("report", "--latest", "--json", "--gate", "ci")
                self.assertNotIn("Traceback", report.stderr)
                self.assertEqual(report.returncode, 1)
                degraded = json.loads(report.stdout)
                self.assertFalse(degraded["result"]["usable_as_evidence"])
                self.assertIn("unit.log" if key == "logs" else key, " ".join(degraded["report_validation"]["problems"]))
        path.write_text(json.dumps(record), encoding="utf-8")
        self.assertEqual(self.repo.run_verify("report", "--latest", "--gate", "ci").returncode, 0)

    def test_report_reads_the_record_without_running_tests(self):
        self.unit(UNIT_MARKER)
        self.repo.commit_all("合成标记")
        marker = Path(self.temp.name) / "marker.txt"
        record = self.prepare("run", "--group", "unit", extra_env={"SYNTH_MARKER": str(marker)})
        self.assertTrue(marker.is_file())
        marker.unlink()
        before = self.repo.run_ids()
        p = self.repo.run_verify("report", "--run", record["run_id"])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("完整成功", p.stdout)
        self.assertIn("可作为通过证据", p.stdout)
        self.assertIn("record.json", p.stdout)
        self.assertEqual(self.repo.run_ids(), before, "report 不再产生新的运行")
        self.assertFalse(marker.exists(), "report 不启动产品测试")

    def test_report_json_returns_the_raw_record(self):
        record = self.prepare("run", "--group", "unit")
        p = self.repo.run_verify("report", "--run", record["run_id"], "--json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(json.loads(p.stdout)["run_id"], record["run_id"])

    def test_report_rechecks_related_lock_for_effective_selectors(self):
        self.repo.write("tests/test_ae_cli.py", UNIT_PASS)
        self.repo.commit_all("合成需持锁的相关单元")
        record = self.prepare("run", "unit-related", "tests/test_synth.py", "test_ae_cli.AlphaTests.test_alpha_ok")
        group = record["groups"][0]
        self.assertEqual(group["resources"], ["host-state"])
        self.assertEqual(self.repo.run_verify("report", "--latest").returncode, 0)
        group["resources"] = []
        group["lock"] = {"resources": [], "wait_seconds": 0, "held_seconds": 0}
        path = self.repo.write(".verify/runs/%s/record.json" % record["run_id"], json.dumps(record))
        damaged = path.read_bytes()
        report = self.repo.run_verify("report", "--latest", "--json")
        self.assertEqual(report.returncode, 1)
        checked = json.loads(report.stdout)
        self.assertFalse(checked["result"]["usable_as_evidence"])
        self.assertIn("锁", " ".join(checked["report_validation"]["problems"]))
        self.assertEqual(path.read_bytes(), damaged)

    def test_report_rejects_inconsistent_unit_exit_without_rewriting_old_records(self):
        for args in (("unit",), ("unit-related", "tests/test_synth.py")):
            record = self.prepare("run", *args)
            path = self.repo.artifact_dir / "runs" / record["run_id"] / "record.json"
            self.assertEqual(self.repo.run_verify("report", "--latest").returncode, 0)
            for status in (7, None, False):
                with self.subTest(group=args[0], status=status):
                    record["groups"][0]["exit_status"] = status
                    path.write_text(json.dumps(record), encoding="utf-8")
                    report = self.repo.run_verify("report", "--latest", "--json")
                    self.assertEqual(report.returncode, 1)
                    self.assertFalse(json.loads(report.stdout)["result"]["usable_as_evidence"])
            record["wrapper_version"] = record["wrapper"]["version"] = 2
            del record["groups"][0]["exit_status"]
            del record["groups"][0]["lock"]
            del record["context"]["selectors_effective"]
            path.write_text(json.dumps(record), encoding="utf-8")
            original = path.read_bytes()
            self.assertEqual(self.repo.run_verify("report", "--latest").returncode, 0)
            self.assertEqual(path.read_bytes(), original)

    def test_current_gate_checks_phase_scope_expiry_and_commit_without_rewriting_history(self):
        self.repo.write("tests/e2e_scenarios.py", E2E_SCENARIOS_STUB)
        self.repo.write("tests/e2e_browser.py", BROWSER_SCENARIO_STUB.replace('"partial"', '"full"'))
        self.repo.commit_all("合成全量浏览器")

        def gate(run_id, expected, phase="pr"):
            result = self.repo.run_verify("report", "--run", run_id, "--gate", phase, "--json")
            self.assertEqual(result.returncode, expected, result.stderr)
            current = json.loads(result.stdout)
            self.assertEqual(current["result"]["usable_as_evidence"], expected == 0)
            self.assertEqual(current["report_validation"]["gate"], phase)
            self.assertEqual(bool(current["report_validation"]["problems"]), expected != 0)

        partial = self.prepare("run", "serve-check", "--phase", "pr")
        gate(partial["run_id"], 1)
        ci = self.prepare("run", "--group", "unit", "--group", "serve-check", "--phase", "ci")
        gate(ci["run_id"], 0, "ci")
        gate(ci["run_id"], 1)
        gate(ci["run_id"], 1, "ci-lint")
        lint = self.prepare("run", "lint", "--phase", "ci")
        gate(lint["run_id"], 0, "ci-lint")
        gate(lint["run_id"], 1, "ci")
        full = self.prepare("run", "all", "--phase", "pr")
        rid = full["run_id"]
        gate(rid, 0)
        path = self.repo.artifact_dir / "runs" / rid / "record.json"
        raw = path.read_bytes()
        for damage in ("missing", "skipped", "scenarios", "expired", "fingerprint"):
            with self.subTest(damage=damage):
                record = json.loads(raw)
                if damage == "missing":
                    record["groups"].pop()
                elif damage == "skipped":
                    for case in record["groups"][0]["cases"]:
                        case["status"] = "skipped"
                elif damage == "scenarios":
                    record["groups"][-1]["scenarios"].pop()
                elif damage == "fingerprint":
                    record["input"]["at_end"]["fingerprint"] = None
                else:
                    record["ended_at"] = "2020-01-01T00:00:00+00:00"
                path.write_text(json.dumps(record), encoding="utf-8")
                gate(rid, 1)
        path.write_bytes(raw)
        gate(rid, 0)
        self.repo.write("README.md", "# 下一提交\n")
        gate(rid, 1)
        self.repo.commit_all("合成后续提交")
        gate(rid, 1)
        self.assertEqual(self.repo.run_verify("report", "--run", rid).returncode, 0)
        self.assertEqual(path.read_bytes(), raw)

    def test_pr_gate_rejects_contradictory_browser_counts_despite_success_summary(self):
        self.repo.write("tests/e2e_scenarios.py", E2E_SCENARIOS_STUB)
        browser = BROWSER_SCENARIO_STUB.replace('"partial"', '"full"')
        self.repo.write(
            "tests/e2e_browser.py",
            browser.replace('print("AE-SCENARIOS:', 'records[0]["checks"]["failed"] = 1\nprint("AE-SCENARIOS:'),
        )
        self.repo.commit_all("合成浏览器摘要与场景计数冲突")
        self.prepare("run", "all", "--phase", "pr")
        report = self.repo.run_verify("report", "--latest", "--gate", "pr", "--json")
        self.assertEqual(report.returncode, 1)
        self.assertIn("浏览器", "".join(json.loads(report.stdout)["report_validation"]["problems"]))

    def test_report_of_a_failed_run_is_not_a_success(self):
        self.unit(UNIT_PASS.replace("self.assertEqual(1 + 1, 2)", "self.assertEqual(1 + 1, 3)"))
        self.repo.commit_all("合成失败")
        p = self.repo.run_verify("run", "--group", "unit")
        self.assertEqual(p.returncode, 1)
        p = self.repo.run_verify("report", "--latest")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("不能作为通过证据", p.stdout)

    def test_corrupt_record_is_reported_as_unusable_evidence(self):
        record = self.prepare("run", "--group", "unit")
        path = self.repo.artifact_dir / "runs" / record["run_id"] / "record.json"
        path.write_text('{"schema": "ae-verify-run/1", "state": "compl', encoding="utf-8")
        p = self.repo.run_verify("report", "--run", record["run_id"])
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("证据不可用", p.stderr)

    def test_unknown_schema_is_reported_as_unusable_evidence(self):
        record = self.prepare("run", "--group", "unit")
        path = self.repo.artifact_dir / "runs" / record["run_id"] / "record.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["schema"] = "ae-verify-run/999"
        path.write_text(json.dumps(payload), encoding="utf-8")
        p = self.repo.run_verify("report", "--run", record["run_id"])
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("不支持的记录 schema", p.stderr)

    def test_unfinished_run_is_reported_as_unusable_evidence(self):
        record = self.prepare("run", "--group", "unit")
        run_dir = self.repo.artifact_dir / "runs" / record["run_id"]
        (run_dir / "record.json").unlink()
        p = self.repo.run_verify("report", "--run", record["run_id"])
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("没有留下结束记录", p.stderr)

    def test_tampered_log_breaks_the_evidence(self):
        record = self.prepare("run", "--group", "unit")
        run_dir = self.repo.artifact_dir / "runs" / record["run_id"]
        original_record = (run_dir / "record.json").read_bytes()
        log = run_dir / "unit.log"
        log.write_text(log.read_text(encoding="utf-8") + "事后补的一行\n", encoding="utf-8")
        p = self.repo.run_verify("report", "--run", record["run_id"])
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("校验和不一致", p.stdout)
        self.assertIn("不能作为通过证据", p.stdout)
        self.assertNotIn("；可作为通过证据", p.stdout)
        report = self.repo.run_verify("report", "--run", record["run_id"], "--json")
        self.assertEqual(report.returncode, 1, report.stdout + report.stderr)
        current = json.loads(report.stdout)
        self.assertFalse(current["result"]["usable_as_evidence"])
        self.assertFalse(current["shadow"]["usable_as_evidence"], "影子证据同步降级")
        self.assertFalse(current["shadow"]["comparable"])
        self.assertIn("校验失败", current["shadow"]["incomparable_reason"])
        self.assertEqual(current["shadow"]["candidate_omissions"], [])
        self.assertEqual(current["evidence"]["integrity"], "degraded")
        self.assertIn("校验和不一致", report.stdout)
        self.assertEqual(current["result"]["outcome"], "passed", "原始测试结论仍然保留")
        self.assertEqual(
            (run_dir / "record.json").read_bytes(), original_record, "报告重新校验证据，但不改写原始运行记录"
        )

    def test_missing_log_breaks_the_evidence(self):
        record = self.prepare("run", "--group", "unit")
        (self.repo.artifact_dir / "runs" / record["run_id"] / "unit.log").unlink()
        p = self.repo.run_verify("report", "--run", record["run_id"])
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("缺少日志", p.stdout)
        self.assertIn("不能作为通过证据", p.stdout)
        report = self.repo.run_verify("report", "--run", record["run_id"], "--json")
        self.assertEqual(report.returncode, 1, report.stdout + report.stderr)
        current = json.loads(report.stdout)
        self.assertFalse(current["result"]["usable_as_evidence"])
        self.assertEqual(current["evidence"]["integrity"], "degraded")
        self.assertIn("缺少日志", report.stdout)

    def test_report_without_any_record_is_not_a_success(self):
        p = self.repo.run_verify("report", "--latest")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("还没有可报告的验证记录", p.stderr)


class ReviewRegressionTests(VerifyEntryTestCase):
    """PR #62 独立审查：边界输入、证据读取与异常退出的命令行回归。"""

    def test_absolute_output_and_selector_paths_are_redacted_in_records(self):
        selector = self.repo.path / "tests" / "test_synth.py"
        for equals_style in (False, True):
            with self.subTest(equals_style=equals_style):
                artifacts = Path(self.temp.name) / ("out-%s" % equals_style)
                out_args = ["--out-dir=" + str(artifacts)] if equals_style else ["--out-dir", str(artifacts)]
                p = self.repo.run_verify("run", "unit-related", str(selector), *out_args)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                run_id = json.loads((artifacts / "latest.json").read_text(encoding="utf-8"))["run_id"]
                record = read_record(artifacts, run_id)
                serialized = json.dumps(record, ensure_ascii=False)
                self.assertNotIn(str(artifacts), serialized, "产物路径不能落入共享记录")
                self.assertNotIn(str(artifacts.resolve()), serialized)
                self.assertNotIn(str(self.repo.path), serialized, "选择器不能暴露本机仓库位置")
                self.assertNotIn(str(self.repo.path.resolve()), serialized)
                self.assertEqual(record["context"]["selectors"], ["tests/test_synth.py"])
                self.assertEqual(absolute_strings(record), [])
                sidecar = (artifacts / "runs" / run_id / "unit-related.cases.json").read_text(encoding="utf-8")
                self.assertNotIn(str(self.repo.path), sidecar, "用例明细也只记仓库相对选择器")
                self.assertNotIn(str(self.repo.path.resolve()), sidecar)

    def test_equal_size_large_fixture_change_invalidates_input_coverage(self):
        self.unit("""import pathlib
import unittest

class LargeFixtureTests(unittest.TestCase):
    def test_change(self):
        with pathlib.Path("fixtures/large.bin").open("r+b") as handle:
            handle.seek(8)
            handle.write(b"B")
""")
        self.repo.commit_all("合成大文件变更测试")
        fixture = self.repo.path / "fixtures" / "large.bin"
        fixture.parent.mkdir()
        fixture.write_bytes(b"A" * (4 * 1024 * 1024 + 1))
        size = fixture.stat().st_size
        p = self.repo.run_verify("run", "--quiet")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(fixture.stat().st_size, size, "复现保持文件长度不变")
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertTrue(record["input"]["changed_during_run"])
        self.assertFalse(record["input"]["covers_final_input"])
        self.assertFalse(record["result"]["usable_as_evidence"])
        self.assertNotEqual(record["input"]["fingerprint"], record["input"]["final_fingerprint"])

    @unittest.skipUnless(os.name == "posix" and os.geteuid() != 0, "文件读取权限回归需要非 root 的 POSIX 用户")
    def test_unreadable_input_cannot_produce_usable_evidence(self):
        fixture = self.repo.write("fixtures/unreadable.txt", "合成受限输入")
        fixture.chmod(0)
        self.addCleanup(fixture.chmod, 0o600)
        p = self.repo.run_verify("run", "--quiet")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertFalse(record["input"]["available"])
        self.assertTrue(record["input"]["reason"])
        self.assertIsNot(record["input"]["covers_final_input"], True)
        self.assertFalse(record["result"]["usable_as_evidence"])
        report = self.repo.run_verify("report", "--latest")
        self.assertEqual(report.returncode, 1, report.stdout + report.stderr)

    def test_multiple_failed_subtests_count_one_failed_main_case(self):
        self.unit("""import unittest

class SubTests(unittest.TestCase):
    def test_failures(self):
        for index in range(3):
            with self.subTest(index=index):
                self.fail("合成子测试失败")

    def test_pass(self):
        self.assertTrue(True)
""")
        self.repo.commit_all("合成多个失败子测试")
        p = self.repo.run_verify("run", "--quiet")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        counts = record["result"]["counts"]
        self.assertEqual((counts["cases"], counts["failed"], counts["passed"]), (3, 1, 2))
        self.assertEqual(counts["subtest_failures"], 3)
        self.assertEqual([case["status"] for case in record["groups"][0]["cases"]], ["passed", "failed", "passed"])

    def test_child_sigint_preserves_interruption_and_completed_cases(self):
        self.unit("""import os
import signal
import unittest

class InterruptTests(unittest.TestCase):
    def test_a_completed(self):
        self.assertTrue(True)

    def test_b_interrupt(self):
        signal.raise_signal(signal.SIGINT)

    def test_c_not_started(self):
        self.fail("中断后的用例不能执行")
""")
        self.repo.commit_all("合成子进程 SIGINT")
        p = self.repo.run_verify("run", "--quiet")
        self.assertEqual(p.returncode, 130, p.stdout + p.stderr)
        run_id = self.repo.latest_run_id()
        record = read_record(self.repo.artifact_dir, run_id)
        self.assertEqual(record["result"]["outcome"], "interrupted")
        self.assertEqual(record["result"]["exit_status"], 130)
        self.assertFalse(record["result"]["usable_as_evidence"])
        cases = {case["name"]: case for case in record["groups"][0]["cases"]}
        self.assertEqual(cases["test_a_completed"]["status"], "passed")
        self.assertNotEqual(cases.get("test_b_interrupt", {}).get("status"), "passed")
        self.assertNotIn("test_c_not_started", cases)
        children = json.loads((self.repo.artifact_dir / "runs" / run_id / "children.json").read_text(encoding="utf-8"))
        self.assertEqual(children[0]["exit_status"], 130)
        self.assertTrue(children[0]["reaped"])

    def test_registry_write_failure_reaps_owned_child_and_preserves_decoy(self):
        self.unit(UNIT_SLOW)
        self.repo.commit_all("合成登记失败时的慢测试")
        injection = Path(self.temp.name) / "injection"
        injection.mkdir()
        pid_file = Path(self.temp.name) / "owned-child.pid"
        (injection / "sitecustomize.py").write_text(
            """import errno
import json
import os
from pathlib import Path

original_replace = os.replace

def replace_with_registry_failure(source, target):
    if Path(target).name == "children.json":
        entries = json.loads(Path(source).read_text(encoding="utf-8"))
        Path(os.environ["SYNTH_CHILD_PID"]).write_text(str(entries[0]["pid"]), encoding="utf-8")
        raise OSError(errno.ENOSPC, "synthetic registry disk full")
    return original_replace(source, target)

os.replace = replace_with_registry_failure
""",
            encoding="utf-8",
        )
        decoy = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        child_pid = None
        try:
            p = self.repo.run_verify(
                "run", "--quiet", timeout=20, extra_env={"PYTHONPATH": str(injection), "SYNTH_CHILD_PID": str(pid_file)}
            )
            self.assertTrue(pid_file.is_file(), "故障发生在子进程已经启动并登记之后")
            child_pid = int(pid_file.read_text(encoding="utf-8"))
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
            self.assertIn("入口自身失败", p.stderr)
            self.assertNotIn("Traceback", p.stderr)
            self.assertFalse(pid_alive(child_pid), "写登记文件失败也必须回收已启动的子进程")
            self.assertIsNone(decoy.poll(), "未登记进程不受异常收尾影响")
            record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
            self.assertEqual(record["result"]["outcome"], "wrapper_error")
            self.assertFalse(record["result"]["usable_as_evidence"])
        finally:
            if child_pid is None and pid_file.is_file():
                child_pid = int(pid_file.read_text(encoding="utf-8"))
            if child_pid and pid_alive(child_pid):
                _kill_pid(child_pid)
            decoy.kill()
            decoy.wait(timeout=5)


class UnitOutcomeBoundaryTests(VerifyEntryTestCase):
    """主用例、子测试与 fixture 的结论分别计数，加载期间的信号仍属于中断。"""

    def run_body(self, body: str, expected_exit: int, *selection: str) -> dict:
        self.unit(body)
        self.repo.commit_all("合成单元结论边界")
        p = self.repo.run_verify("run", *selection, "--quiet")
        self.assertEqual(p.returncode, expected_exit, p.stdout + p.stderr)
        return read_record(self.repo.artifact_dir, self.repo.latest_run_id())

    def test_only_skipped_subtest_is_not_a_pass(self):
        # 契约模块也要整个跳过，套件才是「只有跳过」的形态
        self.repo.write("tests/test_i18n_catalog_contract.py", UNIT_SKIP)
        record = self.run_body(
            """import unittest

class SubTests(unittest.TestCase):
    def test_skipped(self):
        with self.subTest(name="合成跳过"):
            self.skipTest("没有执行子测试")
""",
            1,
        )
        self.assertEqual(record["result"]["outcome"], "skipped")
        self.assertFalse(record["result"]["usable_as_evidence"])
        counts = record["result"]["counts"]
        self.assertEqual((counts["cases"], counts["passed"], counts["skipped"]), (2, 0, 2))
        self.assertEqual(counts["subtest_skips"], 1)
        self.assertEqual(record["groups"][0]["cases"][-1]["status"], "skipped")

    def test_class_fixture_skip_does_not_skip_another_passed_case(self):
        record = self.run_body(
            """import unittest

class AUnavailableTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raise unittest.SkipTest("合成类 fixture 不适用")

    def test_not_started(self):
        self.fail("被跳过的类不能执行")

class BAvailableTests(unittest.TestCase):
    def test_pass(self):
        self.assertTrue(True)
""",
            0,
        )
        self.assertEqual(record["result"]["outcome"], "passed")
        self.assertTrue(record["result"]["usable_as_evidence"])
        counts = record["result"]["counts"]
        self.assertEqual((counts["cases"], counts["passed"], counts["skipped"]), (2, 2, 0))
        self.assertEqual(counts["fixture_skips"], 1)
        self.assertEqual(
            [case["name"] for case in record["groups"][0]["cases"]],
            ["test_shipped_catalogs_stay_consistent", "test_pass"],
        )

    def test_sigint_during_explicit_module_import_is_interrupted(self):
        record = self.run_body(
            """import signal

signal.raise_signal(signal.SIGINT)
""",
            130,
            "unit-related",
            "tests/test_synth.py",
        )
        self.assertEqual(record["result"]["outcome"], "interrupted")
        self.assertEqual(record["result"]["exit_status"], 130)
        self.assertFalse(record["result"]["usable_as_evidence"])
        self.assertEqual(record["result"]["counts"]["cases"], 0)
        self.assertEqual(record["groups"][0]["cases"], [])

    def test_class_fixture_error_is_separate_from_case_errors(self):
        record = self.run_body(
            """import unittest

class BrokenFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raise ValueError("合成类 fixture 错误")

    def test_not_started(self):
        self.fail("准备失败后不能执行")
""",
            1,
        )
        self.assertEqual(record["result"]["outcome"], "error")
        self.assertFalse(record["result"]["usable_as_evidence"])
        counts = record["result"]["counts"]
        self.assertEqual((counts["cases"], counts["passed"], counts["errors"]), (1, 1, 0))
        self.assertEqual(counts["fixture_errors"], 1)
        self.assertEqual(
            [case["name"] for case in record["groups"][0]["cases"]], ["test_shipped_catalogs_stay_consistent"]
        )

    def test_passed_and_skipped_subtests_preserve_passed_main_case(self):
        record = self.run_body(
            """import unittest

class SubTests(unittest.TestCase):
    def test_mixed(self):
        with self.subTest(name="通过"):
            self.assertTrue(True)
        with self.subTest(name="跳过"):
            self.skipTest("合成子测试不适用")
""",
            0,
        )
        self.assertEqual(record["result"]["outcome"], "passed")
        self.assertTrue(record["result"]["usable_as_evidence"])
        counts = record["result"]["counts"]
        self.assertEqual((counts["cases"], counts["passed"], counts["skipped"]), (2, 2, 0))
        self.assertEqual(counts["subtest_skips"], 1)
        self.assertEqual(record["groups"][0]["cases"][-1]["status"], "passed")

    def test_unexpected_success_is_not_counted_as_passed(self):
        record = self.run_body(
            """import unittest

class ExpectedFailureTests(unittest.TestCase):
    @unittest.expectedFailure
    def test_unexpected_success(self):
        self.assertTrue(True)
""",
            1,
        )
        self.assertEqual(record["result"]["outcome"], "failed")
        self.assertFalse(record["result"]["usable_as_evidence"])
        counts = record["result"]["counts"]
        self.assertEqual((counts["cases"], counts["passed"], counts["unexpected_successes"]), (2, 1, 1))
        self.assertEqual(record["groups"][0]["cases"][-1]["status"], "unexpected_success")


# ── 阶段选测与影子对照（issue #55） ─────────────────────────────────────────
#
# 全部用合成仓库验证外部行为：plan 的建议 / 回退解释，run 的影子记录与遗漏归因。
# 合成映射经 AE_SELECTION_MAP 注入（结构与真实仓库内置映射相同）；测试不镜像
# 内置映射表逐字断言，只验证计划、执行与报告的外部行为。

E2E_SCENARIOS_STUB = '''"""合成浏览器场景注册表：与真实 tests/e2e_scenarios.py 同构的最小清单。"""
import dataclasses


@dataclasses.dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    fixture: str
    isolation: str
    full_required: bool = True
    aliases: tuple = ()


SCENARIOS = [
    Scenario(id="skill-search", title="合成场景一", fixture="合成材料", isolation="独立上下文"),
    Scenario(id="server-mode", title="合成场景二", fixture="合成材料", isolation="独立上下文"),
]
SCENARIO_IDS = tuple(scenario.id for scenario in SCENARIOS)
'''

# 合成映射：结构与内置映射一致；version 取 7 以区分内置版本，验证版本随来源透传
SELECTION_MAP_OK = {
    "schema": "ae-verify-selection/1",
    "version": 7,
    "doc_allowlist": [
        {"prefix": "README.md", "category": "仓库说明"},
        {"prefix": "docs/assets/", "category": "头图与截图"},
    ],
    "rules": [
        {
            "id": "r-cli",
            "prefixes": ["tools/synth-cli.py"],
            "selectors": ["tests/test_synth.py"],
            "why": "合成 CLI 影响 test_synth",
        },
        {
            "id": "r-serve",
            "prefixes": ["skill/annotation-everything/scripts/serve.py"],
            "selectors": ["tests/test_synth.py"],
            "serve_check": True,
            "scenarios": ["skill-search"],
            "why": "合成服务影响服务安全自检与场景",
        },
        {
            "id": "r-page",
            "prefixes": ["templates/"],
            "selectors": ["tests/test_synth.py"],
            "scenarios": ["skill-search"],
            "why": "合成页面模板影响场景",
        },
        {
            "id": "r-dict",
            "prefixes": ["locales/"],
            "selectors": ["tests/test_i18n_catalog_contract.py", "tests/test_synth.py"],
            "why": "合成词典与全局契约",
        },
        {
            "id": "r-docs",
            "prefixes": ["docs/"],
            "selectors": [],
            "fallback": "guarded_doc",
            "why": "docs 不在允许列表，保守回退",
        },
        {
            "id": "r-skill",
            "prefixes": ["SKILL.md"],
            "selectors": [],
            "fallback": "shared_resource",
            "why": "技能指引不放行",
        },
        {
            "id": "r-exec",
            "prefixes": ["verify.py"],
            "selectors": [],
            "fallback": "strategy_change",
            "why": "验证入口自身变化",
        },
        {
            "id": "r-fixture",
            "prefixes": ["fixtures/"],
            "selectors": [],
            "fallback": "shared_resource",
            "why": "fixture 不能按扩展名放行",
        },
    ],
}

# 运行期间改写已跟踪文件的慢测试：让结束快照与开始快照不同（AC8 的输入变化）
CHURN_BODY = """import pathlib
import time
import unittest


class ChurnShadowTests(unittest.TestCase):
    def test_touches_source_while_running(self):
        path = pathlib.Path(__file__).resolve().parents[1] / "README.md"
        path.write_text(path.read_text(encoding="utf-8") + "运行期改动\\n", encoding="utf-8")
        time.sleep(1.0)
        self.assertTrue(True)
"""


class SelectionPlanTests(VerifyEntryTestCase):
    """阶段选测计划：plan --phase 的建议、回退与可解释性。"""

    def setUp(self):
        super().setUp()
        self.repo.write("tests/e2e_scenarios.py", E2E_SCENARIOS_STUB)
        self.map_path = self.repo.write(
            "selection-map.json", json.dumps(SELECTION_MAP_OK, ensure_ascii=False, indent=2)
        )
        self.sel_env = {"AE_SELECTION_MAP": str(self.map_path)}
        # 映射与场景 stub 属于测试基建：提交进基线，避免被当成未分类改动
        self.repo.commit_all("选测测试基建")

    def selection(self, *args: str, env: dict | None = None) -> dict:
        merged = dict(self.sel_env)
        if env:
            merged.update(env)
        p = self.repo.run_verify("plan", "--json", *args, extra_env=merged)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return json.loads(p.stdout)["selection"]

    def write_map(self, payload: dict) -> None:
        self.map_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def test_development_plan_matches_rules_and_is_deterministic(self):
        self.repo.write("tools/synth-cli.py", "#!/usr/bin/env python3\nprint('cli')\n")
        self.repo.commit_all("合成 CLI")
        self.repo.write("tools/synth-cli.py", "#!/usr/bin/env python3\nprint('cli v2')\n")
        first = self.selection("--phase", "development")
        self.assertEqual(first["schema"], "ae-verify-selection/1")
        self.assertEqual(first["strategy_version"], 7, "策略版本随映射来源透传")
        self.assertEqual(first["strategy_source"], "override")
        self.assertIsNone(first["fallback"], "命中规则时不需要回退")
        matched = {item["id"]: item for item in first["matched_rules"]}
        self.assertIn("r-cli", matched, "改动命中声明的规则")
        self.assertIn("tools/synth-cli.py", matched["r-cli"]["paths"])
        self.assertTrue(matched["r-cli"]["why"], "每条命中规则可解释")
        suggested = first["suggested"]
        self.assertEqual(suggested["groups"], ["unit-related"])
        self.assertIn("tests/test_synth.py", suggested["selectors"])
        self.assertTrue(suggested["runs_tests"])
        second = self.selection("--phase", "development")
        self.assertEqual(first, second, "同一输入、阶段和策略版本得到相同计划")

    def test_unknown_path_falls_back_to_full_check(self):
        self.repo.write("mystery.xyz", "未知类别\n")
        plan = self.selection("--phase", "development")
        self.assertIsNotNone(plan["fallback"], "未分类路径保守回退")
        self.assertEqual(plan["fallback"]["kind"], "unknown_path")
        self.assertIn("mystery.xyz", plan["fallback"]["reason"], "回退原因点名未知路径")
        self.assertIn("mystery.xyz", plan["unknown_paths"])
        self.assertEqual(plan["suggested"]["groups"], ["unit"], "回退建议完整检查，不是空集合")
        self.assertTrue(plan["suggested"]["notes"])

    def test_bad_baseline_falls_back(self):
        self.repo.write("tools/synth-cli.py", "v1\n")
        self.repo.commit_all("合成 CLI")
        plan = self.selection("--phase", "development", "--baseline", "deadbeefdeadbeef")
        self.assertIsNone(plan["baseline"]["commit"], "解析不了的基线明示为空")
        self.assertEqual(plan["fallback"]["kind"], "bad_baseline")

    def test_unparsable_map_falls_back(self):
        self.repo.write("selection-map.json", "{ 不是 JSON")
        plan = self.selection("--phase", "development")
        self.assertEqual(plan["fallback"]["kind"], "broken_rules")
        self.assertTrue(plan["fallback"]["reason"])

    def test_unknown_scenario_id_falls_back(self):
        import copy

        payload = copy.deepcopy(SELECTION_MAP_OK)
        for rule in payload["rules"]:
            if rule["id"] == "r-serve":
                rule["scenarios"] = ["no-such-scene"]
        self.write_map(payload)
        self.repo.write("skill/annotation-everything/scripts/serve.py", SERVE_STUB)
        plan = self.selection("--phase", "development")
        self.assertEqual(
            plan["fallback"]["kind"], "incomplete_manifest", "规则引用不存在的场景：映射与场景注册表失配，保守回退"
        )
        self.assertIn("no-such-scene", plan["fallback"]["reason"])

    def test_manifest_gaps_fall_back(self):
        import copy

        # 选择器指向不存在的测试文件：测试清单不完整
        payload = copy.deepcopy(SELECTION_MAP_OK)
        for rule in payload["rules"]:
            if rule["id"] == "r-cli":
                rule["selectors"] = ["tests/test_missing.py"]
        self.write_map(payload)
        self.repo.write("tools/synth-cli.py", "v1\n")
        plan = self.selection("--phase", "development")
        self.assertEqual(plan["fallback"]["kind"], "incomplete_manifest")
        # 场景注册表缺失但规则引用场景
        self.write_map(SELECTION_MAP_OK)
        (self.repo.path / "tests" / "e2e_scenarios.py").unlink()
        plan2 = self.selection("--phase", "development")
        self.assertEqual(plan2["fallback"]["kind"], "incomplete_manifest")

    def test_doc_allowlist_is_narrow(self):
        self.repo.write("README.md", "# 合成仓库\n改动\n")
        plan = self.selection("--phase", "development")
        self.assertIsNone(plan["fallback"], "允许列表内的文档不需要产品测试")
        exempt = {item["path"]: item for item in plan["doc_exempt"]}
        self.assertIn("README.md", exempt)
        self.assertTrue(exempt["README.md"]["category"])
        self.assertEqual(plan["suggested"]["groups"], [])
        self.assertIn("unit", plan["suggested"]["not_applicable"], "确认不适用的组显式标注")

    def test_skill_guidance_and_guarded_docs_fall_back(self):
        self.repo.write("SKILL.md", "技能指引\n")
        plan = self.selection("--phase", "development")
        self.assertEqual(plan["fallback"]["kind"], "shared_resource", "技能指引不能按扩展名放行")
        self.repo.commit_all("技能指引")
        self.repo.write("docs/verify/onboarding.md", "接入说明\n")
        plan2 = self.selection("--phase", "development")
        self.assertEqual(plan2["fallback"]["kind"], "guarded_doc")

    def test_rename_cannot_disguise_into_allowlist(self):
        self.repo.git("mv", "README.md", "NOTICE.md")
        plan = self.selection("--phase", "development")
        self.assertIsNotNone(plan["fallback"], "改名换姓进不了允许列表")
        self.assertEqual(plan["fallback"]["kind"], "unknown_path")
        self.assertIn("NOTICE.md", plan["fallback"]["reason"])
        self.assertEqual(plan["changes"]["renamed"], [{"from": "README.md", "to": "NOTICE.md"}], "重命名两端都被识别")

    def test_added_and_deleted_tests_trigger_manifest_check(self):
        # 新增测试用不同内容：与被删文件内容相同时 git 的 rename 检测会把它配成重命名
        self.repo.write(
            "tests/test_new_area.py",
            UNIT_PASS.replace("AlphaTests", "NewAreaTests").replace("test_alpha_ok", "test_new_area_ok"),
        )
        plan = self.selection("--phase", "development")
        self.assertEqual(
            plan["fallback"]["kind"],
            "incomplete_manifest",
            "新增测试即触发清单覆盖检查并保守回退，与是否列入 selectors 无关",
        )
        self.assertIn("tests/test_new_area.py", plan["manifest_check"]["new_tests"])
        self.repo.git("add", "-A")
        plan2 = self.selection("--phase", "development")
        self.assertIn(
            "tests/test_new_area.py", plan2["manifest_check"]["new_tests"], "新增测试提交前后都触发清单覆盖检查"
        )
        # 先把新增测试提交进基线，再删除另一个测试文件：差异里只有删除，
        # 不会被 git 的 rename 检测把新增与删除配对成重命名
        self.repo.commit_all("新增区域测试")
        self.repo.git("rm", "-q", "tests/test_synth.py")
        plan3 = self.selection("--phase", "development")
        self.assertEqual(plan3["fallback"]["kind"], "incomplete_manifest")
        self.assertIn("tests/test_synth.py", plan3["manifest_check"]["deleted_tests"])

    def test_new_test_listed_in_override_selectors_still_falls_back_for_manifest(self):
        import unittest.mock as mock

        new_test = "tests/test_new_mapped_area.py"
        self.repo.write(
            new_test,
            UNIT_PASS.replace("AlphaTests", "NewMappedAreaTests").replace("test_alpha_ok", "test_new_mapped_area_ok"),
        )
        payload = {
            "schema": "ae-verify-selection/1",
            "version": 7,
            "doc_allowlist": [{"prefix": "README.md", "category": "仓库说明"}],
            "rules": [
                {
                    "id": "r-new-area",
                    "prefixes": ["tools/new_area/"],
                    "selectors": [new_test],
                    "why": "合成覆盖映射把新增测试列入选择器",
                }
            ],
        }
        # 该词用转义写出，避免测试源码本身被字面 grep 命中
        forbidden_wording = "\u672a\u7eb3\u5165"
        previous_env = os.environ.get("AE_SELECTION_MAP")
        with tempfile.TemporaryDirectory(prefix="ae-override-map-") as map_dir:
            map_path = Path(map_dir) / "override.json"
            map_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            with mock.patch.dict(os.environ, {"AE_SELECTION_MAP": str(map_path)}):
                result = self.repo.run_verify("plan", "--phase", "development", "--json")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                selection = json.loads(result.stdout)["selection"]
                self.assertEqual(selection["strategy_source"], "override")
                self.assertEqual(selection["fallback"]["kind"], "incomplete_manifest")
                reason = selection["fallback"]["reason"]
                self.assertIn("新增", reason)
                self.assertIn("测试清单", reason)
                self.assertNotIn(forbidden_wording, reason)
                self.assertIn(new_test, selection["manifest_check"]["new_tests"])

                payload["rules"][0]["selectors"] = ["tests/test_synth.py"]
                map_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                control = self.repo.run_verify("plan", "--phase", "development", "--json")
                self.assertEqual(control.returncode, 0, control.stdout + control.stderr)
                control_selection = json.loads(control.stdout)["selection"]
                self.assertEqual(control_selection["strategy_source"], "override")
                self.assertEqual(control_selection["fallback"]["kind"], "incomplete_manifest")
                control_reason = control_selection["fallback"]["reason"]
                self.assertIn("新增", control_reason)
                self.assertIn("测试清单", control_reason)
                self.assertNotIn(forbidden_wording, control_reason)
                self.assertIn(new_test, control_selection["manifest_check"]["new_tests"])
        self.assertEqual(os.environ.get("AE_SELECTION_MAP"), previous_env)

    def test_modified_test_suggests_itself(self):
        self.repo.write("tests/test_synth.py", UNIT_PASS + "\n# 改动\n")
        plan = self.selection("--phase", "development")
        self.assertIsNone(plan["fallback"], "修改已有测试是可解释的常见情形")
        self.assertIn("tests/test_synth.py", plan["suggested"]["selectors"], "测试自身变化建议运行自身")

    def test_fallback_suggestion_keeps_matched_serve_check_and_scenarios(self):
        # R2 回归：回退建议取并集——命中规则的 serve-check 与场景计划不能被丢弃
        self.repo.write("skill/annotation-everything/scripts/serve.py", SERVE_STUB + "\n# 合成变更\n")
        self.repo.write("scratch.xyz", "?\n")
        plan = self.selection("--phase", "development")
        self.assertIsNotNone(plan["fallback"], "未分类路径触发回退")
        self.assertEqual(plan["fallback"]["kind"], "unknown_path")
        matched = {item["id"] for item in plan["matched_rules"]}
        self.assertIn("r-serve", matched, "回退时命中规则仍保留在计划里")
        suggested = plan["suggested"]
        self.assertEqual(suggested["groups"], ["unit", "serve-check"], "回退建议保留命中规则的 serve-check")
        self.assertTrue(suggested["serve_check"])
        self.assertIn("skill-search", suggested["scenarios"], "回退建议保留命中规则的场景计划")

    def test_issue_phase_does_not_auto_start_tests(self):
        self.repo.write("tools/synth-cli.py", "v1\n")
        plan = self.selection("--phase", "issue")
        self.assertFalse(plan["suggested"]["runs_tests"], "需求阶段不自动启动测试")
        self.assertEqual(plan["suggested"]["groups"], [])
        notes = "\n".join(plan["suggested"]["notes"])
        self.assertIn("unit-related", notes, "缺陷复现的显式请求入口写进说明")

    def test_pr_phase_requires_full_acceptance(self):
        self.repo.write("tools/synth-cli.py", "v1\n")
        plan = self.selection("--phase", "pr")
        self.assertIn("all", plan["suggested"]["groups"], "PR 收敛完成完整验收")
        notes = "\n".join(plan["suggested"]["notes"])
        self.assertIn("Python 3.12", notes)
        self.assertNotIn("3.9", notes)

    def test_ci_phase_matches_matrix(self):
        self.repo.write("tools/synth-cli.py", "v1\n")
        plan = self.selection("--phase", "ci")
        self.assertEqual(
            plan["suggested"]["groups"], ["unit", "serve-check"], "CI 阶段与现有矩阵一致：完整单元 + 服务安全自检"
        )

    def test_dict_rule_keeps_global_contract(self):
        self.repo.write("locales/zh-CN.json", '{"a": "甲", "b": "乙"}\n')
        plan = self.selection("--phase", "development")
        matched = {item["id"] for item in plan["matched_rules"]}
        self.assertIn("r-dict", matched)
        self.assertIn(
            "tests/test_i18n_catalog_contract.py",
            plan["suggested"]["selectors_effective"],
            "词典功能局部组包含全局契约",
        )

    def test_uncommitted_changes_are_collected(self):
        self.repo.write("tools/synth-cli.py", "v1\n")
        self.repo.git("add", "tools/synth-cli.py")
        self.repo.write("tools/synth-cli.py", "v2\n")
        self.repo.write("notes-draft.md", "草稿\n")
        plan = self.selection("--phase", "development")
        self.assertIn("tools/synth-cli.py", plan["changes"]["staged"])
        self.assertIn("tools/synth-cli.py", plan["changes"]["unstaged"])
        self.assertIn("notes-draft.md", plan["changes"]["untracked"])
        self.assertIn("notes-draft.md", plan["unknown_paths"], "未分类的未提交文件保守回退")

    def test_baseline_change_changes_the_plan(self):
        self.repo.write("tools/synth-cli.py", "v1\n")
        self.repo.commit_all("CLI v1")
        first = self.repo.git("rev-parse", "HEAD").stdout.strip()
        self.repo.write("README.md", "# 改\n")
        self.repo.commit_all("文档改动")
        with_baseline = self.selection("--phase", "development", "--baseline", first)
        self.assertIsNone(with_baseline["fallback"], "基线之后只有允许列表内的文档")
        self.assertEqual(with_baseline["suggested"]["groups"], [])
        head_plan = self.selection("--phase", "development")
        self.assertIsNotNone(head_plan["fallback"], "默认基线（HEAD）下没有差异")
        self.assertEqual(head_plan["fallback"]["kind"], "no_changes", "空差异不解释成不用测，保守按完整检查")
        self.assertEqual(with_baseline["baseline"]["source"], "explicit")


class SelectionShadowTests(VerifyEntryTestCase):
    """影子对照：run 默认记录建议范围并对照实际完整检查，不改变既有门禁。"""

    def setUp(self):
        super().setUp()
        self.repo.write("tests/e2e_scenarios.py", E2E_SCENARIOS_STUB)
        self.map_path = self.repo.write(
            "selection-map.json", json.dumps(SELECTION_MAP_OK, ensure_ascii=False, indent=2)
        )
        self.sel_env = {"AE_SELECTION_MAP": str(self.map_path)}
        # 映射与场景 stub 属于测试基建：提交进基线，避免被当成未分类改动
        self.repo.commit_all("选测测试基建")

    def run_shadow(self, *args: str, env: dict | None = None, timeout: float = 120) -> tuple:
        merged = dict(self.sel_env)
        if env:
            merged.update(env)
        p = self.repo.run_verify("run", *args, extra_env=merged, timeout=timeout)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        return p, record

    def test_full_group_suggestions_cover_failures_without_false_omissions(self):
        self.repo.write("tests/test_synth.py", UNIT_PASS.replace("1 + 1, 2", "1 + 1, 3"))
        self.repo.write("tests/e2e_browser.py", BROWSER_SCENARIO_STUB, executable=True)
        self.repo.commit_all("合成失败与场景记录")
        self.repo.write("tools/synth-cli.py", "v1\n")
        for phase, groups, expected_groups in (
            ("pr", ["--group", "all"], {"unit", "serve-check", "browser"}),
            ("ci", ["--group", "unit", "--group", "serve-check"], {"unit", "serve-check"}),
        ):
            with self.subTest(phase=phase):
                p, record = self.run_shadow(
                    *groups, "--phase", phase, env={"SYNTH_SERVE_FAILED": "1", "SYNTH_SCENARIO_STATUS": "failed"}
                )
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertIsNone(record["context"]["selection"]["fallback"])
                shadow = record["shadow"]
                self.assertTrue(shadow["comparable"])
                self.assertEqual({item["group"] for item in shadow["failures"]}, expected_groups)
                self.assertEqual(shadow["candidate_omissions"], [], "完整组已覆盖失败，不能根据空 selectors 误报遗漏")

    def test_wildcard_only_expands_for_a_matching_rule(self):
        import copy

        payload = copy.deepcopy(SELECTION_MAP_OK)
        next(rule for rule in payload["rules"] if rule["id"] == "r-page")["scenarios"] = ["*"]
        self.map_path.write_text(json.dumps(payload), encoding="utf-8")
        self.repo.write("tests/e2e_browser.py", BROWSER_SCENARIO_STUB, executable=True)
        self.repo.commit_all("合成全场景映射")
        self.repo.write("tools/synth-cli.py", "v1\n")
        plan = self.repo.run_verify("plan", "--phase", "development", "--json", extra_env=self.sel_env)
        self.assertEqual(plan.returncode, 0, plan.stdout + plan.stderr)
        self.assertEqual(
            json.loads(plan.stdout)["selection"]["suggested"]["scenarios"],
            [],
            "未命中的全场景规则不能把 CLI 建议扩大到浏览器",
        )
        self.repo.write("templates/page.html", "合成模板\n")
        p, record = self.run_shadow("--group", "all", "--phase", "development", env={"SYNTH_SCENARIO_STATUS": "failed"})
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(record["shadow"]["browser_planned_scenarios"], ["server-mode", "skill-search"])
        self.assertEqual(record["shadow"]["candidate_omissions"], [], "全场景覆盖必须识别实际失败场景")
        self.repo.write("unknown.txt", "触发回退\n")
        fallback_plan = self.repo.run_verify("plan", "--phase", "development", "--json", extra_env=self.sel_env)
        self.assertEqual(
            json.loads(fallback_plan.stdout)["selection"]["suggested"]["scenarios"],
            ["server-mode", "skill-search"],
            "回退也保留展开后的场景",
        )

    def test_non_utf8_override_falls_back_and_still_executes_gate(self):
        self.map_path.write_bytes(b"\xff\xfe")
        p, record = self.run_shadow("--phase", "development")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(record["context"]["selection"]["fallback"]["kind"], "broken_rules")
        self.assertGreater(record["result"]["counts"]["cases"], 0, "损坏映射不能阻止实际门禁")

    def test_missing_full_unit_group_is_not_comparable(self):
        self.repo.write("tools/synth-cli.py", "v1\n")
        for group in ("serve-check", "browser"):
            with self.subTest(group=group):
                p, record = self.run_shadow("--group", group, "--phase", "development")
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertFalse(record["shadow"]["comparable"])
                self.assertIn("完整单元", record["shadow"]["incomparable_reason"])

    def test_fallback_keeps_observed_failures(self):
        self.repo.write("tests/test_synth.py", UNIT_PASS.replace("1 + 1, 2", "1 + 1, 3"))
        self.repo.commit_all("合成失败")
        p, record = self.run_shadow("--phase", "development")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIsNotNone(record["context"]["selection"]["fallback"])
        self.assertTrue(record["shadow"]["failures"], "回退只禁止遗漏判断，不丢实际失败")
        self.assertEqual(record["shadow"]["candidate_omissions"], [])

    def test_incomparable_input_keeps_observed_failures(self):
        self.repo.write("tests/test_synth.py", CHURN_BODY.replace("self.assertTrue(True)", "self.fail('合成失败')"))
        self.repo.commit_all("合成输入变化与失败")
        p, record = self.run_shadow("--phase", "development")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertFalse(record["shadow"]["comparable"])
        self.assertTrue(record["shadow"]["failures"], "不可比较不丢实际失败")
        self.assertEqual(record["shadow"]["candidate_omissions"], [])

    def test_run_records_selection_and_shadow_without_changing_gate(self):
        self.repo.write("tools/synth-cli.py", "v1\n")
        p, record = self.run_shadow("--phase", "development", "--reason", "影子样本")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(record["result"]["outcome"], "passed", "影子模式不改变既有完整门禁的结论")
        selection = record["context"]["selection"]
        self.assertEqual(selection["schema"], "ae-verify-selection/1")
        self.assertEqual(selection["strategy_version"], 7)
        self.assertEqual(selection["suggested"]["groups"], ["unit-related"])
        shadow = record["shadow"]
        self.assertEqual(shadow["schema"], "ae-verify-shadow/1")
        self.assertTrue(shadow["comparable"])
        self.assertIsNone(shadow["incomparable_reason"])
        self.assertEqual(shadow["run_outcome"], "passed", "可比较样本同时给出整次运行结论")
        self.assertTrue(shadow["usable_as_evidence"], "可比较样本同时给出证据可用性")
        self.assertEqual(shadow["suggested_groups"], ["unit-related"])
        self.assertEqual(shadow["executed_groups"], ["unit"])
        self.assertTrue(shadow["coverage"]["unit"])
        self.assertFalse(shadow["coverage"]["serve-check"], "未执行的组在覆盖标注里明示")
        self.assertFalse(shadow["coverage"]["browser"])
        self.assertEqual(shadow["candidate_omissions"], [], "完整门禁全绿时没有候选遗漏")
        shadow_file = self.repo.artifact_dir / "runs" / record["run_id"] / "shadow.json"
        self.assertTrue(shadow_file.is_file(), "影子对照单独落盘供 G / H 读取")
        self.assertEqual(json.loads(shadow_file.read_text(encoding="utf-8"))["schema"], "ae-verify-shadow/1")

    def test_planted_miss_is_recorded_and_failure_kept(self):
        import copy

        payload = copy.deepcopy(SELECTION_MAP_OK)
        for rule in payload["rules"]:
            if rule["id"] == "r-serve":
                rule["selectors"] = ["tests/test_synth.py"]
                rule["serve_check"] = False
                rule["scenarios"] = []
        self.map_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        # 窄映射提交进基线；服务变更留在工作树未提交（合成仓库在 main 上，
        # 默认基线退化为 HEAD，提交过的变更相对基线不可见）
        self.repo.commit_all("窄映射")
        self.repo.write("skill/annotation-everything/scripts/serve.py", SERVE_STUB + "\n# 合成变更\n")
        p, record = self.run_shadow(
            "--group", "unit", "--group", "serve-check", "--phase", "development", env={"SYNTH_SERVE_FAILED": "1"}
        )
        self.assertEqual(p.returncode, 1, "完整门禁的失败必须保留，不能被影子层吞掉")
        self.assertEqual(record["result"]["outcome"], "failed")
        serve_group = {group["name"]: group for group in record["groups"]}["serve-check"]
        self.assertEqual(serve_group["outcome"], "failed")
        shadow = record["shadow"]
        omissions = shadow["candidate_omissions"]
        self.assertTrue(omissions, "人工植入的漏选被对照识别")
        targets = {item["group"] for item in omissions}
        self.assertIn("serve-check", targets)
        self.assertTrue(all(item.get("attribution") for item in omissions), "每条候选遗漏带归因")
        self.assertTrue(shadow["rule_candidates"], "遗漏产生修正规则的候选")
        self.assertTrue(shadow["failures"], "实际失败清单保留在影子记录里")

    def test_input_change_marks_shadow_incomparable(self):
        self.repo.write("tests/test_synth.py", CHURN_BODY)
        self.repo.commit_all("慢测试")
        p, record = self.run_shadow("--group", "unit", "--phase", "development")
        self.assertEqual(record["input"]["covers_final_input"], False)
        shadow = record["shadow"]
        self.assertFalse(shadow["comparable"], "输入不匹配的运行不能计为选择遗漏")
        self.assertIn("输入", shadow["incomparable_reason"])
        self.assertEqual(shadow["candidate_omissions"], [], "不可比较时不产出遗漏判断")

    def test_timeout_run_is_not_compared(self):
        # R1 回归：超时的运行没有完整通过的执行可对照，影子不能判「可比较」
        self.repo.write("tools/synth-cli.py", "v1\n")
        p, record = self.run_shadow("--phase", "development", "--timeout", "0.001")
        self.assertEqual(p.returncode, 124, p.stdout + p.stderr)
        self.assertEqual(record["result"]["outcome"], "timeout")
        self.assertFalse(record["result"]["usable_as_evidence"])
        shadow = record["shadow"]
        self.assertEqual(shadow["schema"], "ae-verify-shadow/1")
        self.assertFalse(shadow["comparable"], "超时的运行不能计为选择遗漏的对照")
        self.assertIn("超时", shadow["incomparable_reason"])
        self.assertEqual(shadow["candidate_omissions"], [], "不可比较时不产出遗漏判断")
        self.assertEqual(shadow["rule_candidates"], [])
        self.assertEqual(shadow["run_outcome"], "timeout", "shadow 顶层带整次运行结论")
        self.assertFalse(shadow["usable_as_evidence"], "shadow 顶层带证据可用性")

    def test_partial_run_is_not_compared_as_full_check(self):
        self.repo.write("tools/synth-cli.py", "v1\n")
        p, record = self.run_shadow("unit-related", "tests/test_synth.py", "--phase", "development")
        shadow = record["shadow"]
        self.assertFalse(shadow["comparable"], "局部执行不是完整检查，不产出遗漏判断")
        self.assertIn("完整", shadow["incomparable_reason"])
        self.assertEqual(shadow["candidate_omissions"], [])

    def test_report_shows_suggestion_and_actual_side_by_side(self):
        self.repo.write("tools/synth-cli.py", "v1\n")
        self.run_shadow("--phase", "development")
        p = self.repo.run_verify("report", "--latest")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("影子", p.stdout, "报告并列呈现影子对照")
        self.assertIn("unit-related", p.stdout, "建议范围出现在报告里")

    def test_browser_scenarios_stay_at_plan_level_when_not_executed(self):
        self.repo.write("skill/annotation-everything/scripts/serve.py", SERVE_STUB + "\n# 合成变更\n")
        p, record = self.run_shadow("--group", "unit", "--phase", "development")
        shadow = record["shadow"]
        self.assertFalse(shadow["coverage"]["browser"], "浏览器未执行")
        self.assertIn("skill-search", shadow["browser_planned_scenarios"], "浏览器场景只在计划层对照")


class SelectionSampleReplayTests(unittest.TestCase):
    """docs/verify/shadow-samples.json 的合成样本可复现（R3）：重放变更形态，
    记录字段必须与样本一致；S3 / S13 / S14 由 SelectionShadowTests 的既有用例覆盖。"""

    SAMPLES_PATH = ROOT / "docs" / "verify" / "shadow-samples.json"
    REPLAY_IDS = ("S1", "S2", "S4", "S5", "S6", "S7", "S8", "S9", "S10", "S11", "S12")

    def setUp(self):
        self.counter = 0

    def make_repo(self) -> SynthRepo:
        self.counter += 1
        temp = tempfile.TemporaryDirectory(prefix="verify-sample-replay-")
        self.addCleanup(temp.cleanup)
        lock = tempfile.TemporaryDirectory(prefix="verify-sample-replay-lock-")
        self.addCleanup(lock.cleanup)
        repo = SynthRepo(Path(temp.name) / ("repo-%d" % self.counter))
        repo.test_lock_dir = Path(lock.name)
        # 与 SelectionShadowTests 相同的测试基建：场景 stub + 覆盖映射提交进基线
        repo.write("tests/e2e_scenarios.py", E2E_SCENARIOS_STUB)
        map_path = repo.write("selection-map.json", json.dumps(SELECTION_MAP_OK, ensure_ascii=False, indent=2))
        repo.commit_all("选测测试基建")
        self.sel_env = {"AE_SELECTION_MAP": str(map_path)}
        return repo

    def prepare(self, repo: SynthRepo, sample_id: str) -> None:
        """样本形态的变更（与 shadow-samples.json 的 change 描述一致）。"""
        if sample_id == "S1":
            repo.write("README.md", "# 合成仓库\n\n影子样本说明\n")
        elif sample_id == "S2":
            repo.write("SKILL.md", "# 技能指引\n")
        elif sample_id == "S4":
            repo.write("templates/viewer.html", "<!-- 合成页面 v1 -->\n")
            repo.commit_all("合成页面")
            repo.write("templates/viewer.html", "<!-- 合成页面 v2 -->\n")
        elif sample_id == "S5":
            repo.write("skill/annotation-everything/scripts/serve.py", SERVE_STUB + "\n# 合成变更\n")
        elif sample_id == "S6":
            repo.write("locales/zh-CN.json", '{"a": "甲", "b": "乙"}\n')
        elif sample_id == "S7":
            repo.write("fixtures/sample/new.json", "{}\n")
        elif sample_id == "S8":
            repo.write("scratch.xyz", "?\n")
        elif sample_id == "S9":
            repo.write(
                "tests/test_new_area.py",
                UNIT_PASS.replace("AlphaTests", "NewAreaTests").replace("test_alpha_ok", "test_new_area_ok"),
            )
        elif sample_id == "S10":
            repo.git("rm", "-q", "tests/test_synth.py")
        elif sample_id == "S11":
            repo.write("tools/synth-cli.py", "#!/usr/bin/env python3\nprint('cli')\n")
            repo.commit_all("合成 CLI")
            repo.git("mv", "tools/synth-cli.py", "tools/renamed-cli.py")
            repo.write("tools/renamed-cli.py", "#!/usr/bin/env python3\nprint('cli v2')\n")
        elif sample_id == "S12":
            entry = repo.path / "verify.py"
            entry.write_text(entry.read_text(encoding="utf-8") + "\n# 合成变更\n", encoding="utf-8")
        else:
            raise AssertionError("未登记的重放形态：%s" % sample_id)

    def assert_replays_to_sample(self, repo: SynthRepo, sample: dict) -> None:
        where = sample["id"]
        p = repo.run_verify(
            "run", "--group", "unit", "--group", "serve-check", "--phase", "development", extra_env=dict(self.sel_env)
        )
        self.assertEqual(p.returncode, sample["exit_status"], where + " 退出码与样本不一致：" + p.stdout + p.stderr)
        record = read_record(repo.artifact_dir, repo.latest_run_id())
        selection = record["context"]["selection"]
        shadow = record["shadow"]
        self.assertEqual(record["result"]["outcome"], sample["outcome"], where)
        fallback = selection.get("fallback")
        self.assertEqual(fallback["kind"] if fallback else None, sample["fallback"], where)
        if fallback is not None:
            self.assertTrue(fallback["reason"], where + " 回退必须带原因")
            self.assertEqual(fallback["reason"], sample.get("fallback_reason"), where + " 回退原因与样本记录一致")
        self.assertEqual(sorted(item["id"] for item in selection["matched_rules"]), sample["matched_rules"], where)
        suggested = selection["suggested"]
        self.assertEqual(suggested["groups"], sample["suggested_groups"], where)
        self.assertEqual(suggested.get("not_applicable"), sample.get("not_applicable"), where)
        self.assertEqual(shadow["suggested_selectors"], sample["suggested_selectors"], where)
        self.assertEqual(shadow["browser_planned_scenarios"], sample["suggested_scenarios"], where)
        self.assertEqual(shadow["comparable"], sample["comparable"], where)
        if sample["comparable"]:
            self.assertIsNone(shadow["incomparable_reason"], where)
        else:
            self.assertEqual(shadow["incomparable_reason"], sample["incomparable_reason"], where)
        self.assertEqual(shadow["coverage"], sample["coverage"], where)
        expected_failures = sample["failures"]
        if isinstance(expected_failures, int):
            self.assertEqual(len(shadow["failures"]), expected_failures, where)
        else:
            self.assertEqual(shadow["failures"], expected_failures, where)
        expected_omissions = sample["candidate_omissions"]
        if isinstance(expected_omissions, int):
            self.assertEqual(len(shadow["candidate_omissions"]), expected_omissions, where)
        else:
            self.assertEqual(
                [(item["group"], item["target"], item["attribution"]) for item in shadow["candidate_omissions"]],
                [(item["group"], item["target"], item["attribution"]) for item in expected_omissions],
                where,
            )

    def test_synthetic_samples_replay_to_recorded_fields(self):
        samples = {
            item["id"]: item for item in json.loads(self.SAMPLES_PATH.read_text(encoding="utf-8"))["synthetic_samples"]
        }
        for sample_id in self.REPLAY_IDS:
            with self.subTest(sample=sample_id):
                repo = self.make_repo()
                self.prepare(repo, sample_id)
                self.assert_replays_to_sample(repo, samples[sample_id])


class SelectionBuiltinMapTests(unittest.TestCase):
    """内置映射自身的清单完整性：策略声明属于外部行为，直接校验。"""

    def builtin_repo(self, prefix: str) -> SynthRepo:
        """内置映射可解析的合成仓库：真实场景注册表 + 内置规则声明的全部选择器。"""
        temp = tempfile.TemporaryDirectory(prefix=prefix)
        self.addCleanup(temp.cleanup)
        lock_temp = tempfile.TemporaryDirectory(prefix=prefix + "-lock-")
        self.addCleanup(lock_temp.cleanup)
        repo = SynthRepo(Path(temp.name))
        repo.test_lock_dir = Path(lock_temp.name)
        sys.path.insert(0, str(ROOT))
        import verify_selection as vs

        # 真实场景注册表：声明「*」的规则展开结果必须与真实注册表一致
        repo.write("tests/e2e_scenarios.py", (ROOT / "tests" / "e2e_scenarios.py").read_text(encoding="utf-8"))
        for rule in vs.SELECTION_RULES:
            for selector in rule.selectors:
                if not (repo.path / selector).exists():
                    repo.write(selector, UNIT_PASS)
        # 场景注册表与选择器存根属于测试基建：提交进基线，
        # 避免被当成新增测试（清单检查）或未分类改动
        repo.commit_all("内置映射测试基建")
        return repo

    def test_document_pr_runs_explicit_lint_and_exempts_only_product_tests(self):
        repo = self.builtin_repo("verify-doc-pr-lint-")
        repo.write("docs/assets/example.py", "import os\n")
        failing_ruff = {"SYNTH_RUFF_FAILED": "1"}
        lint_only = repo.run_verify("run", "lint", "--phase", "pr", "--json", extra_env=failing_ruff)
        self.assertEqual(lint_only.returncode, 1, lint_only.stderr)
        self.assertEqual(json.loads(lint_only.stdout)["groups"][0]["outcome"], "failed")
        result = repo.run_verify(
            "run", "--group", "all", "--group", "lint", "--phase", "pr", "--json", extra_env=failing_ruff
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        record = json.loads(result.stdout)
        outcomes = {group["name"]: group["outcome"] for group in record["groups"]}
        self.assertEqual(
            outcomes,
            {"unit": "not_applicable", "serve-check": "not_applicable", "browser": "not_applicable", "lint": "failed"},
        )
        self.assertEqual(record["result"]["counts"]["checks"], 2)
        self.assertFalse(record["result"]["usable_as_evidence"])
        plan = repo.run_verify("plan", "--group", "all", "--group", "lint", "--phase", "pr")
        self.assertEqual(plan.returncode, 0, plan.stderr)
        self.assertIn("本次将执行：lint\n", plan.stdout)

    def test_builtin_map_declares_real_repo_manifest(self):
        sys.path.insert(0, str(ROOT))
        import verify_selection as vs

        problems = vs.validate_builtin_map(repo_root=ROOT)
        self.assertEqual(problems, [], "内置映射的选择器与场景必须在真实仓库里全部可解析")

    def test_text_verification_changes_trigger_strategy_fallback(self):
        repo = self.builtin_repo("verify-text-strategy-")
        for name in ("verify_fix", "verify_text", "verify_text_config", "verify_text_policy", "verify_text_web"):
            repo.write(name + ".py", "# synthetic execution change\n")
        result = repo.run_verify("plan", "--phase", "development", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        selection = json.loads(result.stdout)["selection"]
        self.assertEqual(selection["unknown_paths"], [])
        self.assertEqual(selection["fallback"]["kind"], "strategy_change")
        self.assertEqual(selection["suggested"]["groups"], ["unit"])

    def test_build_and_revision_changes_select_related_contracts(self):
        for name, expected in (
            ("build_viewer", ("build_integrity", "section_requirements", "report_freshness")),
            ("report_check", ("build_integrity", "report_freshness")),
            ("match", ("report_freshness", "skill_discovery")),
        ):
            with self.subTest(source=name):
                repo = self.builtin_repo("verify-report-selection-")
                repo.write(f"skill/annotation-everything/scripts/{name}.py", "# synthetic report change\n")
                result = repo.run_verify("plan", "--phase", "development", "--json")
                self.assertEqual(result.returncode, 0, result.stderr)
                selection = json.loads(result.stdout)["selection"]
                self.assertIsNone(selection["fallback"])
                proposed = selection["suggested"]
                for suite in expected:
                    self.assertIn(f"tests/test_{suite}.py", proposed["selectors_effective"])
                if name != "match":
                    self.assertTrue(proposed["serve_check"])
                    self.assertIn("report-verdict-loop", proposed["scenarios"])

    def test_word_pane_is_a_shared_skill_resource(self):
        repo = self.builtin_repo("verify-word-pane-")
        repo.write("skill/annotation-everything/word-taskpane/index.html", "<p>sample</p>")
        result = repo.run_verify("plan", "--phase", "pr", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        selection = json.loads(result.stdout)["selection"]
        self.assertEqual(selection["fallback"]["kind"], "shared_resource")
        self.assertEqual(selection["suggested"]["groups"], ["all"])

    def test_manifest_distinguishes_mapped_new_suites_without_relaxing_fallback(self):
        repo = self.builtin_repo("verify-new-suites-")
        mapped = "tests/test_build_integrity.py"
        unmapped = "tests/test_new_area.py"
        (repo.path / mapped).unlink()
        repo.commit_all("合成仓库尚无构建校验")
        repo.write(mapped, UNIT_PASS)
        for paths in ([mapped], [mapped, unmapped]):
            with self.subTest(paths=paths):
                if unmapped in paths:
                    repo.write(unmapped, UNIT_PASS)
                result = repo.run_verify("plan", "--phase", "development", "--json")
                self.assertEqual(result.returncode, 0, result.stderr)
                selection = json.loads(result.stdout)["selection"]
                self.assertEqual(selection["fallback"]["kind"], "incomplete_manifest")
                self.assertEqual(selection["suggested"]["groups"], ["unit"])
                manifest = selection["manifest_check"]
                self.assertEqual(manifest["new_tests"], paths)
                mapped_entries = [issue for issue in manifest["problems"] if "已纳入映射" in issue]
                self.assertEqual(bool(mapped_entries), mapped in paths)
                if mapped in paths:
                    self.assertIn(mapped, " ".join(mapped_entries))
                self.assertNotIn(unmapped, " ".join(mapped_entries))
                unmapped_entries = [
                    issue for issue in manifest["problems"] if unmapped in issue and "测试清单变化" in issue
                ]
                self.assertEqual(bool(unmapped_entries), unmapped in paths)

    def test_video_sources_and_fixtures_select_all_video_tests_and_playback(self):
        repo = self.builtin_repo("verify-video-review-")
        paths = [
            f"skill/annotation-everything/scripts/{name}.py"
            for name in ("video_review", "video_source", "video_engines")
        ]
        paths.append("fixtures/video/make_demos.py")
        for path in paths:
            repo.write(path, "# synthetic video change\n")
        result = repo.run_verify("plan", "--phase", "development", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        selection = json.loads(result.stdout)["selection"]
        self.assertEqual(selection["fallback"]["kind"], "shared_resource")
        plan = next(rule for rule in selection["matched_rules"] if rule["id"] == "video-review")
        self.assertEqual(set(plan["paths"]), set(paths))
        self.assertEqual(selection["suggested"]["scenarios"], ["video-review"])
        self.assertTrue(selection["suggested"]["serve_check"])
        expected = {path.relative_to(ROOT).as_posix() for path in (ROOT / "tests").glob("test_video_*.py")}
        self.assertEqual(set(plan["selectors"]), expected)

    def test_glossary_and_adrs_have_consumers_and_are_no_longer_doc_exempt(self):
        """GLOSSARY 与 ADR 自 #162 起被文档契约测试消费，差异被保守回退（未分类/防护文档），不再豁免。"""
        repo = self.builtin_repo("verify-doc-consumers-")
        paths = (DOC_FIXTURES["term_document"], DOC_FIXTURES["decision_document"])
        for path in paths:
            repo.write(path, "# 合成说明\n")
        repo.commit_all("合成说明基线")
        for path in paths:
            repo.write(path, "# 合成说明\n补充术语与设计理由。\n")
        for phase in ("development", "pr"):
            with self.subTest(phase=phase):
                result = repo.run_verify("plan", "--phase", phase, "--json")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                selection = json.loads(result.stdout)["selection"]
                self.assertIsNotNone(selection["fallback"])
                self.assertIn(selection["fallback"]["kind"], ("unknown_path", "guarded_doc"))
                self.assertEqual({item["path"] for item in selection["doc_exempt"]} & set(paths), set())
                self.assertTrue(selection["suggested"]["runs_tests"])

    def test_svg_asset_requires_the_unit_gate(self):
        repo = self.builtin_repo("verify-svg-scope-")
        repo.write("docs/assets/banner.zh.svg", "<svg/>")
        result = repo.run_verify("plan", "--group", "all", "--phase", "pr", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        plan = json.loads(result.stdout)
        self.assertEqual(plan["applicable"], ["unit", "serve-check", "browser"])
        self.assertFalse(plan["selection"]["doc_exempt"])

    def test_document_plan_matches_actual_scope_and_report_with_or_without_forcing(self):
        repo = self.builtin_repo("verify-doc-pr-scope-")
        repo.write("README.md", "# 合成说明\n")
        repo.write("docs/assets/screenshot.png", "synthetic")
        for extra in ([], ["--no-reuse"]):
            with self.subTest(extra=extra):
                args = ["--group", "all", "--group", "lint", "--phase", "pr", "--json", *extra]
                proposal = repo.run_verify("plan", *args)
                self.assertEqual(proposal.returncode, 0, proposal.stderr)
                plan = json.loads(proposal.stdout)
                executed = repo.run_verify("run", *args)
                self.assertEqual(executed.returncode, 0, executed.stderr)
                record = json.loads(executed.stdout)
                report = repo.run_verify("report", "--latest", "--json")
                self.assertEqual(report.returncode, 0, report.stderr)
                checked = json.loads(report.stdout)
                expected = ["unit", "serve-check", "browser", "lint"] if extra else ["lint"]
                self.assertEqual(plan["applicable"], expected)
                self.assertEqual(plan["not_applicable"], [] if extra else ["unit", "serve-check", "browser"])
                for actual in (record, checked):
                    self.assertEqual(plan["selection"], actual["context"]["selection"])
                    self.assertEqual(plan["input"]["fingerprint"], actual["input"]["fingerprint"])
                    self.assertEqual(expected, actual["shadow"]["executed_groups"])

    def test_document_only_pr_records_a_gate_without_executing_product_tests(self):
        for readme in DOC_FIXTURES["readmes"]:
            with self.subTest(readme=readme):
                repo = self.builtin_repo("verify-doc-pr-run-")
                repo.write(readme, "# 合成说明\n文档 PR。\n")
                plan = repo.run_verify("plan", "--phase", "pr", "--json")
                self.assertEqual(plan.returncode, 0, plan.stdout + plan.stderr)
                selection = json.loads(plan.stdout)["selection"]
                self.assertIsNone(selection["fallback"])
                self.assertEqual([item["path"] for item in selection["doc_exempt"]], [readme])
                result = repo.run_verify(
                    "run",
                    "--group",
                    "all",
                    "--phase",
                    "pr",
                    "--json",
                    extra_env={"SYNTH_SERVE_FAILED": "1", "SYNTH_BROWSER_FAILED": "1"},
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                record = json.loads(result.stdout)
                self.assertTrue(record["result"]["usable_as_evidence"])
                self.assertEqual(record["result"]["counts"]["groups"], 0)
                self.assertEqual(record["result"]["counts"]["cases"], 0)
                self.assertEqual(record["result"]["counts"]["checks"], 0)
                self.assertEqual([group["name"] for group in record["groups"]], ["unit", "serve-check", "browser"])
                for group in record["groups"]:
                    self.assertEqual(group["outcome"], "not_applicable")
                    self.assertIsNone(group["started_at"])
                self.assertEqual(record["shadow"]["executed_groups"], [])
                self.assertEqual(record["evidence"]["logs"], [])
                self.assertEqual(record["evidence"]["cases"], [])
                self.assertFalse(list((repo.artifact_dir / "runs" / record["run_id"]).glob("*.log")))
                report = repo.run_verify("report", "--latest")
                self.assertEqual(report.returncode, 0, report.stdout + report.stderr)
                self.assertIn("差异仅在文档允许列表内", report.stdout)
                self.assertIn("由 CI 兜底", report.stdout)
                self.assertIn("不适用", report.stdout)
                summary = json.loads((repo.artifact_dir / "efficiency" / "summary.json").read_text(encoding="utf-8"))
                self.assertEqual(summary["metrics"]["execution_seconds"], 0)
                self.assertEqual(summary["comparison_groups"], [])

    def test_pr_gate_executes_all_groups_for_every_non_document_change(self):
        mixed = {
            "glossary": DOC_FIXTURES["term_document"],
            "adr": DOC_FIXTURES["decision_document"],
            "skill": "skill/annotation-everything/SKILL.md",
            "fixture": "fixtures/sample/synthetic.md",
            "workflow": ".github/workflows/synthetic.yml",
        }
        for change in (
            *mixed,
            "mapped-code",
            "guarded-doc",
            "untracked",
            "staged-rename",
            "committed-rename",
            "retired-readme",
        ):
            with self.subTest(change=change):
                repo = self.builtin_repo("verify-doc-pr-mixed-")
                repo.write("implementation.py", "# 合成源码\n")
                repo.commit_all("合成改名前基线")
                baseline = repo.git("rev-parse", "HEAD").stdout.strip()
                repo.write("README.md", "# 合成说明\n混合改动。\n")
                if change in mixed:
                    repo.write(mixed[change], "# 合成变动\n")
                elif change == "mapped-code":
                    repo.write("ae.py", "# 合成 CLI 改动\n")
                    repo.git("add", "ae.py")
                elif change == "guarded-doc":
                    repo.write("docs/verify/onboarding.md", "# 合成操作说明\n")
                elif change == "untracked":
                    repo.write("unknown.txt", "合成未知文件\n")
                elif change == "retired-readme":
                    repo.write(DOC_FIXTURES["retired_readme"], "# 合成旧英文入口\n")
                else:
                    (repo.path / DOC_FIXTURES["renamed_adr"]).parent.mkdir(parents=True)
                    repo.git("mv", "implementation.py", DOC_FIXTURES["renamed_adr"])
                    if change == "committed-rename":
                        repo.commit_all("合成已提交改名")
                result = repo.run_verify("run", "--group", "all", "--phase", "pr", "--baseline", baseline, "--json")
                self.assertEqual(result.returncode, 0, result.stderr)
                record = json.loads(result.stdout)
                self.assertEqual([group["outcome"] for group in record["groups"]], ["passed"] * 3)
                self.assertEqual(record["shadow"]["executed_groups"], ["unit", "serve-check", "browser"])
                self.assertGreater(record["result"]["counts"]["cases"], 0)
                self.assertTrue(record["result"]["usable_as_evidence"])

    def test_document_only_exemption_does_not_weaken_other_gates(self):
        for case in ("development", "ci", "force", "empty", "bad-baseline", "override", "guard"):
            with self.subTest(case=case):
                repo = self.builtin_repo("verify-doc-pr-fallback-")
                if case != "empty":
                    repo.write("README.md", "# 合成说明\n仅改文档。\n")
                args = ["run", "--group", "all", "--phase", case if case in ("ci", "development") else "pr"]
                env = {}
                if case == "force":
                    args.append("--no-reuse")
                elif case == "bad-baseline":
                    args.extend(["--baseline", "missing-synthetic-ref"])
                elif case == "override":
                    mapping = repo.path.parent / "override.json"
                    mapping.write_text(json.dumps(SELECTION_MAP_OK), encoding="utf-8")
                    env["AE_SELECTION_MAP"] = str(mapping)
                elif case == "guard":
                    target = repo.artifact_dir / "efficiency" / "selection-guard.json"
                    target.parent.mkdir(parents=True)
                    target.write_text("{损坏的合成守卫", encoding="utf-8")
                result = repo.run_verify(*args, "--json", extra_env=env)
                self.assertEqual(result.returncode, 0, result.stderr)
                record = json.loads(result.stdout)
                self.assertEqual(record["shadow"]["executed_groups"], ["unit", "serve-check", "browser"])
                self.assertEqual([group["outcome"] for group in record["groups"]], ["passed"] * 3)

    def test_current_gate_rechecks_doc_exemption_against_base_and_guard(self):
        repo = self.builtin_repo("verify-gate-doc-")
        repo.git("branch", "-M", "main")
        repo.git("checkout", "-b", "synthetic-doc")
        repo.write("README.md", "# 合成说明\n")
        repo.commit_all("合成文档")
        run = repo.run_verify("run", "all", "--phase", "pr", "--json")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)["shadow"]["executed_groups"], [])
        args = ("report", "--latest", "--gate", "pr")
        self.assertEqual(repo.run_verify(*args).returncode, 0)
        guard = repo.artifact_dir / "efficiency" / "selection-guard.json"
        guard.write_text("损坏的守卫", encoding="utf-8")
        self.assertEqual(repo.run_verify(*args).returncode, 1)
        guard.unlink()
        self.assertEqual(repo.run_verify(*args).returncode, 0)

    def test_report_rejects_document_exemption_with_a_non_document_path(self):
        repo = self.builtin_repo("verify-doc-pr-invalid-")
        repo.write("README.md", "# 合成文档改动\n")
        result = repo.run_verify("run", "--group", "all", "--phase", "pr", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        record = json.loads(result.stdout)
        record["context"]["selection"]["changes"]["untracked"].append("implementation.py")
        path = repo.artifact_dir / "runs" / record["run_id"] / "record.json"
        path.write_text(json.dumps(record), encoding="utf-8")
        report = repo.run_verify("report", "--latest", "--json")
        self.assertEqual(report.returncode, 1, report.stderr)
        self.assertFalse(json.loads(report.stdout)["result"]["usable_as_evidence"])

    def test_pr_plan_and_execution_require_builtin_documents_without_hidden_staged_code(self):
        for case in ("override", "staged-code-restored-in-worktree"):
            with self.subTest(case=case):
                repo = self.builtin_repo("verify-doc-pr-consistent-")
                repo.write("implementation.py", "# 合成源码基线\n")
                repo.commit_all("合成源码基线")
                repo.write("README.md", "# 合成文档改动\n")
                env = {}
                if case == "override":
                    mapping = repo.path.parent / "override.json"
                    mapping.write_text(json.dumps(SELECTION_MAP_OK), encoding="utf-8")
                    env["AE_SELECTION_MAP"] = str(mapping)
                else:
                    repo.write("implementation.py", "# 只存在于暂存区的改动\n")
                    repo.git("add", "implementation.py")
                    repo.write("implementation.py", "# 合成源码基线\n")
                    self.assertNotIn("implementation.py", repo.git("diff", "HEAD", "--name-only").stdout)
                plan = repo.run_verify("plan", "--phase", "pr", "--json", extra_env=env)
                self.assertEqual(plan.returncode, 0, plan.stderr)
                self.assertEqual(json.loads(plan.stdout)["selection"]["suggested"]["groups"], ["all"])
                result = repo.run_verify("run", "--group", "all", "--phase", "pr", "--json", extra_env=env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    json.loads(result.stdout)["shadow"]["executed_groups"], ["unit", "serve-check", "browser"]
                )

    def test_report_still_accepts_executed_records_from_strategy_v10(self):
        repo = self.builtin_repo("verify-doc-pr-legacy-")
        result = repo.run_verify("run", "--group", "serve-check", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        record = json.loads(result.stdout)
        record["context"]["selection"]["strategy_version"] = 10
        path = repo.artifact_dir / "runs" / record["run_id"] / "record.json"
        path.write_text(json.dumps(record), encoding="utf-8")
        report = repo.run_verify("report", "--latest", "--json")
        self.assertEqual(report.returncode, 0, report.stderr)
        current = json.loads(report.stdout)
        self.assertTrue(current["result"]["usable_as_evidence"])
        self.assertEqual(current["context"]["selection"]["strategy_version"], 10)

    def test_report_degrades_malformed_document_selection_without_a_traceback(self):
        import copy

        repo = self.builtin_repo("verify-doc-pr-malformed-")
        repo.write("README.md", "# 合成文档改动\n")
        result = repo.run_verify("run", "--group", "all", "--phase", "pr", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        original = json.loads(result.stdout)
        path = repo.artifact_dir / "runs" / original["run_id"] / "record.json"
        malformed = [
            (("groups", 0, "name"), "lint"),
            (("context", "selection"), [1]),
            (("context", "selection", "policy_guard"), "broken"),
            (("context", "selection", "available"), 1),
            (("context", "selection", "baseline"), {}),
            (("context", "selection", "strategy_version"), None),
            (("context", "selection", "changes", "modified"), ["docs/assets/../synthetic.py"]),
            (("context", "selection", "changes", "renamed"), [{}]),
            (("context", "selection", "changes", "renamed"), ["broken"]),
            (("context", "selection", "changes", "staged"), [{}]),
            (("context", "selection", "changes", "modified"), [None]),
        ]
        for keys, value in malformed:
            with self.subTest(keys=keys, value=value):
                record = copy.deepcopy(original)
                target = record
                for key in keys[:-1]:
                    target = target[key]
                target[keys[-1]] = value
                path.write_text(json.dumps(record), encoding="utf-8")
                report = repo.run_verify("report", "--latest", "--json")
                self.assertEqual(report.returncode, 1, report.stderr)
                self.assertNotIn("Traceback", report.stderr)
                current = json.loads(report.stdout)
                self.assertFalse(current["result"]["usable_as_evidence"])
                self.assertEqual(current["evidence"]["integrity"], "degraded")
                self.assertTrue(current["report_validation"]["problems"])

    def test_builtin_map_falls_back_safely_in_foreign_repo(self):
        # 不注入映射：内置映射的选择器在合成仓库不存在，必须安全回退而不是崩溃或空建议
        temp = tempfile.TemporaryDirectory(prefix="verify-selection-builtin-")
        self.addCleanup(temp.cleanup)
        lock_temp = tempfile.TemporaryDirectory(prefix="verify-selection-lock-")
        self.addCleanup(lock_temp.cleanup)
        repo = SynthRepo(Path(temp.name))
        repo.test_lock_dir = Path(lock_temp.name)
        repo.write("mystery.xyz", "?\n")
        p = repo.run_verify("plan", "--json", "--phase", "development")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        selection = json.loads(p.stdout)["selection"]
        self.assertEqual(selection["strategy_source"], "builtin")
        self.assertIsNotNone(selection["fallback"], "外来仓库对内置映射保守回退")

    def test_fsutil_change_selects_the_union_of_its_dependent_rules(self):
        """#98：只改 fsutil.py 时按依赖方给出三组规则的并集，不再回退完整检查。"""
        repo = self.builtin_repo("verify-selection-fsutil-")
        repo.write("skill/annotation-everything/scripts/fsutil.py", "# 合成 fsutil：#88 新增的共享叶子模块\n")
        p = repo.run_verify("plan", "--phase", "development", "--json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        selection = json.loads(p.stdout)["selection"]
        self.assertEqual(selection["strategy_source"], "builtin")
        self.assertEqual(selection["strategy_version"], STRATEGY_VERSION, "内置策略版本随声明透传")
        self.assertIsNone(selection["fallback"], "fsutil.py 已纳入映射：不需要 unknown_path 回退")
        self.assertEqual(selection["unknown_paths"], [])
        self.assertEqual(
            sorted(item["id"] for item in selection["matched_rules"]),
            ["protocol-notes", "serve-page", "skill-updates"],
            "台账 / 批注存储、生成器与更新器三条依赖方同时命中，取并集",
        )
        suggested = selection["suggested"]
        self.assertEqual(suggested["groups"], ["unit-related", "serve-check"])
        self.assertTrue(suggested["serve_check"], "存储协议与对照页都带服务安全自检")
        selectors = suggested["selectors_effective"]
        self.assertIn("tests/test_skill_updates.py", selectors, "技能更新组的选择器")
        self.assertIn("tests/test_core.py", selectors, "存储协议与对照页组的选择器")
        self.assertIn("tests/test_i18n_catalog_contract.py", selectors, "局部组固定附带全局词典契约")
        self.assertIn("server-mode", suggested["scenarios"], "对照页规则的场景计划展开为全部注册场景")

    def test_analysis_boundaries_select_the_complete_analysis_contracts(self):
        """#109：分析存储与投递边界必须选到全部分析契约及两个场景。"""
        expected = {path.relative_to(ROOT).as_posix() for path in (ROOT / "tests").glob("test_analysis*.py")}
        for name in ("analysis_store.py", "wakeup.py"):
            with self.subTest(source=name):
                repo = self.builtin_repo("verify-selection-analysis-")
                repo.write("skill/annotation-everything/scripts/" + name, "# 合成分析边界\n")
                p = repo.run_verify("plan", "--phase", "development", "--json")
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                selection = json.loads(p.stdout)["selection"]
                self.assertIsNone(selection["fallback"])
                self.assertEqual(selection["unknown_paths"], [])
                suggested = selection["suggested"]
                self.assertTrue(expected.issubset(suggested["selectors_effective"]))
                self.assertIn("tests/test_i18n_catalog_contract.py", suggested["selectors_effective"])
                self.assertTrue(suggested["serve_check"])
                self.assertTrue({"analysis-smoke", "analysis-ui"}.issubset(suggested["scenarios"]))


# ── 证据复用与流程接入（issue #56） ─────────────────────────────────────────

# 带执行痕迹的合成单元测试：每次真实执行都在 SYNTH_TOUCH 指向的文件（仓库外）追加一行。
# 「没有重新执行」用真实执行事件证明，不靠报告文字。
UNIT_TOUCH = """import os
import unittest


class TouchTests(unittest.TestCase):
    def test_touch(self):
        with open(os.environ["SYNTH_TOUCH"], "a", encoding="utf-8") as fh:
            fh.write("unit\\n")
        self.assertTrue(True)
"""

# 带执行痕迹的合成服务安全自检：摘要行与 SERVE_STUB 相同，另追加执行痕迹
SERVE_TOUCH_STUB = """#!/usr/bin/env python3
import os
import sys

touch = os.environ.get("SYNTH_SERVE_TOUCH")
if touch:
    with open(touch, "a", encoding="utf-8") as fh:
        fh.write("serve\\n")
total = int(os.environ.get("SYNTH_SERVE_TOTAL", "3"))
failed = int(os.environ.get("SYNTH_SERVE_FAILED", "0"))
for index in range(total - failed):
    print("PASS  合成自检项 %d" % index)
for index in range(failed):
    print("FAIL  合成自检项 %d" % (total - failed + index))
print("\\n%d/%d 通过" % (total - failed, total))
sys.exit(1 if failed else 0)
"""

# 带执行痕迹的合成浏览器入口：摘要行与 BROWSER_STUB 相同，另追加执行痕迹
BROWSER_TOUCH_STUB = """#!/usr/bin/env python3
import os
import sys
import time

touch = os.environ.get("SYNTH_BROWSER_TOUCH")
if touch:
    with open(touch, "a", encoding="utf-8") as fh:
        fh.write("browser\\n")
total = int(os.environ.get("SYNTH_BROWSER_TOTAL", "3"))
failed = int(os.environ.get("SYNTH_BROWSER_FAILED", "0"))
time.sleep(0.2)
for index in range(total - failed):
    print("PASS  合成场景 %d" % index)
for index in range(failed):
    print("FAIL  合成场景 %d" % (total - failed + index))
print("\\n%d/%d 通过" % (total - failed, total))
sys.exit(1 if failed else 0)
"""


class EvidenceReuseTests(VerifyEntryTestCase):
    """证据复用（issue #56）：同输入、同环境、范围覆盖且当前有效的通过记录跨阶段引用。

    复用判定从紧：任一条件不满足就实际执行，失效证据绝不冒充通过。
    组的执行痕迹（trace）证明是否真的重跑：复用后行数不增加。
    """

    def setUp(self):
        super().setUp()
        self.unit_touch = Path(self.temp.name) / "unit-touch.txt"
        self.serve_touch = Path(self.temp.name) / "serve-touch.txt"
        self.browser_touch = Path(self.temp.name) / "browser-touch.txt"
        self.repo.write("tests/test_synth.py", UNIT_TOUCH)
        self.repo.write("tests/e2e_scenarios.py", E2E_SCENARIOS_STUB)
        self.repo.write("skill/annotation-everything/scripts/serve.py", SERVE_TOUCH_STUB, executable=True)
        self.repo.write("tests/e2e_browser.py", BROWSER_TOUCH_STUB, executable=True)
        self.repo.commit_all("合成执行痕迹基建")
        self.trace_env = {
            "SYNTH_TOUCH": str(self.unit_touch),
            "SYNTH_SERVE_TOUCH": str(self.serve_touch),
            "SYNTH_BROWSER_TOUCH": str(self.browser_touch),
        }

    # -- 工具 -------------------------------------------------------------

    def verify(self, *args, **kwargs):
        extra = dict(self.trace_env)
        extra.update(kwargs.pop("extra_env", {}) or {})
        return self.repo.run_verify(*args, extra_env=extra, **kwargs)

    def trace(self, path: Path) -> int:
        return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0

    def record(self) -> dict:
        return read_record(self.repo.artifact_dir, self.repo.latest_run_id())

    def decision(self, record: dict, group: str) -> dict:
        return next(item for item in record["reuse"]["decisions"] if item["group"] == group)

    def group(self, record: dict, name: str) -> dict:
        return next(item for item in record["groups"] if item["name"] == name)

    def index_entries(self) -> list:
        text = (self.repo.artifact_dir / "index.jsonl").read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def backdate(self, run_id: str, hours: float) -> None:
        """把来源记录的结束时间改到 hours 小时前；负数表示未来（时间回退形态）。"""
        path = self.repo.artifact_dir / "runs" / run_id / "record.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        stamp = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours)).isoformat()
        payload["ended_at"] = stamp
        payload["timing"]["ended_at"] = stamp
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # -- 跨阶段演示 ---------------------------------------------------------

    def test_cross_stage_demo_reuses_evidence_and_pr_gate_reruns(self):
        """开发验证 → 审查 → PR 整理引用原有效结果（0 次重跑）；pr 门禁仍实际执行。"""
        p = self.verify(
            "run", "--group", "serve-check", "--phase", "development", "--issue", "56", "--reason", "开发验证"
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        dev_serve = self.repo.latest_run_id()
        p = self.verify("run", "unit-related", "tests/test_synth.py", "--phase", "development", "--reason", "开发验证")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        dev_unit = self.repo.latest_run_id()
        self.assertEqual(self.trace(self.serve_touch), 1)
        self.assertEqual(self.trace(self.unit_touch), 1)

        # 审查阶段：读取有效证据，不重跑
        p = self.verify("run", "--group", "serve-check", "--phase", "review", "--reason", "独立审查读取有效证据")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        review_serve = self.record()
        self.assertEqual(self.group(review_serve, "serve-check")["outcome"], "reused")
        self.assertEqual(self.decision(review_serve, "serve-check")["source_run_id"], dev_serve)
        self.assertEqual(self.trace(self.serve_touch), 1, "审查阶段没有重新执行 serve-check")

        p = self.verify(
            "run", "unit-related", "tests/test_synth.py", "--phase", "review", "--reason", "独立审查读取有效证据"
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        review_unit = self.record()
        self.assertEqual(self.group(review_unit, "unit-related")["outcome"], "reused")
        self.assertEqual(self.decision(review_unit, "unit-related")["source_run_id"], dev_unit)
        self.assertEqual(
            self.group(review_unit, "unit-related")["reuse"]["source_scope"]["selectors"],
            ["tests/test_synth.py", "tests/test_i18n_catalog_contract.py"],
        )
        self.assertEqual(self.trace(self.unit_touch), 1, "审查阶段没有重新执行相关单元")

        # PR 整理（manual 阶段）：继续引用，且来源是实际执行的记录而不是复用记录
        p = self.verify("run", "--group", "serve-check", "--phase", "manual", "--reason", "PR 整理，引用已有验证")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        tidy = self.record()
        self.assertEqual(self.group(tidy, "serve-check")["outcome"], "reused")
        self.assertEqual(
            self.decision(tidy, "serve-check")["source_run_id"],
            dev_serve,
            "复用来源必须是实际执行的记录，不能链式引用另一条复用记录",
        )
        self.assertEqual(self.trace(self.serve_touch), 1)
        self.assertEqual(self.trace(self.unit_touch), 1, "开发验证 → 审查 → PR 整理全程 0 次重复执行")

        # 引用不重复计入通过数量：引用组的检查数不计入 result.counts
        self.assertEqual(review_serve["result"]["counts"]["checks"], 0)
        self.assertEqual(tidy["result"]["counts"]["checks"], 0)
        self.assertEqual(tidy["result"]["outcome"], "passed")
        self.assertTrue(tidy["result"]["usable_as_evidence"])

        # pr 门禁：按口径必须实际执行，不引用
        p = self.verify("run", "--group", "serve-check", "--phase", "pr", "--reason", "PR 收敛门禁")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        gate = self.record()
        self.assertEqual(self.group(gate, "serve-check")["outcome"], "passed")
        self.assertEqual(self.decision(gate, "serve-check")["decision"], "run")
        self.assertIn("门禁", self.decision(gate, "serve-check")["reason"])
        self.assertFalse(gate["reuse"]["enabled"])
        self.assertEqual(self.trace(self.serve_touch), 2)

        # 索引带引用清单，供 H 项汇总
        by_id = {entry["run_id"]: entry for entry in self.index_entries()}
        self.assertEqual(by_id[review_serve["run_id"]]["reused_groups"], ["serve-check"])
        self.assertEqual(by_id[gate["run_id"]]["reused_groups"], [])

        # report 展示证据链：来源 run、时间与指纹（门禁运行没有引用可展示）
        p = self.repo.run_verify("report", "--run", tidy["run_id"])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("证据复用", p.stdout)
        self.assertIn("引用已有验证", p.stdout)

    # -- 输入与环境变化 -------------------------------------------------------

    def test_reference_to_record_with_malformed_input_is_invalid(self):
        self.assertEqual(self.verify("run", "serve-check", "--phase", "development").returncode, 0)
        source = self.repo.artifact_dir / "runs" / self.repo.latest_run_id() / "record.json"
        self.assertEqual(self.verify("run", "serve-check", "--phase", "review").returncode, 0)
        self.assertEqual(self.record()["groups"][0]["outcome"], "reused")
        record = json.loads(source.read_bytes())
        record["input"] = [1]
        source.write_text(json.dumps(record), encoding="utf-8")
        result = self.verify("report", "--latest", "--json")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("input", " ".join(json.loads(result.stdout)["report_validation"]["problems"]))

    def test_single_byte_change_forces_rerun(self):
        self.verify("run", "--group", "serve-check", "--phase", "development")
        # 改动对象是非文档有效输入（README 属于文档允许列表，见文档无关等价用例）
        self.repo.write("locales/en.json", '{"a": "A!"}\n')
        p = self.verify("run", "--group", "serve-check", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "serve-check")
        self.assertEqual(item["decision"], "run")
        self.assertIn("输入指纹不同", item["reason"])
        self.assertEqual(self.trace(self.serve_touch), 2)

    def test_commit_between_runs_keeps_fingerprints_apart(self):
        """未提交改动与提交落地是不同输入（HEAD 参与指纹）：互不沿用。"""
        self.verify("run", "--group", "serve-check", "--phase", "development")
        self.repo.write("locales/en.json", '{"a": "A", "b": "B"}\n')
        p = self.verify("run", "--group", "serve-check", "--phase", "development")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.repo.commit_all("改动落地")
        p = self.verify("run", "--group", "serve-check", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "serve-check")
        self.assertEqual(item["decision"], "run")
        self.assertIn("输入指纹不同", item["reason"])
        self.assertEqual(self.trace(self.serve_touch), 3)

    def test_deleted_file_invalidates_evidence(self):
        self.verify("run", "--group", "serve-check", "--phase", "development")
        self.repo.git("rm", "-q", "locales/zh-CN.json")
        p = self.verify("run", "--group", "serve-check", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "serve-check")
        self.assertEqual(item["decision"], "run")
        self.assertIn("输入指纹不同", item["reason"])
        self.assertEqual(self.trace(self.serve_touch), 2)

    def test_doc_only_change_still_reuses(self):
        """验收：仅变化显式允许且已证明无关的文档时，独立测试组仍可复用。"""
        self.verify("run", "--group", "serve-check", "--phase", "development")
        self.repo.write("README.md", "# 合成仓库\n\n只改了说明文档\n")
        p = self.verify("run", "--group", "serve-check", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "serve-check")
        self.assertEqual(item["decision"], "reuse")
        self.assertIn("文档", item["reason"])
        self.assertEqual(self.trace(self.serve_touch), 1)

    def test_committed_doc_only_change_still_reuses(self):
        """文档改动已提交（HEAD 变化）时同样按文档无关等价处理。"""
        self.verify("run", "--group", "serve-check", "--phase", "development")
        self.repo.write("README.md", "# 合成仓库\n\n提交的文档改动\n")
        self.repo.commit_all("文档改动")
        p = self.verify("run", "--group", "serve-check", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "serve-check")
        self.assertEqual(item["decision"], "reuse")
        self.assertIn("文档", item["reason"])
        self.assertEqual(self.trace(self.serve_touch), 1)

    def test_committed_code_renamed_to_allowed_document_invalidates_evidence(self):
        self.repo.write("engine.py", "# synthetic effective source\n")
        self.repo.commit_all("合成源码")
        baseline = self.repo.git("rev-parse", "HEAD").stdout.strip()
        self.verify("run", "--group", "serve-check", "--phase", "development", "--baseline", baseline)
        self.repo.git("rm", "README.md")
        self.repo.git("mv", "engine.py", "README.md")
        self.repo.commit_all("源码重命名为允许文档")
        p = self.verify("run", "--group", "serve-check", "--phase", "review", "--baseline", baseline)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.decision(self.record(), "serve-check")["decision"], "run")
        self.assertEqual(self.trace(self.serve_touch), 2, "提交重命名不能隐藏源码删除")

    def test_different_or_unknown_logical_session_cannot_reuse(self):
        for session in ("another-synthetic-session", ""):
            with self.subTest(session=session):
                p = self.verify("run", "--group", "serve-check", "--phase", "development", "--no-reuse")
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                p = self.verify(
                    "run", "--group", "serve-check", "--phase", "review", extra_env={"AE_VERIFY_SESSION": session}
                )
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                decision = self.decision(self.record(), "serve-check")
                self.assertEqual(decision["decision"], "run")
                self.assertIn("会话", decision["reason"])
        self.assertEqual(self.trace(self.serve_touch), 4)

    def test_baseline_rename_to_allowed_document_is_not_equivalent(self):
        self.repo.write("engine.py", "# synthetic effective source\n")
        self.repo.commit_all("合成源码基线")
        previous = self.repo.git("rev-parse", "HEAD").stdout.strip()
        self.repo.git("rm", "README.md")
        self.repo.git("mv", "engine.py", "README.md")
        self.repo.commit_all("合成重命名基线")
        current = self.repo.git("rev-parse", "HEAD").stdout.strip()
        self.verify("run", "--group", "serve-check", "--phase", "development", "--baseline", previous)
        p = self.verify("run", "--group", "serve-check", "--phase", "review", "--baseline", current)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        decision = self.decision(self.record(), "serve-check")
        self.assertEqual(decision["decision"], "run")
        self.assertIn("基线不同", decision["reason"])
        self.assertEqual(self.trace(self.serve_touch), 2)

    def test_session_identity_is_hashed_in_the_record(self):
        secret = os.urandom(24).hex()
        p = self.verify(
            "run", "--group", "serve-check", "--phase", "development", extra_env={"AE_VERIFY_SESSION": secret}
        )
        self.assertEqual(p.returncode, 0)
        record = self.record()
        self.assertEqual(record["context"]["session"]["source"], "AE_VERIFY_SESSION")
        self.assertTrue(record["context"]["session"]["id"].startswith("sha256:"))
        # 泄漏回归的诊断也不应带上标记、日志正文或来源路径。
        report = self.verify("report", "--latest", "--json")
        self.assertEqual(report.returncode, 0)
        self.assertFalse(secret in p.stdout + p.stderr + report.stdout + report.stderr)
        for path in self.repo.path.rglob("*"):
            if path.is_file():
                self.assertFalse(secret.encode() in path.read_bytes(), "验证输出或合成仓库残留会话标记")

    def test_doc_change_with_code_change_reruns(self):
        """文档之外还有任何有效输入变化时无法证明无关，回退重新验证。"""
        self.verify("run", "--group", "serve-check", "--phase", "development")
        self.repo.write("README.md", "# 合成仓库\n\n文档也改了\n")
        self.repo.write("locales/en.json", '{"a": "A2"}\n')
        p = self.verify("run", "--group", "serve-check", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "serve-check")
        self.assertEqual(item["decision"], "run")
        self.assertIn("非文档输入不同", item["reason"])
        self.assertEqual(self.trace(self.serve_touch), 2)

    def test_doc_equivalence_requires_builtin_strategy(self):
        """覆盖映射（AE_SELECTION_MAP）下文档等价停用：无法证明独立性就重跑。"""
        map_path = Path(self.temp.name) / "map.json"
        map_path.write_text(json.dumps(dict(SELECTION_MAP_OK)), encoding="utf-8")
        env = {"AE_SELECTION_MAP": str(map_path)}
        self.verify("run", "--group", "serve-check", "--phase", "development", extra_env=env)
        self.repo.write("README.md", "# 合成仓库\n\n覆盖映射下的文档改动\n")
        p = self.verify("run", "--group", "serve-check", "--phase", "review", extra_env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "serve-check")
        self.assertEqual(item["decision"], "run")
        self.assertIn("无法证明文档无关", item["reason"])
        self.assertEqual(self.trace(self.serve_touch), 2)

    def test_environment_change_invalidates_evidence(self):
        self.verify("run", "--group", "serve-check", "--phase", "development")
        p = self.verify("run", "--group", "serve-check", "--phase", "review", extra_env={"AE_LOCALE": "fr"})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "serve-check")
        self.assertEqual(item["decision"], "run")
        self.assertIn("环境不同", item["reason"])
        self.assertEqual(self.trace(self.serve_touch), 2)

    def test_baseline_change_invalidates_evidence(self):
        first_commit = self.repo.git("rev-parse", "HEAD~1").stdout.strip()
        self.verify("run", "--group", "serve-check", "--phase", "development")
        p = self.verify("run", "--group", "serve-check", "--phase", "review", "--baseline", first_commit)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "serve-check")
        self.assertEqual(item["decision"], "run")
        self.assertIn("基线不同", item["reason"])
        self.assertEqual(self.trace(self.serve_touch), 2)

    # -- 时间与证据完整性 -----------------------------------------------------

    def test_expired_evidence_is_rejected(self):
        self.verify("run", "--group", "serve-check", "--phase", "development")
        self.backdate(self.repo.latest_run_id(), hours=25)
        p = self.verify("run", "--group", "serve-check", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "serve-check")
        self.assertEqual(item["decision"], "run")
        self.assertIn("保鲜", item["reason"])
        self.assertEqual(self.trace(self.serve_touch), 2)

    def test_attempts_keep_the_newest_candidates_matching_the_main_reason(self):
        """拒用候选超过上限时保留最新的几条，主原因（最新候选）不出列表。"""
        for _ in range(7):
            self.verify("run", "--group", "serve-check", "--phase", "development")
            self.backdate(self.repo.latest_run_id(), hours=25)
        p = self.verify("run", "--group", "serve-check", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "serve-check")
        self.assertEqual(item["decision"], "run")
        self.assertEqual(len(item["attempts"]), 5)
        self.assertEqual(
            item["attempts"][0]["reason"], item["reason"], "主原因取最新候选，attempts 也必须以最新候选开头"
        )

    def test_newest_group_rejection_precedes_older_general_rejection(self):
        self.repo.write("tests/test_extra.py", UNIT_TOUCH)
        self.repo.commit_all("合成额外模块")
        self.verify("run", "unit-related", "tests/test_synth.py", "--phase", "development")
        self.backdate(self.repo.latest_run_id(), hours=25)
        self.verify("run", "unit-related", "tests/test_synth.py", "--phase", "development")
        newest = self.repo.latest_run_id()
        p = self.verify("run", "unit-related", "tests/test_synth.py", "tests/test_extra.py", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        decision = self.decision(self.record(), "unit-related")
        self.assertEqual(decision["attempts"][0]["run_id"], newest)
        self.assertIn("范围不覆盖", decision["reason"])

    def test_end_time_in_the_future_is_rejected(self):
        self.verify("run", "--group", "serve-check", "--phase", "development")
        self.backdate(self.repo.latest_run_id(), hours=-2)
        p = self.verify("run", "--group", "serve-check", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "serve-check")
        self.assertEqual(item["decision"], "run")
        self.assertIn("未来", item["reason"])
        self.assertEqual(self.trace(self.serve_touch), 2)

    def test_tampered_source_log_is_rejected(self):
        self.verify("run", "--group", "serve-check", "--phase", "development")
        run_id = self.repo.latest_run_id()
        log = self.repo.artifact_dir / "runs" / run_id / "serve-check.log"
        log.write_text(log.read_text(encoding="utf-8") + "事后补写的一行\n", encoding="utf-8")
        p = self.verify("run", "--group", "serve-check", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "serve-check")
        self.assertEqual(item["decision"], "run")
        self.assertIn("证据当前校验不可用", item["reason"])
        self.assertEqual(self.trace(self.serve_touch), 2)

    def test_sources_that_are_not_passes_are_rejected(self):
        self.repo.write(
            "skill/annotation-everything/scripts/serve.py",
            SERVE_TOUCH_STUB.replace('SYNTH_SERVE_FAILED", "0"', 'SYNTH_SERVE_FAILED", "1"'),
            executable=True,
        )
        self.repo.commit_all("自检失败形态")
        p = self.verify("run", "--group", "serve-check", "--phase", "development")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.repo.write("skill/annotation-everything/scripts/serve.py", SERVE_TOUCH_STUB, executable=True)
        self.repo.commit_all("自检恢复")
        p = self.verify("run", "--group", "serve-check", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "serve-check")
        self.assertEqual(item["decision"], "run")
        self.assertIn("不能作为通过证据", item["reason"])
        self.assertEqual(self.trace(self.serve_touch), 2)

        # 半写 / 中止形态：state 不是 complete 的记录同样拒用。
        # 前一条通过记录（恢复后的 run 2）先回拨超期，让中止记录成为唯一候选，
        # 单独验证「中止」这一拒用原因。
        p = self.verify("run", "--group", "serve-check", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        source_id = self.repo.latest_run_id()
        path = self.repo.artifact_dir / "runs" / source_id / "record.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["state"] = "aborted"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        for entry in self.index_entries():
            if entry["run_id"] not in (source_id,) and entry["outcome"] == "passed":
                self.backdate(entry["run_id"], hours=25)
        p = self.verify("run", "--group", "serve-check", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "serve-check")
        self.assertEqual(item["decision"], "run")
        self.assertIn("证据当前校验不可用", item["reason"])
        self.assertEqual(self.trace(self.serve_touch), 3)

    def test_records_without_reuse_policy_version_are_never_reused(self):
        """统一入口 G 之前的记录没有复用策略版本，不参与复用（迁移口径）。"""
        self.verify("run", "--group", "serve-check", "--phase", "development")
        path = self.repo.artifact_dir / "runs" / self.repo.latest_run_id() / "record.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload.pop("reuse")
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        p = self.verify("run", "--group", "serve-check", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "serve-check")
        self.assertEqual(item["decision"], "run")
        self.assertIn("复用策略版本", item["reason"])
        self.assertEqual(self.trace(self.serve_touch), 2)

    # -- 版本与范围 -----------------------------------------------------------

    def test_previous_readme_allowlist_evidence_is_readable_but_not_reused(self):
        first = self.verify("run", "--group", "serve-check", "--phase", "development")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        path = self.repo.artifact_dir / "runs" / self.repo.latest_run_id() / "record.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["context"]["selection"]["strategy_version"] = DOC_FIXTURES["previous_strategy_version"]
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        report = self.verify("report", "--latest", "--json")
        self.assertEqual(report.returncode, 0, report.stdout + report.stderr)
        self.assertTrue(json.loads(report.stdout)["result"]["usable_as_evidence"])

        self.repo.write(DOC_FIXTURES["readmes"][1], "# 合成中文说明\n")
        second = self.verify("run", "--group", "serve-check", "--phase", "review")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        item = self.decision(self.record(), "serve-check")
        self.assertEqual(item["decision"], "run")
        self.assertIn("策略版本不同", item["reason"])
        self.assertEqual(self.trace(self.serve_touch), 2)

    def test_strategy_version_change_invalidates(self):
        payload_v7 = dict(SELECTION_MAP_OK)
        payload_v8 = dict(SELECTION_MAP_OK)
        payload_v8["version"] = 8
        map_v7 = Path(self.temp.name) / "map-v7.json"
        map_v8 = Path(self.temp.name) / "map-v8.json"
        map_v7.write_text(json.dumps(payload_v7), encoding="utf-8")
        map_v8.write_text(json.dumps(payload_v8), encoding="utf-8")
        self.verify(
            "run", "--group", "serve-check", "--phase", "development", extra_env={"AE_SELECTION_MAP": str(map_v7)}
        )
        p = self.verify(
            "run", "--group", "serve-check", "--phase", "review", extra_env={"AE_SELECTION_MAP": str(map_v8)}
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "serve-check")
        self.assertEqual(item["decision"], "run")
        self.assertIn("策略版本不同", item["reason"])
        self.assertEqual(self.trace(self.serve_touch), 2)

    def test_broken_unit_details_cannot_extend_coverage_or_back_a_reference(self):
        args = ["run", "unit-related", "tests/test_synth.py"]
        self.assertEqual(self.verify(*args, "--phase", "development").returncode, 0)
        source = self.repo.artifact_dir / "runs" / self.repo.latest_run_id()
        self.assertEqual(self.verify(*args, "--phase", "review").returncode, 0)
        self.assertEqual(self.trace(self.unit_touch), 1)
        reference_id = self.repo.latest_run_id()
        details = source / "unit-related.cases.json"
        saved = details.read_bytes()
        for damage in ("scope", "empty", "missing"):
            with self.subTest(damage=damage):
                payload = json.loads(saved)
                if damage == "missing":
                    details.unlink()
                else:
                    payload["targets" if damage == "scope" else "cases"] = []
                    details.write_text(json.dumps(payload), encoding="utf-8")
                report = self.verify("report", "--run", reference_id, "--json")
                details.write_bytes(saved)
                self.assertEqual(report.returncode, 1, report.stderr)
                self.assertFalse(json.loads(report.stdout)["result"]["usable_as_evidence"])
        self.assertEqual(self.verify("report", "--run", reference_id).returncode, 0)
        details.unlink()
        self.assertEqual(self.verify(*args, "--phase", "review").returncode, 0)
        self.assertEqual(self.trace(self.unit_touch), 2)

    def test_missing_baselines_do_not_match_each_other(self):
        args = ["run", "--group", "serve-check", "--baseline", "missing-synthetic-ref"]
        self.assertEqual(self.verify(*args, "--phase", "development").returncode, 0)
        self.repo.write("README.md", "# 合成说明\n")
        self.assertEqual(self.verify(*args, "--phase", "review").returncode, 0)
        self.assertEqual(self.trace(self.serve_touch), 2)
        self.assertIn("基线", self.decision(self.record(), "serve-check")["reason"])

    def test_scope_not_covered_reruns(self):
        self.repo.write("tests/test_extra.py", UNIT_TOUCH)
        self.repo.commit_all("新增合成模块")
        self.verify("run", "unit-related", "tests/test_synth.py", "--phase", "development")
        p = self.verify("run", "unit-related", "tests/test_synth.py", "tests/test_extra.py", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "unit-related")
        self.assertEqual(item["decision"], "run")
        self.assertIn("范围不覆盖", item["reason"])
        self.assertEqual(self.trace(self.unit_touch), 3, "两个模块都实际执行")

    def test_case_level_request_reruns_for_targeted_review(self):
        """按疑点点名到类 / 用例的选择器不复用：独立复测不受证据复用限制。"""
        self.verify("run", "unit-related", "tests/test_synth.py", "--phase", "development")
        p = self.verify("run", "unit-related", "tests.test_synth.TouchTests", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "unit-related")
        self.assertEqual(item["decision"], "run")
        self.assertIn("按疑点复测", item["reason"])
        self.assertEqual(self.trace(self.unit_touch), 2)

    def test_host_state_groups_are_never_reused(self):
        """依赖宿主机状态的组指纹相同也不复用；纯逻辑组在同一记录里照常复用。"""
        self.verify("run", "--group", "browser", "--group", "serve-check", "--phase", "development")
        p = self.verify("run", "--group", "browser", "--group", "serve-check", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = self.record()
        browser = self.decision(record, "browser")
        serve = self.decision(record, "serve-check")
        self.assertEqual(browser["decision"], "run")
        self.assertIn("宿主机状态", browser["reason"])
        self.assertEqual(serve["decision"], "reuse")
        self.assertEqual(self.trace(self.browser_touch), 2, "浏览器组重新执行")
        self.assertEqual(self.trace(self.serve_touch), 1, "serve-check 引用已有验证")

    def test_sensitive_module_run_is_never_reused(self):
        """unit-related 命中资源敏感模块（host-state）时不复用。"""
        self.repo.write("tests/test_core.py", UNIT_TOUCH)
        self.repo.commit_all("合成敏感模块")
        self.verify("run", "unit-related", "tests/test_core.py", "--phase", "development")
        p = self.verify("run", "unit-related", "tests/test_core.py", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        item = self.decision(self.record(), "unit-related")
        self.assertEqual(item["decision"], "run")
        self.assertIn("宿主机状态", item["reason"])
        self.assertEqual(self.trace(self.unit_touch), 2)

    # -- 开关与阶段 -----------------------------------------------------------

    def test_no_reuse_flag_forces_full_rerun(self):
        self.verify("run", "--group", "serve-check", "--phase", "development")
        p = self.verify("run", "--group", "serve-check", "--phase", "review", "--no-reuse")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = self.record()
        self.assertFalse(record["reuse"]["enabled"])
        self.assertIn("--no-reuse", record["reuse"]["reason"])
        self.assertEqual(self.decision(record, "serve-check")["decision"], "run")
        self.assertEqual(self.trace(self.serve_touch), 2)

    def test_pr_and_ci_phases_do_not_reuse(self):
        self.verify("run", "--group", "serve-check", "--phase", "development")
        for phase in ("pr", "ci"):
            p = self.verify("run", "--group", "serve-check", "--phase", phase)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            item = self.decision(self.record(), "serve-check")
            self.assertEqual(item["decision"], "run")
            self.assertIn("门禁", item["reason"])
        self.assertEqual(self.trace(self.serve_touch), 3)

    # -- 报告呈现与引用链 -------------------------------------------------------

    def test_report_shows_the_reuse_chain(self):
        self.verify("run", "--group", "serve-check", "--phase", "development")
        first = self.repo.latest_run_id()
        self.verify("run", "--group", "serve-check", "--phase", "review", "--reason", "独立审查")
        second = self.repo.latest_run_id()
        p = self.repo.run_verify("report", "--run", second)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("证据复用", p.stdout)
        self.assertIn("引用已有验证", p.stdout)
        self.assertIn(first, p.stdout, "报告列出被引用的 run ID")
        self.assertIn("serve-check", p.stdout)
        j = self.repo.run_verify("report", "--run", second, "--json")
        self.assertEqual(j.returncode, 0, j.stdout + j.stderr)
        payload = json.loads(j.stdout)
        self.assertTrue(payload["result"]["usable_as_evidence"])
        self.assertTrue(payload["reuse"]["enabled"])
        self.assertEqual(payload["reuse"]["decisions"][0]["source_run_id"], first)
        self.assertEqual(payload["groups"][0]["outcome"], "reused")
        self.assertEqual(payload["groups"][0]["reuse"]["source_run_id"], first)
        reference = payload["groups"][0]["reuse"]
        self.assertEqual(reference["source_scope"]["group"], "serve-check")
        self.assertEqual(reference["source_environment"]["os"], payload["environment"]["os"])
        self.assertIn(reference["source_fingerprint"], p.stdout)
        self.assertIn("来源环境", p.stdout)
        self.assertIn("已验证范围", p.stdout)
        self.assertEqual(payload["result"]["counts"]["groups"], 0)

    def test_report_revalidates_the_reuse_chain(self):
        """来源证据事后被篡改时，引用它的记录在报告里降级为不可用。"""
        self.verify("run", "--group", "serve-check", "--phase", "development")
        first = self.repo.latest_run_id()
        self.verify("run", "--group", "serve-check", "--phase", "review")
        second = self.repo.latest_run_id()
        log = self.repo.artifact_dir / "runs" / first / "serve-check.log"
        log.write_text(log.read_text(encoding="utf-8") + "事后补写的一行\n", encoding="utf-8")
        p = self.repo.run_verify("report", "--run", second)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("引用的证据 run %s" % first, p.stdout)
        self.assertIn("不能作为通过证据", p.stdout)
        j = self.repo.run_verify("report", "--run", second, "--json")
        self.assertEqual(j.returncode, 1, j.stdout + j.stderr)
        payload = json.loads(j.stdout)
        self.assertFalse(payload["result"]["usable_as_evidence"])
        self.assertEqual(payload["evidence"]["integrity"], "degraded")
        self.assertFalse(payload["shadow"]["usable_as_evidence"])
        self.assertFalse(payload["shadow"]["comparable"])
        self.assertTrue(any("引用的证据" in item for item in payload["report_validation"]["problems"]))
        # 原始记录不被改写
        record = read_record(self.repo.artifact_dir, second)
        self.assertTrue(record["result"]["usable_as_evidence"])

    def test_report_rechecks_reference_freshness_environment_session_and_scope(self):
        self.repo.write("tests/test_extra.py", UNIT_TOUCH)
        self.repo.commit_all("合成可追溯范围")
        self.verify("run", "unit-related", "tests/test_synth.py", "tests/test_extra.py", "--phase", "development")
        first = self.repo.latest_run_id()
        self.verify("run", "unit-related", "tests/test_synth.py", "tests/test_extra.py", "--phase", "review")
        second = self.repo.latest_run_id()
        source_path = self.repo.artifact_dir / "runs" / first / "record.json"
        original = source_path.read_text(encoding="utf-8")
        for change in ("freshness", "environment", "session", "scope", "policy", "snapshot", "host-state"):
            with self.subTest(change=change):
                payload = json.loads(original)
                if change == "freshness":
                    payload["ended_at"] = (
                        datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=25)
                    ).isoformat()
                elif change == "environment":
                    payload["environment"]["os"]["system"] = "synthetic-other-os"
                elif change == "session":
                    payload["context"]["session"] = {"id": "synthetic-other-session"}
                elif change == "scope":
                    payload["context"]["selectors_effective"] = ["tests/test_synth.py"]
                elif change == "snapshot":
                    payload["input"]["at_start"]["fingerprint"] = "sha256:" + "0" * 64
                elif change == "host-state":
                    payload["groups"][0]["resources"] = ["host-state"]
                else:
                    payload["reuse"]["policy_version"] = 0
                source_path.write_text(json.dumps(payload), encoding="utf-8")
                report = self.repo.run_verify("report", "--run", second, "--json")
                self.assertEqual(report.returncode, 1, report.stdout + report.stderr)
                self.assertEqual(json.loads(report.stdout)["evidence"]["integrity"], "degraded")
        source_path.write_text(original, encoding="utf-8")

    def test_signal_during_reuse_planning_aborts_without_running_groups(self):
        policy = self.repo.path / "verify_evidence.py"
        source = policy.read_text(encoding="utf-8")
        marker = '    context = record.get("context") or {}\n'
        self.assertIn(marker, source)
        policy.write_text(
            source.replace(marker, '    __import__("signal").raise_signal(__import__("signal").SIGTERM)\n' + marker),
            encoding="utf-8",
        )
        self.repo.commit_all("合成规划期间取消")
        p = self.verify("run", "--group", "serve-check", "--phase", "review")
        self.assertEqual(p.returncode, 128 + signal.SIGTERM, p.stdout + p.stderr)
        record = self.record()
        self.assertEqual(record["state"], "aborted")
        self.assertFalse(record["result"]["usable_as_evidence"])
        self.assertIsNotNone(record["reuse"])
        self.assertEqual(self.trace(self.serve_touch), 0)

    def test_cyclic_evidence_reference_is_unusable_without_crashing(self):
        self.verify("run", "--group", "serve-check", "--phase", "development")
        first = self.repo.latest_run_id()
        self.verify("run", "--group", "serve-check", "--phase", "review")
        second = self.repo.latest_run_id()
        source_path = self.repo.artifact_dir / "runs" / first / "record.json"
        payload = json.loads(source_path.read_text(encoding="utf-8"))
        payload["groups"][0].update(outcome="reused", reuse={"source_run_id": second})
        source_path.write_text(json.dumps(payload), encoding="utf-8")
        report = self.repo.run_verify("report", "--run", second, "--json")
        self.assertEqual(report.returncode, 1, report.stdout + report.stderr)
        self.assertIn("循环", report.stdout)
        self.assertFalse(json.loads(report.stdout)["result"]["usable_as_evidence"])

    # -- 降级 -----------------------------------------------------------------

    def test_broken_policy_module_disables_reuse(self):
        self.verify("run", "--group", "serve-check", "--phase", "development")
        self.repo.write("verify_evidence.py", "raise RuntimeError('合成损坏')\n")
        p = self.verify("run", "--group", "serve-check", "--phase", "review")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = self.record()
        self.assertFalse(record["reuse"]["enabled"])
        self.assertIn("加载失败", record["reuse"]["reason"])
        self.assertEqual(self.decision(record, "serve-check")["decision"], "run")
        self.assertEqual(self.trace(self.serve_touch), 2)

    def test_first_run_without_any_records_executes_everything(self):
        p = self.verify("run", "--group", "serve-check", "--phase", "development")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = self.record()
        self.assertTrue(record["reuse"]["enabled"])
        item = self.decision(record, "serve-check")
        self.assertEqual(item["decision"], "run")
        self.assertIn("没有可引用的已有记录", item["reason"])
        self.assertEqual(item["attempts"], [])


class ParallelUnitTests(VerifyEntryTestCase):
    def prepare_parallel_suite(self, extra=""):
        for index in range(7):
            self.repo.write(
                "tests/test_unclassified_%s.py" % index, UNIT_PASS.replace("AlphaTests", "Unclassified%sTests" % index)
            )
        self.repo.write("tests/test_handoff_i18n.py", UNIT_PASS + extra)
        self.repo.commit_all("合成并行验证集合")

    @unittest.skipUnless(hasattr(os, "fork"), "Windows 首期串行执行，不启动 fork 并行 worker")
    def test_complete_scope_and_unknown_modules_are_preserved(self):
        self.prepare_parallel_suite()
        result = self.repo.run_verify("run", "--no-reuse")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        group = record["groups"][0]
        self.assertEqual(group["counts"]["cases"], 28)
        self.assertEqual(group["counts"]["passed"], 28)
        self.assertEqual(len({case["id"] for case in group["cases"]}), 28)
        execution = group["execution"]
        self.assertEqual(execution["jobs"], 3)
        self.assertEqual({item["id"] for item in execution["workers"]}, {"serial", "independent-1", "independent-2"})
        serial_ids = [case["id"] for case in group["cases"] if "unclassified" in case["id"]]
        self.assertEqual(len(serial_ids), 21, "新模块全部进入串行任务，不能漏掉")

    @unittest.skipUnless(hasattr(os, "fork"), "Windows 首期串行执行，不启动 fork 并行 worker")
    def test_failed_worker_preserves_original_failure_and_counts(self):
        self.prepare_parallel_suite()
        path = self.repo.path / "tests/test_handoff_i18n.py"
        path.write_text(UNIT_PASS.replace("1 + 1, 2", "1 + 1, 3"), encoding="utf-8")
        result = self.repo.run_verify("run", "--no-reuse")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(record["result"]["outcome"], "failed")
        self.assertEqual(record["groups"][0]["counts"]["failed"], 1)
        self.assertEqual(record["groups"][0]["counts"]["passed"], 27)

    @unittest.skipUnless(hasattr(os, "fork"), "Windows 首期串行执行，不启动 fork 并行 worker")
    def test_killed_worker_leaves_unusable_evidence_instead_of_false_success(self):
        self.prepare_parallel_suite()
        self.repo.write(
            "tests/test_handoff_i18n.py",
            "import unittest, os, signal\n"
            "class KilledTests(unittest.TestCase):\n"
            "    def test_killed(self): os.kill(os.getpid(), signal.SIGKILL)\n",
        )
        result = self.repo.run_verify("run", "--no-reuse")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertFalse(record["result"]["usable_as_evidence"])
        self.assertNotEqual(record["groups"][0]["outcome"], "passed")

    def test_explicit_serial_fallback_runs_the_same_cases(self):
        self.prepare_parallel_suite()
        result = self.repo.run_verify("run", "--no-reuse", extra_env={"AE_VERIFY_SERIAL": "1"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(record["groups"][0]["counts"]["cases"], 28)
        self.assertNotIn("execution", record["groups"][0])
        self.assertEqual(record["environment"]["config_summary"]["verification_execution"], "serial")

    def test_browser_signal_exit_codes_keep_the_actual_signal(self):
        signals = [
            sig
            for sig in (signal.SIGTERM, getattr(signal, "SIGHUP", None), getattr(signal, "SIGBREAK", None))
            if sig is not None
        ]
        for sig in signals:
            with self.subTest(signal=sig):
                stub = BROWSER_STUB.replace("sys.exit(1 if failed else 0)", "sys.exit(%s)" % (128 + sig))
                self.repo.write("tests/e2e_browser.py", stub, executable=True)
                result = self.repo.run_verify("run", "--group", "browser", "--no-reuse")
                self.assertEqual(result.returncode, 128 + sig, result.stdout + result.stderr)
                record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
                self.assertEqual(record["groups"][0]["outcome"], "interrupted")
                self.assertEqual(record["groups"][0]["signal"], signal.Signals(sig).name)
                self.assertFalse(record["result"]["usable_as_evidence"])

    @unittest.skipUnless(hasattr(os, "fork"), "Windows 首期串行执行，不启动 fork 并行 worker")
    def test_cancellation_preserves_the_actual_unittest_failure_from_a_worker(self):
        self.prepare_parallel_suite()
        # 正常路径只按失败证据同步；较长上限仅在夹具故障时防止遗留无限等待。
        self.repo.write(
            "tests/test_unclassified_0.py",
            "import time, unittest\n"
            "class WaitingTests(unittest.TestCase):\n"
            "    def test_wait(self):\n"
            "        deadline = time.monotonic() + 60\n"
            "        while time.monotonic() < deadline: time.sleep(.01)\n",
        )

        def cancel_run(process):
            if process.poll() is None:
                process.terminate()  # 让入口先回收自己登记的子进程。
            try:
                process.communicate(timeout=20)
            except subprocess.TimeoutExpired:
                _reap(process)

        # 注入调度延迟模拟高负载；同步条件始终是失败记录已落盘，不是等待若干秒。
        for delay in (0.0, 0.3, 1.0):
            with self.subTest(worker_delay=delay):
                self.repo.write(
                    "tests/test_handoff_i18n.py",
                    "import time, unittest\n"
                    "class PartialTests(unittest.TestCase):\n"
                    "    def test_a_original_failure(self):\n"
                    "        time.sleep(%r)\n"
                    "        self.fail('original synthetic failure')\n" % delay,
                )
                worker_temp = Path(self.temp.name) / ("worker-temp-%s" % delay)
                worker_temp.mkdir()
                env = self.repo.git_env
                env.pop("AE_HELD_LOCKS", None)
                env.pop("AE_VERIFY_DIR", None)
                env.update(
                    AE_LOCK_DIR=str(self.test_lock_dir),
                    AE_HOME=str(Path(self.temp.name) / "ledger"),
                    TMPDIR=str(worker_temp),
                )
                wrapper = subprocess.Popen(
                    [sys.executable, str(self.repo.path / "verify.py"), "run", "--no-reuse"],
                    cwd=self.repo.path,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    start_new_session=True,
                )
                self.addCleanup(cancel_run, wrapper)
                persisted_failure = False
                deadline = time.monotonic() + 30
                while wrapper.poll() is None and time.monotonic() < deadline:
                    # 只在本次合成运行的临时目录中观察工作进程已经写出的证据。
                    for result_path in worker_temp.rglob("*.json"):
                        try:
                            payload = json.loads(result_path.read_text())
                        except (OSError, ValueError):
                            continue
                        persisted_failure = any(
                            case.get("id", "").endswith("test_a_original_failure") and case.get("status") == "failed"
                            for case in payload.get("cases", [])
                        )
                        if persisted_failure:
                            break
                    if persisted_failure:
                        break
                    time.sleep(0.01)
                self.assertTrue(persisted_failure, "必须先观察到工作进程已落盘的原始失败再取消")
                wrapper.terminate()
                out, err = wrapper.communicate(timeout=30)
                self.assertEqual(wrapper.returncode, 143, out + err)
                record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
                self.assertEqual(record["result"]["outcome"], "interrupted")
                self.assertFalse(record["result"]["usable_as_evidence"])
                self.assertEqual(record["groups"][0]["execution"]["jobs"], 3)
                failure = next(
                    (case for case in record["groups"][0]["cases"] if case["id"].endswith("test_a_original_failure")),
                    None,
                )
                self.assertIsNotNone(failure, json.dumps(record, ensure_ascii=False))
                self.assertEqual(failure["status"], "failed")
                self.assertIn(
                    "original synthetic failure",
                    (self.repo.artifact_dir / "runs" / record["run_id"] / "unit.log").read_text(encoding="utf-8"),
                )


class WindowsVerificationContractTests(VerifyEntryTestCase):
    """验证入口在无 fork / 非 POSIX 信号环境下保持串行执行、准确环境摘要与正常收尾。"""

    def test_abort_reaps_job_even_after_its_root_has_exited(self):
        import unittest.mock as mock
        import verify

        ctx = verify.RunContext("job-reap", self.repo.artifact_dir, None, None, True)
        proc = mock.Mock(pid=12345)
        proc.poll.return_value = 0
        proc.wait.return_value = 0
        entry = ctx.registry.register(proc, "synthetic", job=42)
        with (
            mock.patch.object(verify.os, "name", "nt"),
            mock.patch.object(verify, "_win32_job_active_processes", side_effect=[1, 1, 0]),
            mock.patch.object(verify, "_terminate_win32_job", return_value=True) as terminate,
            mock.patch.object(verify, "_close_win32_job") as close,
            mock.patch.object(ctx, "save_children"),
            mock.patch.object(verify.time, "sleep"),
        ):
            ctx.abort(signal.SIGTERM)
        terminate.assert_called_once_with(42)
        close.assert_called_once_with(entry)
        self.assertTrue(entry["reaped"])

    def test_job_query_failure_keeps_child_unreaped_and_handle_open(self):
        import unittest.mock as mock
        import verify

        ctx = verify.RunContext("job-unknown", self.repo.artifact_dir, None, None, True)
        proc = mock.Mock(pid=12345)
        proc.poll.return_value = 0
        proc.wait.return_value = 0
        entry = ctx.registry.register(proc, "synthetic", job=42)
        with (
            mock.patch.object(verify.os, "name", "nt"),
            mock.patch.object(verify, "_win32_job_active_processes", return_value=None),
            mock.patch.object(verify, "_terminate_win32_job", return_value=True),
            mock.patch.object(verify, "KILL_GRACE_SECONDS", 0),
            mock.patch.object(verify, "_close_win32_job") as close,
            mock.patch.object(ctx, "save_children"),
        ):
            ctx.abort(signal.SIGTERM)
        close.assert_not_called()
        self.assertFalse(entry["reaped"])
        self.assertEqual(entry["job"], 42)
        self.assertTrue(ctx.notes)

    @unittest.skipUnless(os.name == "nt", "需要真实 Windows Job Object")
    def test_windows_abort_and_timeout_reap_sigbreak_ignoring_descendants(self):
        import unittest.mock as mock
        import verify

        for mode in ("abort", "timeout"):
            with self.subTest(mode=mode):
                root = Path(self.temp.name) / mode
                root.mkdir()
                release = root / "spawn"
                child_ready = root / "child-ready"
                child_code = (
                    "import os, signal, time\nfrom pathlib import Path\n"
                    "signal.signal(signal.SIGBREAK, signal.SIG_IGN)\n"
                    f"Path({str(child_ready)!r}).write_text(str(os.getpid()))\n"
                    "time.sleep(60)\n"
                )
                script = root / "tree.py"
                script.write_text(
                    "import signal, subprocess, sys, time\nfrom pathlib import Path\n"
                    "signal.signal(signal.SIGBREAK, lambda *_: sys.exit(0))\n"
                    f"while not Path({str(release)!r}).exists(): time.sleep(0.01)\n"
                    f"subprocess.Popen([sys.executable, '-c', {child_code!r}], "
                    "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                    "time.sleep(60)\n",
                    encoding="utf-8",
                )
                ctx = verify.RunContext(mode, root / "artifacts", 2, None, True)
                ctx.run_dir.mkdir(parents=True)
                real_assign = verify._assign_win32_job

                def assign_then_spawn(proc):
                    job = real_assign(proc)
                    self.assertIsNotNone(job, "必须实际建立 Job 后才允许创建后代")
                    release.touch()
                    deadline = time.monotonic() + 10
                    while not child_ready.exists() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue(child_ready.exists(), "后代已安装 SIGBREAK 忽略处理器")
                    return job

                outsider = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
                self.addCleanup(_reap, outsider)
                try:
                    if mode == "abort":
                        proc = subprocess.Popen(
                            [sys.executable, str(script)], creationflags=subprocess.CREATE_NEW_PROCESS_GROUP
                        )
                        self.addCleanup(_reap, proc)
                        job = assign_then_spawn(proc)
                        ctx.registry.register(proc, "synthetic", job=job)
                        ctx.abort(signal.SIGBREAK)
                    else:
                        group = verify.Group(
                            name="synthetic",
                            title="Synthetic",
                            purpose="Synthetic",
                            argv=[sys.executable, str(script)],
                            equivalent="synthetic",
                            counter="log",
                            resources=("host-state",),
                        )
                        handle = mock.Mock(waited_seconds=0.0)
                        handle.file_descriptors.return_value = ()

                        def check_before_unlock(_handle):
                            self.assertFalse(pid_alive(int(child_ready.read_text())), "释放资源锁前后代必须已经退出")

                        with (
                            mock.patch.object(verify, "_assign_win32_job", side_effect=assign_then_spawn),
                            mock.patch.object(verify.host_isolation, "acquire", return_value=handle),
                            mock.patch.object(verify.host_isolation, "release", side_effect=check_before_unlock),
                        ):
                            result = verify.execute_group(group, ctx)
                        self.assertEqual(result["outcome"], "timeout")
                    self.assertFalse(pid_alive(int(child_ready.read_text())))
                    self.assertTrue(ctx.registry.entries[0]["reaped"])
                    self.assertIsNone(outsider.poll(), "未登记的进程不得被回收")
                finally:
                    for entry in ctx.registry.entries:
                        if entry.get("job"):
                            verify._terminate_win32_job(entry["job"])
                            verify._close_win32_job(entry)

    def test_missing_fork_forces_serial_execution_and_records_serial_summary(self):
        for index in range(7):
            self.repo.write(
                "tests/test_serial_extra_%s.py" % index, UNIT_PASS.replace("AlphaTests", "SerialExtra%sTests" % index)
            )
        self.repo.write("tests/test_handoff_i18n.py", UNIT_PASS)
        self.repo.commit_all("合成无 fork 串行验证集合")
        injection = Path(self.temp.name) / "no-fork"
        injection.mkdir()
        (injection / "sitecustomize.py").write_text(
            "import os\nif hasattr(os, 'fork'):\n    delattr(os, 'fork')\n",
            encoding="utf-8",
        )
        p = self.repo.run_verify("run", "--no-reuse", extra_env={"PYTHONPATH": str(injection)})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        self.assertEqual(record["environment"]["config_summary"]["verification_execution"], "serial")
        self.assertNotIn("execution", record["groups"][0])
        self.assertEqual(record["groups"][0]["counts"]["cases"], 28)
        self.assertEqual(record["groups"][0]["counts"]["passed"], 28)

    def test_classify_group_tolerates_missing_sighup(self):
        import unittest.mock as mock
        import verify

        group = verify.build_groups()["browser"]
        original = getattr(signal, "SIGHUP", None)
        if original is not None:
            with mock.patch.object(verify.signal, "SIGHUP", None, create=True):
                # 触发 hasattr/getattr 保护，不应因 SIGHUP 为 None 报 TypeError/AttributeError
                outcome, code = verify.classify_group(
                    group,
                    128 + int(signal.SIGINT),
                    False,
                    {"total": 1, "passed": 0, "failed": 0},
                    None,
                    None,
                    False,
                )
        else:
            outcome, code = verify.classify_group(
                group,
                128 + int(signal.SIGINT),
                False,
                {"total": 1, "passed": 0, "failed": 0},
                None,
                None,
                False,
            )
        self.assertEqual(outcome, verify.INTERRUPTED)
        self.assertEqual(code, 128 + int(signal.SIGINT))

    def test_isolation_mechanism_matches_platform(self):
        p = self.repo.run_verify("run", "--group", "serve-check", "--quiet")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        record = read_record(self.repo.artifact_dir, self.repo.latest_run_id())
        expected = "win32-share-lock" if os.name == "nt" else "flock"
        self.assertEqual(record["environment"]["isolation"]["mechanism"], expected)

    def test_e2e_servers_tolerates_missing_sighup_and_pthread_sigmask(self):
        probe = (
            "import signal, sys\n"
            "for attr in ('SIGHUP', 'pthread_sigmask'):\n"
            "    if hasattr(signal, attr):\n"
            "        delattr(signal, attr)\n"
            "sys.path.insert(0, %r)\n"
            "import e2e_servers\n"
            "cleanup = e2e_servers.TestCleanup()\n"
            "e2e_servers.install(cleanup)\n"
            "with e2e_servers._signals_deferred():\n"
            "    pass\n"
        ) % str(ROOT / "tests")
        result = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_windows_command_resolution_expands_bare_tool_name(self):
        import unittest.mock as mock
        import verify

        with (
            mock.patch.object(verify.os, "name", "nt"),
            mock.patch.object(verify.shutil, "which", return_value=r"C:\synth\bin\uv.cmd") as which_mock,
        ):
            argv = verify._resolve_command_argv(["uv", "run", "tests/e2e_browser.py"], {"PATH": r"C:\synth\bin"})
        self.assertEqual(argv, [r"C:\synth\bin\uv.cmd", "run", "tests/e2e_browser.py"])
        which_mock.assert_called_once_with("uv", path=r"C:\synth\bin")

    def test_windows_interruptible_wait_polls_in_bounded_slices(self):
        import unittest.mock as mock
        import verify

        calls = []

        class FakeProc:
            args = ["uv"]

            def wait(self, timeout=None):
                calls.append(timeout)
                if len(calls) < 3:
                    raise subprocess.TimeoutExpired(self.args, timeout)
                return 0

            def poll(self):
                return None

        with mock.patch.object(verify.os, "name", "nt"):
            code = verify._wait_process(FakeProc(), timeout=None)
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(t is not None and t <= 0.15 for t in calls))

        class StuckProc:
            args = ["uv"]

            def wait(self, timeout=None):
                raise subprocess.TimeoutExpired(self.args, timeout)

            def poll(self):
                return None

        with mock.patch.object(verify.os, "name", "nt"):
            with self.assertRaises(subprocess.TimeoutExpired):
                verify._wait_process(StuckProc(), timeout=0.05)

    def test_artifact_root_resolves_nonexistent_relative_path_to_absolute(self):
        import unittest.mock as mock
        import verify

        old_cwd = os.getcwd()
        outside = Path(self.temp.name) / "outside-rel"
        outside.mkdir()
        os.chdir(outside)
        try:
            real_resolve = Path.resolve

            def python39_win_resolve(path_self, strict=False):
                # 模拟 Windows Python 3.9 Path.resolve() 对不存在路径返回相对路径的缺陷
                if not path_self.exists():
                    return path_self
                return real_resolve(path_self, strict=strict)

            with mock.patch.object(Path, "resolve", python39_win_resolve):
                resolved = verify.artifact_root("evidence-out")
            self.assertTrue(resolved.is_absolute())
            self.assertEqual(resolved, outside.resolve() / "evidence-out")
        finally:
            os.chdir(old_cwd)

    def test_render_report_formats_record_dir_with_os_sep(self):
        import verify

        outside = Path(self.temp.name) / "outside-report" / "evidence-out"
        record = {
            "schema": verify.SCHEMA,
            "run_id": "20261116T000000Z-abc123",
            "result": {"outcome": "passed", "exit_status": 0, "usable_as_evidence": True, "notes": []},
            "context": {"phase": "development", "issue": None, "pr": None, "reason": None},
            "git": {},
            "input": {},
            "environment": {},
            "timing": {},
            "groups": [],
            "evidence": {"integrity": "ok", "record_path": "record.json", "logs": [], "cases": []},
        }
        rendered = verify.render_report(record, root=outside)
        self.assertIn(str(outside / "runs" / record["run_id"]) + os.sep, rendered)

    def test_execute_group_restores_inheritable_false_when_startup_setup_fails(self):
        import unittest.mock as mock
        import verify

        artifact_dir = Path(self.temp.name) / "artifacts"
        ctx = verify.RunContext(
            run_id="20261116T000000Z-abc123",
            artifact_dir=artifact_dir,
            timeout=10,
            echo=lambda _line: None,
            quiet=True,
        )
        ctx.run_dir.mkdir(parents=True)
        group = verify.Group(
            name="unit",
            title="Unit",
            purpose="Synthetic",
            argv=[sys.executable, "-c", "pass"],
            equivalent="python3 -m unittest",
            counter="none",
            requires=(),
        )
        calls = []

        class FakeMsvcrt:
            @staticmethod
            def get_osfhandle(fd):
                if fd == 102:
                    raise OSError("synthetic get_osfhandle failure")
                return fd

        fake_subprocess = mock.MagicMock()
        fake_subprocess.CREATE_NEW_PROCESS_GROUP = 0x200
        fake_subprocess.DEVNULL = subprocess.DEVNULL
        fake_subprocess.PIPE = subprocess.PIPE
        fake_subprocess.STDOUT = subprocess.STDOUT
        fake_subprocess.STARTUPINFO = mock.MagicMock()

        with (
            mock.patch("verify.os.name", "nt"),
            mock.patch("verify.os.set_inheritable", side_effect=lambda fd, flag: calls.append((fd, flag))),
            mock.patch.dict(sys.modules, {"msvcrt": FakeMsvcrt}),
            mock.patch.object(verify, "subprocess", fake_subprocess),
        ):
            with self.assertRaises(OSError):
                verify._execute_group_body(group, ctx, lock_fds=(101, 102))
        self.assertEqual(calls, [(101, True), (102, True), (101, False), (102, False)])


if __name__ == "__main__":
    unittest.main()
