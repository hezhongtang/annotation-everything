"""#269 只读试行。静态资源只在本轮跟踪清单中解析，绝不请求链接或执行待检代码。"""

from __future__ import annotations

import json
import os
import posixpath
import re
import subprocess
import time
from xml.parsers import expat
from collections import defaultdict
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

from verify_text import SPECIALISTS, classify

VERSION = "1"
KINDS = SPECIALISTS["verify_text_web"]
PANE = "skill/annotation-everything/word-taskpane/"
VIEW = "skill/annotation-everything/scripts/viewer_template.html"

# 合成值限定为单行，保持原文件行号。标题在 <title> 与 <h1> 各出现一次。
SLOTS = dict.fromkeys("DOCX PPTX VIDEO OVERVIEW_HOME FULL_CHECK_COMPAT".split(), "null")
SLOTS.update(dict.fromkeys("NS NAME RID LOCALE REPORT_LANG RCSS".split(), '"demo"'))
SLOTS.update(dict.fromkeys("SECTIONS SECT SKILLS ALWAYS".split(), "[]"))
SLOTS.update(
    CSP="default-src 'none'",
    PRIVATE_META="",
    TITLE="A &amp; B",
    ROOTFS="16px",
    INTRO="<p>例</p>",
    PAGES='[{"key":"p1"}]',
    SKILL_CONTEXT="{}",
    CATALOGS="{}",
)


def issue(rule, message, line=1, severity="error", fragment=""):
    return dict(rule=rule, message=message, line=line, severity=severity, fragment=fragment)


def interpolate(path, text, errors):
    counts = defaultdict(int)

    def render(m):
        key = m[1]
        counts[key] += 1
        if key not in SLOTS or counts[key] > (2 if key == "TITLE" else 1):
            errors.append(
                issue("html.placeholder", "按 build_viewer 恢复未知或重复的插槽", text.count("\n", 0, m.start()) + 1)
            )
        return SLOTS.get(key, "null")

    rendered = re.sub(r"__([A-Z][A-Z_0-9]*?)__", render, text)
    if path == VIEW:
        for key in SLOTS:
            if counts[key] != (2 if key == "TITLE" else 1):
                errors.append(issue("html.placeholder", f"对照 build_viewer 恢复 __{key}__ 插槽", fragment=key))
    return rendered


def local(path, href):
    if not href or href.startswith("//") or re.match(r"^[a-zA-Z][\w+.-]*:", href):
        return None
    name, _, anchor = href.partition("#")
    name = unquote(name.split("?")[0])
    target = posixpath.normpath(posixpath.join(posixpath.dirname(path), name)) if name else path
    return target.lstrip("/"), unquote(anchor)


class Page(HTMLParser):
    optional = set("html head body li dt dd p rt rp optgroup option colgroup thead tbody tfoot tr td th".split())
    void = set("area base br col embed hr img input link meta param source track wbr".split())

    def __init__(self, path, text, resources, errors):
        super().__init__()
        self.ids = set()
        self.refs = []
        self.stack = []
        self.scripts = []
        self.errors = errors
        if path.endswith("viewer_template.html"):
            text = interpolate(path, text, errors)
        self.feed(text)
        self.close()
        for name, line in self.stack:
            self.unclosed(name, line)
        for href, line in self.refs:
            ref = local(path, href)
            if not ref:
                continue
            target, anchor = ref
            if target not in resources or (target == path and anchor and anchor not in self.ids):
                errors.append(issue("html.reference", "核对本地资源路径或目标 ID", line))

    def handle_startendtag(self, name, attrs):
        self.handle_starttag(name, attrs)
        if name not in self.void:
            self.handle_endtag(name)

    def handle_starttag(self, name, attrs):
        line = self.getpos()[0]
        attrs = dict(attrs)
        if attrs.get("id"):
            if attrs["id"] in self.ids:
                self.errors.append(issue("html.duplicate-id", "使用唯一 ID 并同步引用", line))
            self.ids.add(attrs["id"])
        for key in ("src", "href", "poster", "data"):
            if attrs.get(key) and (key != "data" or name == "object"):
                self.refs.append((attrs[key], line))
        if name not in self.void:
            self.stack.append((name, line))
        if name == "script":
            self.mime = (attrs.get("type") or "").lower()

    def handle_data(self, data):
        if not self.stack or not data.strip():
            return
        name = self.stack[-1][0]
        if (
            name == "style"
            or name == "script"
            and self.mime in ("", "module", "application/javascript", "text/javascript")
        ):
            self.scripts.append(
                ("css" if name == "style" else "module" if self.mime == "module" else "browser", self.getpos()[0], data)
            )

    def unclosed(self, name, line):
        if name not in self.optional:
            self.errors.append(issue("html.tag", "核对标签嵌套与闭合次序", line))

    def handle_endtag(self, name):
        if not any(opened == name for opened, _ in self.stack):
            self.unclosed(name, self.getpos()[0])
            return
        while self.stack:
            opened, line = self.stack.pop()
            if opened == name:
                break
            self.unclosed(opened, line)


TOOL = Path(__file__).resolve().parent / "tools/text-web"
MESSAGES = {
    "syntax": "核对括号、声明及脚本或 JSX 语法",
    "import": "核对本地导入路径、运行环境和最近的 package.json 依赖",
    "undefined": "核对变量作用域与当前宿主提供的全局对象",
    "unused": "复核未使用声明及跨脚本引用",
    "reference": "核对 CSS url 指向的本地受控资源",
    "property": "核实 CSS 属性拼写或新特性的浏览器支持",
    "value": "核实属性值及兼容回退",
    "duplicate": "核实同一规则块内重复的相同声明",
}


def parse_fragments(fragments, files, resources, results, steps):
    if not fragments:
        return
    started = time.perf_counter()
    step = dict(tool="text-web", files=0, status="blocked", exit_code=None, fragments=len(fragments))
    steps.append(step)
    packages = {}
    for path, text in files.items():
        if posixpath.basename(path) == "package.json":
            try:
                package = json.loads(text)
                packages[path] = [
                    k for name in ("dependencies", "devDependencies", "peerDependencies") for k in package.get(name, {})
                ]
            except (AttributeError, TypeError, ValueError):
                packages[path] = []
    try:
        versions = json.loads((TOOL / "package.json").read_text(encoding="utf-8"))["dependencies"]
        step["versions"] = versions
        for name, version in versions.items():
            if (
                json.loads((TOOL / "node_modules" / name / "package.json").read_text(encoding="utf-8"))["version"]
                != version
            ):
                raise ValueError
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "SystemRoot")}
        proc = subprocess.run(
            ["node", "check.cjs"],
            cwd=TOOL,
            env=env,
            encoding="utf-8",
            timeout=30,
            capture_output=True,
            input=json.dumps(dict(fragments=fragments, names=sorted(resources), packages=packages)),
        )
        step["exit_code"] = proc.returncode
        if proc.returncode:
            raise ValueError
        output = json.loads(proc.stdout)
        if output["count"] != len(fragments):
            raise ValueError
        for index, rule, line in output["results"]:
            path, kind, start, _ = fragments[index]
            code = rule.split(".")[1]
            results[path].append(
                issue(rule, MESSAGES[code], start + line - 1, "warning" if code == "unused" else "error", kind)
            )
        step.update(files=len({f[0] for f in fragments}), node=output["node"], status="executed")
    except (OSError, KeyError, IndexError, TypeError, ValueError, subprocess.TimeoutExpired) as exc:
        if isinstance(exc, subprocess.TimeoutExpired):
            step["status"] = "timeout"
        for path, kind, line, _ in fragments:
            results[path].append(
                issue(
                    "web.tool",
                    "确认 Node 和锁定版本，运行 npm ci --ignore-scripts --prefix tools/text-web 后重试",
                    line,
                    "blocked",
                    kind,
                )
            )
    step["seconds"] = round(time.perf_counter() - started, 6)


def prepare(files, resources, root, steps):
    results = defaultdict(list)
    fragments = []
    docs = {}
    versions(files, results, root)
    directories = {posixpath.dirname(name) for name in resources}
    directories.add(".")  # normpath 将 ./ 和子目录中指向仓库根的 ../ 归一成 .
    for path, text in files.items():
        if format_preview(path, text) != text:
            results[path].append(
                issue("web.format", "核对开头标记后的多余空格，不改写嵌入内容或受保护文件", severity="format")
            )
        category, purpose, _ = classify(path)
        if category == "markdown":
            docs[path] = markdown(text, results[path], purpose)
        if category == "svg":
            results[path].extend(svg(path, text, resources))
        if path == PANE + "index.html":
            if text.count("<!-- AE-PANE-FRAGMENTS -->") != 1 or any(
                PANE + name not in files
                for name in ("context.pane.html", "revisions.pane.html", "revision-batch.pane.html", "word-evidence.js")
            ):
                results[path].append(issue("word.fragments", "恢复窗格入口中的片段标记和四个脚本来源"))
        if path == PANE + "manifest.xml":
            results[path].extend(manifest(text, resources))
        if category == "html":
            page = Page(path, text, resources, results[path])
            fragments.extend((path, *data) for data in page.scripts)
        elif category in ("javascript", "css", "tsx"):
            kind = path.rsplit(".", 1)[-1].lower()
            if kind == "cjs":
                kind = "test" if path.startswith("tests/") else "commonjs"
            if kind == "js":
                kind = "node" if path.startswith("tools/") else "browser"
            fragments.append((path, kind, 1, text))
    # 仅接收人工复查已有的超时信息。链接不出网，不将目标 URL 写进报告。
    timeouts = set(os.environ.get("AE_TEXT_LINK_TIMEOUTS", "").splitlines())
    for path, (_, links) in docs.items():
        for href, n in links:
            ref = local(path, href)
            if not ref:
                if href.startswith(("https://", "http://")) and href in timeouts:
                    results[path].append(
                        issue("markdown.remote-timeout", "外链超时，联网后人工复查可用性", n, "warning")
                    )
                continue
            target, anchor = ref
            if (
                target not in resources
                and target not in directories
                and not any(p.startswith(target + "/") for p in resources)
            ):
                results[path].append(issue("markdown.link", "核对跟踪路径和文档相对目录", n))
            elif anchor and target in docs and anchor not in docs[target][0]:
                results[path].append(issue("markdown.anchor", "核对标题锚点、标点与重复序号", n))
    parse_fragments(fragments, files, resources, results, steps)
    return lambda path, text, files, root: results[path]


def check(path, text, files, root):
    return prepare(files, set(files), root, [])(path, text, files, root)


def elements(text):
    parser = expat.ParserCreate(namespace_separator="}")
    nodes = []

    def start(name, attrs):
        namespace, _, name = name.rpartition("}")
        nodes.append((name, namespace, attrs, parser.CurrentLineNumber))

    parser.StartElementHandler = start
    try:
        parser.Parse(text, True)
    except expat.ExpatError:
        return []  # xml.parse 由基础扫描报告
    return nodes


def manifest(text, resources):
    office = "http://schemas.microsoft.com/office/"
    basic = office + "officeappbasictypes/1.0"
    app = office + "appforoffice/1.1"
    overrides = office + "taskpaneappversionoverrides"
    nodes = elements(text)
    if not nodes:
        return
    ids = {}
    refs = []
    source = False
    if nodes[0][0] != "OfficeApp":
        yield issue("word.namespace", "核对 OfficeApp 根标签", nodes[0][3])
    for name, namespace, attrs, line in nodes:
        expected = (
            basic
            if name in {"Image", "Images", "Url", "Urls", "ShortStrings", "LongStrings", "String"}
            else (overrides if name == "VersionOverrides" else app if name == "OfficeApp" else None)
        )
        if namespace not in (basic, app, overrides) or expected and namespace != expected:
            yield issue("word.namespace", "使用 OfficeApp、VersionOverrides 和 bt 对应命名空间", line)
        if "id" in attrs:
            if attrs["id"] in ids or not attrs["id"]:
                yield issue("word.id", "恢复唯一的清单 ID", line)
            ids[attrs["id"]] = name
        if "resid" in attrs:
            refs.append(
                (
                    attrs["resid"],
                    "Url" if name in ("FunctionFile", "SourceLocation") else "Image" if name == "Image" else "String",
                    line,
                )
            )
        if name in ("Image", "Url", "IconUrl", "HighResolutionIconUrl", "SourceLocation") and "resid" not in attrs:
            url = attrs.get("DefaultValue", "")
            if name in ("Url", "SourceLocation"):
                source |= name == "SourceLocation"
                valid = url == "https://127.0.0.1:43821/index.html" and PANE + "index.html" in resources
            else:
                valid = re.fullmatch(r"https://127\.0\.0\.1:43821/api/icon/(16|32|80)\.png", url)
            if not valid:
                yield issue("word.path", "核对窗格本机 HTTPS 入口、图标路由与受控文件", line)
    if not source:
        yield issue("word.path", "恢复 DefaultSettings 的 SourceLocation")
    for ref, expected, line in refs:
        if ids.get(ref) != expected:
            yield issue("word.resource", "将 resid 指向存在且类型对应的资源 ID", line)
    yield issue("word.host", "仅静态核对清单，仍需在 Word 实机验证加载、绑定与修订", severity="warning")


def markdown(text, errors, purpose):
    level = 0
    fence = ""
    links = []
    anchors = set()
    for n, line in enumerate(text.splitlines(), 1):
        if fence:
            if re.fullmatch(r" {0,3}" + re.escape(fence) + re.escape(fence[0]) + r"*\s*", line):
                fence = ""
            continue
        match = re.match(r" {0,3}(`{3,}|~{3,})", line)
        if match:
            fence, start = match[1], n
            continue
        if line.startswith(("    ", "\t")):
            continue
        heading = re.match(r" {0,3}(#{1,6})\s+(.+)", line)
        if heading:
            next_level = len(heading[1])
            if level and next_level > level + 1 and not (purpose == "讲稿" and next_level == 3):
                errors.append(issue("markdown.level", "按上下文补齐中间标题层级", n, "warning"))
            level = next_level
            label = re.sub(r"\[([^]]*)\]\([^)]+\)|<[^>]+>", r"\1", heading[2])
            slug = re.sub(r"[^\w -]", "", label.strip().lower()).replace(" ", "-")
            name = slug
            count = 0
            while name in anchors:
                count += 1
                name = f"{slug}-{count}"
            anchors.add(name)
        line = re.sub(r"(`+).*?\1", "", line)
        anchors.update(re.findall(r"""<(?:a|h[1-6])\b[^>]*?\b(?:id|name)=["']([^'"]+)""", line))
        for expr in (
            r"\]\(\s*<?((?:[^()\s>]|\([^()]*\))+)",
            """<[^>]+?\\b(?:href|src)=["']([^'"]+)""",
            r"^ {0,3}\[[^]]+\]:\s*<?([^>\s]+)",
        ):
            links.extend((href, n) for href in re.findall(expr, line))
    if fence:
        errors.append(issue("markdown.fence", "用相同符号和足够长度闭合代码围栏", start))
    return anchors, links


SERVE = "skill/annotation-everything/scripts/serve.py"
EXTRA_PATHS = {SERVE}
VERSION_PATTERN = re.compile(r"""(?m)^VERSION\s*=\s*['"](\d+\.\d+\.\d+)['"]""")
BANNERS = {"README.md": "docs/assets/banner.en.svg", "README.zh-CN.md": "docs/assets/banner.zh.svg"}


def versions(files, results, root):
    if SERVE not in files:
        return
    current = VERSION_PATTERN.search(files[SERVE])
    if not current:
        results[SERVE].append(issue("docs.version", "核对产品版本常量"))
        return
    version = current[1]
    for path, banner in BANNERS.items():
        if path not in files:
            results[SERVE].append(issue("docs.readme", f"恢复 {path} 和版本徽章"))
            continue
        text = unquote(files[path])
        en = path == "README.md"
        if banner not in files or not re.search(r"""(?:src=["']|\()\.?/?""" + re.escape(banner) + r"""["')]""", text):
            results[path].append(issue("docs.banner", "核对 README 中与语言对应的头图引用"))
        label = "version" if en else "版本"
        badge = re.search(r"img\.shields\.io/badge/(version|版本)-(\d+\.\d+\.\d+)-", text, re.I)
        alt = re.search(r"""alt=["'](version|版本) (\d+\.\d+\.\d+)["']""", text, re.I)
        if not badge or not alt or any(m[1].lower() != label or m[2] != version for m in (badge, alt)):
            results[path].append(
                issue(
                    "docs.badge", "同步徽章文案、语言和产品版本", text.count("\n", 0, badge.start()) + 1 if badge else 1
                )
            )
        if banner not in files:
            continue
        body = files[banner]
        label = "Version" if en else "版本"
        number = re.search(r"(?:Version|版本)\s+(\d+\.\d+\.\d+)", body)
        line = body.count("\n", 0, number.start()) + 1 if number else 1
        if not number or number[1] != version:
            results[banner].append(issue("svg.version", "核对头图产品版本", line))
        visible = re.sub(r"<[^>]+>", "", body)
        if (
            not number
            or not number[0].startswith(label)
            or (en and re.search(r"[一-鿿]", visible))
            or (not en and re.search(r"[A-Za-z]+\s+[A-Za-z]+", visible.replace("Claude Code", "")))
        ):
            results[banner].append(issue("svg.language", "核对头图语言、专名与双语语义", line))

    base = os.environ.get("AE_TEXT_BASE", "")
    if not re.fullmatch("[0-9a-f]{40}", base):
        base = "refs/remotes/origin/main"
    previous = None
    for rev in (base, "HEAD") if not os.environ.get("AE_TEXT_BASE") else (base,):
        try:
            raw = subprocess.check_output(
                ["git", "show", rev + ":" + SERVE], cwd=root, stderr=subprocess.DEVNULL, timeout=3, encoding="utf-8"
            )
            previous = VERSION_PATTERN.search(raw)
            break
        except (OSError, UnicodeError, subprocess.SubprocessError):
            continue
    if previous and previous[1] == version:
        return
    body = os.environ.get("AE_TEXT_PR_BODY")
    milestone = os.environ.get("AE_TEXT_MILESTONE")
    if not previous or body is None or milestone is None or os.environ.get("GITHUB_EVENT_NAME") == "push":
        results[SERVE].append(
            issue("release.evidence", "核实基线、PR 关联关闭和对应版本里程碑，缺远端证据", severity="warning")
        )
        return
    if not re.search(r"(?im)^\s*(?:[-*]\s*)?closes\s+#[1-9]\d*\b", body):
        results[SERVE].append(issue("release.closes", "核对 PR 的 Closes 关联与实际 issue"))
    if milestone != "v" + version:
        results[SERVE].append(issue("release.milestone", "核对 PR 的 v 版本里程碑"))


def svg(path, text, resources):
    nodes = elements(text)
    if not nodes:
        return
    if nodes[0][:2] != ("svg", "http://www.w3.org/2000/svg"):
        yield issue("svg.namespace", "恢复 SVG 根标签和命名空间", nodes[0][3])
    ids = set()
    refs = []
    for _, _, attrs, n in nodes:
        if "id" in attrs:
            if attrs["id"] in ids:
                yield issue("svg.id", "为图形设置唯一 ID 并同步引用", n)
            ids.add(attrs["id"])
        for key, value in attrs.items():
            if key.rsplit("}", 1)[-1] == "href":
                refs.append((value, n))
            if key == "aria-labelledby":
                refs.extend(("#" + id_, n) for id_ in value.split())
            refs.extend((s, n) for s in re.findall(r"""url\(['"]?([^'")]+)""", value))
    for href, n in refs:
        target = local(path, href)
        if target and (target[0] not in resources or target[0] == path and target[1] and target[1] not in ids):
            yield issue("svg.reference", "核对 SVG 的资源、坐标与 ID 引用", n)


# 只在文首可判定的标记间压缩多余空格，不遍历正文、代码片段或字符串。
def format_preview(path, text):
    kind, purpose, _ = classify(path)
    if kind == "markdown" and purpose == "说明文档":
        token = r"#{1,6}"
    elif kind in ("html", "svg", "xml"):
        token = r"<[A-Za-z][\w:.-]*"
    elif kind in ("javascript", "tsx"):
        token = r"(?:var|const|let|import|export)"
    elif kind == "css":
        token = r"[.#:]?[a-zA-Z][\w-]*(?= {2,}\{)"
    else:
        return text
    return re.sub(r"^(" + token + r") {2,}(?=\S)", r"\1 ", text, count=1)
