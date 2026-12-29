"""开发和 CI 的只读配置检查。输入只取扫描清单，不执行工作流、脚本或钩子。"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from decimal import Decimal
from functools import partial
from pathlib import Path, PurePosixPath

from verify_text import _issue, classify

KINDS = {"json", "jsonl", "yaml", "toml", "shell", "git"}
VERSION = "1"

# 先以键对验证语法，再扫描字符串和对象边界。区别同名的子键、转义键和字符串内的常量。
_TOKENS = re.compile(r'"(?:[^"\\]|\\.)*"|[{}]|NaN|-?Infinity')
_COLON = re.compile(r"\s*:")


def _json(text, line):
    try:
        json.loads(text, object_pairs_hook=list, parse_float=str)
    except json.JSONDecodeError:
        return None, []  # 基础检查已报告语法错误
    stack = []
    issues = []
    start = 0
    for token in _TOKENS.finditer(text):
        line += text.count("\n", start, token.start())
        start = token.start()
        value = token[0]
        if value == "{":
            stack.append(set())
        elif value == "}":
            stack.pop()
        elif not value.startswith('"'):
            issues.append(_issue("json.number", "将非标准数值改为协议允许的值", line))
        elif stack and _COLON.match(text, token.end()):
            key = json.loads(value)
            if key in stack[-1]:
                issues.append(_issue("json.duplicate", "同一对象的键重复，合并前逐项核对原值", line))
            stack[-1].add(key)

    return (None if issues else json.loads(text, parse_float=Decimal)), issues


def _messages(data, tag):
    if isinstance(data, dict) and data.get("locale") == tag and isinstance(data.get("messages"), dict):
        return data["messages"]


def _placeholders(value):
    return {s for s in re.findall(r"\{\{|\}\}|\{([A-Za-z_][A-Za-z_0-9]*)\}", value) if s}


def _base_keys(messages):
    return {k for k in messages if k.rpartition(".")[2] not in ("one", "other") or k.rpartition(".")[0] not in messages}


def _catalog(path, text, files, data):
    tag = PurePosixPath(path).stem
    messages = _messages(data, tag)
    if messages is None:
        yield _issue("catalog.structure", "词典须声明匹配文件名的 locale 和 messages 对象")
        return

    def issue(rule, key, hint):
        index = text.find(json.dumps(key, ensure_ascii=False))
        fragment = key if re.fullmatch(r"[\w.-]{1,120}", key, re.ASCII) else ""
        return {**_issue("catalog." + rule, hint, text.count("\n", 0, max(index, 0)) + 1), "fragment": fragment}

    other = "zh-CN" if tag == "en" else "en"
    peer = files.get(str(PurePosixPath(path).with_name(other + ".json")))
    if peer is None:
        yield _issue("catalog.language", "恢复对应语言的受控词典")
        reference = {}
    else:
        # 复用严格解析，另一份词典自己的诊断由它单独报告。
        other_data, _ = _json(peer, 1)
        reference = _messages(other_data, other) or {}
    bases = _base_keys(messages)
    for key in sorted(_base_keys(reference) - bases):
        yield issue("key", key, "补齐对应语言消息键")
    for key, value in messages.items():
        if not isinstance(value, str):
            yield issue("structure", key, "每份消息值须为字符串")
            continue
        if key not in bases:
            continue
        placeholders = _placeholders(value)
        if tag == "en" and isinstance(reference.get(key), str) and placeholders != _placeholders(reference[key]):
            yield issue("placeholder", key, "对照中文消息修复命名占位符")
        branches = [key + ".one", key + ".other"]
        required = tag == "en" and "count" in placeholders
        if required or any(k in messages for k in branches):
            for branch in branches:
                if branch not in messages or tag == "zh-CN" and "count" in placeholders:
                    yield issue("plural", branch, "核对英文计数消息 one 和 other，中文计数只保留主键")
                elif isinstance(messages[branch], str) and _placeholders(messages[branch]) != placeholders:
                    yield issue("placeholder", branch, "复数分支应保留主键的占位符")


def _positive(value):
    return type(value) is int and value > 0


def _events(path, text):
    last = 0
    for line, raw in enumerate(text.removesuffix("\n").split("\n"), 1):
        event, issues = _json(raw, line)
        yield from issues
        if not isinstance(event, dict):
            if event is not None or raw.strip() == "null":
                yield _issue("event.structure", "每一行应为单个事件对象", line)
            continue
        if path.endswith("/events.jsonl"):
            if line == 1 and (type(event.get("schema")) is not int or event["schema"] != 1):
                yield _issue("event.version", "分析事件首行须声明受支持的 schema", line)
            name = event.get("type")
            if not isinstance(name, str) or not name or (line == 1 and not event.get("id")):
                yield _issue("event.identity", "核对分析发起标识与各行事件类型", line)
            if (line == 1) != (name == "started"):
                yield _issue("event.order", "分析事件仅首行应为 started", line)
            continue
        op = event.get("op")
        if not isinstance(op, str) or not op.strip():
            yield _issue("event.identity", "补齐事件的操作标识", line)
            continue
        handoff = op.startswith("handoff") or op in {"word-retry", "submit-order", "recover-video-stages"}
        if not handoff:
            rev = event.get("rev")
            if not _positive(rev):
                yield _issue("event.version", "批注事件须有正整数 rev", line)
            elif rev <= last:
                yield _issue("event.order", "核实原始事件，rev 必须递增，禁止重排日志", line)
            else:
                last = rev
        note_id = event.get("id")
        has_id = isinstance(note_id, str) and note_id.strip()
        if handoff or op in {"finalize", "video-decode-failed", "video-receipt", "video-receipt-failed"}:
            valid = _positive(event.get("seq")) or (
                op in {"recover-video-stages", "handoff-video-withdraw"} and event.get("batches")
            )
        else:
            valid = op in {"import", "remap"} or has_id
        if not valid or (isinstance(event.get("note"), dict) and event["note"].get("id") != note_id):
            yield _issue("event.identity", "核对该操作的 id、批次 seq 或批量事件标识", line)


def format_copy(path, text):
    """只在内存里规范普通配置的结构空格，保留原始值、条目次序和换行。"""
    kind, _, protection = classify(path)
    if protection:
        return text
    if kind == "json":
        # 只删行首键与冒号间的空格。JSON 字符串不能跨物理行。
        candidate = re.sub(r'(?m)^([ \t]*\{?[ \t]*"(?:[^"\\]|\\.)*") +:', r"\1:", text)
        if candidate != text:
            data, problems = _json(text, 1)
            if not problems and isinstance(data, (dict, list)) and _json(candidate, 1) == (data, []):
                return candidate
    elif kind == "toml":
        # 仅首行简单赋值，避免命中多行字符串里的相似片段。
        candidate = re.sub(r"\A([A-Za-z0-9_-]+)[ \t]*=[ \t]*", r"\1 = ", text)
        if candidate != text:
            try:
                parser = _toml_parser()
                if parser.loads(text) == parser.loads(candidate):
                    return candidate
            except (ValueError, ImportError):
                pass
    return text


def prepare(files, resources, root, steps):
    return partial(check, steps=steps)


def check(path, text, files, root, *, steps=None):
    kind, purpose, _ = classify(path)
    if kind in {"json", "toml"}:
        candidate = format_copy(path, text)
        if candidate != text:
            line = next(
                i for i, pair in enumerate(zip(text.split("\n"), candidate.split("\n")), 1) if pair[0] != pair[1]
            )
            yield _issue("config.format", "核对配置分隔符两侧空格，保留顺序、精度和转义", line, "format")
    if kind == "json":
        data, issues = _json(text, 1)
        yield from issues
        if purpose == "词典":
            yield from _catalog(path, text, files, data)
    elif kind == "jsonl":
        yield from _events(path, text)
    elif kind == "yaml":
        yield from _yaml(path, text, files, purpose, steps)
    elif kind == "git":
        yield from _git(path, text, root)
    elif kind == "shell":
        yield from _shell(path, text, root, steps)
    elif kind == "toml":
        yield from _toml(path, text, files)


def _toml_parser():
    try:
        import tomllib
    except ImportError:
        import tomli as tomllib

        if tomllib.__version__ != "2.2.1":
            raise ImportError
    return tomllib


def _toml(path, text, files):
    try:
        tomllib = _toml_parser()
    except ImportError:
        yield _issue("toml.tool", "用 Python 3.11+ 或安装开发依赖 tomli==2.2.1", severity="blocked")
        return
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        where = re.search(r"line (\d+)", str(exc))
        yield _issue(
            "toml.parse", "核对 TOML 语法、重复键与表名", int(where[1]) if where else max(1, len(text.splitlines()))
        )
        return
    if path == "pyproject.toml":
        from verify import RUFF_VERSION

        # 在独立副本也核对被测入口，只读源码，绝不导入被测文件。
        match = re.search(r"""(?m)^RUFF_VERSION\s*=\s*["']([^"']+)["']""", files.get("verify.py", ""))
        try:
            actual = data["tool"]["ruff"]["required-version"]
        except (TypeError, KeyError):
            actual = None
        if actual != "==" + RUFF_VERSION or "verify.py" in files and (not match or match[1] != RUFF_VERSION):
            line = text.count("\n", 0, max(0, text.find("required-version"))) + 1
            yield _issue("toml.ruff", "核对 required-version 与 verify.py 入口的 RUFF_VERSION", line)


def _yaml(path, text, files, purpose, steps):
    try:
        import yaml

        if yaml.__version__ != "6.0.3":
            raise ImportError
    except ImportError:
        yield _issue("yaml.tool", "在开发环境安装 PyYAML==6.0.3 后重跑", severity="blocked")
        return
    if steps is not None and not any(row.get("tool") == "PyYAML" for row in steps):
        steps.append({"tool": "PyYAML", "version": yaml.__version__, "status": "loaded"})
    # BaseLoader 不把 on 当成布尔值，也不实例化 YAML 自定义标签。
    loader = yaml.BaseLoader(text)
    marks = {}
    try:
        root = loader.get_single_node()
        queue = [(root, ())]
        visited = set()
        while queue:
            node, keys = queue.pop()
            if node is None or id(node) in visited:
                continue
            visited.add(id(node))
            marks.setdefault(keys, node.start_mark.line + 1)
            if isinstance(node, yaml.MappingNode):
                names = set()
                for key, value in node.value:
                    if not isinstance(key, yaml.ScalarNode):
                        yield _issue("yaml.key", "配置键须为标量", key.start_mark.line + 1)
                        return
                    name = key.value
                    if name in names:
                        yield _issue("yaml.duplicate", "删除同一映射内的重复键，保留正确的值", key.start_mark.line + 1)
                        return
                    names.add(name)
                    marks[keys + (name,)] = key.start_mark.line + 1
                    queue.append((value, keys + (name,)))
            elif isinstance(node, yaml.SequenceNode):
                queue.extend((value, keys + (i,)) for i, value in enumerate(node.value))
        data = loader.construct_document(root) if root else None
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        yield _issue("yaml.parse", "核对 YAML 缩进、引用和语法", mark.line + 1 if mark else 1)
        return
    finally:
        loader.dispose()
    if purpose == "Actions":
        yield from _workflow(path, text, files, marks, data, steps)
    elif purpose == "issue 表单":
        yield from _form(path, data, marks)
    elif purpose == "评测" and PurePosixPath(path).name in ("case.yaml", "case.yml"):
        parent = PurePosixPath(path).parent
        if (
            not isinstance(data, dict)
            or data.get("name") != parent.name
            or data.get("schema_version") != "1.1"
            or not _nonempty(data.get("expected_outcome"))
            or not isinstance(data.get("context"), dict)
        ):
            yield _issue("eval.case", "核对评测版本 1.1、目录同名标识、预期与 context")
            return
        script = data["context"].get("scaffold_script")
        if not _nonempty(script) or str(parent / script) not in files or not script.endswith(".sh"):
            yield _issue(
                "eval.reference",
                "恢复本用例下受控的 scaffold_script 脚本",
                marks.get(("context", "scaffold_script"), marks[("context",)]),
            )


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _form(path, data, marks):
    if PurePosixPath(path).stem == "config":
        if (
            not isinstance(data, dict)
            or data.get("blank_issues_enabled", "true") not in ("true", "false")
            or not isinstance(data.get("contact_links", []), list)
        ):
            yield _issue("form.config", "核对空白 issue 开关与联系链接列表")
        return
    if (
        not isinstance(data, dict)
        or not all(_nonempty(data.get(k)) for k in ("name", "description"))
        or not isinstance(data.get("body"), list)
        or not data["body"]
    ):
        yield _issue("form.structure", "补齐表单 name、description 与非空 body 列表")
        return
    ids = set()
    for i, entry in enumerate(data["body"]):
        row = entry if isinstance(entry, dict) else {}
        kind = row.get("type")
        attrs = row.get("attributes")
        key = row.get("id")
        if (
            kind not in ("markdown", "input", "textarea", "dropdown", "checkboxes", "upload")
            or not isinstance(attrs, dict)
            or not _nonempty(attrs.get("value" if kind == "markdown" else "label"))
            or kind in ("dropdown", "checkboxes")
            and (not isinstance(attrs.get("options"), list) or not attrs["options"])
        ):
            yield _issue("form.field", "核对字段类型、标签、说明值和必需选项", marks.get(("body", i), 1))
        if key is not None:
            if not isinstance(key, str) or not re.fullmatch("[a-zA-Z0-9_-]+", key) or key in ids:
                yield _issue("form.id", "修复重复或非法的字段标识", marks.get(("body", i, "id"), 1))
            else:
                ids.add(key)


PINNED = {"actionlint": "1.7.12", "shellcheck": "0.11.0"}


def _lintrun(tool, path, text, steps, dialect=None):
    started = time.perf_counter()
    code = None
    status = "blocked"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            # 禁用用户 RC 和仓库配置发现，stdin 是唯一输入；不传脚本参数、凭据或工作区环境。
            env = {"HOME": tmp, "PATH": os.environ.get("PATH", ""), "SHELLCHECK_OPTS": "--norc"}

            def run(args, source=""):
                return subprocess.run(
                    args, input=source, cwd=tmp, env=env, capture_output=True, encoding="utf-8", timeout=10
                )

            def pinned(name):
                exe = shutil.which(name)
                if not exe:
                    raise OSError
                probe = run([exe, "--version"])
                # go install 构建的 actionlint 输出模块标签 v1.7.12，Homebrew 输出 1.7.12。
                prefix = r"(?:version: |v)?" if name == "actionlint" else r"(?:version: )?"
                if probe.returncode or not re.search(r"(?m)^" + prefix + re.escape(PINNED[name]) + r"$", probe.stdout):
                    raise ValueError
                return exe

            binary = pinned(tool)
            if tool == "actionlint":
                args = ["-pyflakes", "", "-shellcheck", pinned("shellcheck"), "-format", "{{json .}}", "-"]
            else:
                args = ["--norc", "--format=json", "--shell=" + dialect, "-"]
            output = run([binary, *args], text)
            code = output.returncode
            rows = json.loads(output.stdout)
            if not isinstance(rows, list) or code not in (0, 1) or bool(code) != bool(rows):
                raise ValueError
            status = "executed"
            return rows
    except subprocess.TimeoutExpired:
        status = "timeout"
    except (OSError, ValueError):
        pass
    finally:
        if steps is not None:
            steps.append(
                dict(
                    tool=tool,
                    version=PINNED[tool],
                    path=path,
                    status=status,
                    exit_code=code,
                    seconds=round(time.perf_counter() - started, 6),
                )
            )


# 仅此行有意在单引号里写 Markdown 反引号。其他 SC2016 仍照常报告。
_SUMMARY_PRINTF = r"""printf '源提交 `%s`，检出提交 `%s`\n\n' "$SOURCE_SHA" "$GITHUB_SHA" """.strip()


def _run_block(source, line):
    return bool(re.search(r"run:\s*\|[+-]?\s*(?:#.*)?$", source[line - 1]))


def _workflow(path, text, files, marks, data, steps):
    source = text.split("\n")
    rows = _lintrun("actionlint", path, text, steps)
    if rows is None:
        yield _issue("actions.tool", "核对锁定的 actionlint、ShellCheck 与执行环境后重跑", severity="blocked")
    else:
        for row in rows:
            kind = row["kind"]
            line = row["line"]
            if kind == "shellcheck":
                found = re.search(r"\b(SC\d+):(\w+):(\d+):", row["message"])
                if found:
                    code, level, offset = found.groups()
                    if _run_block(source, line):
                        line += int(offset)
                    severity = "error" if level == "error" else "warning"
                    message = "按 ShellCheck 规则复核 run 块中的变量展开与引号"
                    if (
                        code == "SC2016"
                        and path == ".github/workflows/ci.yml"
                        and source[line - 1].strip() == _SUMMARY_PRINTF
                    ):
                        severity = "exception"
                        message = "GitHub 摘要的 Markdown 反引号须按原文输出"
                    yield {**_issue("actions.shellcheck", message, line, severity), "fragment": code}
                    continue
            yield _issue("actions." + kind, "按 actionlint 复查表达式、字段或脚本，引用外部输入先经环境变量", line)
    # actionlint 只接收 stdin，另外以跟踪清单核对本仓库的 action、可复用工作流和脚本。
    for keys, line in marks.items():
        if len(keys) not in (3, 5) or keys[0] != "jobs" or keys[-1] not in ("uses", "run"):
            continue
        value = data
        for k in keys:
            value = value[k]
        if not isinstance(value, str):
            continue
        if keys[-1] == "uses" and value.startswith("./"):
            name = value[2:].rstrip("/")
            choices = (
                [name] if len(keys) == 3 else [name + "/" + n for n in ("action.yml", "action.yaml", "Dockerfile")]
            )
            if not any(p in files for p in choices):
                yield _issue("actions.reference", "本地 uses 引用须指向受控工作流或 action", line)
        if keys[-1] == "run":
            for i, snippet in enumerate(value.splitlines()):
                script = re.match(
                    r"""^\s*(?:(?:python3?|bash|sh)\s+["']?(?:\./)?|\./)([\w./-]+\.(?:py|sh))\b""", snippet
                )
                if script and script[1] not in files:
                    yield _issue(
                        "actions.reference",
                        "核对脚本路径与实际跟踪清单",
                        line + i + int(_run_block(source, line)),
                        "warning",
                    )


_UNUSED_FIELDS = {
    "tools/git-hooks/pre-push": (
        "while read -r local_ref local_sha remote_ref remote_sha; do",
        {"local_ref", "remote_sha"},
    ),
    "tools/git-hooks/reference-transaction": ("while read -r old new ref; do", {"old"}),
}


def _shell(path, text, root, steps):
    lines = text.split("\n")
    shebang = re.match(r"^#!\s*/(?:[\w.-]+/)*(?:env\s+(?:-S\s+)?)?(sh|bash|dash|ksh|busybox)(?:\s|$)", lines[0])
    if not shebang:
        yield _issue("shell.interpreter", "请明确受支持的脚本解释器，在对应方言下复核", severity="blocked")
        return
    if path.startswith("tools/git-hooks/") and os.name != "nt" and not (root / path).stat().st_mode & 0o111:
        yield _issue("shell.mode", "恢复受控钩子的可执行位")
    rows = _lintrun("shellcheck", path, text, steps, shebang[1])
    if rows is None:
        yield _issue("shell.tool", "核对 ShellCheck 0.11.0 和静态解析环境后重跑", severity="blocked")
        return
    for row in rows:
        code = row["code"]
        line = row["line"]
        level = "error" if row["level"] == "error" else "warning"
        message = "依据 ShellCheck 规则复核对应方言的语法、变量引用与展开"
        source, fields = _UNUSED_FIELDS.get(path, ("", set()))
        if code == 2034 and lines[line - 1] == source and source[row["column"] - 1 : row["endColumn"] - 1] in fields:
            level = "exception"
            message = "Git 标准输入的有意占位字段，保留 read 参数次序"
        yield _issue("shell.SC" + str(code), message, line, level)


def _git_run(root, *args, paths=(), codes=(0,)):
    env = {
        "PATH": os.environ["PATH"],
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_ALLOW_PROTOCOL": "",
    }
    result = subprocess.run(
        ["git", "-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false", *args],
        cwd=root,
        env=env,
        input="".join(p + "\0" for p in paths),
        capture_output=True,
        timeout=5,
        encoding="utf-8",
    )
    if result.returncode not in codes or any(
        "warning:" in s and not s.startswith("git: warning: confstr") for s in result.stderr.splitlines()
    ):
        raise ValueError
    return result.stdout


def _git(path, text, root):
    try:
        if path == ".git-blame-ignore-revs":
            seen = set()
            for i, raw in enumerate(text.split("\n"), 1):
                sha = raw.partition("#")[0].strip()
                if not sha:
                    continue
                if not re.fullmatch("[0-9a-f]{40}", sha) or sha in seen:
                    yield _issue("git.revision", "每行只允许一个尚未列出的完整提交哈希", i)
                elif _git_run(root, "cat-file", "-t", sha, codes=(0, 128)).strip() != "commit":
                    shallow = _git_run(root, "rev-parse", "--is-shallow-repository").strip() == "true"
                    yield _issue("git.revision", "在完整历史中核实该提交存在", i, "blocked" if shallow else "error")
                seen.add(sha)
        elif path in (".gitattributes", ".gitignore"):
            # 只把规则文本写进空仓库。既不加载本机排除文件，也不写入任何模拟材料。
            with tempfile.TemporaryDirectory() as tmp:
                _git_run(tmp, "init", "-q", "--template=")
                (Path(tmp) / path).write_bytes(text.encode())
                if path == ".gitignore":
                    yield from _ignore(tmp)
                else:
                    yield from _attributes(tmp)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        yield _issue("git.tool", "检查 Git 工具、规则语法、临时目录权限与本地历史", severity="blocked")


def _ignore(tmp):
    protected = (
        ["synthetic/report." + ext for ext in "pptx docx xlsx pdf csv tsv mp4 mov key".split()]
        + [
            "synthetic/review/" + name
            for name in ("notes.json", "notes.jsonl", "handoff.json", "report-record.json", "analysis/a1/events.jsonl")
        ]
        + [".env.local", ".verify/runs/example.json"]
    )
    allowed = [
        "skill/annotation-everything/evals/demo/files/review/" + name
        for name in ("notes.json", "notes.jsonl", "report-record.json")
    ] + ["fixtures/sample/report.html", ".env.example"]
    paths = protected + allowed
    rows = _git_run(tmp, "check-ignore", "--no-index", "-v", "-n", "--stdin", "-z", paths=paths, codes=(0, 1)).split(
        "\0"
    )
    if len(rows) != len(paths) * 4 + 1:
        raise ValueError
    for i, path in enumerate(paths):
        source, line, pattern, name = rows[4 * i : 4 * i + 4]
        if name != path:
            raise ValueError
        ignored = bool(source) and not pattern.startswith("!")
        if (name in protected) != ignored:
            rule = "git.allow" if ignored else "git.protect"
            yield {**_issue(rule, "核对模拟路径的最后一条匹配与放行次序", int(line or 1)), "fragment": name}


def _attributes(tmp):
    expected = {
        "tool.sh": ("auto", "lf"),
        "fixtures/a.json": ("auto", "lf"),
        "LICENSE": ("set", "lf"),
        "NOTICE": ("set", "lf"),
    }
    expected.update({"demo." + ext: ("set", "crlf") for ext in ("bat", "cmd", "ps1")})
    expected.update({"demo." + ext: ("unset", None) for ext in "png gz zip docx pptx pdf".split()})
    rows = _git_run(tmp, "check-attr", "--stdin", "-z", "text", "eol", paths=expected).split("\0")
    if len(rows) != 6 * len(expected) + 1:
        raise ValueError
    for i, (path, (text, eol)) in enumerate(expected.items()):
        name, _, actual, _, _, ending = rows[6 * i : 6 * i + 6]
        if name != path:
            raise ValueError
        if actual != text or eol and eol != ending:
            yield {**_issue("git.attributes", "对照模拟路径复查 text、eol 和二进制规则次序"), "fragment": name}
