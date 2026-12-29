"""合成工作树经同一试行入口，只断言可观察的诊断、证据和原文件。"""

import json
import os
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

import verify_text
from tests import test_verify_text

ROOT = Path(__file__).resolve().parents[1]
PANE = "skill/annotation-everything/word-taskpane/"
VIEW = "skill/annotation-everything/scripts/viewer_template.html"


class WebTrialTests(unittest.TestCase):
    setUp = test_verify_text.TextTrialTests.setUp
    put = test_verify_text.TextTrialTests.put

    def issues(self):
        result = verify_text.scan(self.root)
        return {(i["rule"], i["path"], i["line"]): i["severity"] for i in result["issues"]}

    def test_template_interpolation_and_html_links(self):
        original = (ROOT / VIEW).read_text(encoding="utf-8")
        self.put(VIEW, original)
        self.assertFalse([r for r in self.issues() if r[0].startswith("html.")])
        self.put(VIEW, original.replace("__CSP__", "__WRONG__"))
        self.put("mini.html", '<p id="a">a</p>\n<div id="a"><b></div>\n<img src="gone.png">\n')
        issues = self.issues()
        for rule, path, line in [
            ("html.placeholder", VIEW, 2),
            ("html.duplicate-id", "mini.html", 2),
            ("html.tag", "mini.html", 2),
            ("html.reference", "mini.html", 3),
        ]:
            self.assertEqual(issues.get((rule, path, line)), "error", issues)
        self.put("mini.html", '<p id="a">a</p><img src="exists.png"><a href="#a">a</a>\n')
        self.put("exists.png", b"\x89PNG")
        self.put(VIEW, original)
        self.assertFalse([r for r in self.issues() if r[0].startswith("html.")])

    def test_no_node_is_missing_evidence(self):
        self.put("main.js", 'console.log("PRIVATE_MARKER");\n')
        with patch.dict(os.environ, PATH=str(self.root) + os.pathsep + "/usr/bin:/bin"):
            # 独立 Git 可用，Node 不在隔离路径。
            (self.root / "git").symlink_to(shutil.which("git"))
            with patch.dict(os.environ, PATH=str(self.root)):
                result = verify_text.scan(self.root)
        self.assertFalse(result["complete"])
        self.assertEqual(result["coverage"]["javascript"]["blocked"], 1)
        self.assertEqual(result["coverage"]["javascript"]["executed"], 0)
        self.assertNotIn("PRIVATE_MARKER", json.dumps(result))

    @unittest.skipUnless(
        (ROOT / "tools/text-web/node_modules/@babel/parser").exists() and shutil.which("node"),
        "Web 解析器仅在已安装锁版工具的独立试行环境中可用",
    )
    def test_web_environment_and_embedded_lines(self):
        self.put(
            "viewer_template.html",
            "<style>\n.a{color: no-such-color;display:block;display:block}\n.b{colr:red}\n</style>\n<script>\nconst p=__PAGES__;\nconst x=;\n</script>\n",
        )
        self.put("bad.cjs", 'document.title = "no";\nrequire("./absent");\n')
        self.put("broken.JS", "const x=;\n")
        self.put("bad.js", "process.exit(42);\nconst orphan=0;\n")
        self.put("src/a.tsx", 'import { X } from "./missing";\nexport const x = <X/>;\n')
        self.put("src/b.tsx", "export const y = <div></p>;\n")
        self.put("bad.css", ".a{color red}\n.b{background:url(lost.png)}\n")
        self.put("tools/bad.js", "require('node:fs');\n")
        inputs = {
            "tools/server.js": 'import fs from "node:fs"; fs.readFileSync("absent");\n',
            "browser.js": "document.querySelector('a');\n",
            "good.css": ".x {display:block;display:flex;color:var(--red);--red:red}\n",
            "tests/fake.cjs": 'const document={}; require("node:fs").writeFileSync("RUN",document.title);\n',
            "src/good.tsx": "export const X = () => <strong>好</strong>;\n",
            "src/use.tsx": 'import { X } from "./good"; export const x = <X/>;\n',
            "template.html": '<script type="application/json">{"name":"demo"}</script>\n',
        }
        for path, text in inputs.items():
            self.put(path, text)
        result = verify_text.scan(self.root)
        issues = result["issues"]
        self.assertTrue(result["complete"], issues)
        self.assertIn(("broken.JS", "js.syntax"), {(i["path"], i["rule"]) for i in issues})
        self.assertFalse([i for i in issues if i["path"] in inputs], issues)
        for rule, line in [
            ("css.value", 2),
            ("css.property", 3),
            ("css.duplicate", 2),
            ("js.syntax", 7),
            ("js.undefined", 1),
            ("js.import", 2),
            ("js.unused", 2),
            ("tsx.import", 1),
            ("tsx.syntax", 1),
            ("css.syntax", 1),
            ("css.reference", 2),
        ]:
            self.assertTrue(
                any(i["rule"] == rule and i["line"] == line and i["message"] and i["fragment"] for i in issues),
                (rule, issues),
            )
        self.assertIn(
            ("tools/bad.js", "node"), {(i["path"], i["fragment"]) for i in issues if i["rule"] == "js.undefined"}
        )
        self.assertFalse((self.root / "RUN").exists())
        self.assertTrue(any(step.get("exit_code") == 0 and step["seconds"] > 0 for step in result["steps"]))

    def test_word_pane_manifest_namespace_resources_and_host(self):
        path = PANE + "manifest.xml"
        manifest = (ROOT / path).read_text(encoding="utf-8")
        self.put(path, manifest)
        self.put(PANE + "index.html", "<meta charset='utf-8' />\n<!-- AE-PANE-FRAGMENTS -->\n")
        for name in ("context.pane.html", "revisions.pane.html", "revision-batch.pane.html", "word-evidence.js"):
            self.put(PANE + name, "\n")
        self.assertEqual(
            {r: s for r, s in self.issues().items() if r[0] != "web.tool"}, {("word.host", path, 1): "warning"}
        )
        self.put(
            path,
            manifest.replace("officeappbasictypes/1.0", "wrong")
            .replace('id="Icon32"', 'id="Icon16"')
            .replace('resid="Pane.Url"', 'resid="Gone"')
            .replace("/index.html", "/gone.html"),
        )
        self.put(PANE + "index.html", "<p>missing</p>\n")
        issues = self.issues()
        self.assertTrue(
            {"word.namespace", "word.id", "word.resource", "word.path", "word.fragments"}.issubset(
                {r for (r, p, n), s in issues.items() if s == "error"}
            ),
            issues,
        )

    def test_ruff_format_does_not_hide_style_differences_as_tool_failures(self):
        from tests.test_verify_entry import UV_STUB

        self.put("sample.py", "x=  2\n")
        for name, body in [
            ("uv", UV_STUB),
            (
                "ruff",
                """#!/usr/bin/env python3
import json,os,sys
if sys.argv[1]=="check":
    print("[]")
elif "--output-format=json" in sys.argv:
    print(json.dumps([dict(filename=os.path.abspath("sample.py"),location=dict(row=1))]))
    sys.exit(1)
else:
    print("unformatted: File would be reformatted")
    print("  --> sample.py:1:1")
    sys.exit(1)
""",
            ),
        ]:
            (self.root / name).write_text(body, encoding="utf-8")
            (self.root / name).chmod(0o755)
        with patch.dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ["PATH"]):
            self.assertEqual(self.issues(), {("ruff.format", "sample.py", 1): "format"})

    def test_markdown_anchors_examples_and_speaker_notes(self):
        self.put("manual.md", "# 说明\n## 本地 标题！\n## 本地 标题！\n")
        self.put("refs/SKILL.md", "[正确](../manual.md#本地-标题-1)\n\n````md\n```\n[x](missing)\n````\n")
        self.put("example/graders/demo.md", "# Synthetic\n[timeout](https://not-reached.invalid/)\n")
        self.put("script.md", "### 第 1 页｜开场\n中文  \n下一行\n")
        self.assertFalse(self.issues())
        with patch.dict(os.environ, AE_TEXT_LINK_TIMEOUTS="https://not-reached.invalid/"):
            self.assertEqual(self.issues(), {("markdown.remote-timeout", "example/graders/demo.md", 2): "warning"})
        self.put("doc.md", "# Test\n### Jump\n[broken](missing)\n[anchor](manual.md#gone)\n\n~~~sh\necho 1\n")
        issues = self.issues()
        self.assertEqual(
            {(r, n) for r, p, n in issues if p == "doc.md"},
            {("markdown.level", 2), ("markdown.link", 3), ("markdown.anchor", 4), ("markdown.fence", 6)},
        )
        self.assertEqual(verify_text.classify("script.md")[1], "讲稿")
        self.assertEqual(verify_text.classify("example/graders/demo.md")[1], "判分标准")

    def test_markdown_repository_root_and_outside_links(self):
        self.put("guide.md", "[根](./)\n[目录](deep/)\n[丢失](missing/)\n")
        self.put("deep/page.md", "[根](../)\n[上级文件](../guide.md)\n[越界](../../)\n")
        self.assertEqual(
            self.issues(),
            {("markdown.link", "guide.md", 3): "error", ("markdown.link", "deep/page.md", 3): "error"},
        )

    @unittest.skipUnless(
        (ROOT / "tools/text-web/node_modules/@babel/parser").exists() and shutil.which("node"),
        "Web 解析器仅在已安装锁版工具的独立试行环境中可用",
    )
    def test_tsx_type_declarations_are_not_runtime_globals(self):
        self.put("a.tsx", "type Props = {text: string};\nexport const Card = (p: Props) => <p>{p.text}</p>;\n")
        self.put("b.tsx", "interface Props {text: string}\nexport const Card = (p: Props) => <p>{p.text}</p>;\n")
        self.put("c.tsx", "type Props = {text: string};\nexport const x = <p>{Props}</p>;\n")
        self.put("d.tsx", "console.log(Props);\ntype Props = {text: string};\n")
        self.assertEqual(
            self.issues(), {("tsx.undefined", "c.tsx", 2): "error", ("tsx.undefined", "d.tsx", 1): "error"}
        )

    @unittest.skipUnless(
        (ROOT / "tools/text-web/node_modules/@babel/parser").exists() and shutil.which("node"),
        "Web 解析器仅在已安装锁版工具的独立试行环境中可用",
    )
    def test_tsx_enums_and_type_only_imports_in_expressions(self):
        self.put("types.tsx", "export type Card = {text: string};\n")
        self.put("a.tsx", "import type {Card} from './types';\nexport const element = <Card/>;\n")
        self.put("b.tsx", "import {type Card} from './types';\nexport const view = (c: Card) => <p>{c.text}</p>;\n")
        self.put("c.tsx", "enum Mode {A, B = A + 1}\nexport const view = <p>{Mode.B}</p>;\n")
        self.put("d.tsx", "export function f() {enum Mode {A} return Mode.A;}\nconsole.log(Mode);\n")
        self.assertEqual(
            self.issues(), {("tsx.undefined", "a.tsx", 2): "error", ("tsx.undefined", "d.tsx", 2): "error"}
        )

    def test_bilingual_versions_and_remote_evidence(self):
        serve = "skill/annotation-everything/scripts/serve.py"
        self.put(serve, 'VERSION = "1.0.0"\n')
        self.git("commit", "-qm", "version")
        self.put(serve, 'VERSION = "1.0.1"\n')
        for locale, readme, label in [("zh", "README.zh-CN.md", "版本"), ("en", "README.md", "Version")]:
            self.put(
                readme,
                f'<img src="docs/assets/banner.{locale}.svg">\n<img alt="{label} 1.0.1" src="https://img.shields.io/badge/{label}-1.0.1-green">\n',
            )
            self.put(
                f"docs/assets/banner.{locale}.svg",
                f'<svg xmlns="http://www.w3.org/2000/svg"><text>{label} 1.0.1</text></svg>\n',
            )

        def release_issues(**env):
            with patch.dict(os.environ, {"PATH": "/usr/bin:/bin", **env}, clear=True):
                return {
                    (r, line): s
                    for (r, p, line), s in self.issues().items()
                    if r.startswith(("docs.", "svg.", "release."))
                }

        self.assertEqual(release_issues(), {("release.evidence", 1): "warning"})
        self.assertEqual(release_issues(AE_TEXT_PR_BODY="Closes #269", AE_TEXT_MILESTONE="v1.0.1"), {})
        self.put(
            "README.md",
            '<img src="docs/assets/banner.zh.svg">\n<img src="https://img.shields.io/badge/version-1.0.0-green">\n',
        )
        self.put(
            "docs/assets/banner.en.svg",
            '<svg xmlns="http://www.w3.org/2000/svg">\n<text>版本 1.0.0</text>\n<use href="#missing"/>\n</svg>\n',
        )
        received = release_issues(AE_TEXT_PR_BODY="see #269", AE_TEXT_MILESTONE="v1.0.0")
        self.assertTrue(
            {
                "docs.banner",
                "docs.badge",
                "svg.version",
                "svg.language",
                "svg.reference",
                "release.closes",
                "release.milestone",
            }.issubset({r for r, line in received}),
            received,
        )

    def test_style_preview_idempotent_and_preserves_embedded_content(self):
        copies = {
            "viewer_template.html": '<div  data-key="p1"><script>const p=__PAGES__;console.log(p);</script><style>:host{display:block;display:flex}</style></div>\n',
            "demo.css": ':host  {--name:"中  文";display:block;display:flex}\n',
            "demo.js": "const  pages=['p1']; console.log(pages);\n",
            "demo.cjs": "const  fs=require('node:fs');module.exports=fs;\n",
            "demo.tsx": "export  const Card = () => <p>中  文</p>;\n",
            "sample.xml": '<r  xmlns="urn:example"><p id="s">Text  Text</p></r>\n',
            "sample.svg": '<svg  xmlns="http://www.w3.org/2000/svg"><path id="a" d="M 0 0"/></svg>\n',
            "guide.md": "#  样例\n中文  \n换行\n```js\nconst  y=1;\n```\n```python\nx= 1\n```\n",
        }
        for path, text in copies.items():
            self.put(path, text)
        self.put("script.md", "###  第 1 页｜标题\n中文  \n换行\n")
        with patch.dict(os.environ, PATH="/usr/bin:/bin"):
            result = verify_text.scan(self.root)
        self.assertEqual(
            {i["path"] for i in result["issues"] if i["rule"] == "web.format" and i["severity"] == "format"},
            set(copies),
        )
        from verify_text_web import format_preview

        for path, text in copies.items():
            with self.subTest(path=path):
                once = format_preview(path, text)
                self.assertEqual(once, text.replace("  ", " ", 1))
                self.assertEqual(format_preview(path, once), once)
                self.assertEqual((self.root / path).read_bytes(), text.encode())
