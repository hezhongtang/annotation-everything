"""只读试行始终在独立合成工作树上验证，不运行待检代码。"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import verify_text
from tests.synthetic_git import init_synthetic_git


class TextTrialTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.git = init_synthetic_git(self, self.root)
        self.git("commit", "-qm", "base", "--allow-empty")

    def put(self, path, data):
        dest = self.root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data.encode() if isinstance(data, str) else data)
        self.git("add", "-f", "--", path)

    def test_synthetic_repository_commands_do_not_inherit_signing_configuration(self):
        with patch.dict(os.environ, GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="commit.gpgsign", GIT_CONFIG_VALUE_0="true"):
            self.assertEqual(self.git("config", "--default", "false", "--get", "commit.gpgsign").strip(), b"false")

    def test_tracked_owners_once_with_private_and_generated_inputs_redacted(self):
        self.put("tools/git-hooks/pre-push", "#!/bin/sh\nexit 1\n")
        self.put("docs/example.md", "# 例子\n\n一行  \n下一行\n")
        self.put("fixtures/sample/report.html", "<style>b{color:red}</style><script>void 0</script>\n")
        self.put("asset.png", b"\x89PNG")
        self.put("unknown.xyz", "unknown_body")
        self.put("skill/annotation-everything-workspace/secret.json", "secret_body")
        self.put("materials/private.md", "secret_body")
        (self.root / "untracked.md").write_text("secret_body", encoding="utf-8")
        result = verify_text.scan(self.root, specialists=False)
        self.assertEqual(result["coverage"]["shell"]["executed"], 1)
        self.assertEqual(result["coverage"]["markdown"]["executed"], 1)
        self.assertEqual(result["coverage"]["html"]["executed"], 1)
        self.assertEqual(result["coverage"]["css"]["executed"], 0)
        self.assertEqual(result["coverage"]["binary"]["total"], 1)
        self.assertEqual(result["coverage"]["unknown"]["total"], 1)
        self.assertEqual(result["coverage"]["excluded"]["total"], 2)
        html = next(row for row in result["files"] if row["kind"] == "html")
        self.assertEqual([frag["kind"] for frag in html["fragments"]], ["css", "javascript"])
        self.assertTrue(html["protection"])
        self.assertFalse(result["complete"])
        public = json.dumps(result)
        for name in ("private", "secret", "untracked", "unknown_body", str(self.root)):
            self.assertNotIn(name, public)

    def test_broken_encoding_and_symbolic_link_are_uncovered(self):
        self.put("bad.md", b"\xff")
        self.put("link.md", "before\n")
        (self.root / "link.md").unlink()
        (self.root / "link.md").symlink_to(self.root / "bad.md")
        self.put("ok.md", "# 标题\n")
        result = verify_text.scan(self.root, specialists=False)
        self.assertFalse(result["complete"])
        self.assertEqual(result["coverage"]["markdown"]["executed"], 1)
        self.assertEqual(result["coverage"]["markdown"]["blocked"], 2)
        self.assertEqual({r["path"] for r in result["files"] if "reason" in r}, {"bad.md", "link.md"})

    def test_same_line_moves_but_different_violation_is_not_old_debt(self):
        paths = [
            "test.py",
            "doc.md",
            "demo.html",
            "a.css",
            "x.cjs",
            "e.tsx",
            "a.json",
            "a.jsonl",
            "a.yml",
            "x.toml",
            "tool.sh",
            "a.xml",
            "b.svg",
            ".gitignore",
            "fixtures/show-baseline/en.txt",
            "NOTICE",
        ]
        for path in paths:
            self.put(path, "OLD")
        self.put("example.md", "```python\nimport unused\n```\n")
        with patch.dict(os.environ, PATH="/usr/bin:/bin"):
            first = verify_text.scan(self.root, specialists=False)
        issues = [i for i in first["issues"] if i["rule"] == "text.final-newline"]
        self.assertEqual({i["path"] for i in issues}, set(paths))
        self.assertEqual(len({i["kind"] for i in issues}), 16)
        self.assertTrue(all(i["context"] and i["version"] and i["purpose"] for i in issues))
        self.assertEqual(first["coverage"]["python"]["blocked"], 1)
        self.assertEqual(first["coverage"]["markdown"]["blocked"], 1)
        self.assertFalse(first["complete"])
        self.put("doc.md", "another\nOLD")
        self.put("tool.sh", "NEW")
        with patch.dict(os.environ, PATH="/usr/bin:/bin"):
            second = verify_text.scan(self.root, specialists=False)
        after = {i["fingerprint"] for i in second["issues"]}
        matched = {i["path"] for i in issues if i["fingerprint"] in after}
        self.assertEqual(matched, set(paths) - {"tool.sh"})
        for path in paths:
            if path not in ("doc.md", "tool.sh"):
                self.assertEqual((self.root / path).read_bytes(), b"OLD")

    def test_protected_counterexample_snapshot_and_known_bytes(self):
        negative = "skill/annotation-everything/evals/verify-structure-and-visual/files/materials/report-draft.html"
        snapshot = "skill/annotation-everything/evals/import-pasted-notes/files/review/index.html"
        for path in [
            negative,
            snapshot,
            "LICENSE",
            "skill/annotation-everything/LICENSE",
            "fixtures/show-baseline/en.txt",
        ]:
            self.put(path, (Path(__file__).resolve().parents[1] / path).read_bytes())
        before = verify_text.scan(self.root, specialists=False)
        expected = [i for i in before["issues"] if i["rule"] == "fixture.overflow"]
        self.assertEqual([i["severity"] for i in expected], ["exception"])
        self.assertFalse(any(i["rule"] == "protected.bytes" for i in before["issues"]))
        self.put(negative, "<html></html>\n")
        for p in [snapshot, "LICENSE", "skill/annotation-everything/LICENSE", "fixtures/show-baseline/en.txt"]:
            self.put(p, "altered\n")
        after = verify_text.scan(self.root, specialists=False)
        self.assertIn("fixture.overflow", {i["rule"] for i in after["issues"] if i["severity"] == "error"})
        self.assertEqual(
            {i["path"] for i in after["issues"] if i["rule"] == "protected.bytes"},
            {snapshot, "LICENSE", "skill/annotation-everything/LICENSE", "fixtures/show-baseline/en.txt"},
        )
        self.assertEqual((self.root / snapshot).read_bytes(), b"altered\n")


class RuntimeImportsTests(unittest.TestCase):
    def test_ae_limits_imports_to_stdlib_and_shipped_siblings(self):
        files = {
            "ae.py": "from pathlib import Path\nimport winreg\nimport fcntl\n",
            "skill/annotation-everything/scripts/one.py": "import two\nfrom xml.etree import ElementTree\n",
            "skill/annotation-everything/scripts/two.py": "import os\n",
            "tests/e2e_browser.py": "import playwright\n",
        }
        self.assertEqual(list(verify_text.runtime_issues(files)), [])
        files["ae.py"] += "from nonstdlib.sub import name\n"
        files["skill/annotation-everything/scripts/two.py"] += "import os, another as x\n"
        bad = list(verify_text.runtime_issues(files))
        self.assertEqual(
            [(path, issue["line"]) for path, issue in bad],
            [("ae.py", 4), ("skill/annotation-everything/scripts/two.py", 2)],
        )
        self.assertTrue(all(issue["rule"] == "python.stdlib" for _, issue in bad))

    def test_import_aliases_and_named_literal_arguments(self):
        source = (
            "from importlib import import_module as load\n"
            "from builtins import __import__ as fetch\n"
            "import importlib as tools\n"
            "load('json')\n"
            "fetch(name='os')\n"
            "tools.import_module(name='pathlib')\n"
            "load('outside.mod')\n"
            "fetch('third_party')\n"
            "tools.import_module(name='external')\n"
            "__import__(name='unsupported')\n"
            "def inner(load):\n"
            "    load('local argument')\n"
            "def nested():\n"
            "    from importlib import import_module as inside\n"
            "    inside('not_installed')\n"
            "def unrelated(inside):\n"
            "    inside('other argument')\n"
            "def parse():\n"
            "    from json import loads as load\n"
            "    load('null')\n"
        )
        self.assertEqual(
            [(item["rule"], item["line"]) for _, item in verify_text.runtime_issues({"ae.py": source})],
            [("python.stdlib", line) for line in (7, 8, 9, 10, 15)],
        )

    def test_deferred_import_aliases_and_local_shadowing(self):
        source = (
            "def later():\n"
            "    return load('external')\n"
            "from importlib import import_module as load\n"
            "later()\n"
            "def shadow():\n"
            "    load = lambda s: s\n"
            "    return load('local')\n"
            "def default(load=load('external_default')):\n"
            "    return load('local')\n"
            "def via_alias():\n"
            "    fetch = load\n"
            "    fetch('external_alias')\n"
            "def local_function():\n"
            "    def load(s): return s\n"
            "    load('local')\n"
        )
        self.assertEqual(
            [(item["rule"], item["line"]) for _, item in verify_text.runtime_issues({"ae.py": source})],
            [("python.stdlib", line) for line in (2, 8, 12)],
        )

    def test_shipped_runtime_obeys_existing_dependency_contract(self):
        root = Path(__file__).resolve().parents[1]
        paths = [root / "ae.py", *(root / "skill/annotation-everything/scripts").rglob("*.py")]
        files = {path.relative_to(root).as_posix(): path.read_text(encoding="utf-8") for path in paths}
        self.assertEqual(list(verify_text.runtime_issues(files)), [])
