"""开发与 CI 只读试行。输入限 Git 跟踪文件，诊断从不回显源码或工具原始输出。"""

from __future__ import annotations

import ast
import hashlib
import importlib
import json
import os
import platform
import re
import subprocess
import sys
import sysconfig
import time
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path, PurePosixPath

SCHEMA = "ae-text-trial/1"
VERSION = "1"
SKILL = "skill/annotation-everything/"
EVAL = SKILL + "evals/"
KINDS = {
    "py": "python",
    "md": "markdown",
    "html": "html",
    "css": "css",
    "js": "javascript",
    "cjs": "javascript",
    "tsx": "tsx",
    "json": "json",
    "jsonl": "jsonl",
    "yaml": "yaml",
    "yml": "yaml",
    "toml": "toml",
    "sh": "shell",
    "xml": "xml",
    "svg": "svg",
}
EXCLUDED_DIRS = {
    ".verify",
    ".ae-home",
    ".snapshots",
    ".git",
    ".worktrees",
    "node_modules",
    ".venv",
    "test-results",
    "playwright-report",
    "build",
    "dist",
    "vault",
    "materials",
    "reviews",
    "material",
    ".claude",
    ".codegraph",
    ".zcode",
    "private",
    "user-materials",
    "__pycache__",
}
PRIVATE_NAMES = {
    "notes.json",
    "notes.jsonl",
    "report-record.json",
    "review.json",
    "skills.json",
    "handoff.json",
    "events.jsonl",
}
NON_TEXT = ("binary", "unknown", "excluded")
SPECIALISTS = {
    "verify_text_web": {"html", "css", "javascript", "tsx", "markdown", "svg", "xml"},
    "verify_text_config": {"json", "jsonl", "yaml", "toml", "shell", "git"},
}
BYTE_INVENTORY = "fixtures/verify-text-bytes.json"


def classify(path: str) -> tuple[str, str, str]:
    """返回类别、用途、保护原因。空保护原因亦不授予写入权限。"""
    p = PurePosixPath(path)
    name = p.name
    # 隔离路径在大小写不敏感的文件系统中仍须生效。合成样例的放行保持精确匹配。
    folded = path.casefold()
    suffix = p.suffix[1:].lower()
    sample = path.startswith(("fixtures/", "tests/fixtures/")) or bool(re.fullmatch(EVAL + r"[^/]+/files/.+", path))
    if (
        p.is_absolute()
        or ".." in p.parts
        or "\\" in path
        or not path.isprintable()
        or any(
            d.endswith("-workspace") or d in EXCLUDED_DIRS and not (sample and d == "materials")
            for d in PurePosixPath(folded).parts
        )
        or name.casefold().startswith((".env", ".annotation-"))
        or (not sample and name.casefold() in PRIVATE_NAMES)
        or suffix in "pdf doc docx xls xlsx ppt pptx csv tsv key pem mp4 mov".split()
    ):
        return "excluded", "隔离", "生成目录、敏感材料或异常路径，不读内容"
    if suffix in ("png", "jpg", "jpeg", "gif", "gz", "zip", "webp", "ico"):
        return "binary", "资源", "二进制"
    if name in ("LICENSE", "NOTICE"):
        return "license", name, "许可原文与副本须同步"
    if name in (".gitignore", ".gitattributes", ".git-blame-ignore-revs"):
        return "git", name, "规则顺序和空白有意义"
    if path.startswith("fixtures/show-baseline/") and suffix == "txt":
        return "golden", "show 输出", "逐字基准"
    if path.startswith("tools/git-hooks/"):
        return "shell", "Git 钩子", "保留解释器、权限和字面量"
    kind = KINDS.get(suffix)
    if not kind:
        return "unknown", "用途待核实", "未注册类型，禁止自动写入"
    if path.startswith("tests/fixtures/video/"):
        return kind, "嵌套视频工程", "只读样例，禁止执行入口"
    if name == "viewer_template.html":
        return kind, "对照页模板", "插值及内嵌脚本"
    if kind == "jsonl":
        return kind, "历史事件", "按行保留顺序与字节"
    if (
        "/files/review/" in folded
        or folded.startswith("docs/verify/samples/")
        or folded == "docs/verify/text-baseline.json"
    ):
        return kind, "生成快照", "专用流程再生成"
    if "/graders/" in path:
        return kind, "判分标准", "保留判分条件"
    if name == "SKILL.md" or "/references/" in path and kind == "markdown":
        return kind, "技能指引", "示例和指令"
    if name.startswith("script.") and kind == "markdown":
        return kind, "讲稿", "保留页头和换行"
    if path == EVAL + "verify-structure-and-visual/files/materials/report-draft.html":
        return kind, "预设溢出反例", "保留已知视觉缺陷"
    if sample or folded.startswith(("fixtures/", "tests/fixtures/")):
        return kind, "合成样例", "合成输入与反例保留原样"
    if path.startswith(SKILL + "scripts/") or path == "ae.py":
        return kind, "AE 运行脚本", ""
    if path.startswith("tests/") and kind == "javascript":
        return kind, "CommonJS 测试替身", "不得运行待检脚本"
    if path.startswith(".github/workflows/"):
        return kind, "Actions", "表达式与脚本"
    if path.startswith(".github/ISSUE_TEMPLATE/"):
        return kind, "issue 表单", "字段与块文本"
    if folded.startswith(EVAL):
        return kind, "评测", "保留预期行为"
    if "/locales/" in path:
        return kind, "词典", "保留占位符"
    if "/word-taskpane/" in path:
        return kind, "Word 窗格", "清单及资源引用"
    if kind == "svg":
        return kind, "双语头图" if path.startswith("docs/assets/banner.") else "SVG 图形", "保留坐标、文本和 ID"
    if kind in ("xml", "shell", "tsx"):
        return kind, "结构或原样文本", "只读核实语义"
    return kind, "说明文档" if kind == "markdown" else "项目文件", ""


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def issue_fingerprint_v1(row):
    identity = [row[k] for k in ("path", "kind", "purpose", "rule", "fragment", "version", "context")]
    return _hash(json.dumps(identity).encode())


def _fragments(kind, text):
    if kind == "html":
        for m in re.finditer(r"<(script|style)\b[^>]*>", text, re.I):
            yield {
                "kind": "css" if m[1].lower() == "style" else "javascript",
                "line": text.count("\n", 0, m.start()) + 1,
            }
    elif kind == "markdown":
        fence = ""
        for line, raw in enumerate(text.splitlines(), 1):
            if fence:
                if re.fullmatch(r" {0,3}" + re.escape(fence) + re.escape(fence[0]) + r"*\s*", raw):
                    fence = ""
                continue
            match = re.match(r" {0,3}(`{3,}|~{3,})\s*([\w-]*)", raw)
            if not match:
                continue
            fence, tag = match[1], match[2].lower()
            if tag in ("python", "python3", "py"):
                yield {"kind": "python", "line": line}
            elif tag in ("js", "javascript", "css", "html"):
                yield {"kind": KINDS.get(tag, tag), "line": line}


def scan(root: Path, *, specialists=True, only_tools=None, only_kinds=None) -> dict:
    """同一轮中每个主文件仅计一次。所有规则共用同一份只读输入。"""

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.PIPE).decode("utf-8")

    started_scan = time.perf_counter()
    root = root.resolve()
    kinds = sorted(set(KINDS.values()) | {"golden", "git", "license", *NON_TEXT})
    if only_kinds is not None and (
        only_tools != {"text"} or not only_kinds or not set(only_kinds) <= set(kinds) - set(NON_TEXT)
    ):
        raise ValueError("按类型检查仅支持已登记的基础文本类型")
    coverage = {k: {"total": 0, "executed": 0, "seconds": 0.0} for k in kinds}
    rows = []
    files = {}
    commit = git("rev-parse", "HEAD").strip()
    ignored = set(git("ls-files", "-ci", "-z", "--exclude-per-directory=.gitignore").split("\0"))
    tracked = set(git("ls-files", "-z").split("\0")) - {""}
    for path in sorted(tracked):
        start = time.perf_counter()
        kind, purpose, protection = classify(path)
        if path in ignored:
            kind, purpose, protection = "excluded", "隔离", "强制跟踪的忽略文件，不读内容"
        if only_kinds is not None and kind not in only_kinds:
            continue
        row = {"kind": kind, "purpose": purpose, "protection": protection}
        rows.append(row)
        coverage[kind]["total"] += 1
        if kind != "excluded":
            row["path"] = path
        if kind in NON_TEXT:
            continue
        full = root / path
        try:
            if any(p.is_symlink() for p in [full, *full.parents]) or not full.is_file():
                raise OSError
            raw = full.read_bytes()
            files[path] = raw.decode("utf-8")
            row["sha256"] = _hash(raw)
            row["fragments"] = list(_fragments(kind, files[path]))
        except (OSError, UnicodeError):
            row["reason"] = "无法读取常规 UTF-8 文件，检查链接、编码和版本"
        coverage[kind]["seconds"] += time.perf_counter() - start

    issues = []
    by_path = {row["path"]: row for row in rows if row.get("path")}
    python = [
        path
        for path in files
        if by_path[path]["kind"] == "python"
        or (by_path[path]["kind"] == "markdown" and any(f["kind"] == "python" for f in by_path[path]["fragments"]))
    ]
    tools = {"python": platform.python_version(), "text": VERSION}

    tool = "text"
    source_lines = {}

    def report(path, rule, message, line=1, severity="error", version=VERSION, fragment=""):
        row = by_path[path]
        if path not in source_lines:
            source_lines[path] = files.get(path, "").split("\n")
        lines = source_lines[path]
        context = _hash(lines[max(0, min(len(lines), line) - 1)].encode())
        issue = {
            "path": path,
            "kind": row["kind"],
            "purpose": row["purpose"],
            "rule": rule,
            "tool": tool,
            "message": message,
            "line": line,
            "severity": severity,
            "version": version,
            "context": context,
            "fragment": fragment,
            "elapsed_seconds": round(time.perf_counter() - started_scan, 6),
        }
        issue["fingerprint"] = issue_fingerprint_v1(issue)
        issues.append(issue)

    tool_root = Path(__file__).resolve().parent
    if only_kinds is not None:
        # 仅 _basic 的按类检查不核对字节清单。完整试行与依赖该清单的规则仍走原路径。
        reference = {}
    elif tool_root == root:
        if BYTE_INVENTORY not in files:
            raise ValueError("受保护字节清单不可用")
        reference = json.loads(files[BYTE_INVENTORY])
        if not isinstance(reference, dict):
            raise ValueError("受保护字节清单格式错误")
        for name in sorted(reference.keys() - files.keys()):
            kind, purpose, protection = classify(name)
            if name in ignored or kind in NON_TEXT:
                report(
                    BYTE_INVENTORY, "protected.excluded", "受保护条目已隔离，请核查清单与忽略规则", severity="blocked"
                )
            elif name not in tracked:
                by_path[name] = dict(kind=kind, purpose=purpose, protection=protection)
                report(name, "protected.missing", "受保护文件不在跟踪清单，核对删除或改名", severity="blocked")
            else:
                report(name, "protected.unreadable", "受保护文件无法读取，恢复原件并核对编码", severity="blocked")
    else:
        # 独立片段只按固定开发清单校验已有项，不要求合成仓库包含整个项目。
        reference = json.loads((tool_root / BYTE_INVENTORY).read_text(encoding="utf-8"))
    for path, text in files.items():
        kind = by_path[path]["kind"]
        start = time.perf_counter()
        if (
            only_kinds is None
            and (kind in ("golden", "license") or path in reference)
            and reference.get(path) != by_path[path]["sha256"]
        ):
            line = 1
            try:
                old = git("show", "HEAD:" + path)
            except (subprocess.CalledProcessError, UnicodeError):
                old = ""
            if _hash(old.encode()) == reference.get(path):
                line = next(
                    (i for i, (a, b) in enumerate(zip(old.split("\n"), text.split("\n")), 1) if a != b),
                    min(old.count("\n"), text.count("\n")) + 1,
                )
            report(path, "protected.bytes", "按专用流程核对基准、许可原文与副本或重新生成快照", line)
        if only_kinds is None and path == EVAL + "verify-structure-and-visual/files/materials/report-draft.html":
            overflow = re.search(r"width:1600px", text)
            if overflow and "width:1280px" in text:
                report(
                    path,
                    "fixture.overflow",
                    "保留已知的画布溢出反例，视觉判定由评测完成",
                    text.count("\n", 0, overflow.start()) + 1,
                    "exception",
                )
            else:
                report(path, "fixture.overflow", "恢复预设溢出反例并核对判分标准")
        for issue in _basic(kind, text):
            report(path, **issue)
        coverage[kind]["seconds"] += time.perf_counter() - start
        coverage[kind]["executed"] += 1

    steps = []
    if python and only_kinds is None:
        start = time.perf_counter()
        for path, issue in runtime_issues(files):
            report(path, **issue)
        if only_tools is None or "ruff" in only_tools:
            from verify import RUFF_VERSION

            tool = "ruff"
            tools[tool] = RUFF_VERSION
            steps = _ruff(root, python, report, RUFF_VERSION)
        coverage["python"]["seconds"] += time.perf_counter() - start
    for name in SPECIALISTS if specialists else ():
        if only_tools is not None and name not in only_tools:
            continue
        # 只接入开发工具自己的显式注册模块，绝不在待检目录中发现或执行插件。
        tool = name
        source = tool_root / (name + ".py")
        try:
            if (tool_root == root and source.name not in files) or source.is_symlink() or not source.is_file():
                raise ImportError
            module = importlib.import_module(name)
            applicable = set(module.KINDS)
            tools[name] = module.VERSION
        except Exception:
            scope = [
                path
                for path in files
                if by_path[path]["kind"] in SPECIALISTS[name]
                or (name == "verify_text_web" and path == SKILL + "scripts/serve.py")
            ]
            steps.append({"tool": name, "files": 0, "blocked": len(scope), "status": "blocked"})
            for path in scope:
                report(path, name, "专项模块加载失败，核对开发工具版本后重跑", severity="blocked")
            continue
        started = time.perf_counter()
        # 批处理只解析已读入的文本，另传允许引用的跟踪资源名，二进制内容仍不读。
        try:
            check = module.check
            if hasattr(module, "prepare"):
                resources = set(files) | {p for p, r in by_path.items() if r["kind"] == "binary"}
                check = module.prepare(files, resources, root, steps) or check
        except Exception:
            check = None
        checked = 0
        failed = 0
        for path, text in files.items():
            kind = by_path[path]["kind"]
            if kind not in applicable and path not in getattr(module, "EXTRA_PATHS", ()):
                continue
            mark = time.perf_counter()
            try:
                if check is None:
                    raise RuntimeError("专项准备失败")
                blocked = False
                for issue in check(path, text, files, root):
                    report(path, version=module.VERSION, **issue)
                    blocked = blocked or issue.get("severity") == "blocked"
                checked += int(not blocked)
                failed += int(blocked)
            except Exception:
                failed += 1
                report(path, name, "专项工具异常，检查开发环境并单独复现", severity="blocked", version=module.VERSION)
            coverage[kind]["seconds"] += time.perf_counter() - mark
        steps.append(
            {"tool": name, "files": checked, "blocked": failed, "seconds": round(time.perf_counter() - started, 6)}
        )

    for kind, counts in coverage.items():
        subset = [it for it in issues if it["kind"] == kind]
        levels = Counter(it["severity"] for it in subset)
        counts.update({s: levels[s] for s in ("error", "warning", "format", "exception")})
        members = [r for r in rows if r["kind"] == kind]
        counts["protected"] = sum(bool(r["protection"]) for r in members)
        blocked = {it["path"] for it in subset if it["severity"] == "blocked"}
        counts["basic_executed"] = counts["executed"]
        counts["executed"] -= len(blocked.intersection(files))
        counts["blocked"] = len(blocked | {r["path"] for r in members if "reason" in r})
        counts["seconds"] = round(counts["seconds"], 6)
    return {
        "schema": SCHEMA,
        **({"basic_kinds": sorted(only_kinds)} if only_kinds is not None else {}),
        "elapsed_seconds": round(time.perf_counter() - started_scan, 6),
        "commit": commit,
        "files": rows,
        "coverage": coverage,
        "tools": tools,
        "steps": steps,
        "input_sha256": _hash(json.dumps(rows, sort_keys=True).encode()),
        "issues": issues,
        "complete": bool(files)
        and not coverage["unknown"]["total"]
        and not any(c["blocked"] for c in coverage.values())
        and not any(step.get("status") in ("blocked", "timeout") for step in steps),
    }


def _issue(rule, message, line=1, severity="error"):
    return dict(rule=rule, message=message, line=line, severity=severity)


def _basic(kind, text):
    if text and not text.endswith("\n"):
        yield _issue("text.final-newline", "核对文件末尾 LF，受保护文件由专用流程处理", text.count("\n") + 1, "format")
    for rule, pattern, message in [
        ("text.conflict", r"(?m)^(?:<<<<<<< |>>>>>>> )", "核对并解决合并冲突"),
        ("text.control", r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "核对不可见控制字符"),
        ("text.eol", r"\r", "按 .gitattributes 核对换行"),
    ]:
        line, start = 1, 0
        for match in re.finditer(pattern, text):
            line += text.count("\n", start, match.start())
            start = match.start()
            yield _issue(rule, message, line)
    if kind in ("xml", "svg"):
        try:
            ET.fromstring(text)
        except ET.ParseError as e:
            yield _issue("xml.parse", "修复 XML 标签或命名空间", e.position[0])
    if kind in ("json", "jsonl"):
        for line, item in enumerate(text.removesuffix("\n").split("\n") if kind == "jsonl" else [text], 1):
            try:
                json.loads(item, object_pairs_hook=list, parse_float=str)
            except json.JSONDecodeError as e:
                yield _issue("json.parse", "修复结构，事件按原有顺序逐行核实", line + e.lineno - 1)


def _ruff(root, python, report, version):
    """显式列出跟踪范围，继续执行两步，解析有误或工具不可用均不得当成零问题。"""
    from verify import resolve_ruff

    ruff, setup = resolve_ruff(os.environ, timeout=30)
    steps = [{"tool": "ruff", "step": "setup", **setup}]
    for name, args in (
        ("check", ["check", "--output-format=json"]),
        ("format", ["format", "--check", "--output-format=json"]),
    ):
        # Ruff 只对 Markdown 里的 Python 围栏提供格式检查，静态步骤跳过这类文件。
        targets = python if name == "format" else [p for p in python if p.lower().endswith(".py")]
        if not targets:
            continue
        started = time.perf_counter()
        code = None
        state = "executed"
        try:
            if ruff is None:
                raise OSError
            proc = subprocess.run(
                [ruff, *args, "--no-cache", "--", *targets], cwd=root, capture_output=True, timeout=60, encoding="utf-8"
            )
            code = proc.returncode
            if code not in (0, 1):
                raise ValueError
            found = json.loads(proc.stdout)
            if not isinstance(found, list) or bool(code) != bool(found):
                raise ValueError
            for issue in found:
                path = Path(issue["filename"]).relative_to(root).as_posix()
                if path not in targets:
                    raise ValueError
                if name == "check":
                    report(
                        path,
                        "ruff." + issue["code"],
                        "按正式 Ruff 规则核对源码",
                        issue["location"]["row"],
                        version=version,
                    )
                else:
                    report(path, "ruff.format", "复查 Ruff 排版差异", issue["location"]["row"], "format", version)
        except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired) as exc:
            state = "timeout" if isinstance(exc, subprocess.TimeoutExpired) else "blocked"
            for path in targets:
                report(
                    path, "ruff." + name, "核实 uv 缓存、锁定版本和诊断输出后重试", severity="blocked", version=version
                )
        steps.append(
            {
                "tool": "ruff",
                "step": name,
                "files": len(targets) if state == "executed" else 0,
                "status": state,
                "exit_code": code,
                "seconds": round(time.perf_counter() - started, 6),
            }
        )
    return steps


def _literal_imports(tree):
    """直接调用按语句顺序检查，函数体等外层作用域的导入收集完再检查。"""
    calls = {}

    class Imports(ast.NodeVisitor):
        def __init__(self, names):
            self.names = names.copy()
            self.functions = []

        def scope(self, body):
            for stmt in body:
                self.visit(stmt)
            for fn in self.functions:
                child = Imports(self.names)
                args = fn.args
                for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
                    if arg:
                        child.names.discard(arg.arg)
                child.scope([fn.body] if isinstance(fn, ast.Lambda) else fn.body)

        def visit_ImportFrom(self, node):
            for alias in node.names:
                if not node.level and (node.module, alias.name) in {
                    ("importlib", "import_module"),
                    ("builtins", "__import__"),
                }:
                    self.names.add(alias.asname or alias.name)
                else:
                    self.names.discard(alias.asname or alias.name)

        def visit_Import(self, node):
            for alias in node.names:
                self.names.discard(alias.asname or alias.name.partition(".")[0])

        def visit_FunctionDef(self, node):
            # 默认参数、装饰器和注解在外层求值，函数形参只能遮蔽函数体中的同名导入。
            self.visit(node.args)
            if not isinstance(node, ast.Lambda):
                for decorator in node.decorator_list:
                    self.visit(decorator)
                if node.returns:
                    self.visit(node.returns)
                self.names.discard(node.name)
            self.functions.append(node)

        visit_AsyncFunctionDef = visit_Lambda = visit_FunctionDef

        def visit_ClassDef(self, node):
            for expr in [*node.decorator_list, *node.bases, *node.keywords]:
                self.visit(expr)
            # 方法的自由变量从类的外层查找。
            child = Imports(self.names)
            for stmt in node.body:
                child.visit(stmt)
            self.functions.extend(child.functions)
            self.names.discard(node.name)

        def visit_Name(self, node):
            if isinstance(node.ctx, (ast.Store, ast.Del)):
                self.names.discard(node.id)

        def is_import(self, expr):
            return (
                isinstance(expr, ast.Name)
                and expr.id in self.names
                or isinstance(expr, ast.Attribute)
                and expr.attr in ("import_module", "__import__")
            )

        def visit_Assign(self, node):
            self.visit(node.value)
            alias = self.is_import(node.value)
            for target in node.targets:
                self.visit(target)
                if alias and isinstance(target, ast.Name):
                    self.names.add(target.id)

        def visit_Call(self, node):
            if self.is_import(node.func):
                target = (
                    node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == "name"), None)
                )
                if isinstance(target, ast.Constant) and isinstance(target.value, str):
                    calls[node] = target.value
            self.generic_visit(node)

    Imports({"import_module", "__import__"}).scope(tree.body)
    return calls


def runtime_issues(files):
    """静态检查 AE 入口和随技能发布的脚本，不导入被测代码。"""
    scripts = SKILL + "scripts/"
    siblings = {PurePosixPath(path).stem for path in files if path.startswith(scripts) and path.endswith(".py")}
    stdlib = getattr(sys, "stdlib_module_names", None)
    if stdlib is None:  # Python 3.9 没有 stdlib_module_names
        lib = Path(sysconfig.get_path("stdlib"))
        stdlib = set(sys.builtin_module_names) | {"winreg", "msvcrt", "fcntl"}
        stdlib.update(p.stem for p in lib.glob("*.py"))
        stdlib.update(p.parent.name for p in lib.glob("*/__init__.py"))
        stdlib.update(p.name.split(".")[0] for p in (lib / "lib-dynload").glob("*"))
    for path, text in files.items():
        if not (path == "ae.py" or path.startswith(scripts) and path.endswith(".py")):
            continue
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError) as exc:
            yield path, _issue("python.parse", "先恢复可解析的 Python 脚本", getattr(exc, "lineno", None) or 1)
            continue
        dynamic = _literal_imports(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            elif node in dynamic:
                names = [dynamic[node]]
            else:
                continue
            for name in names:
                module = name.partition(".")[0]
                if module not in stdlib and module not in siblings:
                    yield path, _issue("python.stdlib", "运行时仅用标准库和随技能交付的模块", node.lineno)


def main():
    try:
        from verify_text_policy import gate

        root = Path(__file__).resolve().parent
        result = scan(root)
        result["policy"] = gate(result, root / "docs/verify/text-baseline.json")
        for decision in result["policy"]["decisions"]:
            print(
                f"规则 {decision['rule']} · {decision['kind'] or '全部'} · {decision['stage']} · "
                f"{decision['status']} {decision.get('recovery', '')}"
            )
        if len(sys.argv) == 2:
            with (Path(sys.argv[1]) / "text-trial.json").open("x", encoding="utf-8") as handle:
                json.dump(result, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
    except (OSError, ValueError, subprocess.SubprocessError):
        print("无法确认跟踪范围、保护清单或报告目录，核对检出与权限后重跑。\n0/1 通过")
        return 1
    coverage = result["coverage"]
    for kind, c in coverage.items():
        print(
            f"{kind:12} 基础执行 {c['basic_executed']}，完成 {c['executed']}/{c['total']}，错误 {c['error']}，提示 {c['warning']}，"
            f"格式 {c['format']}，保护 {c['protected']}，例外 {c['exception']}，受阻 {c['blocked']}，{c['seconds']:.3f} 秒"
        )
    for it in result["issues"]:
        print(f"诊断 {it['path']}:{it['line']} {it['rule']} [{it['severity']}] {it['message']}")
    print(
        f"text-trial.json 共 {len(result['issues'])} 条诊断（含合法例外），"
        f"覆盖{'完整' if result['complete'] else '未完成'}，仅供试行。"
    )
    print(f"试行覆盖检查 {int(result['complete'])}/1 通过")
    return int(not result["complete"])


if __name__ == "__main__":
    sys.exit(main())
