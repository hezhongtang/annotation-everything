#!/usr/bin/env python3
"""PPTX 画布文字定位（#299）：子进程用 ctypes 调 Poppler GLib 取每码点矩形，按空间位置与原文唯一对齐。

只用 Python 标准库（兼容 Python 3.9）。源 PPTX 段落原文与码点偏移始终是事实源：
PDF 只提供经校验的逐码点矩形；任何对不上、超时、输出超限或依赖缺失都回退为不发 boxes。
"""

from __future__ import annotations

import ctypes
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unicodedata

EXTRACT_TIMEOUT = 15
MAX_OUTPUT_BYTES = 16 * 1024 * 1024
MAX_LAYOUT_PER_PAGE = 50000
MAX_PAGE_PT = 1_000_000
PAGE_RATIO_REL_TOL = 0.002


def _finite_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _valid_rect(r) -> bool:
    return (
        isinstance(r, (list, tuple))
        and len(r) == 4
        and all(_finite_number(v) for v in r)
        and r[2] > r[0]
        and r[3] > r[1]
    )


def page_chars_from_layout(text: str, layout) -> list[dict] | None:
    """Poppler 为每个码点给出一个矩形，换行等空白的占位框可以为空。"""
    if len(text) != len(layout) or len(text) > MAX_LAYOUT_PER_PAGE:
        return None
    chars = []
    for ch, r in zip(text, layout):
        if ch.isspace():
            continue
        rect = list(r)
        if not _valid_rect(rect):
            return None
        chars.append({"ch": ch, "rect": rect})
    return chars


def _norm_region_chars(chars: list, pw: float, ph: float) -> list[dict] | None:
    if not (_finite_number(pw) and _finite_number(ph)) or pw <= 0 or ph <= 0 or pw > MAX_PAGE_PT or ph > MAX_PAGE_PT:
        return None
    out = []
    for c in chars:
        if not isinstance(c, dict):
            return None
        ch, r = c.get("ch"), c.get("rect")
        if not isinstance(ch, str) or len(ch) != 1 or not _valid_rect(r):
            return None
        if ch.isspace():
            continue
        nx0, ny0, nx1, ny1 = r[0] / pw, r[1] / ph, r[2] / pw, r[3] / ph
        cx, cy = (nx0 + nx1) / 2, (ny0 + ny1) / 2
        out.append({"ch": ch, "rect": (nx0, ny0, nx1, ny1), "cx": cx, "cy": cy})
    return out


def _visual_lines(items: list[dict]) -> list[list[dict]]:
    """按垂直中心聚类分行（对偏高 emoji 稳健、不被微小行距重叠串链），行内按 x0 排序。"""
    lines = []
    center = height = 0.0
    for c in sorted(items, key=lambda c: c["cy"]):
        if not lines or c["cy"] - center > height * 0.5:
            lines.append([])
            center = c["cy"]
            height = c["rect"][3] - c["rect"][1]
        line = lines[-1]
        line.append(c)
        center += (c["cy"] - center) / len(line)
        height += (c["rect"][3] - c["rect"][1] - height) / len(line)
    for line in lines:
        line.sort(key=lambda c: c["rect"][0])
    return lines


def _norm_geo(geo) -> tuple[float, float, float, float] | None:
    if not isinstance(geo, dict):
        return None
    vals = (geo.get("x"), geo.get("y"), geo.get("width"), geo.get("height"))
    if not all(_finite_number(v) for v in vals):
        return None
    x, y, w, h = (float(v) for v in vals)
    if w <= 0 or h <= 0:
        return None
    return (x, y, w, h)


def _region_boxes(paragraphs: list, norm_chars: list[dict], region: tuple[float, float, float, float]) -> dict:
    rx, ry, rw, rh = region
    inside = [c for c in norm_chars if rx <= c["cx"] <= rx + rw and ry <= c["cy"] <= ry + rh]
    slots = []
    for p in paragraphs:
        line_start = True
        for i, ch in enumerate(p["text"]):
            if ch in "\n\r\v\f\u2028\u2029":
                line_start = True
            elif not ch.isspace():
                # 即使 XML 没有显式方向，强 RTL 字符也能改变同文字符的视觉次序。
                if unicodedata.bidirectional(ch) in ("R", "AL", "RLE", "RLO", "RLI"):
                    return {}
                slots.append((p["index"], i, ch, line_start))
                line_start = False
    if not slots or len(inside) != len(slots):
        return {}
    out = {}
    lengths = {p["index"]: len(p["text"]) for p in paragraphs}
    ordered = (item for line in _visual_lines(inside) for item in enumerate(line))
    for (index, pos, ch, line_start), (column, c) in zip(slots, ordered):
        # 一段可自动折为多行，但新段落或显式换行后必须另起一行。
        if line_start and column != 0:
            return {}
        if ch != c["ch"] or not all(0 <= v <= 1 for v in c["rect"]):
            return {}
        if index not in out:
            out[index] = [None] * lengths[index]
        out[index][pos] = list(c["rect"])
    return out


def _element_boxes_norm(element: dict, norm_chars: list[dict]) -> dict:
    if element.get("rotated") or element.get("unsupportedTextLayout") or element.get("parent") is not None:
        return {}
    kind = element.get("kind")
    if kind == "shape":
        geo = _norm_geo((element.get("geometry") or {}).get("normalized"))
        if geo is None:
            return {}
        return _region_boxes(element.get("paragraphs") or [], norm_chars, geo)
    if kind == "table":
        if _norm_geo((element.get("geometry") or {}).get("normalized")) is None:
            return {}
        # 单元格内独立匹配，一处缺字不妨碍其余单元格。
        by_cell = {}
        for p in element["paragraphs"]:
            by_cell.setdefault((p["row"], p["column"]), []).append(p)
        out = {}
        for cell in element["cells"]:
            cg = _norm_geo((cell.get("geometry") or {}).get("normalized"))
            if cg is not None and not cell.get("unsupportedTextLayout"):
                out.update(_region_boxes(by_cell.get((cell["row"], cell["column"]), []), norm_chars, cg))
        return out
    return {}


def model_boxes(model: dict, pages: list) -> dict:
    """只保留校验过的原文位置，不把 PDF 文字或临时路径放进审阅数据。"""
    slides = model["slides"]
    if not isinstance(pages, list) or len(pages) != len(slides):
        return {}
    ratio = model["canvas"]["width"] / model["canvas"]["height"]
    result = {}
    for slide, page in zip(slides, pages):
        if (
            not isinstance(page, dict)
            or not isinstance(page.get("chars"), list)
            or len(page["chars"]) > MAX_LAYOUT_PER_PAGE
        ):
            continue
        width, height = page["width"], page["height"]
        chars = _norm_region_chars(page["chars"], width, height)
        if not chars or not math.isclose(width / height, ratio, rel_tol=PAGE_RATIO_REL_TOL):
            continue
        # 限制极端页面的区域扫描量。一个矩形同时归属于多个对象时，不能按层级猜测原文。
        elements = [e for e in slide["elements"] if e.get("paragraphs")]
        # PDF 可能缺字，不能用它的字数约束原文匹配和空白占位的内存。
        if sum(len(p["text"]) for e in elements for p in e["paragraphs"]) > MAX_LAYOUT_PER_PAGE:
            continue
        if len(chars) * sum(len(e.get("cells") or [None]) for e in elements) > 5_000_000:
            continue
        by_element = {}
        seen, ambiguous = set(), set()
        for el in elements:
            boxes = _element_boxes_norm(el, chars)
            if boxes:
                by_element[el["key"]] = boxes
                for row in boxes.values():
                    for box in row:
                        if box:
                            key = tuple(box)
                            if key in seen:
                                ambiguous.add(key)
                            seen.add(key)
        for key, boxes in by_element.items():
            for index, row in boxes.items():
                if not any(box and tuple(box) in ambiguous for box in row):
                    result.setdefault(slide["key"], {}).setdefault(key, {})[index] = row
    return result


def slide_boxes(pdf: Path | None, model: dict, *, workdir: Path, env: dict | None) -> dict:
    """布局库是可选能力。在渲染临时目录里隔离原生崩溃、阻塞及输出过大。"""
    if not pdf or not (sys.platform == "darwin" or sys.platform.startswith("linux")):
        return {}
    try:
        with tempfile.TemporaryFile(dir=workdir) as output:
            proc = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    str(Path(__file__).resolve()),
                    str(pdf.resolve()),
                    str(len(model["slides"])),
                ],
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.DEVNULL,
                timeout=EXTRACT_TIMEOUT,
                cwd=workdir,
                env=env,
            )
            if proc.returncode or output.seek(0, 2) > MAX_OUTPUT_BYTES:
                return {}
            output.seek(0)
            return model_boxes(model, json.load(output))
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return {}


# 以下只在独立子进程加载 GLib。PopplerRectangle 是四个 gdouble，文字另取并单独释放。
_Rectangle = ctypes.c_double * 4


def _aligned_pages(pdf: Path, page_count: int) -> set[int]:
    """pdftoppm 默认按 MediaBox 出图，GLib 按 CropBox 定位。只接受两框相同、未旋转的页。"""
    with tempfile.TemporaryFile(dir=pdf.parent) as output:
        proc = subprocess.run(
            ["pdfinfo", "-box", "-f", "1", "-l", str(page_count), str(pdf)],
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "LC_ALL": "C"},
            timeout=5,
        )
        if proc.returncode or output.seek(0, 2) > MAX_OUTPUT_BYTES:
            return set()
        output.seek(0)
        frames = {}
        for line in output:
            if len(line) > 256:
                continue
            fields = line.split(maxsplit=3)
            if len(fields) != 4 or fields[0] != b"Page" or not fields[1].isdigit():
                continue
            index, key = int(fields[1]) - 1, fields[2]
            if 0 <= index < page_count and key in (b"rot:", b"MediaBox:", b"CropBox:"):
                frame = frames.setdefault(index, {})
                # 重复字段也视为证据不足（文档元数据可能含换行）。
                frame[key] = fields[3].split() if key not in frame else []
    return {
        i
        for i, frame in frames.items()
        if frame.get(b"rot:") == [b"0"]
        and len(frame.get(b"MediaBox:", ())) == 4
        and frame[b"MediaBox:"] == frame.get(b"CropBox:")
    }


def _poppler_apis():
    if sys.platform == "darwin":
        paths = (Path(root) / "libpoppler-glib.dylib" for root in ("/opt/homebrew/lib", "/usr/local/lib"))
        lib = ctypes.CDLL(str(next(path for path in paths if path.is_file())))
    else:
        lib = ctypes.CDLL("libpoppler-glib.so.8")

    def declare(name, result, *args):
        func = getattr(lib, name)
        func.argtypes, func.restype = args, result

    ptr, integer, ref = ctypes.c_void_p, ctypes.c_int, ctypes.POINTER
    declare("poppler_document_new_from_file", ptr, ctypes.c_char_p, ctypes.c_char_p, ptr)
    declare("poppler_document_get_n_pages", integer, ptr)
    declare("poppler_document_get_page", ptr, ptr, integer)
    declare("poppler_page_get_size", None, ptr, ref(ctypes.c_double), ref(ctypes.c_double))
    declare("poppler_page_get_crop_box", None, ptr, ref(_Rectangle))
    declare("poppler_page_get_text", ptr, ptr)
    declare("poppler_page_get_text_layout", integer, ptr, ref(ref(_Rectangle)), ref(ctypes.c_uint))
    declare("g_free", None, ptr)
    declare("g_object_unref", None, ptr)
    return lib


def _extract_page(lib, page) -> dict | None:
    width, height, crop = ctypes.c_double(), ctypes.c_double(), _Rectangle()
    lib.poppler_page_get_size(page, ctypes.byref(width), ctypes.byref(height))
    lib.poppler_page_get_crop_box(page, ctypes.byref(crop))
    if list(crop) != [0, 0, width.value, height.value]:
        return None
    text_ptr = lib.poppler_page_get_text(page)
    if not text_ptr:
        return None
    try:
        text = ctypes.string_at(text_ptr).decode()
    finally:
        lib.g_free(text_ptr)
    if not text or len(text) > MAX_LAYOUT_PER_PAGE:
        return None
    rects, count = ctypes.POINTER(_Rectangle)(), ctypes.c_uint()
    try:
        if not lib.poppler_page_get_text_layout(page, ctypes.byref(rects), ctypes.byref(count)):
            return None
        if not rects or count.value != len(text):
            return None
        chars = page_chars_from_layout(text, rects[: count.value])
    finally:
        lib.g_free(rects)
    if chars:
        return {"width": width.value, "height": height.value, "chars": chars}
    return None


def _worker_main(pdf: Path, page_count: int) -> int:
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    limit = resource.getrlimit(resource.RLIMIT_FSIZE)[0]
    if limit == resource.RLIM_INFINITY or limit > MAX_OUTPUT_BYTES:
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT_BYTES, MAX_OUTPUT_BYTES))
    aligned = _aligned_pages(pdf, page_count)
    if not aligned:
        return 1
    lib = _poppler_apis()
    doc = lib.poppler_document_new_from_file(pdf.as_uri().encode(), None, None)
    if not doc:
        return 1
    try:
        if lib.poppler_document_get_n_pages(doc) != page_count:
            return 1
        sys.stdout.write("[")
        for index in range(page_count):
            page = lib.poppler_document_get_page(doc, index) if index in aligned else None
            try:
                entry = _extract_page(lib, page) if page else None
            finally:
                if page:
                    lib.g_object_unref(page)
            if index:
                sys.stdout.write(",")
            json.dump(entry, sys.stdout, separators=(",", ":"), allow_nan=False)
        sys.stdout.write("]")
        return 0
    finally:
        lib.g_object_unref(doc)


if __name__ == "__main__":
    sys.exit(_worker_main(Path(sys.argv[1]), int(sys.argv[2])))
