#!/usr/bin/env python3
"""生成「报告 + 讲稿」左右对照审阅页（单文件 index.html），可逐页批注。

左侧：报告逐页 HTML（Shadow DOM 渲染，文字可选中）；右侧：同页讲稿（可省略）。
方向键翻页，显示本页时长与累计用时；可选中文字引用、在报告上点位置标点、写批注。

批注保存位置：
- 用 serve.py 启动（http://127.0.0.1:端口/）：每次增删改即写入审阅目录 notes.json / notes.jsonl；
  服务断开时新改动暂存浏览器，恢复后自动补传。
- 直接双击打开 index.html（file://）：批注存浏览器 localStorage，用「复制全部 / 下载」交给 Claude。

输入约定：
- 报告 HTML：逐页 <section class="page" data-page="N" data-key="唯一键">…</section>；<style> 与本地
  <link rel="stylesheet"> 会一并带上；本地图片、字体等相对路径资源会内联成 data URI（单个上限 10 MB）。
  板块导航优先从报告目录推断（<a data-range-start="键" data-range-end="键"> 内含 .toc-label / .toc-title），
  也可用 --sections "开篇:1-6,主线一:7-21" 指定。
- 讲稿 Markdown（可选）：中文每页以「### 第 N 页｜标题」开头，英文每页以「### Page N｜Title」开头（同一份
  讲稿里可以混用，识别与界面语言无关）；字段中文写 **时长** / **讲法** / **过渡** / **可能被问**，英文写
  **Duration** / **Talking points** / **Transition** / **Likely questions**（冒号全角半角都可以，
  「可能被问」逐行写「问：……答：……」或「Q: … A: …」）。首个页头之前的内容作为「说明」浮层。
  页头认不出来或页码重复时报错退出。字段重复时提示行号并采用最后一次的值。

用法：
  python3 build_viewer.py --report 报告.html [--script 讲稿.md] --out 审阅目录 [--title 标题] [--name 审阅名] [--sections ...]
  python3 build_viewer.py --rebuild 审阅目录          # 按 review.json 记录的源文件与参数重建
输出 <out>/index.html 与 <out>/review.json（审阅标识、页码、标题、源文件路径）；不会动已有的 notes.json。
只用 Python 标准库。
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import html
import json
import mimetypes
import os
import re
import secrets
import shutil
import sys
import tempfile
from collections import Counter
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fsutil  # noqa: E402
import vault  # noqa: E402
import vault_reviews  # noqa: E402

if TYPE_CHECKING:  # 只为注解：pptx_report 在用到它的函数里才导入
    import pptx_report  # noqa: E402

PAGE_HEAD = re.compile(r"^###\s*第\s*(\d+)\s*页\s*[｜|]\s*(.*)$", re.M)
PAGE_HEAD_EN = re.compile(r"^###\s*page\s*(\d+)\s*[｜|]\s*(.*)$", re.M | re.I)
# 以 ### 开头、紧跟页码标记，但不是合法页头的行：认不出来时指出来，不并进上一页或前言
HEAD_LIKE = re.compile(r"^#{3,}\s*(?:第\s*\d+\s*页?|page\s*\d+)", re.M | re.I)
# 字段名行：先抓出来，再判断认不认得；认不出的按正文保留（旧讲稿里的加粗引导句不会丢）
FIELD_LABEL = re.compile(r"^\*\*([^*：:]+)\*\*\s*[：:]", re.M)
FIELD_ALIASES = {  # 规范化字段名 → 认得的写法（大小写、空格多少不限）
    "时长": ("时长", "duration", "time"),
    "讲法": ("讲法", "talking points", "talking point", "talk"),
    "过渡": ("过渡", "transition"),
    "可能被问": ("可能被问", "likely questions", "likely question", "q&a", "questions"),
}
FIELD_BY_LABEL = {alias: name for name, aliases in FIELD_ALIASES.items() for alias in aliases}
# 问答行：「问：……答：……」与「Q: … A: …」。答的标记取先出现的那个；英文 A 紧贴字母或汉字时
# 不算标记（「套餐A：」「plan A:」都是正文），只有前面是空白、标点或行首才算。
QA_ANSWER = re.compile(r"答\s*[：:]|(?<!\w)A\s*[：:]")
QA_QUESTION = re.compile(r"^\s*(?:问|Q)\s*[：:]")
DURATION_UNIT = re.compile(r"([\d.]+)\s*(分钟|分|秒|min|minute|sec|second|s)", re.I)
MINUTE_UNITS = frozenset({"分钟", "分", "min", "minute"})
ATTR = re.compile(r"""([\w:.-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""")
SECTION_TAG = re.compile(r"<(/?)section\b[^>]*>", re.I)
MASKED = re.compile(r"<!--.*?-->|<script\b[^>]*>.*?</script\s*>|<style\b[^>]*>.*?</style\s*>", re.S | re.I)
MAX_ASSET = 10 * 1024 * 1024
TEMPLATE = Path(__file__).resolve().parent / "viewer_template.html"
EXTRA_MIME = {
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".otf": "font/otf",
    ".ttf": "font/ttf",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".avif": "image/avif",
}
APP = "annotation-everything"


def esc(s: str) -> str:
    return html.escape(s.strip())


def inline(s: str) -> str:
    s = esc(s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    return re.sub(r"`(.+?)`", r"<code>\1</code>", s)


def strip_tags(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def attrs_of(tag: str) -> dict[str, str]:
    return {
        m.group(1).lower(): html.unescape(next(g for g in m.groups()[1:] if g is not None)) for m in ATTR.finditer(tag)
    }


def md_block(text: str) -> str:
    """说明区用的极简 Markdown：标题、列表、表格、段落。"""
    out: list[str] = []
    table: list[str] = []

    def flush() -> None:
        if table:
            rows = [r for r in table if not re.match(r"^\|[\s\-|:]+\|$", r)]
            cells = [[inline(c) for c in r.strip().strip("|").split("|")] for r in rows]
            head = "".join(f"<th>{c}</th>" for c in cells[0])
            body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in cells[1:])
            out.append(f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>")
            table.clear()

    for line in text.splitlines():
        if line.startswith("|"):
            table.append(line)
            continue
        flush()
        if line.startswith("# "):
            out.append(f"<h2>{inline(line[2:])}</h2>")
        elif line.startswith("## "):
            out.append(f"<h3>{inline(line[3:])}</h3>")
        elif line.startswith("- "):
            out.append(f"<li>{inline(line[2:])}</li>")
        elif line.strip() and line.strip() != "---":
            out.append(f"<p>{inline(line)}</p>")
    flush()
    return re.sub(r"((?:<li>.*?</li>)+)", r"<ul>\1</ul>", "".join(out))


def duration_seconds(dur: str) -> tuple[int, bool]:
    """时长字段 → (秒数, 是否至少成功读出一段)。写错的数字（「1.2.3 分钟」）跳过，不让生成器崩掉。"""
    total, read = 0.0, False
    for v, unit in DURATION_UNIT.findall(dur):
        try:
            total += float(v) * (60 if unit.lower() in MINUTE_UNITS else 1)
        except ValueError:
            continue
        read = True
    return round(total), read


def seconds(dur: str) -> int:
    return duration_seconds(dur)[0]


class ScriptError(Exception):
    """讲稿格式问题：messages 是已经本地化的诊断，调用方转成 SystemExit 报给作者。"""

    def __init__(self, messages: list[str]):
        super().__init__("\n".join(messages))
        self.messages = messages


class BuildError(SystemExit):
    """可复用库函数（报告分页、板块参数、源文件查找）的报错：调用方捕它来降级，
    不用再捕 SystemExit——那会连调用方自己的 sys.exit 一起吞掉。继承 SystemExit：
    库函数直接作为命令行跑时，退出码与 stderr 和以前完全一样。"""


def page_heads(script: str) -> list[re.Match]:
    """中英页头按出现顺序合并：`### 第 N 页｜标题` 与 `### Page N｜Title` 可以在同一份讲稿里混用。

    两种写法的 group(1) 都是页码、group(2) 都是标题。
    """
    return sorted((*PAGE_HEAD.finditer(script), *PAGE_HEAD_EN.finditer(script)), key=lambda m: m.start())


def field_name(label: str) -> str | None:
    """字段名归一：中文原名或英文写法（大小写、空格不限）→ 规范中文名；认不出返回 None。"""
    return FIELD_BY_LABEL.get(" ".join(label.split()).lower())


def line_no(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def line_of(text: str, pos: int) -> str:
    """pos 所在的整行（从 pos 到行尾）。"""
    end = text.find("\n", pos)
    return text[pos : len(text) if end < 0 else end]


def clip(text: str, limit: int = 60) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def join_lines(locale: str | None, lines: list[int]) -> str:
    """诊断里的行号列表：英文用逗号加空格，中文用顿号。"""
    return (", " if ui_locale(locale) == "en" else "、").join(str(x) for x in lines)


def qa_pair(line: str) -> tuple[str, str]:
    """一行问答拆成 (问, 答)：答的标记取先出现的那个，问的标记在开头时才去掉。"""
    m = QA_ANSWER.search(line)
    q, a = (line[: m.start()], line[m.end() :]) if m else (line, "")
    return QA_QUESTION.sub("", q, count=1).strip(), a.strip()


def ui_locale(locale: str | None) -> str:
    """本次生成用的具体语言：auto 按系统语言，没有配置（旧审阅、旧调用）保持中文。"""
    import i18n

    try:
        return i18n.resolve_locale(locale, system_languages=i18n.system_languages())
    except i18n.LocaleError:
        return i18n.DEFAULT_LOCALE


def diag(locale: str | None, key: str, **params: object) -> str:
    """按当前语言取一条诊断文案。"""
    import i18n

    return i18n.translate(i18n.catalog(ui_locale(locale)), key, **params)


def parse_script(script: str, locale: str | None = None, path: str = "") -> tuple[str, str, list[dict], list[str]]:
    """返回 (H1 标题, 说明浮层 HTML, 逐页讲稿, 格式警告)。

    页头与字段的中英文写法都认，与界面语言无关：locale 只决定诊断用哪种语言说，path 只用在诊断里。
    认不出的字段名按正文保留（旧讲稿不会丢内容），重复字段采用最后一次的值，都给出警告；
    认不出的页头和重复的页码是格式错误，抛 ScriptError。
    """
    heads = page_heads(script)
    if not heads:
        raise ScriptError([diag(locale, "build.scriptNoPages", path=path, expected=diag(locale, "formats.pageHead"))])
    problems: list[str] = []
    starts = {h.start() for h in heads}
    for m in HEAD_LIKE.finditer(script):
        if m.start() in starts:
            continue
        problems.append(
            diag(
                locale,
                "build.scriptBadHead",
                path=path,
                line=line_no(script, m.start()),
                text=clip(line_of(script, m.start()).strip()),
                expected=diag(locale, "formats.pageHead"),
            )
        )
    seen: dict[int, list[int]] = {}
    for h in heads:
        seen.setdefault(int(h.group(1)), []).append(line_no(script, h.start()))
    for n, lines in sorted(seen.items()):
        if len(lines) > 1:
            problems.append(
                diag(locale, "build.scriptDuplicatePage", path=path, page=n, lines=join_lines(locale, lines))
            )
    if problems:
        raise ScriptError(problems)
    intro = script[: heads[0].start()]
    h1 = next((ln[2:].strip() for ln in intro.splitlines() if ln.startswith("# ")), "")
    pages, warnings = [], []
    for i, h in enumerate(heads):
        body = script[h.end() : heads[i + 1].start() if i + 1 < len(heads) else len(script)]
        base = h.end()  # body 里的偏移换算回整份讲稿的行号
        page_no = int(h.group(1))
        fields: dict[str, str] = {}
        known: list[tuple[re.Match, str]] = []
        for m in FIELD_LABEL.finditer(body):
            name = field_name(m.group(1))
            if name is None:
                warnings.append(
                    diag(
                        locale,
                        "build.scriptUnknownField",
                        page=page_no,
                        line=line_no(script, base + m.start()),
                        field=m.group(1).strip(),
                        known=diag(locale, "formats.fields"),
                    )
                )
                continue
            known.append((m, name))
        placed: dict[str, list[int]] = {}
        labels: dict[str, str] = {}
        for j, (m, name) in enumerate(known):
            end = known[j + 1][0].start() if j + 1 < len(known) else len(body)
            here = line_no(script, base + m.start())
            if name in fields:  # 重复字段：后面的值生效，并指出前面几次出现在哪几行
                placed[name].append(here)
                warnings.append(
                    diag(
                        locale,
                        "build.scriptDuplicateField",
                        page=page_no,
                        field=labels[name],
                        lines=join_lines(locale, placed[name]),
                    )
                )
            else:
                placed[name] = [here]
                labels[name] = m.group(1).strip()  # 诊断里用作者写的字段名，中英各按原样
            fields[name] = body[m.end() : end].strip()
        # 第一个字段之前的内容也按「讲法」显示：写错的字段名、漏掉的加粗都不会让文字凭空消失
        lead = body[: known[0][0].start()].strip() if known else ""
        talk_src = (lead + "\n" + fields.get("讲法", "")) if known else body.strip()
        talk = "".join(f"<p>{inline(ln)}</p>" for ln in talk_src.splitlines() if ln.strip() and ln.strip() != "---")
        qa = []
        for ln in fields.get("可能被问", "").splitlines():
            ln = ln.strip().lstrip("-*•").strip()
            if not ln:
                continue
            q, a = qa_pair(ln)
            qa.append({"q": inline(q), "a": inline(a)})
        dur = fields.get("时长", "").strip()
        sec, read = duration_seconds(dur)
        if dur and not read and re.search(r"\d", dur):
            # 有时长字段、里面也有数字，却一段都没读出来：写法看不懂，别静默按 0 秒算
            warnings.append(diag(locale, "build.scriptBadDuration", page=page_no, text=clip(dur)))
        pages.append(
            {
                "n": int(h.group(1)),
                "title": esc(h.group(2)),
                "dur": esc(dur),
                "sec": sec,
                "talk": talk,
                "next": inline(fields.get("过渡", "")),
                "qa": qa,
            }
        )
    return h1, md_block(intro), pages, warnings


# ---------- 报告解析 ----------
def find_pages(doc: str, *, locale: str | None = None) -> list[dict]:
    """按嵌套层级找出 class 含 page 且带 data-page 的 section（注释、脚本、样式里的标签不算）。"""
    masked = MASKED.sub(lambda m: " " * len(m.group(0)), doc)
    stack: list[tuple[int, dict[str, str], bool]] = []
    pages: list[dict] = []
    for m in SECTION_TAG.finditer(masked):
        if not m.group(1):
            attrs = attrs_of(doc[m.start() : m.end()])
            is_page = "page" in attrs.get("class", "").split() and "data-page" in attrs
            if is_page and any(p for _s, _a, p in stack):
                raise BuildError(diag(locale, "build.report.nested", page=attrs["data-page"]))
            stack.append((m.start(), attrs, is_page))
        elif stack:
            start, attrs, is_page = stack.pop()
            if is_page:
                pages.append({"attrs": attrs, "html": doc[start : m.end()]})
    unclosed = [a.get("data-page") for _s, a, p in stack if p]
    if unclosed:
        raise BuildError(diag(locale, "build.report.unclosed", pages=unclosed))
    out, seen = [], set()
    for p in pages:
        a = p["attrs"]
        try:
            n = int(a["data-page"].strip())
        except ValueError:
            raise BuildError(diag(locale, "build.report.pageNumber", page=repr(a["data-page"]))) from None
        if n in seen:
            raise BuildError(diag(locale, "build.report.duplicate", page=n))
        seen.add(n)
        key = a.get("data-key") or a.get("id", "").removeprefix("page-") or f"p{n}"
        hm = re.search(r"<h[1-3][^>]*>(.*?)</h[1-3]>", p["html"], re.S)
        out.append(
            {
                "n": n,
                "key": key,
                "stable": stable_key(key, bool(a.get("data-key"))),
                "html": p["html"],
                "title": strip_tags(hm.group(1)) if hm else key,
                "kind": a.get("data-kind", "").strip().lower(),
            }
        )
    return out


def duplicate_keys(pages: list[dict]) -> str:
    by_key: dict[str, list[int]] = {}
    for page in pages:
        by_key.setdefault(page["key"], []).append(page["n"])
    return ", ".join(f"{key} {numbers}" for key, numbers in by_key.items() if len(numbers) > 1)


def stable_key(key: str, explicit: bool = True) -> bool:
    """页面键能不能用来在重排页序后找回原页：由页码生成的（p3、page-3、3）不算。"""
    return explicit and not re.fullmatch(r"(?:p|page)?[-_]?\d+", str(key), re.I)


def _extract_class_text(fragment: str, cls: str) -> str:
    """提取指定 class 元素的内部纯文本（兼容 <strong> 等嵌套子标签）。"""
    m = re.search(rf'<([a-zA-Z0-9]+)\b[^>]*\bclass="[^"]*\b{re.escape(cls)}\b[^"]*"[^>]*>', fragment, re.S)
    if not m:
        return ""
    tag = m.group(1).lower()
    depth = 1
    pos = m.end()
    for tm in re.finditer(rf"<(/?){re.escape(tag)}\b[^>]*>", fragment[pos:], re.I | re.S):
        depth += -1 if tm.group(1) else 1
        if depth == 0:
            return strip_tags(fragment[pos : pos + tm.start()])
    return strip_tags(fragment[pos:].split("<", 1)[0])


class _NavigationLinkParser(HTMLParser):
    """仅收集实际锚点，忽略注释、原始文本元素和未实例化的模板。"""

    CDATA_CONTENT_ELEMENTS = ("script", "style", "textarea", "title")

    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, dict[str, str | None]]] = []
        self.anchors: dict[str, list[str]] = {}
        self.sections: list[str] = []
        self.template_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "template":
            self.template_depth += 1
        if self.template_depth:
            return
        attributes = dict(attrs)
        if tag == "section":
            current = self.sections[-1] if self.sections else ""
            if "page" in (attributes.get("class") or "").split() and attributes.get("data-page"):
                current = attributes["data-page"].strip()
            self.sections.append(current)
        source = self.sections[-1] if self.sections else ""
        if tag == "a":
            self.links.append((source, attributes))
        for anchor in {attributes.get("id"), attributes.get("name") if tag == "a" else None}:
            if anchor:
                self.anchors.setdefault(anchor, []).append(source)

    def handle_endtag(self, tag: str) -> None:
        if tag == "template" and self.template_depth:
            self.template_depth -= 1
        elif not self.template_depth and tag == "section" and self.sections:
            self.sections.pop()


def navigation_issues(pages: list[dict], doc: str, locale: str | None) -> list[tuple[str, str]] | None:
    """返回断链和无效范围，未声明跨页导航时返回 None。页序按原报告，不排序。"""
    if not pages:
        return None
    parser = _NavigationLinkParser()
    parser.feed(doc)
    parser.close()
    numbers = {p["n"]: p["key"] for p in pages}
    positions = {p["key"]: i for i, p in enumerate(pages)}

    def page_key(number):
        try:
            return numbers.get(int(number))
        except ValueError:
            return None

    found = False
    broken, ranges = [], []
    for source, attrs in parser.links:
        href = (attrs.get("href") or "").strip()
        ref = (attrs.get("data-page-ref") or "").strip()
        fragment = href.lower().startswith("#page-")
        has_range = "data-range-start" in attrs or "data-range-end" in attrs
        if not (fragment or has_range or "data-page-ref" in attrs):
            continue
        found = True
        key = page_key(source)
        origin = (
            diag(locale, "build.location.page", page=source, pageKey=key)
            if key
            else diag(locale, "build.location.document")
        )
        target = href[6:].strip() if fragment else None
        if fragment:
            anchors = parser.anchors.get(href[1:], [])
            if target not in positions or len(anchors) != 1 or page_key(anchors[0]) != target:
                broken.append(f"{origin} → {href}")
        if "data-page-ref" in attrs and (ref not in positions or (fragment and ref != target)):
            broken.append(f"{origin} → data-page-ref={ref or '?'}")
        if has_range:
            start = (attrs.get("data-range-start") or "").strip()
            end = (attrs.get("data-range-end") or "").strip()
            if start not in positions or end not in positions or positions[start] > positions[end]:
                ranges.append(f"{origin} → {start or '?'}..{end or '?'}")
    issues = []
    if broken:
        issues.append(
            ("report.nav-broken-link", diag(locale, "check.err.navBrokenLink", refs=", ".join(dict.fromkeys(broken))))
        )
    if ranges:
        issues.append(
            ("report.nav-bad-range", diag(locale, "check.err.navBadRange", items=", ".join(dict.fromkeys(ranges))))
        )
    return issues if found else None


def infer_sections(doc: str, sects: list[dict]) -> list[list]:
    """从报告目录推断板块：<a data-range-start data-range-end> 内的 .toc-label / .toc-title。"""
    by_key = {s["key"]: s["n"] for s in sects}
    order = {s["n"]: i for i, s in enumerate(sects)}
    cands, seen = [], set()
    visible = MASKED.sub("", doc)
    for m in re.finditer(r"<a\b([^>]*\bdata-range-start\s*=[^>]*)>(.*?)</a>", visible, re.S | re.I):
        attrs = attrs_of(m.group(1))
        a, b = by_key.get(attrs.get("data-range-start", "")), by_key.get(attrs.get("data-range-end", ""))
        if a is None or b is None or order[a] > order[b] or a > b:
            continue
        label_text = _extract_class_text(m.group(2), "toc-label")
        title_text = _extract_class_text(m.group(2), "toc-title")
        name = " ".join(x for x in (label_text, title_text) if x) or strip_tags(m.group(2))[:20]
        lo, hi = a, b
        if (lo, hi) in seen:
            continue
        seen.add((lo, hi))
        cands.append({"name": name, "lo": lo, "hi": hi, "labelled": bool(label_text)})
    # 目录页的主条目带 .toc-label；板块导航页里的子链接不带，有主条目时只取主条目
    if any(c["labelled"] for c in cands):
        cands = [c for c in cands if c["labelled"]]
    # 只保留最外层范围，嵌套在别的范围里的子板块不进导航条
    top = [
        c
        for c in cands
        if not any(
            o is not c and o["lo"] <= c["lo"] and c["hi"] <= o["hi"] and (o["lo"], o["hi"]) != (c["lo"], c["hi"])
            for o in cands
        )
    ]
    return [[c["name"], c["lo"], c["hi"]] for c in sorted(top, key=lambda c: c["lo"])]


def parse_sections_arg(arg: str, *, locale: str | None = None) -> list[list]:
    out = []
    for part in re.split(r"[,，]", arg):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^(.+?)[:：]\s*(\d+)\s*(?:[-–~]\s*(\d+))?$", part)
        if not m:
            raise BuildError(diag(locale, "build.report.sections", part=repr(part)))
        name, start = m.group(1).strip(), int(m.group(2))
        end = int(m.group(3) or start)
        if start > end:
            raise BuildError(diag(locale, "build.sections.range", index=len(out) + 1, name=name, start=start, end=end))
        out.append([name, start, end])
    return out


def section_at(n: int, sections: list[list]) -> list | None:
    """导航范围可能重叠，清单和重建检查都取第一个匹配项。"""
    return next((s for s in sections if s[1] <= n <= s[2]), None)


def manifest_pages(pages: list[dict], sections: list[list]) -> list[dict]:
    return [
        {
            "n": p["n"],
            "key": p["key"],
            "stable": p["stable"],
            "title": html.unescape(p["title"]),
            "section": section[0] if (section := section_at(p["n"], sections)) else "",
            **(
                {"w": p["w"], "h": p["h"], "orient": p["orient"], "label": p["label"]}
                if "w" in p and "label" in p
                else {"w": p["w"], "h": p["h"], "orient": p["orient"]}
                if "w" in p
                else {}
            ),
        }
        for p in pages
    ]


def unique_stable_pages(pages: list[dict]) -> dict[str, dict]:
    counts = Counter(p.get("key") for p in pages)
    return {p["key"]: p for p in pages if p.get("stable") and p.get("key") and counts[p["key"]] == 1}


def section_move(before: dict, page: dict, sections: list[list], locale: str | None) -> str | None:
    """复用的范围按页码固定，可据此区分同名板块，也能还原上次暂时关闭的导航。"""
    if not isinstance(before.get("section"), str) or not isinstance(before.get("n"), int):
        return None
    if before["n"] == page["n"]:
        return None
    source = section_at(before["n"], sections)
    target = section_at(page["n"], sections)
    if source == target:
        return None
    if source and target and source[0] == target[0]:
        return diag(
            locale,
            "build.sections.movedRange",
            page=page["n"],
            title=page["title"],
            name=source[0],
            oldStart=source[1],
            oldEnd=source[2],
            newStart=target[1],
            newEnd=target[2],
        )
    unassigned = diag(locale, "build.sections.unassigned")
    return diag(
        locale,
        "build.sections.moved",
        page=page["n"],
        title=page["title"],
        before=source[0] if source else unassigned,
        after=target[0] if target else unassigned,
    )


def section_changes(manifest: dict, pages: list[dict], sections: list[list], locale: str | None) -> list[str]:
    """比较沿用手工页码范围前后的清单。只用稳定键判断是否换页。"""
    previous = manifest.get("pages")
    if not isinstance(previous, list) or not previous:
        return []
    old = {
        p["n"]: p
        for p in previous
        if isinstance(p, dict) and type(p.get("n")) is int and isinstance(p.get("key", ""), str)
    }
    current = {p["n"]: p for p in pages}
    old_keys = unique_stable_pages(list(old.values()))
    current_keys = unique_stable_pages(pages)
    tracked = old_keys.keys() & current_keys.keys()
    changes = []
    if len(previous) != len(pages):
        changes.append(diag(locale, "build.sections.pageCount", before=len(previous), after=len(pages)))
    for name, start, end in sections:
        boundaries = [(start, "build.sections.start")]
        if end != start:
            boundaries.append((end, "build.sections.end"))
        for n, message in boundaries:
            before, after = old.get(n), current.get(n)
            if not before or not before.get("key"):
                continue
            if after is None:
                # HTML 页码允许不连续，页数未变时也可能丢失范围端点。
                if before["key"] in old_keys:
                    changes.append(
                        diag(locale, "build.sections.lostEndpoint", name=name, page=n, title=before.get("title", ""))
                    )
                continue
            if before["key"] == after["key"]:
                continue
            # 一侧无稳定键时，另一侧的原页若能在对方清单中找到，也能确认换页。
            both_stable = before["key"] in old_keys and after["key"] in current_keys
            if both_stable or before["key"] in tracked or after["key"] in tracked:
                changes.append(
                    diag(
                        locale,
                        message,
                        name=name,
                        page=n,
                        beforeTitle=before.get("title", ""),
                        beforeKey=before["key"],
                        afterTitle=after["title"],
                        afterKey=after["key"],
                    )
                )
    for page in pages:
        stable = page["key"] in current_keys
        before = old_keys.get(page["key"]) if stable else None
        if before:
            moved = section_move(before, page, sections, locale)
            if moved is not None:
                changes.append(moved)
        elif not page["section"]:
            # 同页码原本就留空时，只有能认出新页，或能在别处找回原页，才算新增空缺。
            prior = old.get(page["n"])
            if prior:
                key = prior.get("key")
                if key not in old_keys or (not stable and key not in current_keys):
                    continue
            elif len(old) != len(previous):
                # 旧页码不全，无法确定这页是否原本就留空。
                continue
            changes.append(diag(locale, "build.sections.uncovered", page=page["n"], title=page["title"]))
    return changes


def check_sections(
    sections: list[list], page_numbers: set[int], check: dict, locale: str | None, stale: str | None = None
) -> None:
    """核对交付方声明的板块导航。页面和清单都使用同一份 sections。"""
    if not isinstance(check, dict):
        raise BuildError(diag(locale, "build.sections.invalid"))
    names = check.get("names", [])
    count = check.get("count")
    if (
        not isinstance(names, list)
        or any(not isinstance(name, str) or not name.strip() for name in names)
        or (count is not None and (type(count) is not int or count < 1))
    ):
        raise BuildError(diag(locale, "build.sections.invalid"))
    errors = []
    if not sections:
        errors.append(diag(locale, "build.sections.missing"))
    if count is not None and count != len(sections):
        errors.append(diag(locale, "build.sections.count", expected=count, actual=len(sections)))
    for index, (name, start, end) in enumerate(sections, 1):
        if not name.strip() or start > end or start not in page_numbers or end not in page_numbers:
            errors.append(diag(locale, "build.sections.range", index=index, name=name, start=start, end=end))
    if names:
        for i in range(max(len(names), len(sections))):
            if i >= len(sections):
                errors.append(diag(locale, "build.sections.absent", index=i + 1, expected=names[i]))
            elif i >= len(names):
                errors.append(diag(locale, "build.sections.extra", index=i + 1, actual=sections[i][0]))
            elif names[i] != sections[i][0]:
                errors.append(
                    diag(locale, "build.sections.name", index=i + 1, expected=names[i], actual=sections[i][0])
                )
    if stale is not None:
        errors.append(stale)
    if errors:
        raise BuildError("\n".join(errors))


# ---------- 资源内联 ----------
ASSET_TYPES = ("image/", "font/", "audio/", "video/")
CSS_STRING = r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')"""
CSS_COMMENT = r"/\*(?:[^*]|\*(?!/))*\*/"
CSS_RESOURCE = re.compile(
    rf"""{CSS_COMMENT}|{CSS_STRING}"""
    rf"""|@import(?:\s|{CSS_COMMENT})*(?P<sheet>{CSS_STRING}|url\([^)]*\))"""
    r"""|url\(\s*(?P<quote>["']?)(?P<url>.*?)(?P=quote)\s*\)""",
    re.I | re.S,
)


class Assets:
    """把本地相对路径资源换成 data URI；外链、找不到、超出允许目录或类型不对的文件记警告后跳过。

    只内联 root（默认报告所在目录）之内的图片、字体、音视频；样式表另行处理。
    这样报告里写错的路径（例如 ../../.ssh/id_rsa）不会被悄悄塞进要分享出去的单文件页面。
    """

    def __init__(
        self,
        root: Path,
        *,
        locale: str | None = None,
        capture: bool = False,
        probe: bool = False,
        aliases: dict[str, str] | None = None,
    ) -> None:
        self.locale = locale
        if fsutil.is_unc_or_device_path(root, allow_local_extended=True):
            raise BuildError(f"Unsupported UNC or device path: {root}")
        self.root = root.resolve()
        self.cache: dict[Path, str] = {}
        self.warnings: list[str] = []
        self.total = 0
        self.capture = capture
        self.probe = probe
        self.inputs: dict[str, dict] = {}
        self.has_references = False
        self.page: dict | None = None
        self.problems: list[str] = []
        self.files: set[Path] = set()
        self.aliases = dict(aliases or {})

    def skip(self, reason: str) -> None:
        location = (
            diag(self.locale, "build.location.page", page=self.page["n"], pageKey=self.page["key"])
            if self.page
            else diag(self.locale, "build.location.all")
        )
        message = diag(self.locale, "build.asset.issue", location=location, reason=reason)
        if message not in self.problems:
            self.problems.append(message)
            self.warn(message)

    def local(self, ref: str, base: Path) -> Path | None:
        """解析本地引用；拒绝 UNC/设备路径并拦截超出允许目录的引用。"""
        stripped = ref.strip()
        raw_ref = unquote(stripped.split("#", 1)[0].split("?", 1)[0]).strip()
        if fsutil.is_unc_or_device_path(stripped) or fsutil.is_unc_or_device_path(raw_ref):
            self.skip(diag(self.locale, "build.asset.external", ref=stripped[:120]))
            return None
        candidate = self.root / self.aliases[raw_ref] if raw_ref in self.aliases else base / raw_ref
        try:
            path = candidate.resolve()
        except (ValueError, OSError, RuntimeError):
            self.skip(diag(self.locale, "build.asset.missing", ref=ref[:120], base=base))
            return None
        if not path.is_relative_to(self.root):
            self.skip(diag(self.locale, "build.asset.outside", ref=ref[:120], root=self.root))
            return None
        return path

    def include(self, ref: str, base: Path, path: Path) -> None:
        """Remember source files consumed by the HTML preview, including supported absolute references."""
        if not self.capture:
            return
        raw_ref = unquote(ref.strip().split("#", 1)[0].split("?", 1)[0]).strip()
        if Path(raw_ref).is_absolute():
            self.aliases[raw_ref] = path.relative_to(self.root).as_posix()
        elif Path(os.path.abspath(base.resolve() / raw_ref)) != path:
            raise vault.VaultError("unsafe-path")
        self.files.add(path)

    def record_input(self, path: Path, data: bytes | None = None) -> None:
        """只记录解析器实际接受的相对路径和使用范围。共用资源只读一次。"""
        name = path.relative_to(self.root).as_posix()
        if name not in self.inputs:
            digest = hashlib.sha256(data if data is not None else path.read_bytes()).hexdigest()
            self.inputs[name] = {"sha256": digest, "shared": False, "pages": []}
        row = self.inputs[name]
        if self.page is None:
            row["shared"] = True
        elif self.page["key"] not in row["pages"]:
            row["pages"].append(self.page["key"])

    def uri(self, ref: str, base: Path) -> str | None:
        r = ref.strip()
        low = r.lower()
        if not r or low.startswith(("data:", "#", "mailto:", "javascript:", "blob:", "about:")):
            return None
        self.has_references = True
        raw_ref = unquote(r.split("#", 1)[0].split("?", 1)[0]).strip()
        if (
            low.startswith(("http:", "https:", "//"))
            or fsutil.is_unc_or_device_path(r)
            or fsutil.is_unc_or_device_path(raw_ref)
        ):
            self.skip(diag(self.locale, "build.asset.external", ref=r[:120]))
            return None
        path = self.local(r, base)
        if path is None:
            return None
        if path in self.cache:
            self.include(r, base, path)
            return self.cache[path]
        if not path.is_file():
            self.skip(diag(self.locale, "build.asset.missing", ref=r[:120], base=base))
            return None
        mime = EXTRA_MIME.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if not mime.startswith(ASSET_TYPES):
            self.skip(diag(self.locale, "build.asset.type", mime=mime, ref=r[:120]))
            return None
        size = path.stat().st_size
        if size > MAX_ASSET:
            self.skip(diag(self.locale, "build.asset.large", limit=MAX_ASSET // 1024 // 1024, path=path))
            return None
        try:
            if self.probe:
                self.record_input(path)
                return None
            data = f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode()
        except OSError:
            self.skip(diag(self.locale, "build.asset.missing", ref=r[:120], base=base))
            return None
        self.include(r, base, path)
        self.cache[path] = data
        self.total += size
        return data

    def warn(self, msg: str) -> None:
        if msg not in self.warnings:
            self.warnings.append(msg)

    def css(self, css: str, base: Path) -> str:
        def rep(m: re.Match) -> str:
            if m["sheet"] is not None:
                # 审阅页不能加载外部样式，@import 也不会随 link 一起内联。
                self.has_references = True
                self.skip(diag(self.locale, "build.asset.importCss", ref=m["sheet"][:120]))
            if m["url"] is None:
                return m.group(0)
            got = self.uri(m["url"], base)
            return f"url({got})" if got else m.group(0)

        return CSS_RESOURCE.sub(rep, css)

    def html(self, frag: str, base: Path) -> str:
        def tag(m: re.Match) -> str:
            raw = m.group()
            if raw.startswith("<!--") or re.match(r"<(?:script|textarea|template|title)\b", raw, re.I):
                return raw
            if re.match(r"<style\b", raw, re.I):
                return self.css(raw, base)
            image = bool(re.match(r"<image\b", raw, re.I))

            def attr(match: re.Match) -> str:
                name = match.group(1).lower()
                value = match.group(match.lastindex)
                if name == "srcset":
                    # data: 的逗号属于 URI，不把其中的数据段当成本地路径。
                    parts = []
                    for cand in re.split(r",\s+" if "data:" in value.lower() else ",", value):
                        bits = cand.strip().split(None, 1)
                        if bits:
                            got = self.uri(html.unescape(bits[0]), base)
                            parts.append(" ".join([got or bits[0], *bits[1:]]))
                    new_value = ", ".join(parts)
                elif name in ("src", "poster") or (image and name in ("href", "xlink:href")):
                    new_value = self.uri(html.unescape(value), base)
                elif name in ("style", "fill", "stroke", "filter", "mask", "clip-path"):
                    new_value = self.css(value, base)
                else:
                    return match.group()
                if not new_value or new_value == value:
                    return match.group()
                pos = match.start(match.lastindex) - match.start()
                text = match.group()
                return text[:pos] + new_value + text[pos + len(value) :]

            return ATTR.sub(attr, raw)

        return re.sub(
            r"""<!--.*?-->|<(?P<raw>script|style|textarea|template|title)\b[^>]*>.*?</(?P=raw)\s*>|<[a-z][\w:-]*(?:[^<>"']|"[^"]*"|'[^']*')*>""",
            tag,
            frag,
            flags=re.I | re.S,
        )


# ---------- 样式：适配 Shadow DOM ----------
SEL_ROOT = re.compile(r"""(?<![\w.#\-\]\)"'=])(:root|html|body)((?:\.[\w-]+|#[\w-]+|\[[^\]]*\])*)(?![\w-])""")
NESTING_AT = {"media", "supports", "layer", "container", "document", "scope"}


def _skip(css: str, i: int) -> int:
    """i 处若是注释或字符串，返回其后位置；否则原样返回。"""
    if css.startswith("/*", i):
        j = css.find("*/", i + 2)
        return len(css) if j < 0 else j + 2
    if css[i] in "\"'":
        q, j = css[i], i + 1
        while j < len(css) and css[j] != q:
            j += 2 if css[j] == "\\" else 1
        return j + 1
    return i


def _block_end(css: str, i: int) -> int:
    """i 指向 '{' 之后；返回与之匹配的 '}' 的位置。"""
    depth = 1
    while i < len(css):
        j = _skip(css, i)
        if j != i:
            i = j
            continue
        if css[i] == "{":
            depth += 1
        elif css[i] == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return len(css)


SEL_MASK = re.compile(r"""\\.|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\[[^\]]*\]|::(?:part|slotted)\([^)]*\)""")


def _rewrite_selector(prelude: str) -> str:
    """只改写真正的 html / body / :root 选择器：引号、属性选择器、转义字符、::part() 里的同名文字不动。"""
    masked = SEL_MASK.sub(lambda m: m.group(0)[0] + "_" * (len(m.group(0)) - 1), prelude)
    out, last = [], 0
    for m in SEL_ROOT.finditer(masked):
        tag, suf = m.group(1), prelude[m.start(2) : m.end(2)]
        out.append(prelude[last : m.start()])
        out.append("#ae-stage" + suf if tag == "body" else (f":host({suf})" if suf else ":host"))
        last = m.end()
    out.append(prelude[last:])
    return "".join(out)


ROOT_FS = re.compile(r"(?:^|[};])\s*((?:html|:root)\s*(?:,[^{};]*)?)\{([^}]*)\}")
SAFE_FS = re.compile(r"^\d+(?:\.\d+)?(?:px|%|pt|em|rem)$")


def root_font_size(css: str) -> str | None:
    """报告在 html / :root 上设的字号。Shadow DOM 里 rem 按外层文档的根字号算，生成时把它搬到外层。"""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    found = None
    for m in ROOT_FS.finditer(css):
        sel = [x.strip() for x in m.group(1).split(",")]
        if not any(x in ("html", ":root") for x in sel):
            continue
        for d in re.finditer(r"font-size\s*:\s*([^;!}]+)", m.group(2)):
            v = d.group(1).strip()
            if SAFE_FS.match(v):
                found = v
    return found


def shadow_css(css: str) -> str:
    """报告样式放进 Shadow DOM 后，:root / html 不再匹配：改写成 :host，body 改写成 #stage。"""
    out, i, start = [], 0, 0
    while i < len(css):
        j = _skip(css, i)
        if j != i:
            i = j
            continue
        ch = css[i]
        if ch == ";" or ch == "}":
            out.append(css[start : i + 1])
            start = i = i + 1
            continue
        if ch == "{":
            prelude = css[start:i]
            end = _block_end(css, i + 1)
            inner = css[i + 1 : end]
            at = re.match(r"\s*@([\w-]+)", prelude)
            if at:
                body = shadow_css(inner) if at.group(1).lower() in NESTING_AT else inner
                out.append(prelude + "{" + body + "}")
            else:
                out.append(_rewrite_selector(prelude) + "{" + inner + "}")
            start = i = end + 1
            continue
        i += 1
    out.append(css[start:])
    return "".join(out)


def report_parts(doc: str, report: Path, assets: Assets) -> tuple[str, str, list[dict]]:
    """取报告的 <title>、样式（含本地样式表）与逐页 section，并内联本地资源。"""
    base = report.resolve().parent
    title_m = re.search(r"<title>(.*?)</title>", doc, re.S | re.I)
    css_parts = []
    # 去掉注释与脚本后，按出现顺序收集 <link rel=stylesheet> 与 <style>（保持原来的层叠顺序）
    visible = MASKED.sub(
        lambda m: m.group(0) if m.group(0).lower().startswith("<style") else " " * len(m.group(0)), doc
    )
    for m in re.finditer(r"<link\b[^>]*>|<style\b[^>]*>(.*?)</style\s*>", visible, re.S | re.I):
        if m.group(0).lower().startswith("<style"):
            css_parts.append(assets.css(m.group(1), base))
            continue
        a = attrs_of(m.group(0))
        if "stylesheet" not in a.get("rel", "").lower().split() or not a.get("href"):
            continue
        assets.has_references = True
        href = a["href"].strip()
        raw_href = unquote(href.split("#", 1)[0].split("?", 1)[0]).strip()
        if (
            href.lower().startswith(("http:", "https:", "//"))
            or fsutil.is_unc_or_device_path(href)
            or fsutil.is_unc_or_device_path(raw_href)
        ):
            assets.skip(diag(assets.locale, "build.asset.externalCss", ref=href[:120]))
            continue
        f = assets.local(href, base)
        if f is None:
            continue
        try:
            if f.is_file():
                raw_css = f.read_bytes()
                if assets.probe:
                    assets.record_input(f, raw_css)
                css = raw_css.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
                assets.include(href, base, f)
                css_parts.append(assets.css(css, f.parent))
                continue
        except OSError:
            pass
        assets.skip(diag(assets.locale, "build.asset.missingCss", ref=href))
    sects = find_pages(doc, locale=assets.locale)
    for s in sects:
        assets.page = s
        s["html"] = assets.html(s["html"], base)
    assets.page = None
    raw_css = "\n".join(css_parts)
    assets.root_fs = root_font_size(raw_css)
    return (strip_tags(title_m.group(1)) if title_m else ""), shadow_css(raw_css), sects


# ---------- 输出 ----------
def _js(obj: object) -> str:
    """嵌入 <script> 的 JSON：转义 </ 与 <!-- 防止提前结束脚本。"""
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/").replace("<!--", "<\\!--")


def page_csp(page_html: str) -> str:
    """与 serve.py 的响应头一致：只放行页面自身的内联脚本（按 sha256）。用于 file:// 打开时。

    哈希算法与 serve.py 的响应头共用一份；这一版不带 frame-ancestors、没有脚本时也不兜底。
    """
    hashes = fsutil.script_hashes(page_html)
    return (
        f"default-src 'none'; script-src {hashes}; style-src 'unsafe-inline'; img-src data: blob:; "
        "font-src data:; media-src 'self' data: blob:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
        "object-src 'none'"
    )


def write_private(path: Path, text: str) -> None:
    """原子写入（临时文件 + os.replace），权限 0600：服务读到的不会是写了一半的文件。"""
    import fsutil

    fsutil.atomic_write(path, text, prefix="." + path.name + "-", fsync=False)


class _ReviewCommit:
    """构建提交阶段的撤销记录：动过审阅目录里的哪些文件、它们原来是什么。

    提交点之前失败或被 Ctrl+C 打断时整体恢复。批注文件（notes.json）不在这里：恢复只退回对照页、
    清单和导出缓存，不会覆盖期间新写的批注。"""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._before: dict[Path, tuple[Path, os.stat_result] | None] = {}
        self.committed = False

    def _remember(self, path: Path) -> None:
        if path in self._before:
            return
        if not path.exists():
            self._before[path] = None
            return
        # 先在同一文件系统保留旧版。即使写清单时空间耗尽，恢复也只需改名。
        backup = self._folder / path.name
        original = path.lstat()
        shutil.copy(path, backup, follow_symlinks=False)
        self._before[path] = (backup, original)

    def write_text(self, path: Path, text: str) -> None:
        self._remember(path)
        write_private(path, text)

    def write_bytes(self, path: Path, data: bytes, *, prefix: str) -> None:
        self._remember(path)
        fsutil.atomic_write_bytes(path, data, prefix=prefix)

    def remove(self, path: Path) -> None:
        if path.exists():
            self._remember(path)
            path.unlink()

    def mark(self) -> None:
        self.committed = True

    def restore(self) -> list[str]:
        """把动过的文件恢复成构建前的内容与权限，返回没能恢复的文件名。恢复期间不响应 Ctrl+C。"""
        failed = []
        with fsutil.deferred_interrupts():
            for path, previous in self._before.items():
                try:
                    if previous is None:
                        path.unlink(missing_ok=True)
                    else:
                        backup, original = previous
                        # 写入均用原子替换。原始文件还在，说明失败发生在替换前，不要误报恢复失败。
                        if not path.exists() or not os.path.samestat(original, path.lstat()):
                            os.replace(backup, path)
                except OSError:
                    failed.append(path.name)
        return failed


@contextlib.contextmanager
def _publication(out: Path, locale: str | None):
    """持有元数据锁时发布和回滚，避免覆盖释放锁后其他构建写入的版本。"""
    commit = None
    try:
        with tempfile.TemporaryDirectory(dir=out, prefix=".publish-") as folder:
            commit = _ReviewCommit(Path(folder))
            try:
                yield commit
            except BaseException:
                if not commit.committed:
                    failed = commit.restore()
                    if failed:
                        message = diag(locale, "build.commit.restoreFailed", count=len(failed), paths=", ".join(failed))
                        print(message, file=sys.stderr)
                raise
    except OSError as exc:
        if commit is not None and commit.committed:
            raise  # 批注日志等提交点之后的故障保留原来的异常。
        raise BuildError(diag(locale, "build.output.write", detail=exc)) from None


def check_output(out: Path, previous: dict, sources: tuple, locale: str | None) -> None:
    """只替换这份审阅的派生文件，输出不得与源文件重合。"""
    import ledger

    # 旧清单可能没有 app。仅有一个同名的 sources 字段不能证明这是审阅目录。
    legacy_sources = previous.get("sources")
    known = previous.get("app") == APP or (
        "app" not in previous
        and isinstance(legacy_sources, dict)
        and isinstance(legacy_sources.get("report"), str)
        and legacy_sources["report"].strip()
        and (
            ledger.RID.fullmatch(str(previous.get("reviewId", "")))
            or isinstance(previous.get("sourcesRel"), dict)
            or (isinstance(previous.get("pages"), list) and isinstance(previous.get("build"), dict))
        )
    )
    for target in (out / "index.html", out / "review.json"):
        if target.is_symlink() or (
            target.exists()
            and (
                not known
                or not target.is_file()
                or any(source is not None and source.is_file() and target.samefile(source) for source in sources)
            )
        ):
            raise BuildError(diag(locale, "build.output.conflict", path=target))


def read_skills(review_dir: Path) -> list[dict]:
    """审阅目录里代理写入的技能目录（skills.json），嵌进页面供「技能」输入栏做候选（本地文件模式也能用）。"""
    import notes_store

    return notes_store.skills_catalog(review_dir)


def read_always(review_dir: Path) -> list[dict]:
    """常驻技能（skills.json 的 always），嵌进页面：本地文件模式没有服务时也能看到、导出。"""
    import notes_store  # 与服务、命令行同一套宽松读取：坏项跳过、好项保留

    return notes_store.always_skills(review_dir)


def is_html_report(report: Path) -> bool:
    """逐页 HTML 报告；Word、PPT 和 MP4 自带全部内容，没有要一起复制的外部资源。"""
    import docx_review
    import pptx_report
    import video_review

    return not (
        video_review.is_mp4(report)
        or docx_review.is_word_like(report)
        or pptx_report.is_pptx(report)
        or pptx_report.is_ppt(report)
    )


def capture_assets(
    report: Path, asset_root: Path | None, aliases: dict[str, str] | None = None, *, locale: str | None = None
) -> Assets:
    """走一遍 HTML 报告，收集它实际用到的本地资源文件（files）和绝对路径引用的去处（aliases）。"""
    scanner = Assets(asset_root or report.resolve().parent, locale=locale, capture=True, aliases=aliases)
    try:
        report_parts(report.read_text(encoding="utf-8"), report, scanner)
    except UnicodeDecodeError:
        raise BuildError(diag(locale, "build.report.notText", path=report)) from None
    return scanner


def resolve_sources(
    review_dir: Path, manifest: dict | None = None, *, locale: str | None = None, include_pptx_pdf: bool = False
) -> dict[str, Path | None]:
    """先找相对路径，再找绝对路径。只有重建和搬家需要画面 PDF，快照与回写只用可编辑源文件。"""
    import ledger

    m = manifest if manifest is not None else ledger.read_manifest(review_dir)
    try:
        root = vault_reviews.review_root(review_dir)
    except vault.VaultError as exc:
        raise BuildError(f"{exc.code}: {diag(locale, f'vault.err.{exc.code}')}") from None
    problem = ledger.unsupported_format(m)
    if problem:  # 更高版本写下的报告格式：明确拒绝，不按普通文本读
        raise BuildError(problem)
    if m.get("format", {}).get("report") == "video":
        import video_review

        try:
            version_id = str(m.get("video", {}).get("currentVersionId") or "V1")
            media = video_review.media_path(review_dir, m, version_id)
            if root is not None and (not media.is_file() or not vault.contains_path(media)):
                raise BuildError(diag(locale, "vault.err.material-missing"))
            return {"report": media, "script": None}
        except vault.VaultError as exc:
            raise BuildError(diag(locale, f"vault.err.{exc.code}")) from None
        except video_review.MediaError as exc:
            raise BuildError(diag(locale, "build.video.error", path=review_dir, reason=exc.localized(locale))) from exc
    if "sourcesRel" in m:  # 0.1 版格式：sources 是绝对路径
        rel, absolute = m.get("sourcesRel") or {}, m.get("sources") or {}
    else:
        rel, absolute = m.get("sources") or {}, m.get("sourcesAbs") or {}
    out: dict[str, Path | None] = {}
    keys = ["report", "script"]
    if include_pptx_pdf and (m.get("pptx") or {}).get("renderer", {}).get("source") == "external-pdf":
        keys.append("pptxPdf")
    try:
        for k in keys:
            cand = [review_dir / rel[k]] if rel.get(k) else []
            cand += [Path(absolute[k])] if absolute.get(k) else []
            for path in cand:
                _reject_unc_path(path)
            hit = next((c.resolve() for c in cand if c.is_file() and (root is None or vault.contains_path(c))), None)
            if hit is None and (cand or k == "pptxPdf"):
                tried = diag(locale, "build.source.listSep").join(str(c) for c in cand)
                if k == "pptxPdf":
                    raise BuildError(diag(locale, "build.pptx.pdfUnreadable", detail=tried or "--pptx-pdf"))
                raise BuildError(
                    diag(locale, "build.source.missing", kind=diag(locale, "cli.show.source." + k), paths=tried)
                )
            out[k] = hit
    except vault.VaultError as exc:
        raise BuildError(f"{exc.code}: {diag(locale, f'vault.err.{exc.code}')}") from None
    if root is not None and out["report"] is None:
        raise BuildError(diag(locale, "vault.err.material-missing"))
    return out


def verification_sources(review_dir: Path, manifest: dict) -> dict[str, Path | None] | None:
    """批次收尾查不到原件时留待补验。生成、搬迁和写回仍用严格的 resolve_sources。"""
    try:
        return resolve_sources(review_dir, manifest)
    except BuildError:
        return None


def pptx_parts(
    report: Path, locale: str | None, pptx_pdf: Path | None = None, powerpoint: dict | None = None
) -> tuple[str, str, list[dict], dict]:
    """PPTX 报告 → (标题, 样式, 逐页 section, PPTX 元数据)。渲染走本机工具，缺工具或
    转换失败时报明确的原因，不按文本读，也不静默给空白页。powerpoint 见 pptx_report.parts。"""
    import pptx_report

    try:
        r = pptx_report.parts(report, pptx_pdf, powerpoint=powerpoint)
    except pptx_report.PptxReportError as exc:
        raise BuildError(_pptx_error(exc, locale, report)) from None
    sects = [
        {
            "n": pg["n"],
            "key": pg["key"],
            "stable": True,
            "html": pg["html"],
            "title": pg["title"],
            "w": pg["w"],
            "h": pg["h"],
            "orient": pg["orient"],
        }
        for pg in r["pages"]
    ]
    return r["title"], r["css"], sects, r["meta"]


def _check_export_cache(cache: Path, previous: dict, exporting: bool, sources: tuple, locale: str | None) -> bool:
    """只处理由这份审阅登记的导出缓存。返回改用其他画面来源时可否删除旧缓存。"""
    pptx = previous.get("pptx")
    prior = pptx.get("renderer") if isinstance(pptx, dict) else None
    owned = (
        previous.get("app") == APP
        and isinstance(prior, dict)
        and prior.get("source") == "powerpoint"
        and bool(prior.get("pdfFingerprint"))
        and bool(prior.get("pairedPptxFingerprint"))
    )
    if not exporting and not owned:
        return False
    if cache.is_symlink():
        raise BuildError(diag(locale, "build.pptx.cacheConflict", path=cache))
    if not cache.exists():
        return False
    if not owned or not cache.is_file():
        raise BuildError(diag(locale, "build.pptx.cacheConflict", path=cache))
    # 用户可以改用目录中这份 PDF 作外部原件；一旦选中，它就不再是可删的缓存。
    if any(source is not None and source.is_file() and cache.samefile(source) for source in sources):
        if not exporting:
            return False
        raise BuildError(diag(locale, "build.pptx.cacheConflict", path=cache))
    return not exporting


def _pptx_error(exc: pptx_report.PptxReportError, locale: str | None, report: Path) -> str:
    """pptx_report.PptxReportError → 诊断文案。导出失败之外 PowerPoint 里还留着没关掉的副本时，
    另行说明它的名字和目录。"""
    leftover = getattr(exc, "left_open", None)
    if leftover and exc.code == "powerpointLeftOpen":
        return diag(locale, "build.pptx.powerpointLeftOpen", name=leftover[0], path=leftover[1])
    message = diag(locale, f"build.pptx.{exc.code}", path=report, detail=exc.detail)
    if leftover:
        message += "\n" + diag(locale, "build.pptx.powerpointLeftOpen", name=leftover[0], path=leftover[1])
    return message


def pptx_warnings(meta: dict, locale: str | None) -> list[str]:
    """PPT 构建诊断 → 当前语言的提示（画面来源、渲染证据、字体与未核验项）。"""
    renderer = meta["renderer"]
    message = {
        "external-pdf": "build.pptx.externalPdf",
        "powerpoint": "build.pptx.powerpoint",
    }.get(renderer.get("source"), "build.pptx.rendered")
    out = [diag(locale, message, pages=renderer["pages"])]
    if renderer.get("reused"):
        out.append(diag(locale, "build.pptx.powerpointReused"))
    if renderer.get("stale"):
        out.append(diag(locale, "build.pptx.stalePdf"))
    if meta.get("fonts", {}).get("warning") or meta.get("fonts", {}).get("installed") != "ok":
        out.append(diag(locale, "build.pptx.fonts"))
    unverified = meta.get("unverified") or []
    if unverified:
        sep = diag(locale, "build.pptx.listSep")
        out.append(
            diag(
                locale,
                "build.pptx.unverified",
                items=sep.join(diag(locale, f"build.pptx.unverified.{k}") for k in unverified),
            )
        )
    return out


def _pptx_view_element(e: dict, boxes: dict | None = None) -> dict:
    """元素模型瘦身到交互与定位所需：身份、几何、能力、文本段落与 run 边界（样式细节不进页面）。"""
    paragraphs = [
        {
            "n": p["index"],
            "text": p["text"],
            "digest": p["digest"],
            "runs": [{"start": r["start"], "end": r["end"]} for r in p["runs"]],
            **({"cell": p["cell"]} if "cell" in p else {}),
            **({"boxes": boxes[p["index"]]} if boxes and p["index"] in boxes else {}),
        }
        for p in e.get("paragraphs") or []
        if p.get("text")
    ]
    out = {
        "key": e["key"],
        "id": str(e.get("id") or ""),
        "name": e.get("name") or "",
        "kind": e["kind"],
        "z": e.get("z", 0),
        "geo": (e.get("geometry") or {}).get("normalized"),
        "cap": e["capabilities"],
        "digest": e.get("evidenceDigest") or "",
    }
    if paragraphs:
        out["paragraphs"] = paragraphs
    return out


def pptx_view(meta: dict | None) -> dict | None:
    """对照页用的 PPTX 摘要：渲染信息、字体证据、未核验项与逐页元素模型（交互与幻灯片定位的依据）。"""
    import pptx_report

    if meta is None:
        return None
    # 工具报错可包含本机或保险箱暂存路径，完整字体证据只留在清单。
    fonts = meta.get("fonts") or {}
    renderer = meta.get("renderer") or {}
    boxes = {} if renderer.get("stale") else meta.get("_boxes", {})
    return {
        "v": pptx_report.FORMAT_VERSION,
        "fp": meta.get("fingerprint") or "",
        "renderer": {k: renderer[k] for k in ("source", "tool", "pages", "stale") if k in renderer},
        "fonts": {k: fonts[k] for k in ("installed", "review", "warning") if k in fonts},
        "slides": [
            {
                "key": s["key"],
                "n": s["n"],
                "notes": bool(s.get("notes")),
                "elements": [
                    _pptx_view_element(e, boxes.get(s["key"], {}).get(e["key"], {})) for e in s.get("elements") or []
                ],
            }
            for s in meta.get("slides", [])
        ],
        "unverified": meta.get("unverified") or [],
    }


def docx_parts(report: Path, locale: str | None) -> tuple[str, str, list[dict], dict, str]:
    """DOCX 报告 → (标题, 样式, 逐页 section, DOCX 元数据, 文档语言)。读不了时报明确的原因，不按文本读。"""
    import docx_review

    try:
        r = docx_review.render(report)
    except docx_review.DocxError as exc:
        raise BuildError(diag(locale, f"build.docx.{exc.code}", path=report, detail=exc.detail)) from None
    sects = [
        {
            "n": pg["n"],
            "key": pg["key"],
            "stable": True,
            "html": pg["html"],
            "title": pg["title"],
            "w": pg["w"],
            "h": pg["h"],
            "orient": pg["orient"],
            "label": pg["label"],
        }
        for pg in r["pages"]
    ]
    meta = {
        "pagination": r["pagination"],
        "appPages": r["appPages"],
        "application": r["application"],
        "pages": len(sects),
        "diagnostics": r["diagnostics"],
        "fingerprint": r["fingerprint"],
        "anchorVersion": docx_review.ANCHOR_VERSION,
        "_paragraphs": r["paragraphs"],
    }  # 只给本次重建的重映射用，不写进 review.json
    return r["title"], shadow_css(r["css"]), sects, meta, r["lang"]


def docx_warnings(meta: dict, locale: str | None) -> list[str]:
    """DOCX 的分页可信度与支持矩阵诊断 → 当前语言的提示（只列有限制的结构，正常显示的不刷屏）。"""
    import docx_review

    out = []
    if meta["pagination"] != "verified":
        out.append(
            diag(
                locale,
                f"build.docx.pagination.{meta['pagination']}",
                pages=meta["pages"],
                app=meta.get("appPages") or "?",
                application=meta.get("application") or "?",
            )
        )
    sep = ", " if ui_locale(locale) == "en" else "、"
    for d in meta["diagnostics"]:
        if d["code"] in docx_review.INFO_KINDS or d["code"] == "estimatedPages":
            continue
        pages = sep.join(str(x) for x in d["pages"][:8]) + ("…" if len(d["pages"]) > 8 else "")
        extra = (
            (" · " + sep.join(d["examples"][:3]))
            if d["code"] in ("unknown", "numbering", "object") and d["examples"]
            else ""
        )
        out.append(
            diag(
                locale,
                "build.docx.diagLine",
                text=diag(locale, f"docx.diag.{d['code']}"),
                count=d["count"],
                pages=pages or "-",
            )
            + extra
        )
    return out


def file_label(name: str, rid: str) -> str:
    """导出文件名里的审阅标签：审阅名（只留文件名安全的字符，最多 40 字）+ 标识前 4 位，两份审阅同名也分得开。"""
    slug = re.sub(r"[^\w.-]+", "_", name).strip("._")[:40] or "审阅"
    return f"{slug}_{rid[:4]}"


def _reject_unc_path(path: Path | None) -> None:
    if path is not None and fsutil.is_unc_or_device_path(path, allow_local_extended=True):
        raise BuildError(f"Unsupported UNC or device path: {path}")


def build(
    report: Path,
    script: Path | None,
    out: Path,
    title: str | None = None,
    sections_arg: str | None = None,
    no_sections: bool = False,
    lenient: bool = False,
    asset_root: Path | None = None,
    name: str | None = None,
    skills_from: list[Path] | None = None,
    no_scan_skills: bool = False,
    locale: str | None = None,
    video_composition: str | None = None,
    reuse_movie: Path | None = None,
    no_reuse: bool = False,
    render_timeout: float | None = None,
    section_check: dict | None = None,
    pptx_pdf: Path | None = None,
    pptx_renderer: str | None = None,
    rebuild: bool = False,
) -> dict:
    try:
        with vault_reviews.operation(out) as root:
            return _build(
                report,
                script,
                out,
                title,
                sections_arg,
                no_sections,
                lenient,
                asset_root,
                name,
                skills_from,
                no_scan_skills,
                locale,
                video_composition,
                reuse_movie,
                no_reuse,
                render_timeout,
                root,
                section_check,
                pptx_pdf,
                pptx_renderer,
                rebuild,
            )
    except vault.VaultError as exc:
        raise BuildError(f"{exc.code}: {diag(locale, f'vault.err.{exc.code}')}") from None


def _build(
    report,
    script,
    out,
    title,
    sections_arg,
    no_sections,
    lenient,
    asset_root,
    name,
    skills_from,
    no_scan_skills,
    locale,
    video_composition,
    reuse_movie,
    no_reuse,
    render_timeout,
    root,
    section_check,
    pptx_pdf,
    pptx_renderer,
    rebuild,
) -> dict:
    for item in (report, script, out, asset_root, reuse_movie, pptx_pdf, *(skills_from or ())):
        _reject_unc_path(item)
    import docx_review
    import i18n
    import ledger
    import notes_store
    import pptx_powerpoint
    import pptx_report
    import video_review

    preview = ledger.read_manifest(out) if out.exists() else {}
    try:
        # 调用方没写 --locale 时沿用已有 review.json；两边都没有则不写入（旧审阅保持中文）
        locale_choice = i18n.canonical_choice(
            i18n.effective_choice(locale, os.environ.get("AE_LOCALE"), preview.get("locale"))
        )
    except i18n.LocaleError as exc:
        raise SystemExit(f"错误：{exc}") from exc
    if report.is_dir():
        if root is not None or vault.contains_path(report):
            raise vault.VaultError("private-engine")
        # 先报出工程文件冲突，再按普通审阅目录规则检查其他输出。
        project_root, destination = report.resolve(), out.resolve()
        if destination == project_root or (
            project_root in destination.parents
            and not preview.get("video")
            and any((destination / name).exists() for name in ("index.html", "review.json"))
        ):
            raise BuildError(diag(locale_choice, "build.video.projectOutput", path=out))
    check_output(out, preview, (report, script, pptx_pdf), locale_choice)
    # 命令行预读语言时卷可能尚未挂载。进入审阅操作锁后再继承清单中的范围和检查条件。
    stored_build = preview.get("build") or {}
    reuse_sections = rebuild and sections_arg is None
    if reuse_sections:
        sections_arg = stored_build.get("sections")
        no_sections = no_sections or (bool(stored_build.get("noSections")) and section_check is None)
    stored_check = stored_build.get("sectionCheck")
    if not no_sections and stored_check is not None:
        if not isinstance(stored_check, dict) or (section_check is not None and not isinstance(section_check, dict)):
            raise BuildError(diag(locale_choice, "build.sections.invalid"))
        section_check = {**stored_check, **(section_check or {})}
    aliases = stored_build.get("assetAliases")
    aliases = {key: val for key, val in aliases.items() if isinstance(val, str)} if isinstance(aliases, dict) else {}
    copied_material = False
    if pptx_pdf is not None and (not pptx_report.is_pptx(report) or report.is_dir()):
        raise BuildError(diag(locale_choice, "build.pptx.pdfOnly"))
    if pptx_renderer == "powerpoint":
        if not pptx_report.is_pptx(report) or report.is_dir():
            raise BuildError(diag(locale_choice, "build.pptx.rendererOnly"))
        if not pptx_powerpoint.supported():
            raise BuildError(diag(locale_choice, "build.pptx.powerpointUnsupported", path=report))
        # 导出要把稿件复制进保险箱外的 PowerPoint 容器目录，隐私审阅一律不开放（ADR 0010 的边界）
        if root is not None or vault.contains_path(report):
            raise vault.VaultError("private-powerpoint")
    if pptx_pdf is not None and root is None and vault.contains_path(pptx_pdf):
        raise vault.VaultError("unsafe-path")
    cached_export = out / pptx_report.POWERPOINT_CACHE
    exporting = pptx_renderer == "powerpoint"
    _check_export_cache(cached_export, preview, exporting, (report, script, pptx_pdf), locale_choice)
    has_engine_opts = video_composition is not None or reuse_movie is not None or no_reuse or render_timeout is not None
    if root is not None:
        if has_engine_opts:
            raise vault.VaultError("private-engine")
        is_html = is_html_report(report)
        outside_assets = asset_root is not None and not vault.contains_path(asset_root)
        scanner = None
        try:
            if is_html and report.is_file() and (not vault.contains_path(report) or outside_assets):
                scanner = capture_assets(report, asset_root, aliases, locale=locale_choice)
                aliases = scanner.aliases
            report, script, asset_root, pptx_pdf, copied_material = vault_reviews.copy_materials(
                root,
                report,
                script,
                asset_root=asset_root,
                assets=scanner.files if scanner is not None else None,
                pptx_pdf=pptx_pdf,
            )
        except OSError:
            raise vault.VaultError("material-copy-failed") from None
    if notes_store.video_recovery_pending(out, preview) and ledger.copied_from(out, preview):
        raise BuildError(diag(locale_choice, "build.source.pendingRecovery"))
    # 生成侧的提示按本次选择的语言写；没选就是中文（旧审阅、旧调用）。auto 在这里定成具体语言
    warn_catalog = i18n.catalog(i18n.resolve_locale(locale_choice, system_languages=i18n.system_languages()))
    assets = Assets(asset_root or report.resolve().parent, locale=locale_choice, aliases=aliases)
    if copied_material:
        assets.warn(diag(locale_choice, "vault.review.externalOriginal"))
    assets.root_fs = None
    docx_meta: dict | None = None
    docx_paragraphs: list[dict] = []
    docx_lang = ""
    pptx_meta: dict | None = None
    video_meta: dict | None = None
    new_export: bytes | None = None  # PowerPoint 这次新导出的画面 PDF

    movie_for_v1: Path | None = None
    engine_result: dict | None = None
    engine_cleanup: Path | None = None
    video_input = video_review.is_mp4(report) or report.is_dir()

    def check_review_type(existing):
        if existing and (ledger.report_format(existing)[0] == "video") != video_input:
            raise BuildError(diag(locale_choice, "build.video.separateReview", path=out))

    check_review_type(preview)
    video_default_title = (preview.get("title") if preview.get("video") else None) or report.stem
    if script is not None and video_input:
        raise BuildError(diag(locale_choice, "build.video.scriptUnsupported", path=script))
    if video_review.is_mp4(report):
        movie_for_v1 = report
    elif report.is_dir():
        # 从 Remotion / HyperFrames 源工程直接开始：引擎解析起始成片（复用或渲染）
        import video_engines

        try:
            resolved = video_engines.resolve_source(
                report,
                out,
                preview,
                composition=video_composition,
                reuse_movie=reuse_movie,
                no_reuse=no_reuse,
                render_timeout=render_timeout,
                locale=locale_choice,
            )
        except video_engines.EngineError as exc:
            raise BuildError(
                diag(locale_choice, f"build.video.{exc.code}", path=report, detail=exc.detail or "-")
            ) from exc
        engine_result = resolved
        movie_for_v1 = resolved["source"]
        engine_cleanup = resolved.get("cleanup")
    if movie_for_v1 is not None:
        try:
            try:
                origin = None
                if engine_result:
                    video_default_title = str(engine_result["composition"]["id"])
                    for warning in engine_result.get("warnings", []):
                        assets.warn(warning)
                    origin = {
                        "root": engine_result["root"],
                        "entry": engine_result["entry"],
                        "engine": engine_result["engine"],
                        "sourceFingerprint": engine_result.get("sourceFingerprint"),
                        "reuse": str(reuse_movie.resolve()) if reuse_movie else None,
                    }
                video_meta = video_review.prepare(
                    movie_for_v1,
                    out,
                    preview,
                    origin=origin,
                    expected_sha256=engine_result["movieSha256"] if engine_result else None,
                )
            finally:
                if engine_cleanup is not None:
                    video_engines.remove_render_staging(engine_cleanup)
        except video_review.MediaError as exc:
            raise BuildError(
                diag(locale_choice, "build.video.error", path=report, reason=exc.localized(locale_choice))
            ) from exc
        version = video_review.registered_version({"video": video_meta}, video_meta["currentVersionId"])
        if engine_result is not None:
            # #193 契约：直接入口把引擎证据写进 video.sourceProject。声明与登记 V1
            # 一致时自动 linked/verified；渲染结果与声明有差异时 pending，差异证据
            # 留给审阅人在页面按 /api/video/source-project/confirm 确认。
            import video_source

            try:
                video_meta = video_source.link(
                    video_meta,
                    engine=engine_result["engine"],
                    root=engine_result["root"],
                    entry=engine_result["entry"],
                    media=engine_result["declaration"],
                    by="build",
                    verified_source=reuse_movie is None and not engine_result.get("sourceChanged"),
                )
                if reuse_movie is not None and not video_meta["sourceProject"]["differences"]:
                    video_meta = video_source.confirm(video_meta, by="cli")
            except video_source.SourceError as exc:
                raise BuildError(
                    diag(locale_choice, "build.video.error", path=report, reason=exc.localized(locale_choice))
                ) from exc
        doc = ""
        rtitle, rcss = "", ""
        sects = [{"n": 1, "key": "video-v1", "stable": True, "title": esc(video_default_title), "html": ""}]
    elif pptx_report.is_pptx(report):
        # PPTX 直接审阅：渲染图负责视觉、结构化元素模型负责定位；不按 UTF-8 文本读
        doc = ""
        rtitle, rcss, sects, pptx_meta = pptx_parts(
            report,
            locale_choice,
            pptx_pdf,
            powerpoint=(
                None
                if pptx_renderer != "powerpoint"
                else {"cache": cached_export, "prior": (preview.get("pptx") or {}).get("renderer")}
            ),
        )
        # 新导出的 PDF 由下面的写入阶段存进审阅目录；复用上次导出时为 None
        new_export = pptx_meta.pop("_pdf", None)
        if pptx_pdf is not None:
            # 记住这份 PDF 首次配对的 PPTX。连续重建不能消除警告，撤销改动后则可恢复。
            renderer = pptx_meta["renderer"]
            prior = (preview.get("pptx") or {}).get("renderer") or {}
            paired = pptx_meta["fingerprint"]
            if prior.get("pdfFingerprint") == renderer["pdfFingerprint"]:
                paired = prior.get("pairedPptxFingerprint") or preview["pptx"]["fingerprint"]
            renderer.update(pairedPptxFingerprint=paired, stale=paired != pptx_meta["fingerprint"])
        for w in pptx_warnings(pptx_meta, locale_choice):
            assets.warn(w)
    elif pptx_report.is_ppt(report):
        raise BuildError(diag(locale_choice, "build.pptx.legacyPpt", path=report))
    elif docx_review.is_word_like(report):
        # Word 文档直接渲染：不按 UTF-8 文本读，也不过 HTML 资源内联（正文里的 url(...) 只是文字）
        doc = ""
        rtitle, rcss, sects, docx_meta, docx_lang = docx_parts(report, locale_choice)
        docx_paragraphs = docx_meta.pop("_paragraphs")
        for w in docx_warnings(docx_meta, locale_choice):
            assets.warn(w)
    else:
        try:
            doc = report.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            raise BuildError(diag(locale_choice, "build.report.notText", path=report)) from None
        except OSError:
            raise BuildError(diag(locale_choice, "check.fileMissing", path=report)) from None
        rtitle, rcss, sects = report_parts(doc, report, assets)
    if not sects:
        raise SystemExit(diag(locale_choice, "build.report.noPages", path=report))
    duplicates = duplicate_keys(sects)
    if duplicates:
        raise BuildError(diag(locale_choice, "build.key.duplicate", keys=duplicates))
    if doc:
        for _, problem in navigation_issues(sects, doc, locale_choice) or []:
            assets.warn(problem)
    h1, intro, spages = ("", "", [])
    script_warnings: list[str] = []
    if script is not None:
        try:
            h1, intro, spages, script_warnings = parse_script(
                script.read_text(encoding="utf-8"), locale_choice, str(script)
            )
        except UnicodeDecodeError as exc:
            raise BuildError(diag(locale_choice, "build.text.invalid", path=script, offset=exc.start + 1)) from None
        except OSError:
            raise BuildError(diag(locale_choice, "check.fileMissing", path=script)) from None
        except ScriptError as exc:
            raise SystemExit("\n".join(exc.messages)) from None
    if pptx_meta is not None and script is None:
        # 无外部讲稿：已有演讲者备注逐页进讲稿侧（两个事实源不混用；讲稿侧快捷修改由 pptx_edit.py 写回备注）
        notes_by_n = pptx_report.notes_by_slide(report)
        if notes_by_n:
            spages = [
                {
                    "n": pg["n"],
                    "title": esc(pg["title"]),
                    "dur": "",
                    "sec": 0,
                    "talk": "".join(
                        f"<p>{inline(ln)}</p>" for ln in notes_by_n.get(pg["n"], "").splitlines() if ln.strip()
                    ),
                    "next": "",
                    "qa": [],
                }
                for pg in sects
            ]
            assets.warn(diag(locale_choice, "build.pptx.notesScript"))
    elif pptx_meta is not None:
        # 显式外部讲稿优先：PPT 备注不参与合并，也不是回写目标；讲稿修改走既有文本流程
        assets.warn(diag(locale_choice, "build.pptx.notesNotMerged"))
    rnums = [s["n"] for s in sects]
    if script is not None:
        snums = [p["n"] for p in spages]
        if snums != rnums:
            only_r = sorted(set(rnums) - set(snums))
            only_s = sorted(set(snums) - set(rnums))
            detail = "".join(
                x
                for x in (
                    diag(locale_choice, "build.diff.onlyReport", pages=only_r) if only_r else "",
                    diag(locale_choice, "build.diff.onlyScript", pages=only_s) if only_s else "",
                    diag(locale_choice, "build.diff.order") if not only_r and not only_s else "",
                )
                if x
            )
            msg = diag(locale_choice, "build.pageMismatch", report=len(rnums), script=len(snums), detail=detail)
            if not lenient:
                # 讲稿里的格式警告一起给出：只报页码不一致，作者不知道该先修哪一处
                for w in script_warnings:
                    print(diag(locale_choice, "cli.notes.warning", reason=w), file=sys.stderr)
                raise SystemExit(msg + diag(locale_choice, "build.pageMismatchLenient"))
            print(diag(locale_choice, "cli.notes.warning", reason=msg), file=sys.stderr)
        for w in script_warnings:
            assets.warn(w)
    by_n = {p["n"]: p for p in spages}
    pages = []
    for s in sects:
        p = by_n.get(s["n"]) or {
            "n": s["n"],
            "title": esc(s["title"]),
            "dur": "",
            "sec": 0,
            "talk": "",
            "next": "",
            "qa": [],
        }
        pg = {**p, "key": s["key"], "stable": s["stable"]}
        if docx_meta is not None:  # 每页自己的尺寸与 Word 页码：舞台按它显示，不套 1280×720
            pg.update(w=s["w"], h=s["h"], label=s["label"], orient=s["orient"])
        if pptx_meta is not None:  # 外部讲稿只提供讲法，页名与图片替代文字都取自幻灯片
            pg.update(title=esc(s["title"]), w=s["w"], h=s["h"], orient=s["orient"])
        if video_meta is not None:
            pg.update(w=version["width"], h=version["height"], orient="landscape")
        pages.append(pg)
    if no_sections:
        sections: list[list] = []
    elif sections_arg:
        sections = parse_sections_arg(sections_arg, locale=locale_choice)
    elif docx_meta is not None or pptx_meta is not None or video_meta is not None:
        sections = []
    else:
        sections = infer_sections(doc, sects)
    page_records = manifest_pages(pages, sections)
    stale = None
    if reuse_sections and sections_arg and not no_sections:
        changes = section_changes(preview, page_records, sections, locale_choice)
        if changes:
            # 以连字符开头的名称需要和选项连写，否则 argparse 会将它当成另一个选项。
            option = [f"--sections={sections_arg}"] if sections_arg.startswith("-") else ["--sections", sections_arg]
            stale = diag(
                locale_choice, "build.sections.stale", changes="\n".join(changes), option=fsutil.join_cli(option)
            )
    if not no_sections and section_check is not None:
        check_sections(sections, {p["n"] for p in pages}, section_check, locale_choice, stale)
    elif stale is not None:
        assets.warn(stale)
    final_title = title or rtitle or h1 or (video_default_title if video_meta is not None else report.stem)
    if not intro:
        # 讲稿没有前言时用系统默认简介：句子走词典，页面切语言时由 applyLocale 重写
        intro = (
            f"<h2>{esc(final_title)}</h2>"
            f'<p data-msg="viewer.introDefault">'
            f"{esc(i18n.translate(i18n.catalog(ui_locale(locale_choice)), 'viewer.introDefault'))}</p>"
        )

    def require_same_review() -> None:
        """重建期间审阅可能被移进保险箱。旧位置已经没有这份审阅时，不能把目录和页面写回来。"""
        if preview.get("reviewId") and ledger.read_manifest(out).get("reviewId") != preview["reviewId"]:
            raise BuildError(diag(locale_choice, "build.reviewMoved", path=out))

    require_same_review()
    out.mkdir(parents=True, exist_ok=True)
    if not no_scan_skills:
        import notes_store
        import skill_sources

        skill_sources.set_locale(i18n.resolve_locale(locale_choice, system_languages=i18n.system_languages()))
        try:
            results, skill_warnings = skill_sources.scan(
                skills_from if skills_from is not None else skill_sources.default_roots()
            )
            for warning in skill_warnings:
                assets.warn(warning)
            if skills_from is not None and any(items is None for _key, items, _complete in results):
                assets.warn(i18n.translate(warn_catalog, "cli.skills.warnUnavailable"))
            if (
                any(items is not None for _key, items, _complete in results)
                or (out / notes_store.SKILL_SOURCES_FILE).exists()
            ):
                _catalog, retained = notes_store.skills_merge_scan(out, results)
                if retained and skills_from is None:
                    assets.warn(i18n.translate(warn_catalog, "cli.skills.warnUnavailable"))
        except (OSError, notes_store.NoteError) as e:
            assets.warn(str(e))
    old = ledger.read_manifest(out)
    old_keys = {
        int(pg["n"]): str(pg["key"])
        for pg in (old.get("pages") or [])
        if isinstance(pg, dict)
        and isinstance(pg.get("n"), int)
        and isinstance(pg.get("key"), str)
        and pg["key"]
        and pg.get("stable", stable_key(pg["key"]))
    }
    # 审阅标识：页面据此确认连上的是这份审阅的服务；重建时沿用。目录是从别处复制来的，就换一个新的
    rid = old.get("reviewId") if ledger.RID.fullmatch(str(old.get("reviewId", ""))) else None
    # 原目录还在、且标识相同才算复制；整个目录被移走（原目录已不在）则沿用标识，浏览器里的暂存不丢
    copied = rid is not None and ledger.copied_from(out, old) is not None
    if copied:
        assets.warn(diag(locale_choice, "build.source.copied", path=old["reviewDir"]))
    if rid is None or copied:
        rid = secrets.token_hex(8)
    # 审阅名：给人看的名字（导出文件名、台账列表都用它），默认取标题；不要求唯一
    review_name = (name or "").strip() or final_title
    ns = file_label(review_name, rid)
    image_pages = sum(bool(re.search(r"<img\b", s["html"], re.I)) for s in sects)
    skill_context = {
        "report": report.name,
        "script": script.name if script else "",
        "kind": "视频成片"
        if video_meta is not None
        else "PPT 幻灯片"
        if pptx_meta is not None
        else "Word 文档"
        if docx_meta is not None
        else "图片 幻灯片"
        if image_pages >= (len(sects) + 1) // 2
        else "HTML 报告",
    }
    import notes_store
    import i18n

    catalogs = {tag: i18n.catalog(tag)["messages"] for tag in i18n.SUPPORTED}
    report_html = re.search(r"<html\b[^>]*>", doc, re.I)
    report_language = attrs_of(report_html.group()).get("lang", "") if report_html else docx_lang
    page_title = i18n.translate(warn_catalog, "viewer.private.title") if root is not None else final_title
    values = {
        "TITLE": html.escape(page_title),
        "PRIVATE_META": '\n<meta name="ae-private" content="1">' if root is not None else "",
        "INTRO": intro,
        "PAGES": _js(pages),
        "SECTIONS": _js(sections),
        "NS": _js(ns),
        "NAME": _js(review_name),
        "RID": _js(rid),
        "RCSS": _js(rcss),
        "SECT": _js([s["html"] for s in sects]),
        "ROOTFS": assets.root_fs or "100%",
        "SKILLS": _js(read_skills(out)),
        "ALWAYS": _js(read_always(out)),
        "SKILL_CONTEXT": _js(skill_context),
        "FULL_CHECK_COMPAT": _js("【本批提交选项】" + notes_store.FULL_CHECK_TEXT),
        "CATALOGS": _js(catalogs),
        "LOCALE": _js(locale_choice),
        "REPORT_LANG": _js(report_language),
        "DOCX": _js(docx_view(docx_meta)),
        "PPTX": _js(pptx_view(pptx_meta)),
        "VIDEO": _js(
            video_review.public_manifest({"reviewId": rid, "video": video_meta}, locale=locale_choice)
            if video_meta is not None
            else None
        ),
        "OVERVIEW_HOME": _js(None),
    }  # 对照页不是总览首页宿主；总览视图按 hash 路由照旧
    # 一次性替换，避免内容里恰好出现占位符文字时被二次替换；CSP 要等脚本定稿后再算哈希
    template = TEMPLATE.read_text(encoding="utf-8")

    for variable, field in (("RID", "RID"), ("P", "PAGES"), ("S", "SECTIONS"), ("SECT", "SECT")):
        if template.count(f"__{field}__") != 1 or not re.search(rf"\b{variable}\s*=\s*__{field}__", template):
            raise BuildError(diag(locale_choice, "build.output.mismatch", field=field))

    def render_page():
        page_html = re.sub(
            r"__(TITLE|PRIVATE_META|INTRO|PAGES|SECTIONS|NS|NAME|RID|RCSS|SECT|ROOTFS|SKILLS|ALWAYS|SKILL_CONTEXT|FULL_CHECK_COMPAT|CATALOGS|LOCALE|REPORT_LANG|DOCX|PPTX|VIDEO|OVERVIEW_HOME)__",
            lambda m: values[m.group(1)],
            template,
        )
        page_html = page_html.replace("__CSP__", page_csp(page_html), 1)
        return page_html

    page_html = render_page()
    rr, rs = report.resolve(), (script.resolve() if script else None)
    out_resolved = out.resolve()

    def _rel_or_none(target: Path | None) -> str | None:
        if target is None:
            return None
        try:
            return os.path.relpath(target, out_resolved)
        except ValueError:
            return None

    manifest = {
        "app": APP,
        "kind": "deck",
        "reviewId": rid,
        "reviewDir": str(out_resolved),
        "title": final_title,
        "name": review_name,
        "namespace": ns,
        "builtAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        # 相对审阅目录的路径优先：整棵目录树被移动或复制后仍指向同一处的源文件；Windows 跨盘符回退 sourcesAbs
        "sources": {"report": _rel_or_none(rr), "script": _rel_or_none(rs)},
        "sourcesAbs": {"report": str(rr), "script": str(rs) if rs else None},
        "build": {
            "title": title,
            "name": (name or "").strip() or None,
            "sections": sections_arg,
            "noSections": no_sections,
            **({"sectionCheck": section_check} if not no_sections and section_check is not None else {}),
            "lenient": lenient,
            "assetRoot": str(asset_root.resolve()) if asset_root else None,
            "skillsFrom": [str(x.expanduser().absolute()) for x in skills_from] if skills_from is not None else None,
            "noScanSkills": no_scan_skills,
        },
        "sections": sections,
        "pages": page_records,
    }
    if docx_meta is not None:
        manifest["format"] = {"report": "docx", "version": docx_review.FORMAT_VERSION}
        manifest["docx"] = docx_meta
    if pptx_meta is not None:
        manifest["format"] = {"report": "pptx", "version": pptx_report.FORMAT_VERSION}
        pptx_meta.pop("_boxes", None)  # 坐标只随对应的画面嵌入页面，重建时从新画面提取
        manifest["pptx"] = pptx_meta
        if pptx_pdf is not None:
            pdf = pptx_pdf.resolve()
            manifest["sources"]["pptxPdf"] = _rel_or_none(pdf)
            manifest["sourcesAbs"]["pptxPdf"] = str(pdf)
    if video_meta is not None:
        manifest["format"] = {"report": "video", "version": video_review.FORMAT_VERSION}
        manifest["video"] = video_meta
        if preview.get("video"):
            for key in ("sources", "sourcesAbs"):
                if key in preview:
                    manifest[key] = preview[key]
    if locale_choice is not None:
        manifest["locale"] = locale_choice
        manifest["build"]["locale"] = locale_choice
    if aliases:
        manifest["build"]["assetAliases"] = aliases
    # 页码只能证明位置。无稳定键时，仅同一位置、两侧内容都未变的页可免去人工确认。
    unchanged_unkeyed = None
    if doc:
        hashes = {
            str(pg["n"]): hashlib.sha256(_js([s["html"], pg]).encode()).hexdigest()
            for s, pg in zip(sects, pages)
            if not pg["stable"]
        }
        if hashes:
            manifest["build"]["unstablePageHashes"] = hashes
        prior = stored_build.get("unstablePageHashes")
        unchanged_unkeyed = {
            pg["n"]: pg["key"]
            for pg in pages
            if not pg["stable"] and isinstance(prior, dict) and prior.get(str(pg["n"])) == hashes[str(pg["n"])]
        }
    verification = None
    if docx_meta is None and pptx_meta is None and video_meta is None:
        import report_check

        expected = stored_build.get("reportRecord") is True
        record = rr.parent / "report-record.json"
        if record.exists() or record.is_symlink() or expected:
            manifest["build"]["reportRecord"] = True
            verification = report_check.safe_verification(rr, rs, locale_choice)
            if not verification["deliverable"]:
                assets.warn(report_check.verification_text(verification, ui_locale(locale_choice)))
    # 已有批注：按页面键校正页码（重排、增删页之后批注跟着原来的页走）
    dup = {key for key, count in Counter(old_keys.values()).items() if count > 1}
    unstable = [pg["n"] for pg in pages if not pg["stable"]]
    if unstable:
        assets.warn(diag(locale_choice, "build.key.unstable", n=len(unstable), pages=unstable[:5]))
    remap = {"moved": [], "orphans": [], "keyed": 0}
    # DOCX：带段落定位的批注先按段落找回现在所在的页（页首会随 Word 重排换段，页面键管不住）
    docx_ctx = (
        None
        if docx_meta is None
        else {
            "paragraphs": docx_paragraphs,
            "fingerprint": docx_meta["fingerprint"],
            "keys": {pg["n"]: pg["key"] for pg in pages if pg["key"] not in dup},
        }
    )
    # PPT：带幻灯片定位的批注按稳定幻灯片和元素身份找回（重命名、顺序与文本变化后仍指同一对象）
    pptx_ctx = (
        None
        if pptx_meta is None
        else {
            "slides": pptx_meta["slides"],
            "previousTables": {
                (s["key"], e["key"]): e
                for s in (preview.get("pptx") or {}).get("slides") or []
                for e in s.get("elements") or []
                if e.get("kind") == "table"
            },
            "fingerprint": pptx_meta["fingerprint"],
            "keys": {pg["n"]: pg["key"] for pg in pages if pg["key"] not in dup},
        }
    )
    require_same_review()
    # 提交阶段：导出缓存、对照页和清单一起写入，批注页码重映射是最后一步，也是提交点。
    # 与 vault_move._quiet 的顺序一致，先取批注锁再取元数据锁。视频不重映射批注。
    with notes_store.locked(out) if video_meta is None else contextlib.nullcontext():
        with ledger.metadata_lock(out, exclusive=True), _publication(out, locale_choice) as commit:
            require_same_review()
            current = ledger.read_manifest(out)
            check_review_type(current)
            if video_meta is None and current != preview:
                raise BuildError(diag(locale_choice, "build.output.mismatch", field="review.json"))
            if video_meta is not None and not preview.get("video") and current.get("video"):
                raise BuildError(diag(locale_choice, "build.video.reviewChanged", path=out))
            if video_meta is not None and preview.get("video"):
                if current.get("reviewId") != preview.get("reviewId") or not isinstance(current.get("video"), dict):
                    raise BuildError(diag(locale_choice, "build.video.reviewChanged", path=out))
                if current["video"] != video_meta:
                    video_meta = current["video"]
                    values["VIDEO"] = _js(
                        video_review.public_manifest({**current, "reviewId": rid}, locale=locale_choice)
                    )
                    page_html = render_page()
                    manifest["video"] = video_meta
            check_output(out, current, (report, script, pptx_pdf), locale_choice)
            if (
                [(p["n"], p["key"], p["stable"]) for p in sects]
                != [(p["n"], p["key"], p["stable"]) for p in manifest["pages"]]
                or manifest_pages(pages, manifest["sections"]) != manifest["pages"]
                or values["RID"] != _js(manifest["reviewId"])
                or values["SECTIONS"] != _js(manifest["sections"])
                or values["PAGES"] != _js(pages)
            ):
                raise BuildError(diag(locale_choice, "build.output.mismatch", field="pages / sections / reviewId"))
            remove_cache = _check_export_cache(
                cached_export, current, exporting, (report, script, pptx_pdf), locale_choice
            )
            if exporting:
                renderer = pptx_meta["renderer"]
                if not pptx_powerpoint.matches_file(report, renderer["pairedPptxFingerprint"]):
                    raise BuildError(diag(locale_choice, "build.pptx.sourceChanged", detail=report.name))
                if renderer["reused"] and not pptx_powerpoint.matches_file(cached_export, renderer["pdfFingerprint"]):
                    raise BuildError(diag(locale_choice, "build.pptx.cacheConflict", path=cached_export))
            if new_export is not None:
                commit.write_bytes(cached_export, new_export, prefix=".pptx-export-")
            elif remove_cache:
                commit.remove(cached_export)  # 改用其他画面来源：不再保留 PowerPoint 的导出
            index = out / "index.html"
            if (
                current != {**manifest, "builtAt": current.get("builtAt")}
                or not index.exists()
                or index.read_bytes() != page_html.encode()
            ):
                commit.write_text(index, page_html)
                commit.write_text(out / "review.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
            if video_meta:
                commit.remove(out / ".video-first-build.json")
            if (out / "notes.json").exists() and video_meta is None:
                remap = notes_store.remap_pages(
                    out,
                    old_keys,
                    {pg["key"]: pg["n"] for pg in pages if pg["stable"]},
                    {pg["n"]: html.unescape(pg["title"]) for pg in pages},
                    dup,
                    docx=docx_ctx,
                    pptx=pptx_ctx,
                    unchanged_unkeyed=unchanged_unkeyed,
                    on_written=commit.mark,
                    already_locked=True,
                )
            commit.committed = True  # 提交点：此后失败保留新页面与重映射后的批注页码，两者一致
    for mv in remap["moved"]:
        assets.warn(
            diag(locale_choice, "build.note.moved", id=mv["id"], pageKey=mv["key"], old=mv["from"], new=mv["to"])
        )
    for o in remap["orphans"]:
        if o.get("reason") == "uncertain-page":
            assets.warn(diag(locale_choice, "build.note.ambiguous", id=o["id"], page=o["page"]))
            continue
        if o.get("reason"):  # 按段落/幻灯片定位没找到：原因在下面的 DOCX / PPT 诊断里说
            continue
        assets.warn(diag(locale_choice, "build.note.orphan", id=o["id"], page=o["page"], pageKey=o["key"]))
    for x in remap.get("docx", []):
        if x["status"] != "ok":
            assets.warn(diag(locale_choice, f"build.note.docx.{x['status']}", id=x["id"], page=x["page"]))
            continue
        if x["why"]:
            assets.warn(diag(locale_choice, f"build.note.docx.{x['why']}", id=x["id"], page=x["page"]))
        if x["changed"]:
            assets.warn(diag(locale_choice, "build.note.docx.changed", id=x["id"], page=x["page"]))
    for x in remap.get("pptx", []):
        if x["status"] != "ok":
            assets.warn(diag(locale_choice, f"build.note.pptx.{x['status']}", id=x["id"], page=x["page"]))
            continue
        if x["changed"]:
            assets.warn(diag(locale_choice, "build.note.pptx.changed", id=x["id"], page=x["page"]))
    register_review(rid, out, review_name, assets, root=root)
    if assets.total > 40 * 1024 * 1024:
        assets.warn(diag(locale_choice, "build.asset.total", size=assets.total // 1024 // 1024))
    return {
        "pages": len(pages),
        "sections": len(sections),
        "seconds": sum(p["sec"] for p in pages),
        "title": final_title,
        "name": review_name,
        "warnings": assets.warnings,
        "verification": verification,
        "reviewId": rid,
        "remap": remap,
        "locale": locale_choice,
        "docx": docx_meta,
        "video": video_review.public_manifest({"reviewId": rid, "video": video_meta}, locale=locale_choice)
        if video_meta is not None
        else None,
        "pptxRenderer": (pptx_meta or {}).get("renderer", {}).get("source"),
    }


def build_overview_home(out: Path, *, host_id: str, locale: str | None = None) -> dict:
    """总览首页页面：只注入宿主种类、宿主标识与界面语言，不注入报告、讲稿、审阅标识、批注状态与技能清单。

    这种构建不登记台账、不写 review.json（没有审阅），产物是 out 下的单个 ledger.OVERVIEW_PAGE_FILE，
    位置由调用方决定——首页宿主放台账目录。语言解析与 build() 相同：--locale > AE_LOCALE > 默认中文。
    """
    import i18n
    import ledger

    ledger.ensure_home()  # 首页页面按约定放台账目录（首页宿主场景 out 就是台账目录），目录还不存在时先建
    try:
        choice = i18n.canonical_choice(i18n.effective_choice(locale, os.environ.get("AE_LOCALE"), None))
    except i18n.LocaleError as exc:
        raise SystemExit(f"错误：{exc}") from exc
    ui = i18n.resolve_locale(choice, system_languages=i18n.system_languages())
    ui_catalog = i18n.catalog(ui)
    title = i18n.translate(ui_catalog, "viewer.overview.title")
    values = {
        "TITLE": html.escape(title),
        "PRIVATE_META": "",
        "OVERVIEW_HOME": _js({"kind": ledger.HOST_KIND_OVERVIEW, "id": host_id}),
        "INTRO": "",
        "PAGES": _js([]),
        "SECTIONS": _js([]),
        "NS": _js(""),
        "NAME": _js(None),
        "RID": _js(None),
        "RCSS": _js(""),
        "SECT": _js([]),
        "ROOTFS": "100%",
        "SKILLS": _js([]),
        "ALWAYS": _js([]),
        "SKILL_CONTEXT": _js({}),
        "FULL_CHECK_COMPAT": _js(""),
        "CATALOGS": _js({tag: i18n.catalog(tag)["messages"] for tag in i18n.SUPPORTED}),
        "LOCALE": _js(ui),
        "REPORT_LANG": _js(""),
        "DOCX": _js(None),
        "PPTX": _js(None),
        "VIDEO": _js(None),
    }
    # 一次性替换，避免注入内容里恰好出现占位符文字时被二次替换；CSP 要等脚本定稿后再算哈希
    page_html = re.sub(
        r"__(TITLE|PRIVATE_META|INTRO|PAGES|SECTIONS|NS|NAME|RID|RCSS|SECT|ROOTFS|SKILLS|ALWAYS|SKILL_CONTEXT|FULL_CHECK_COMPAT|CATALOGS|LOCALE|REPORT_LANG|DOCX|PPTX|VIDEO|OVERVIEW_HOME)__",
        lambda m: values[m.group(1)],
        TEMPLATE.read_text(encoding="utf-8"),
    )
    page_html = page_html.replace("__CSP__", page_csp(page_html), 1)
    write_private(out / ledger.OVERVIEW_PAGE_FILE, page_html)
    return {"title": title, "locale": ui, "page": out / ledger.OVERVIEW_PAGE_FILE}


def docx_view(meta: dict | None) -> dict | None:
    """对照页用的 DOCX 摘要：分页可信度与有限制的结构（文案由页面按当前语言取词典）。"""
    if meta is None:
        return None
    import docx_review

    return {
        "v": docx_review.FORMAT_VERSION,
        "pagination": meta["pagination"],
        "appPages": meta.get("appPages"),
        # 批注定位：页面写入的定位字段版本，以及写下定位时的源文件指纹
        "anchor": docx_review.ANCHOR_VERSION,
        "fp": meta.get("fingerprint") or "",
        "application": meta.get("application") or "",
        "diags": [
            {k: d[k] for k in ("code", "count", "pages", "display", "writeback")}
            for d in meta["diagnostics"]
            if d["code"] not in docx_review.INFO_KINDS
        ],
    }


def register_review(rid: str, out: Path, review_name: str, assets: Assets, *, root: Path | None = None) -> None:
    """登记到本机审阅台账；第一次登记时台账里已有同名的别的审阅就提醒（不拦）。台账出错只警告。"""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ledger

    if root is not None:
        vault_reviews.require_materials(out)
    try:
        known = ledger.get(rid, root=root) is not None
    except (ledger.LedgerError, OSError):
        known = True
    warn = ledger.try_register(rid, out, root=root)
    if warn:
        assets.warn(warn)
        return
    if known:  # 重名只在第一次登记时提醒，之后每次重建不再刷屏
        return
    try:
        same = [
            (k, e["dir"])
            for k, e in ledger.entries(root=root).items()
            if k != rid
            and ledger.entry_state(k, e) == "ok"
            and ledger.review_name(ledger.read_manifest(Path(e["dir"]))) == review_name
        ]
    except (ledger.LedgerError, OSError):
        return
    for k, d in same[:3]:
        assets.warn(diag(assets.locale, "build.review.sameName", name=review_name, id=k[:8], path=d))


def main(argv: list[str] | None = None) -> int:
    fsutil.configure_stdio()
    import i18n
    import ledger
    import pptx_powerpoint

    argv = sys.argv[1:] if argv is None else argv
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--locale")
    pre.add_argument("--rebuild", type=Path)
    pre.add_argument("--out", type=Path)
    requested, _ = pre.parse_known_args(argv)
    _reject_unc_path(requested.rebuild)
    _reject_unc_path(requested.out)
    previous = ledger.read_manifest(requested.rebuild or requested.out) if requested.rebuild or requested.out else {}
    try:
        language = i18n.cli_locale(requested.locale, stored=previous.get("locale"))
    except i18n.LocaleError as exc:
        language = i18n.normalize_locale(os.environ.get("AE_LOCALE")) or i18n.DEFAULT_LOCALE
        print(diag(language, "cli.notes.invalidLocale", name=exc.params.get("locale", "")), file=sys.stderr)
        return 2
    t = i18n.Translator(language)
    ledger.set_locale(language)
    ap = argparse.ArgumentParser(prog="build_viewer.py", description=t("build.cli.description"))
    ap.add_argument("--rebuild", type=Path, metavar=t("build.cli.reviewDir"), help=t("build.cli.rebuild"))
    ap.add_argument("--report", "--html", dest="report", type=Path, help=t("build.cli.report"))
    ap.add_argument("--pptx-pdf", type=Path, metavar="PDF", help=t("build.cli.pptxPdf"))
    ap.add_argument("--pptx-renderer", choices=("powerpoint", "libreoffice"), help=t("build.cli.pptxRenderer"))
    ap.add_argument("--script", type=Path, help=t("build.cli.script"))
    ap.add_argument("--out", type=Path, help=t("build.cli.out"))
    ap.add_argument("--title", help=t("build.cli.title"))
    ap.add_argument("--name", help=t("build.cli.name"))
    ap.add_argument("--sections", help=t("build.cli.sections"))
    ap.add_argument("--no-sections", action="store_true", help=t("build.cli.noSections"))
    ap.add_argument("--require-sections", action="store_true", help=t("build.cli.requireSections"))
    ap.add_argument("--expect-section", action="append", metavar="NAME", help=t("build.cli.expectSection"))
    ap.add_argument("--expect-section-count", type=int, metavar="N", help=t("build.cli.expectSectionCount"))
    ap.add_argument("--lenient", action="store_true", help=t("build.cli.lenient"))
    ap.add_argument("--asset-root", type=Path, help=t("build.cli.assetRoot"))
    ap.add_argument(
        "--skills-from",
        action="extend",
        nargs="+",
        type=Path,
        metavar=t("build.cli.directory"),
        help=t("build.cli.skillsFrom"),
    )
    ap.add_argument("--no-scan-skills", action="store_true", help=t("build.cli.noScan"))
    ap.add_argument("--locale", help=t("build.cli.locale"))
    ap.add_argument(
        "--video-composition", metavar=t("build.cli.videoComposition"), help=t("build.cli.videoComposition")
    )
    ap.add_argument("--reuse-movie", type=Path, metavar=t("build.cli.reuseMovie"), help=t("build.cli.reuseMovie"))
    ap.add_argument("--no-reuse", action="store_true", help=t("build.cli.noReuse"))
    ap.add_argument(
        "--render-timeout", type=float, metavar=t("build.cli.renderTimeout"), help=t("build.cli.renderTimeout")
    )
    a = ap.parse_args(argv)
    if a.pptx_renderer is not None and a.pptx_pdf is not None:
        ap.error(t("build.cli.pptxRendererConflict"))
    requested_check = a.require_sections or a.expect_section is not None or a.expect_section_count is not None
    if a.no_sections and requested_check:
        ap.error(t("build.sections.conflict"))
    section_check = None
    if requested_check:
        section_check = {}
        if a.expect_section is not None:
            section_check["names"] = [name.strip() for name in a.expect_section]
        if a.expect_section_count is not None:
            section_check["count"] = a.expect_section_count
    if a.rebuild:
        try:
            with vault_reviews.operation(a.rebuild):
                m = ledger.read_manifest(a.rebuild)
                if not m:
                    ap.error(t("build.cli.missingManifest", path=a.rebuild / "review.json"))
                src = resolve_sources(
                    a.rebuild,
                    m,
                    locale=language,
                    include_pptx_pdf=a.pptx_pdf is None and a.pptx_renderer is None,
                )
                opt = m.get("build") or {}
        except vault.VaultError as exc:
            raise BuildError(f"{exc.code}: {diag(language, f'vault.err.{exc.code}')}") from None
        a.out, a.report, a.script = a.rebuild, src["report"], src["script"]
        a.pptx_pdf = a.pptx_pdf or src.get("pptxPdf")
        prior_renderer = (m.get("pptx") or {}).get("renderer") or {}
        if a.pptx_renderer is None and a.pptx_pdf is None and prior_renderer.get("source") == "powerpoint":
            a.pptx_renderer = "powerpoint"  # 沿用上次选定的来源；改用别的来源要显式给参数
        a.title = a.title or opt.get("title")
        a.name = a.name or opt.get("name")
        a.lenient = a.lenient or bool(opt.get("lenient"))
        a.asset_root = a.asset_root or (Path(opt["assetRoot"]) if opt.get("assetRoot") else None)
        explicit_sources = a.skills_from is not None
        if not explicit_sources and opt.get("skillsFrom") is not None:
            a.skills_from = [Path(x) for x in opt["skillsFrom"]]
        if not explicit_sources:
            a.no_scan_skills = a.no_scan_skills or bool(opt.get("noScanSkills"))
    elif not (a.report and a.out):
        ap.error(t("build.cli.missingArgs"))
    if a.reuse_movie is not None and a.no_reuse:
        ap.error(t("build.cli.reuseConflict"))
    try:
        r = build(
            a.report,
            a.script,
            a.out,
            a.title,
            a.sections,
            a.no_sections,
            a.lenient,
            a.asset_root,
            name=a.name,
            skills_from=a.skills_from,
            no_scan_skills=a.no_scan_skills,
            locale=a.locale,
            video_composition=a.video_composition,
            reuse_movie=a.reuse_movie,
            no_reuse=a.no_reuse,
            render_timeout=a.render_timeout,
            section_check=section_check,
            pptx_pdf=a.pptx_pdf,
            pptx_renderer=a.pptx_renderer,
            rebuild=bool(a.rebuild),
        )
    except KeyboardInterrupt as exc:
        leftover = getattr(exc, "ae_left_open", None)  # Ctrl+C 之后没能从 PowerPoint 关掉的副本
        if leftover:
            print(
                t(
                    "cli.notes.warning",
                    reason=diag(language, "build.pptx.powerpointLeftOpen", name=leftover[0], path=leftover[1]),
                ),
                file=sys.stderr,
            )
        raise
    for w in r["warnings"]:
        print(t("cli.notes.warning", reason=w), file=sys.stderr)
    # 只在没有指定画面来源时提示；已经显式选了 libreoffice 或 powerpoint 的不再提
    if (
        not a.rebuild
        and a.pptx_renderer is None
        and r.get("pptxRenderer") == "libreoffice"
        and pptx_powerpoint.find_powerpoint()
    ):
        print(t("cli.notes.warning", reason=diag(language, "build.pptx.powerpointHint")), file=sys.stderr)
    mins = r["seconds"] // 60
    print(
        t("build.cli.success", path=a.out / "index.html", pages=r["pages"], sections=r["sections"])
        + (t("build.cli.duration", minutes=mins) if r["seconds"] else "")
        + "\n"
        + t("build.cli.identity", name=r["name"], id=r["reviewId"])
        + ("\n" + t("build.cli.language", locale=r["locale"]) if r.get("locale") else "")
        + (
            "\n" + t("build.cli.docx", pagination=t(f"docx.pagination.{r['docx']['pagination']}"))
            if r.get("docx")
            else ""
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
