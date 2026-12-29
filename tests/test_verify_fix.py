"""只在合成仓库测试写入边界。以独立进程充当锁定的外部格式工具。"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.synthetic_git import init_synthetic_git

ROOT = Path(__file__).resolve().parents[1]


class SafeFixTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.git = init_synthetic_git(self, self.root)
        for name in ("mixed.py", "own.py", "other.py"):
            self.put(name, b"x = 0\n")
        self.original = {path.name: path.read_bytes() for path in self.root.glob("*.py")}
        self.git("add", ".")
        self.git("commit", "-qm", "initial")
        tools = self.root / ".git"
        for name, body in {
            "uv": 'import json,os\nprint(json.dumps(["0.17.5",os.path.join(os.path.dirname(__file__),"ruff")]))',
            "ruff": """import sys
s = sys.stdin.buffer.read()
if sys.argv[1] == "format":
    formatted = s.replace(b"x=1", b"x = 1").replace(b"unsafe()", b"changed()")
    if "--check" in sys.argv:
        sys.exit(s != formatted)
    sys.stdout.buffer.write(formatted)
""",
        }.items():
            self.put(".git/" + name, ("#!/usr/bin/env python3\n" + body + "\n").encode()).chmod(0o755)
        self.env = dict(os.environ, PATH=str(tools) + os.pathsep + os.environ["PATH"])
        for key in ("CI", "GITHUB_ACTIONS"):
            self.env.pop(key, None)

    def put(self, name, contents):
        path = self.root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(contents)
        return path

    def fix(self, *owned, apply=True, expected=0, baseline="HEAD"):
        args = [sys.executable, str(ROOT / "verify.py"), "fix", "--baseline", baseline]
        if apply:
            args.append("--apply")
        for path in owned:
            before = hashlib.sha256(self.original[path]).hexdigest() if path in self.original else "new"
            args.extend(
                ["--owned", path + "=" + before + ":" + hashlib.sha256((self.root / path).read_bytes()).hexdigest()]
            )
        p = subprocess.run(args, env=self.env, cwd=self.root, text=True, capture_output=True)
        self.assertEqual(p.returncode, expected, p.stderr + p.stdout)
        return json.loads(p.stdout)

    def test_only_exclusive_python_changed_no_index_writes_and_second_run_is_clean(self):
        self.put("mixed.py", b"staged = True\n")
        self.git("add", "mixed.py")
        index = self.git("ls-files", "-s")
        keep = {
            "mixed.py": b"staged = True\nx=1\n",
            "other.py": b"x=1\n",
            "template.py": b'x=1\ns = "{{slot}}"\n',
            "fixtures/bad.py": b"x=1\n",
            "docs/verify/samples/output.py": b"x=1\n",
            "fixtures/show-baseline/en.txt": b"x=1\n",
            "LICENSE": b"x=1\n",
            "doc.md": b"\x60\x60\x60python\nx=1\n\x60\x60\x60\n",
            "materials/private.py": b"x=1\n",
        }
        for name, data in keep.items():
            self.put(name, data)
        mine = ("new.py", "own.py")
        for name in mine:
            self.put(name, b"x=1\n").chmod(0o755)
        owned = [*mine, *(name for name in keep if name not in ("other.py", "materials/private.py"))]
        plan = self.fix(*owned, apply=False)
        self.assertEqual([r["path"] for r in plan["targets"] if r["status"] == "eligible"], list(mine))
        self.assertNotIn("private", json.dumps(plan))
        report = self.fix(*owned)
        self.assertEqual([r["path"] for r in report["targets"] if r["status"] == "fixed"], list(mine))
        again = self.fix(*mine)
        self.assertFalse([r for r in again["targets"] if r["status"] == "fixed"])
        for name in mine:
            self.assertEqual((self.root / name).read_bytes(), b"x = 1\n")
            self.assertEqual((self.root / name).stat().st_mode & 0o777, 0o755)
        for name, data in keep.items():
            self.assertEqual((self.root / name).read_bytes(), data)
        self.assertEqual(self.git("ls-files", "-s"), index)
        self.assertEqual(set(report["whitespace"]), {"staged", "unstaged", "baseline", "untracked"})

    def test_case_variants_do_not_expose_or_rewrite_isolated_materials(self):
        names = ["Materials/original.py", "Demo-Workspace/raw.py", "Fixtures/negative.py"]
        for name in names:
            self.put(name, b"x=1\n")
        report = self.fix(*names)
        self.assertNotIn("original.py", json.dumps(report))
        self.assertNotIn("raw.py", json.dumps(report))
        self.assertEqual([row["status"] for row in report["targets"]], ["skipped"] * len(names))
        for name in names:
            self.assertEqual((self.root / name).read_bytes(), b"x=1\n")

    def test_dirty_start_unverified_semantics_links_and_ci_never_write(self):
        path = self.put("own.py", b"x=1\n")
        self.original["own.py"] = b"dirty = True\n"
        self.put("changed.py", b"x=1\nunsafe()\n")
        link = self.root / "link.py"
        link.symlink_to(path)
        report = self.fix("own.py", "changed.py", "link.py", expected=1)
        self.assertEqual(
            {r["path"]: r["status"] for r in report["targets"]},
            {"changed.py": "blocked", "link.py": "skipped", "own.py": "skipped"},
        )
        self.assertEqual((self.root / "changed.py").read_bytes(), b"x=1\nunsafe()\n")
        self.assertTrue(link.is_symlink())
        self.assertEqual(path.read_bytes(), b"x=1\n")
        self.original["own.py"] = b"x = 0\n"
        self.fix("own.py", baseline="not-a-revision", expected=1)
        self.env["CI"] = "true"
        self.fix("own.py", expected=1)
        self.assertEqual(path.read_bytes(), b"x=1\n")
