"""PPTX 批注定位（#149）：可选 pptx 批注字段的清洗、元素目标有序列表与页面元素模型。

fixture 全部现场合成，不入库真实材料。只用标准库：
python3 -m unittest tests.test_pptx_annotations
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill" / "annotation-everything" / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT / "fixtures" / "pptx"))
os.environ["AE_HOME"] = tempfile.mkdtemp(prefix="ae-test-home-")  # 测试不碰用户真实的审阅台账
_test_user = tempfile.mkdtemp(prefix="ae-test-user-")
os.environ.setdefault("HOME", _test_user)
os.environ.setdefault("USERPROFILE", _test_user)

import pptx_reader as pr  # noqa: E402
import pptx_text as pt  # noqa: E402
import notes_store as store  # noqa: E402
import make_pptx as mp  # noqa: E402

FP = "ab" * 32
D64 = "0f" * 32


def tmp() -> Path:
    return Path(tempfile.mkdtemp(prefix="ae-pptx-note-"))


def review_dir() -> Path:
    d = tmp()
    (d / "review.json").write_text("{}", encoding="utf-8")
    return d


def element(
    key: str = "e2",
    *,
    eid: str = "2",
    name: str = "合成标题",
    kind: str = "shape",
    z: int = 0,
    digest: str = D64,
    ro: list[str] | None = None,
    **more,
) -> dict:
    out = {"key": key, "id": eid, "name": name, "kind": kind, "z": z, "digest": digest, **more}
    if ro is not None:
        out["ro"] = ro
    return out


def anchor(kind: str, via: str, **more) -> dict:
    return {"v": 1, "slide": "s260", "kind": kind, "via": via, **more}


class PptxAnchorFieldTests(unittest.TestCase):
    """批注的 pptx 定位字段 v1：写入时按 kind 清洗；更高版本原样保留；坏数据拒绝。"""

    def test_elements_anchor_keeps_order_and_drops_unknown_keys(self):
        d = review_dir()
        a = anchor(
            "elements",
            "click",
            fp=FP,
            elements=[
                element("e11", eid="11", name="合成图片", kind="picture", z=1, ro=["text", "geometry", "style"]),
                element("e12", eid="12", name="合成组合", kind="group", z=2, ro=["geometry", "style"], junk=1),
            ],
            junk="x",
        )
        _doc, note = store.add(d, {"page": 1, "text": "成组调整", "pptx": a})
        self.assertEqual(
            note["pptx"],
            {
                "v": 1,
                "slide": "s260",
                "kind": "elements",
                "via": "click",
                "fp": FP,
                "elements": [
                    {
                        "key": "e11",
                        "id": "11",
                        "name": "合成图片",
                        "kind": "picture",
                        "z": 1,
                        "digest": D64,
                        "ro": ["text", "geometry", "style"],
                    },
                    {
                        "key": "e12",
                        "id": "12",
                        "name": "合成组合",
                        "kind": "group",
                        "z": 2,
                        "digest": D64,
                        "ro": ["geometry", "style"],
                    },
                ],
            },
        )
        self.assertEqual(
            [e["key"] for e in note["pptx"]["elements"]],
            ["e11", "e12"],
            "多元素批注保存每个目标的稳定身份，顺序就是选择顺序",
        )

    def test_text_anchor_keeps_paragraph_offsets_quote_and_run_boundaries(self):
        d = review_dir()
        a = anchor(
            "text",
            "selection",
            fp=FP,
            elements=[element()],
            text={
                "para": 0,
                "paraDigest": D64,
                "start": 1,
                "end": 4,
                "quote": "相同😀",
                "runs": [{"start": 0, "end": 2}, {"start": 2, "end": 4}],
            },
        )
        _doc, note = store.add(d, {"page": 1, "text": "改措辞", "pptx": a})
        self.assertEqual(
            note["pptx"]["text"],
            {
                "para": 0,
                "paraDigest": D64,
                "start": 1,
                "end": 4,
                "quote": "相同😀",
                "runs": [{"start": 0, "end": 2}, {"start": 2, "end": 4}],
            },
        )

    def test_page_point_region_anchors_use_normalized_canvas_coordinates(self):
        d = review_dir()
        cases = (
            (anchor("page", "thumb", fp=FP), {"v": 1, "slide": "s260", "kind": "page", "via": "thumb", "fp": FP}),
            (anchor("point", "point", point={"x": 0.5, "y": 0.1}), None),
            (anchor("region", "region", region={"x": 0.25, "y": 0.18, "w": 0.3, "h": 0.1}), None),
        )
        for raw, want in cases:
            with self.subTest(kind=raw["kind"]):
                _doc, note = store.add(d, {"page": 1, "text": "x", "pptx": raw})
                self.assertEqual(note["pptx"], want if want else raw, "点与区域保存相对幻灯片画布的归一化坐标")

    def test_malformed_anchor_is_rejected(self):
        d = review_dir()
        bad = (
            "x",
            {"v": 1},
            {"v": 0},
            {"v": True},
            anchor("elements", "thumb"),  # kind 与 via 不匹配
            anchor("elements", "click", elements=[]),  # 元素目标至少一个
            anchor("page", "thumb", elements=[element()]),  # 整页不带元素列表
            anchor("text", "click", elements=[element()]),  # 文本定位来源只能是选区或文本反查
            anchor("text", "selection", elements=[element(), element("e3", eid="3")]),  # 文本只落一个元素
            anchor("text", "selection", elements=[element()]),  # 缺文本选区
            anchor("point", "point"),  # 缺点坐标
            anchor("region", "region"),  # 缺区域坐标
            anchor("elements", "click", elements=[element(ro=["nope"])]),
            anchor("elements", "click", elements=[element(digest="zz")]),
            anchor("elements", "click", elements=[element(kind="strange")]),
            anchor("elements", "click", elements=[element(z=-1)]),
            anchor(
                "text",
                "selection",
                elements=[element()],
                text={"para": 0, "paraDigest": D64, "start": 4, "end": 2, "quote": "甲"},
            ),
            anchor("point", "point", point={"x": 1.5, "y": 0.1}),
            anchor("region", "region", region={"x": 0.2, "y": 0.1, "w": 0.9, "h": 0.1}),
            anchor("point", "point", point={"x": 0.5, "y": 0.1, "h": 0.2}),
            {**anchor("elements", "click"), "slide": ""},
            anchor("elements", "click", fp="not-hex"),
        )
        for raw in bad:
            with self.subTest(bad=json.dumps(raw, ensure_ascii=False)[:90]), self.assertRaises(store.NoteError):
                store.add(d, {"page": 1, "text": "x", "pptx": raw})

    def test_text_anchor_without_offsets_keeps_element_and_paragraph_only(self):
        """段内重复文字的文本反查：只记元素与逻辑段落（含上下文摘要），不猜字符偏移。"""
        d = review_dir()
        a = anchor("text", "text", elements=[element()], text={"para": 1, "paraDigest": D64, "quote": "相同"})
        _doc, note = store.add(d, {"page": 1, "text": "改措辞", "pptx": a})
        self.assertEqual(note["pptx"]["text"], {"para": 1, "paraDigest": D64, "quote": "相同"})

    def test_notes_without_anchor_stay_as_before(self):
        d = review_dir()
        _doc, note = store.add(d, {"page": 1, "text": "旧式批注"})
        self.assertNotIn("pptx", note)

    def test_newer_anchor_version_is_kept_verbatim(self):
        d = review_dir()
        future = {"v": 2, "slide": "s260", "shape": {"new": [1, 2]}}
        _doc, note = store.add(d, {"page": 1, "text": "x", "pptx": future})
        self.assertEqual(note["pptx"], future)
        with self.assertRaises(store.NoteError):
            store.add(d, {"page": 1, "text": "y", "pptx": {"v": 2, "blob": "x" * 9000}})

    def test_update_replaces_or_clears_the_anchor(self):
        d = review_dir()
        _doc, note = store.add(d, {"page": 1, "text": "x", "pptx": anchor("elements", "click", elements=[element()])})
        _doc, note = store.update(
            d, note["id"], {"pptx": anchor("region", "region", region={"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2})}
        )
        self.assertEqual(note["pptx"]["kind"], "region")
        _doc, note = store.update(d, note["id"], {"pptx": None})
        self.assertNotIn("pptx", note)

    def test_manual_page_move_drops_the_anchor(self):
        """人工挪页以这次决定为准：读得懂的 pptx 定位不再保留（与 docx 同一条规则）。"""
        d = review_dir()
        _doc, note = store.add(
            d, {"page": 1, "key": "s260", "text": "x", "pptx": anchor("elements", "click", elements=[element()])}
        )
        _doc, moved = store.update(d, note["id"], {"page": 2, "key": "s257", "orphan": False})
        self.assertNotIn("pptx", moved)

    def test_import_round_trips_the_anchor(self):
        d = review_dir()
        a = anchor(
            "text",
            "selection",
            elements=[element()],
            text={
                "para": 0,
                "paraDigest": D64,
                "start": 0,
                "end": 2,
                "quote": "相同",
                "runs": [{"start": 0, "end": 2}],
            },
        )
        store.import_notes(d, [{"id": "n1", "page": 1, "text": "x", "pptx": a}])
        self.assertEqual(store.load(d)["notes"][0]["pptx"], a)


PNG_1PX = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01"
    b"\x0d\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def build_page(out: Path, source: Path) -> dict:
    """真实 build_viewer 构建（渲染注入受控 PNG），返回 review.json 内容。"""
    import build_viewer

    with mock.patch.object(__import__("pptx_report"), "render_slides", lambda p, w: [PNG_1PX, PNG_1PX]):
        build_viewer.main(["--report", str(source), "--out", str(out), "--no-scan-skills"])
    return json.loads((out / "review.json").read_text(encoding="utf-8"))


def viewer_pptx(out: Path) -> dict:
    """构建出的 index.html 里 PPTX 常量的元素模型。"""
    text = (out / "index.html").read_text(encoding="utf-8")
    start = text.find("const PPTX=")
    end = text.find(";\n", start)
    assert start > 0 and end > start, "index.html 缺 PPTX 常量"
    return json.loads(text[start + len("const PPTX=") : end])


class PptxViewModelTests(unittest.TestCase):
    """对照页的 PPTX 常量携带逐页元素模型：身份、几何、能力与文本 run 边界（#149 交互依据）。"""

    @classmethod
    def setUpClass(cls):
        cls.out = tmp() / "rv"
        cls.manifest = build_page(cls.out, mp.build_sample(tmp() / "deck.pptx"))

    def test_generated_page_script_parses(self):
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("没有 Node.js")
        html = (self.out / "index.html").read_text(encoding="utf-8")
        script = html.split("<script>", 1)[1].rsplit("</script>", 1)[0]
        result = subprocess.run([node, "--check"], input=script, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr[:500])

    def test_slides_carry_the_reader_element_model(self):
        pptx = viewer_pptx(self.out)
        slides = {s["key"]: s for s in pptx["slides"]}
        self.assertEqual(set(slides), {"s260", "s257"})
        title = slides["s260"]["elements"][0]
        self.assertEqual(title["key"], "e2")
        self.assertEqual(title["kind"], "shape")
        self.assertEqual(
            title["geo"],
            {"x": 914400 / 12192000, "y": 914400 / 6858000, "width": 5486400 / 12192000, "height": 914400 / 6858000},
        )
        self.assertTrue(title["cap"]["textWrite"] and title["cap"]["geometryWrite"])

    def test_paragraphs_keep_logical_text_digest_and_run_boundaries(self):
        pptx = viewer_pptx(self.out)
        title = pptx["slides"][0]["elements"][0]
        self.assertEqual([p["n"] for p in title["paragraphs"]], [0, 1])
        first = title["paragraphs"][0]
        self.assertEqual(first["text"], "相同😀&<")
        self.assertEqual(
            first["digest"], hashlib.sha256("相同😀&<".encode()).hexdigest(), "段落摘要保持读取层口径（上下文摘要）"
        )
        self.assertEqual(
            first["runs"],
            [{"start": 0, "end": 2}, {"start": 2, "end": 5}],
            "跨 run 选区所需的样式边界按 Unicode 码点保留",
        )
        second = title["paragraphs"][1]
        self.assertEqual((second["text"], second["runs"]), ("相同", [{"start": 0, "end": 2}]))

    def test_capability_matrix_reaches_the_page_for_readonly_elements(self):
        pptx = viewer_pptx(self.out)
        kinds = {e["kind"]: e for e in pptx["slides"][1]["elements"]}
        self.assertIn("picture", kinds)
        self.assertFalse(kinds["picture"]["cap"]["textWrite"], "图片按能力矩阵不可文本回写")
        self.assertFalse(kinds["group"]["cap"]["geometryWrite"], "组合形状不可自动回写几何")
        self.assertTrue(kinds["picture"]["cap"]["select"], "只读元素仍可选择")
        self.assertIn("unknown", kinds)
        self.assertFalse(kinds["unknown"]["cap"]["styleWrite"], "未知结构默认只读")


def pptx_view_model(source: Path) -> dict:
    """与 build_viewer.pptx_view 同构的页面 PPTX 常量（真实读取层输出）。"""
    import build_viewer

    model = pr.read(source)
    return {
        "fp": model["fingerprint"],
        "slides": [
            {
                "key": s["key"],
                "n": s["n"],
                "notes": False,
                "elements": [build_viewer._pptx_view_element(e) for e in s["elements"]],
            }
            for s in model["slides"]
        ],
    }


_PURE_START = "// ---------- PPT 幻灯片定位（pptx 字段 v1）"
_PURE_END = "// ---------- PPT 幻灯片定位结束 ----------"


def pure_js() -> str:
    text = (ROOT / "skill" / "annotation-everything" / "scripts" / "viewer_template.html").read_text(encoding="utf-8")
    start, end = text.find(_PURE_START), text.find(_PURE_END)
    assert start > 0 and end > start, "页面缺少 PPT 幻灯片定位纯函数块"
    return text[start:end]


def _js_engine() -> list[str] | None:
    import shutil

    node = shutil.which("node")
    if node:
        return [node]
    if sys.platform == "darwin" and shutil.which("osascript"):
        return ["osascript", "-l", "JavaScript"]
    return None


class ViewerPptxLogicTests(unittest.TestCase):
    """页面里 PPT 定位纯函数的确定性检查：文本反查消歧、命中测试、目标身份与只读限制。

    有 node 或 macOS 的 JavaScriptCore 时直接执行模板里的函数；没有 JS 引擎的环境跳过
    （本机和端到端测试会真正执行），先例见 tests/test_review_page_i18n.py。
    """

    @classmethod
    def setUpClass(cls):
        engine = _js_engine()
        if engine is None:
            raise unittest.SkipTest("没有 JS 引擎，跳过页面 PPT 函数执行")
        cls.source = mp.build_sample(tmp() / "logic.pptx")
        model = pptx_view_model(cls.source)
        prologue = (
            "const PPTX = " + json.dumps(model, ensure_ascii=False) + ";\n"
            "const P = " + json.dumps([{"n": s["n"], "key": s["key"]} for s in model["slides"]]) + ";\n"
            "let i = 0;\n"
            "const clip = (s, n) => Array.from(String(s)).slice(0, n).join('');\n"
            "const cpLen = s => { let n = 0; for (const _ of s) n++; return n; };\n"
            "const tMsg = (k, p) => k + (p ? ':' + JSON.stringify(p) : '');\n"
        )
        cases = r"""
var __out = {
  crossRun: pptxFromText('相同😀&<'),
  repeated: pptxFromText('相同'),
  absent: pptxFromText('本页没有的文字 zqxj'),
  secondParaOnly: (i = 0, pptxFromText('相同')),
  hitTable: (i = 1, pptxHit(pptxSlide(), 0.04, 0.07)),
  tableText: pptxFromText('第二列'),
  hitMedia: pptxHit(pptxSlide(), 0.45, 0.07),
  hitGroupOverPicture: pptxHit(pptxSlide(), 0.15, 0.12),
  targetShape: (i = 0, pptxTargetOf(pptxSlide().elements[0])),
  targetPicture: (i = 1, pptxTargetOf(pptxHit(pptxSlide(), 0.45, 0.07))),
  point: (i = 0, pptxAnchor('point', 'point', {point: {x: 0.5, y: 0.1}})),
  locText: pptxLocText({v: 1, kind: 'text', slide: 's260',
    elements: [{key: 'e2', name: '合成标题', ro: []}],
    text: {para: 0, paraDigest: 'x', start: 1, end: 4, quote: '相同😀', runs: []}}),
  locElements: pptxLocText({v: 1, kind: 'elements', slide: 's257',
    elements: [{key: 'e11', name: '合成图片', ro: ['text', 'geometry', 'style']},
               {key: 'e12', name: '合成组合', ro: []}]})
};
"""
        script = prologue + pure_js() + "\n" + cases + "console.log(JSON.stringify(__out));"
        path = tmp() / "pptx_logic.js"
        path.write_text(script, encoding="utf-8")
        import subprocess

        done = subprocess.run(engine + [str(path)], capture_output=True, text=True, timeout=30)
        assert done.returncode == 0, done.stderr[:2000]
        cls.out = json.loads(done.stdout.strip().splitlines()[-1])

    def test_cross_run_text_lookup_keeps_paragraph_offsets_and_style_boundaries(self):
        a = self.out["crossRun"]
        self.assertEqual((a["kind"], a["via"], a["slide"]), ("text", "text", "s260"))
        self.assertEqual(a["elements"][0]["key"], "e2")
        self.assertEqual(a["text"]["para"], 0)
        self.assertEqual((a["text"]["start"], a["text"]["end"]), (0, 5))
        self.assertEqual(
            a["text"]["runs"],
            [{"start": 0, "end": 2}, {"start": 2, "end": 5}],
            "跨 run 反查保留样式边界所需的 run 边界",
        )
        self.assertEqual(a["text"]["quote"], "相同😀&<")

    def test_repeated_text_across_paragraphs_is_not_anchored_by_text_alone(self):
        self.assertIsNone(self.out["repeated"], "「相同」在两个段落都出现：只匹配文字会选错目标，不写定位")
        self.assertIsNone(self.out["absent"])

    def test_hit_test_prefers_the_topmost_selectable_element(self):
        self.assertEqual(
            self.out["hitTable"]["key"], "e18", "原点一带表格/图表/SmartArt/OLE/未知结构叠放：命中 z 最高的未知结构"
        )
        self.assertEqual(self.out["hitMedia"]["key"], "e16")
        self.assertEqual(self.out["hitGroupOverPicture"]["key"], "e12", "组合形状盖在图片上方时命中组合（z 更高）")

    def test_targets_carry_identity_and_readonly_limits(self):
        shape = self.out["targetShape"]
        self.assertEqual((shape["key"], shape["kind"], shape["id"]), ("e2", "shape", "2"))
        self.assertNotIn("ro", shape, "普通文本形状不在只读限制里")
        picture = self.out["targetPicture"]
        self.assertEqual(picture["ro"], ["text", "geometry", "style"], "图片按能力矩阵整组只读")
        self.assertEqual(picture["digest"], self.out["targetShape"]["digest"] and picture["digest"])

    def test_point_anchor_is_normalized_with_slide_key_and_fingerprint(self):
        model = pptx_view_model(self.source)
        p = self.out["point"]
        self.assertEqual(
            (p["kind"], p["via"], p["slide"], p["point"]), ("point", "point", "s260", {"x": 0.5, "y": 0.1})
        )
        self.assertEqual(p["fp"], model["fp"])

    def test_table_text_lookup_preserves_cell_and_flattened_paragraph(self):
        loc = self.out["tableText"]
        self.assertEqual((loc["slide"], loc["elements"][0]["key"], loc["text"]["para"]), ("s257", "e10", 1))
        self.assertEqual(loc["text"]["cell"], {"row": 0, "column": 1, "paragraph": 0})

    def test_location_summaries_name_target_type_and_quote(self):
        self.assertIn("viewer.pptx.loc.text", self.out["locText"])
        self.assertIn("相同😀", self.out["locText"])
        self.assertIn("viewer.pptx.loc.elements", self.out["locElements"])
        self.assertIn("viewer.pptx.ro", self.out["locElements"], "含只读元素时摘要标只读")

    def test_canvas_glyph_drag_maps_mouse_endpoints_to_text_anchor(self):
        """画面拖选纯函数：按鼠标按下/松开的整页归一化坐标命中字形，产出文本选区或明确回退。"""
        engine = _js_engine()
        if engine is None:
            raise unittest.SkipTest("没有 JS 引擎，跳过页面 PPT 画布选字测试")

        def row_boxes(text, x0, y0, w=0.02, h=0.03, step=0.025, nulls=()):
            out = []
            for k in range(len(text)):
                if k in nulls:
                    out.append(None)
                else:
                    left = x0 + k * step
                    out.append([round(left, 4), y0, round(left + w, 4), round(y0 + h, 4)])
            return out

        def center(boxes, k):
            b = boxes[k]
            return ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)

        text = "甲乙 丙😀e\u0301乙"
        boxes = row_boxes(text, 0.2, 0.2, nulls={2})
        digest = "11" * 32
        cell_a, cell_b = row_boxes("相同字", 0.2, 0.52), row_boxes("相同字", 0.4, 0.52)

        def para(n, value, rects, runs=None):
            return {
                "n": n,
                "text": value,
                "digest": digest,
                "boxes": rects,
                "runs": runs or [{"start": 0, "end": len(value)}],
            }

        def element(eid, paragraphs, table=False):
            return {
                "key": f"e{eid}",
                "id": str(eid),
                "name": "表格" if table else "正文",
                "kind": "table" if table else "shape",
                "cap": {"select": True, "textWrite": not table, "geometryWrite": not table, "styleWrite": not table},
                "paragraphs": paragraphs,
                "digest": D64,
            }

        runs = [{"start": 0, "end": 3}, {"start": 3, "end": 7}, {"start": 7, "end": 8}]
        slide = {
            "key": "s260",
            "elements": [
                element(2, [para(0, text, boxes, runs)]),
                element(
                    18,
                    [
                        {**para(2, "相同字", cell_a), "cell": {"row": 0, "column": 0, "paragraph": 2}},
                        {**para(7, "相同字", cell_b), "cell": {"row": 0, "column": 1, "paragraph": 0}},
                    ],
                    table=True,
                ),
                element(30, [para(0, "甲乙", [[0.8, 0.1, 0.84, 0.16], [0.81, 0.13, 0.85, 0.17]])]),
                element(31, [para(0, "甲乙", [[0.8, 0.8, 0.84, 0.86], [0.82, 0.8, 0.86, 0.86]])]),
                element(40, [para(0, "甲\n乙", row_boxes("甲\n乙", 0.1, 0.7, nulls={1}))]),
            ],
        }
        no_map = {"key": "s260", "elements": [element(9, [para(0, "无框", None)])]}
        bad_map = {"key": "s260", "elements": [element(9, [para(0, "无框", [[0.2, 0.2, 0.22, 0.23]])])]}
        c = {k: center(boxes, k) for k in range(len(text)) if boxes[k]}
        cases = {
            "fwd": [c[1], c[4]],
            "rev": [c[4], c[1]],
            "graphemeEnd": [c[4], c[5]],
            "graphemeStart": [c[6], c[7]],
            "spaceGapStart": [(0.26, 0.215), c[3]],
            "sameGlyph": [c[0], c[0]],
            "crossCellPara": [center(cell_a, 1), center(cell_b, 1)],
            "inCellB": [center(cell_b, 1), center(cell_b, 2)],
            "crossElement": [c[0], center(cell_b, 0)],
            "overlapNear0": [(0.821, 0.131), (0.821, 0.131)],
            "overlapNear1": [(0.829, 0.148), (0.829, 0.148)],
            "overlapTie": [(0.83, 0.83), (0.805, 0.83)],
            "lineBreak": [(0.11, 0.715), (0.16, 0.715)],
        }
        script = (
            "const PPTX = " + json.dumps({"fp": "ab" * 32, "slides": [slide]}, ensure_ascii=False) + ";\n"
            "const P = [{n: 1, key: 's260'}];\nlet i = 0;\n"
            "const clip = (s, n) => Array.from(String(s)).slice(0, n).join('');\n"
            "const cpLen = s => Array.from(String(s)).length;\n"
            "const tMsg = (k, p) => k + (p ? ':' + JSON.stringify(p) : '');\n" + pure_js() + "\n"
            "const slide = PPTX.slides[0];\n"
            f"const noMap = {json.dumps(no_map, ensure_ascii=False)};\n"
            f"const badMap = {json.dumps(bad_map, ensure_ascii=False)};\n"
            f"const cases = {json.dumps(cases, ensure_ascii=False)};\n"
            "var __out = {};\n"
            "for (const [name, [a, b]] of Object.entries(cases)) {\n"
            "  __out[name] = pptxCanvasTextSelect(slide, a[0], a[1], b[0], b[1]);\n"
            "}\n"
            "__out.noMap = pptxCanvasTextSelect(noMap, 0.2, 0.2, 0.3, 0.2);\n"
            "__out.badMap = pptxCanvasTextSelect(badMap, 0.2, 0.2, 0.3, 0.2);\n"
            "__out.staleSlide = pptxCanvasTextSelect(Object.assign({}, slide, {stale: true}), 0.21, 0.215, 0.235, 0.215);\n"
            "__out.textOnlyAmbiguous = pptxFromText('相同字');\n"
            "console.log(JSON.stringify(__out));"
        )
        import subprocess

        path = tmp() / "pptx_canvas_select.js"
        path.write_text(script, encoding="utf-8")
        done = subprocess.run(engine + [str(path)], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr[:2000])
        out = json.loads(done.stdout.strip().splitlines()[-1])

        fwd = out["fwd"]
        self.assertTrue(fwd["ok"], fwd)
        self.assertEqual((fwd["start"], fwd["end"]), (1, 5), "起止偏移按原文 Unicode 码点保留空白与 emoji")
        self.assertEqual(fwd["quote"], "乙 丙😀")
        self.assertEqual(
            fwd["runs"], [{"start": 0, "end": 3}, {"start": 3, "end": 7}], "跨样式 run 记录覆盖到的 run 边界"
        )
        self.assertEqual([r["i"] for r in fwd["rects"]], [1, 3, 4], "null 空白项不产生高亮但偏移保留")
        self.assertEqual(fwd["rects"][1]["box"], boxes[3])
        a = fwd["anchor"]
        self.assertEqual((a["v"], a["kind"], a["via"], a["slide"]), (1, "text", "selection", "s260"))
        self.assertEqual(a["fp"], "ab" * 32)
        self.assertEqual(a["elements"][0]["key"], "e2")
        self.assertNotIn("ro", a["elements"][0])
        self.assertEqual(
            (a["text"]["para"], a["text"]["paraDigest"], a["text"]["start"], a["text"]["end"], a["text"]["quote"]),
            (0, digest, 1, 5, "乙 丙😀"),
        )
        self.assertEqual(a["text"]["runs"], fwd["runs"])
        self.assertEqual(out["rev"]["start"], 1)
        self.assertEqual(out["rev"]["end"], 5)
        self.assertEqual(out["rev"]["quote"], "乙 丙😀", "反向拖选选中同一范围")

        self.assertEqual((out["graphemeEnd"]["start"], out["graphemeEnd"]["end"]), (4, 7))
        self.assertEqual(out["graphemeEnd"]["quote"], "😀e\u0301", "松开在组合字素内部时向外扩到完整字素")
        self.assertEqual((out["graphemeStart"]["start"], out["graphemeStart"]["end"]), (5, 8))
        self.assertEqual(out["graphemeStart"]["quote"], "e\u0301乙")

        self.assertEqual((out["sameGlyph"]["start"], out["sameGlyph"]["end"]), (0, 1))
        for name in ("spaceGapStart", "crossCellPara", "crossElement", "overlapTie", "lineBreak", "noMap", "badMap"):
            self.assertFalse(out[name]["ok"], f"{name} 不应生成猜测的文本定位: {out[name]}")
            self.assertNotIn("anchor", out[name])
        self.assertEqual(out["crossCellPara"]["reason"], "cross-para")
        self.assertEqual(out["crossElement"]["reason"], "cross-element")
        self.assertEqual(out["overlapTie"]["reason"], "ambiguous")
        self.assertEqual(out["lineBreak"]["reason"], "line-break")
        self.assertEqual(out["noMap"]["reason"], "no-map")
        self.assertEqual(out["badMap"]["reason"], "no-map")
        self.assertFalse(out["staleSlide"]["ok"])
        self.assertNotIn("anchor", out["staleSlide"])

        cell_sel = out["inCellB"]
        self.assertTrue(cell_sel["ok"])
        self.assertEqual(cell_sel["para"], 7, "表格段落用同元素下唯一编号区分不同单元格")
        self.assertEqual(cell_sel["anchor"]["text"]["cell"], {"row": 0, "column": 1, "paragraph": 0})
        self.assertEqual((cell_sel["start"], cell_sel["end"], cell_sel["quote"]), (1, 3, "同字"))
        self.assertIn("text", cell_sel["anchor"]["elements"][0]["ro"], "只读单元格目标带 text 只读限制")
        self.assertEqual(out["textOnlyAmbiguous"], None, "两个单元格同文时纯文本反查不可靠")

        self.assertTrue(out["overlapNear0"]["ok"])
        self.assertEqual((out["overlapNear0"]["start"], out["overlapNear0"]["end"]), (0, 1))
        self.assertTrue(out["overlapNear1"]["ok"])
        self.assertEqual((out["overlapNear1"]["start"], out["overlapNear1"]["end"]), (1, 2))


def sample_with_table(out: Path) -> Path:
    parts = mp.sample_parts()
    parts["ppt/slides/slide2.xml"] = mp.table_slide_xml()
    return mp.write_package(out, parts)


class PptxTableParagraphTests(unittest.TestCase):
    """表格元素按行列展平段落且 index 唯一；保留 cells/只读能力；重定位与回写边界。"""

    def test_table_flattens_paragraphs_with_unique_index_and_keeps_cells_readonly(self):
        model = pr.read(sample_with_table(tmp() / "table.pptx"))
        slide = next(s for s in model["slides"] if s["n"] == 2)
        table = next(e for e in slide["elements"] if e["kind"] == "table")
        self.assertFalse(table["capabilities"]["textWrite"])
        self.assertEqual(table["text"], "相同\n首格第二段\n相同\n第三格\n末格")
        self.assertEqual([(c["row"], c["column"]) for c in table["cells"]], [(0, 0), (0, 1), (1, 0), (1, 1)])
        self.assertEqual([c["text"] for c in table["cells"]], ["相同\n首格第二段", "相同", "第三格", "末格"])
        for cell in table["cells"]:
            self.assertFalse(cell["capabilities"]["textWrite"], "单元格不可文本回写")
            self.assertTrue(cell["capabilities"]["select"])
        self.assertEqual([p["index"] for p in table["paragraphs"]], [0, 1, 2, 3, 4])
        self.assertEqual([p["text"] for p in table["paragraphs"]], ["相同", "首格第二段", "相同", "第三格", "末格"])
        self.assertEqual(
            [(p["row"], p["column"]) for p in table["paragraphs"]],
            [(0, 0), (0, 0), (0, 1), (1, 0), (1, 1)],
            "展平段落携带来源行列，同表不同单元格可区分",
        )
        self.assertEqual([p["index"] for p in table["cells"][0]["paragraphs"]], [0, 1], "cells 原有段内序号保留")


class PptxTextMappingTests(unittest.TestCase):
    """按元素几何框内字符空间位置分行、按 x 排序并与原文唯一对齐的正反例（#299）。"""

    EXAMPLE_LAYOUT = [
        ("😀", [115, 58, 133, 105]),
        ("&", [137, 77, 149, 97]),
        ("<", [149, 77, 160, 97]),
        ("相", [79, 74, 97, 98]),
        ("同", [97, 74, 115, 98]),
        ("相", [79, 96, 97, 120]),
        ("同", [97, 96, 115, 120]),
    ]

    def boxes(self, element, chars, width, height):
        model = {"canvas": {"width": width, "height": height}, "slides": [{"key": "s1", "elements": [element]}]}
        page = {"width": width, "height": height, "chars": chars}
        return pt.model_boxes(model, [page]).get("s1", {}).get(element["key"], {})

    def example_chars(self):
        return [{"ch": ch, "rect": rect} for ch, rect in self.EXAMPLE_LAYOUT]

    def test_mixed_fonts_and_repeated_paragraph_use_visual_order(self):
        model = pr.read(mp.build_sample(tmp() / "ex.pptx"))
        el = model["slides"][0]["elements"][0]
        chars = self.example_chars()
        got = self.boxes(el, chars, 960, 540)
        expected0 = [
            [79 / 960, 74 / 540, 97 / 960, 98 / 540],
            [97 / 960, 74 / 540, 115 / 960, 98 / 540],
            [115 / 960, 58 / 540, 133 / 960, 105 / 540],
            [137 / 960, 77 / 540, 149 / 960, 97 / 540],
            [149 / 960, 77 / 540, 160 / 960, 97 / 540],
        ]
        expected1 = [
            [79 / 960, 96 / 540, 97 / 960, 120 / 540],
            [97 / 960, 96 / 540, 115 / 960, 120 / 540],
        ]
        self.assertEqual(got[0], expected0, "同行高 emoji 不串行，行内按 x 排序还原「相同😀&<」")
        self.assertEqual(got[1], expected1, "第二段「相同」取第二视觉行而非首次命中")
        self.assertEqual(len(got[0]), len("相同😀&<"), "emoji 按 1 个码点计 1 个框")

    def test_layout_codepoint_length_and_sequence_validation(self):
        zero = [0, 0, 0, 0]
        box = [0, 0, 10, 10]
        ok = pt.page_chars_from_layout("甲 \n😀", [box, zero, zero, [12, 0, 24, 12]])
        self.assertEqual([c["ch"] for c in ok], ["甲", "😀"])
        self.assertIsNone(pt.page_chars_from_layout("相同", [box]))
        for bad in (zero, [10, 0, 0, 10], [float("nan"), 0, 10, 10]):
            self.assertIsNone(pt.page_chars_from_layout("甲", [bad]))

    def test_palindromes_cannot_prove_left_to_right_order(self):
        parts = mp.sample_parts()
        for text, props in (("ABBA", '<a:bodyPr rot="10800000"/>'), ("אבא", "<a:bodyPr/>")):
            with self.subTest(text=text):
                parts["ppt/slides/slide10.xml"] = mp.slide_xml(text).replace("<a:bodyPr/>", props)
                shape = pr.read(mp.write_package(tmp() / "reverse.pptx", parts))["slides"][0]["elements"][0]
                chars = [{"ch": ch, "rect": [80 + 12 * i, 80, 90 + 12 * i, 100]} for i, ch in enumerate(text)]
                self.assertEqual(self.boxes(shape, chars, 960, 540), {})
                self.assertEqual(shape["text"], text)

    def test_a_visual_line_must_not_straddle_paragraphs_or_explicit_breaks(self):
        parts = mp.sample_parts()
        for separator, paragraph, offset in (("</a:p><a:p>", 1, 0), ("<a:br/>", 0, 3)):
            with self.subTest(separator=separator):
                body = f"<a:p>{mp.text_run('AB')}{separator}{mp.text_run('BC')}</a:p>"
                parts["ppt/slides/slide10.xml"] = mp.slide_xml(paragraphs=body)
                shape = pr.read(mp.write_package(tmp() / "dense.pptx", parts))["slides"][0]["elements"][0]
                # 过密的两行会被聚类成一行，横向排序后两个 B 交换位置，仍能拼成 ABBC。
                for y in (89, 105):
                    chars = [
                        {"ch": ch, "rect": [x, top, x + 10, top + 20]}
                        for ch, x, top in (("A", 80, 80), ("B", 100, 80), ("B", 80, y), ("C", 100, y))
                    ]
                    mapped = self.boxes(shape, chars, 960, 540)
                    if y == 89:
                        self.assertEqual(mapped, {})
                    else:
                        self.assertEqual(mapped[0][1][0], 100 / 960)
                        self.assertEqual(mapped[paragraph][offset][0], 80 / 960)

    def test_whitespace_soft_wrap_and_conservative_fallbacks(self):
        def el_with(text, geometry=True, rotated=False):
            e = {
                "key": "e2",
                "kind": "shape",
                "geometry": {"normalized": {"x": 0.05, "y": 0.05, "width": 0.5, "height": 0.4}} if geometry else None,
                "paragraphs": [
                    {"index": 0, "text": text, "digest": hashlib.sha256(text.encode()).hexdigest(), "runs": []}
                ],
            }
            if rotated:
                e["rotated"] = True
            return e

        def ch(c, x, y, h=10):
            return {"ch": c, "rect": [x, y, x + 10, y + h]}

        # 空格无 glyph 框：保留码点下标，空白位为 None；自动折行不增加字符
        got = self.boxes(el_with("甲 乙"), [ch("乙", 40, 10), ch("甲", 10, 10)], 100, 100)
        self.assertEqual(got[0], [[0.1, 0.1, 0.2, 0.2], None, [0.4, 0.1, 0.5, 0.2]])
        wrapped = self.boxes(
            el_with("甲乙丙丁"), [ch("丙", 10, 30), ch("丁", 25, 30), ch("甲", 10, 10), ch("乙", 25, 10)], 100, 100
        )
        self.assertEqual(len(wrapped[0]), 4)
        self.assertEqual(wrapped[0][2], [0.1, 0.3, 0.2, 0.4])

        # 反例：PDF 独有额外文字、数量对不上、缺几何、旋转均不发 boxes
        self.assertEqual(
            self.boxes(el_with("相同"), [ch("相", 10, 10), ch("同", 25, 10), ch("X", 40, 10)], 100, 100), {}
        )
        self.assertEqual(self.boxes(el_with("相同相同"), [ch("相", 10, 10), ch("同", 25, 10)], 100, 100), {})
        self.assertEqual(self.boxes(el_with("甲", geometry=False), [ch("甲", 10, 10)], 100, 100), {})
        self.assertEqual(self.boxes(el_with("甲", rotated=True), [ch("甲", 10, 10)], 100, 100), {})

    def test_visible_table_cell_regions_distinguish_rows_and_columns(self):
        model = pr.read(sample_with_table(tmp() / "tmap.pptx"))
        table = next(e for e in model["slides"][1]["elements"] if e["kind"] == "table")
        self.assertTrue(all("geometry" in c for c in table["cells"]), "带 tblGrid 的可见单元格有几何框")

        # 单独写出各格文字和坐标，避免用待测结果生成期望值。
        chars = []
        for x, y, text in (
            (80, 80, "相同"),
            (80, 101, "首格第二段"),
            (368, 80, "相同"),
            (80, 130, "第三格"),
            (368, 130, "末格"),
        ):
            for i, ch in enumerate(text):
                left = x + i * 18
                chars.append({"ch": ch, "rect": [left, y, left + 12, y + 10]})
        got = self.boxes(table, chars, 960, 540)
        self.assertEqual(sorted(got), list(range(5)))
        self.assertEqual(got[0][0][0], 80 / 960)
        self.assertEqual(got[2][0][0], 368 / 960, "两格同文，第二列取右侧的字框")
        self.assertEqual(got[4][0][1], 130 / 540, "第二行取下方的字框")
        parts = mp.sample_parts()
        parts["ppt/slides/slide2.xml"] = mp.table_slide_xml().replace("<a:tcPr/>", '<a:tcPr vert="vert270"/>', 1)
        mixed = pr.read(mp.write_package(tmp() / "mixed.pptx", parts))["slides"][1]["elements"][0]
        self.assertEqual(sorted(self.boxes(mixed, chars, 960, 540)), [2, 3, 4], "仅首格竖排时，其他格仍可选")
        chars.append({"ch": "杂", "rect": [135, 80, 145, 90]})
        self.assertEqual(sorted(self.boxes(table, chars, 960, 540)), [2, 3, 4], "一格多出 PDF 文字不污染其他格")

    def test_identical_overlapping_shapes_cannot_share_the_same_pdf_glyphs(self):
        model = pr.read(mp.build_sample(tmp() / "overlap.pptx"))
        elements = model["slides"][0]["elements"]
        elements.append({**elements[0], "key": "e3"})
        page = {"width": 960, "height": 540, "chars": self.example_chars()}
        self.assertEqual(pt.model_boxes(model, [page, None]), {})

    def test_page_ratio_and_page_count_guard(self):
        model = pr.read(mp.build_sample(tmp() / "guard.pptx"))
        chars = self.example_chars()
        # 页数不符：不映射任何页
        self.assertEqual(pt.model_boxes(model, [{"width": 960, "height": 540, "chars": chars}]), {})
        # 第 1 页比例与 PPTX 画布不符（如被裁剪或旋转）：整页回退，第 2 页无字也不影响构建
        pages = [
            {"width": 540, "height": 960, "chars": chars},
            {"width": 960, "height": 540, "chars": []},
        ]
        self.assertEqual(pt.model_boxes(model, pages), {})
        self.assertNotIn("boxes", model["slides"][0]["elements"][0]["paragraphs"][0])


if __name__ == "__main__":
    unittest.main()
