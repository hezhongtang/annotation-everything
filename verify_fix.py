"""本地开发交接。只把已证明独占、等价且幂等的 Ruff 输出写回工作树。"""

from __future__ import annotations

import ast
import difflib
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import tempfile
import time
import tokenize
from pathlib import Path

from verify import RUFF_VERSION, resolve_ruff
from verify_text import classify


def _git(root, *args):
    return subprocess.check_output(
        ["git", "--no-optional-locks", *args], cwd=root, stderr=subprocess.PIPE, timeout=20
    ).decode()


def _ranges(root, baseline):
    def names(*args):
        return set(_git(root, *args).split("\0")) - {""}

    diff = ("diff", "--name-only", "--no-renames", "--no-ext-diff", "-z")
    return {
        "committed": names(*diff, baseline, "HEAD", "--"),
        "staged": names(*diff, "--cached", "--"),
        "unstaged": names(*diff, "--"),
        "untracked": names("ls-files", "-o", "-z", "--exclude-standard"),
    }


def _whitespace(root, baseline, paths, untracked):
    checks = {"staged": ["--cached"], "unstaged": [], "baseline": [baseline]}
    results = {"untracked": {"status": "not_covered", "count": len(untracked)}}
    for name, extra in checks.items():
        if not paths:
            results[name] = None
            continue
        results[name] = subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "--literal-pathspecs",
                "diff",
                "--no-ext-diff",
                "--check",
                *extra,
                "--",
                *paths,
            ],
            cwd=root,
            capture_output=True,
            timeout=20,
        ).returncode
    return results


def _read(path):
    mode = path.lstat()
    if (
        not stat.S_ISREG(mode.st_mode)
        or mode.st_nlink != 1
        or path.resolve() != path
        or mode.st_mode & 0o7000
        or not mode.st_mode & stat.S_IWUSR
    ):
        raise ValueError
    return path.read_bytes(), stat.S_IMODE(mode.st_mode)


def _inspect(root, name, ranges, owned, ignored, head):
    kind, _, protection = classify(name)
    areas = [key for key, paths in ranges.items() if name in paths]
    hidden = name in ignored or kind == "excluded"
    row = {"path": None if hidden else name, "areas": areas, "status": "skipped"}
    if hidden:
        row["reason"] = "隔离或忽略路径，不读内容"
    elif protection or kind != "python":
        row["reason"] = protection or "未批准通用写入"
    elif "staged" in areas or len(areas) != 1 or areas[0] not in ("unstaged", "untracked"):
        row["reason"] = "含暂存、已提交、混合、未变或范围不明的编辑"
    elif name not in owned:
        row["reason"] = "没有本次独占声明"
    else:
        try:
            data, mode = _read(root / name)
            digest = hashlib.sha256(data).hexdigest()
            start = "new"
            if "unstaged" in areas:
                start = hashlib.sha256(_git(root, "show", head + ":" + name).encode()).hexdigest()
            row["eol"] = {"cr": data.count(b"\r"), "lf": data.count(b"\n"), "final_lf": data.endswith(b"\n")}
            if (start, digest) != owned[name]:
                row["reason"] = "本次独占摘要已失效，核实其他编辑"
            elif re.search(rb"\{\{|\{%|\$\{|__[A-Z][A-Z0-9_]*__|%\([^)]+\)|@@|\r", data):
                row["reason"] = "含占位符或特殊行尾"
            else:
                row.update(status="eligible", before=digest, mode=mode)
                return row, data
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            row["reason"] = "非常规、不可写或已删除的文件"
    return row, None


def _meaning(data):
    # 对字面量、注释和有效 token 也做核对，避免同 AST 的字符串或指令改写。
    source = data.decode("utf-8")
    ignored = {tokenize.NEWLINE, tokenize.NL, tokenize.INDENT, tokenize.DEDENT}
    tokens = [
        (t.type, t.string, t.start[0] if t.type == tokenize.COMMENT else None)
        for t in tokenize.tokenize(io.BytesIO(data).readline)
        if t.type not in ignored
    ]
    return ast.dump(ast.parse(source, type_comments=True)), tokens


def _apply(root, row, data, ruff, baseline, head):
    name = row["path"]
    path = root / name
    row["steps"] = []

    def invoke(step, args, source):
        started = time.monotonic()
        record = {"step": step, "exit_code": None}
        row["steps"].append(record)
        try:
            proc = subprocess.run(
                [
                    ruff,
                    *args,
                    "--no-cache",
                    "--config",
                    str(Path(__file__).with_name("pyproject.toml")),
                    "--stdin-filename",
                    name,
                    "-",
                ],
                cwd=root,
                input=source,
                capture_output=True,
                timeout=20,
            )
            record["exit_code"] = proc.returncode
            return proc
        finally:
            record["seconds"] = round(time.monotonic() - started, 6)

    first = invoke("format", ["format"], data)
    candidate = first.stdout
    if first.returncode or _meaning(data) != _meaning(candidate):
        row.update(status="blocked", reason="格式化失败或无法证明等价，保留原文")
        return
    check = invoke("check", ["check"], candidate)
    formatted = invoke("format-check", ["format", "--check"], candidate)
    second = invoke("repeat", ["format"], candidate)
    row["idempotent"] = second.returncode == 0 and second.stdout == candidate
    if check.returncode or formatted.returncode or not row["idempotent"]:
        row.update(status="blocked", reason="静态、格式或重复执行未通过，保留原文并人工处理")
        return
    row.update(
        after=hashlib.sha256(candidate).hexdigest(),
        changes=[
            [a, b, c, d]
            for op, a, b, c, d in difflib.SequenceMatcher(
                None, data.splitlines(True), candidate.splitlines(True), autojunk=False
            ).get_opcodes()
            if op != "equal"
        ],
    )
    if data == candidate:
        row["status"] = "unchanged"
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        tmp = Path(handle.name)
        try:
            handle.write(candidate)
            handle.close()
            tmp.chmod(row["mode"])
            ranges = _ranges(root, baseline)
            if (
                _git(root, "rev-parse", "HEAD").strip() != head
                or [k for k, v in ranges.items() if name in v] != row["areas"]
                or name in _git(root, "ls-files", "-ci", "-z", "--exclude-standard").split("\0")
                or _read(path) != (data, row["mode"])
            ):
                raise ValueError
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    if _read(path) != (candidate, row["mode"]):
        raise ValueError
    row["status"] = "fixed"


def run(root: Path, args) -> int:
    start = time.monotonic()
    report = {"targets": [], "ruff": RUFF_VERSION, "apply": args.apply}
    failed = False
    try:
        owned = {}
        for item in args.owned:
            name, _, digest = item.rpartition("=")
            before, _, after = digest.partition(":")
            if not name or not re.fullmatch(r"(?:new|[0-9a-f]{64}):[0-9a-f]{64}", digest) or name in owned:
                raise ValueError
            owned[name] = (before, after)
        if Path(_git(root, "rev-parse", "--show-toplevel").strip()).resolve() != root:
            raise ValueError
        if args.apply and (os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS")):
            raise ValueError
        baseline = _git(root, "rev-parse", "--verify", "--end-of-options", args.baseline + "^{commit}").strip()
        head = _git(root, "rev-parse", "HEAD").strip()
        _git(root, "merge-base", "--is-ancestor", baseline, head)
        report.update(commit=head, baseline=baseline)
        ranges = _ranges(root, baseline)
        ignored = set(_git(root, "ls-files", "-ci", "-z", "--exclude-standard").split("\0"))
        paths = []
        for name in sorted(set(owned).union(*ranges.values())):
            row, data = _inspect(root, name, ranges, owned, ignored, head)
            report["targets"].append(row)
            if row["path"] and row["areas"] and name not in ranges["untracked"]:
                paths.append(name)
            if row["status"] != "eligible" or not args.apply:
                continue
            if "setup" not in report:
                ruff, report["setup"] = resolve_ruff(os.environ, timeout=20)
            try:
                if not ruff:
                    raise ValueError
                _apply(root, row, data, ruff, baseline, head)
            except (OSError, ValueError, SyntaxError, tokenize.TokenError, subprocess.SubprocessError):
                row.update(status="blocked", reason="工具、解析、独占范围或回读异常，核实差异后重新检查")
            failed |= row["status"] == "blocked"
        report["whitespace"] = _whitespace(root, baseline, paths, ranges["untracked"])
    except (OSError, ValueError, subprocess.SubprocessError):
        report["reason"] = "无法确认本地工作树、基线或独占范围，检查参数、CI 环境和 Git 后重试"
        failed = True
    report["seconds"] = round(time.monotonic() - start, 6)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return int(failed)
