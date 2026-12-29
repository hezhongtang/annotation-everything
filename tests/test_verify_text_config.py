"""#270 只测只读试行的公开结果，合成资料、钩子和脚本均不执行。"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import verify_text


class ConfigTrialTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.git("init", "-q", "--template=")
        self.git(
            "-c",
            "user.name=Synthetic",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "base",
            "--allow-empty",
        )

    def git(self, *args):
        return (
            subprocess.check_output(
                ["git", "-c", "core.hooksPath=" + os.devnull, *args],
                cwd=self.root,
                stderr=subprocess.PIPE,
                env={"PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull},
            )
            .decode()
            .strip()
        )

    def put(self, path, source):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.encode())
        self.git("add", "-f", "--", path)
        return target

    def scan(self):
        result = verify_text.scan(self.root)
        self.assertTrue(result["complete"], result["issues"])
        return [(item["rule"], item["line"]) for item in result["issues"]]

    def test_check_json_before_merge_and_leave_lexemes_alone(self):
        valid = '{\n "precise": 0.123456789012345678912345, "b": {"b": 2},\n "a": "\\u4e2d 文 NaN"\n}\n'
        path = self.put("config.json", valid)
        self.put("nested.json", '{"a": 1,\n "\\u0061": 2,\n "c": [NaN, Infinity,\n -Infinity]}\n')
        self.assertCountEqual(
            self.scan(),
            [("json.duplicate", 2), ("json.number", 3), ("json.number", 3), ("json.number", 4)],
        )
        self.put("nested.json", "{}\n")
        self.assertEqual(self.scan(), [])
        self.assertEqual(path.read_bytes(), valid.encode())

    def test_catalog_uses_per_language_plural_and_placeholder_rules(self):
        base = "skill/annotation-everything/locales/"
        self.put(base + "zh-CN.json", '{"locale":"zh-CN","messages":{"a":"{count} 篇","b":"{{keep}} {name}"}}\n')
        self.put(base + "en.json", '{"locale":"en","messages":{\n "a":"{count}",\n "a.one":"{number}"}}\n')
        report = verify_text.scan(self.root)
        self.assertEqual(
            {(r["path"], r["rule"], r["fragment"]) for r in report["issues"]},
            {
                (base + "en.json", "catalog.key", "b"),
                (base + "en.json", "catalog.placeholder", "a.one"),
                (base + "en.json", "catalog.plural", "a.other"),
            },
        )
        self.put(
            base + "en.json",
            '{"locale":"en","messages":{"a":"{count}","a.one":"{count}","a.other":"{count}","b":"{name}"}}\n',
        )
        self.assertEqual(self.scan(), [])

    def test_event_syntax_identity_order_and_version_do_not_require_rev_on_handoff(self):
        start = '{"rev":1,"op":"add","id":"k","note":{"id":"k"}}\n'
        end = '{"op":"handoff","seq":1}\n{"op":"resolve","rev":2,"id":"k"}\n'
        path = self.put(
            "fixtures/notes.jsonl",
            start + 'broken\n{"rev":1,"op":"update","id":""}\n{"rev":false,"op":"delete","id":"a"}\n' + end,
        )
        self.assertCountEqual(
            self.scan(), [("json.parse", 2), ("event.order", 3), ("event.identity", 3), ("event.version", 4)]
        )
        self.put("fixtures/notes.jsonl", start + end)
        self.assertEqual(self.scan(), [])
        self.assertEqual(path.read_bytes(), (start + end).encode())

    def test_append_only_adds_utf8_and_lf_to_existing_events(self):
        with patch.object(
            sys, "path", [str(Path(__file__).resolve().parents[1] / "skill/annotation-everything/scripts"), *sys.path]
        ):
            import notes_store
        path = self.put("fixtures/notes.jsonl", '{"rev": 1, "op":"import"}\r\n')
        notes_store.append_private(path, '{"rev":2,"op":"import","by":"示例"}')
        self.assertEqual(
            path.read_bytes(), '{"rev": 1, "op":"import"}\r\n{"rev":2,"op":"import","by":"示例"}\n'.encode()
        )

    def require_parser(self, name, version):
        try:
            if name == "tomli":
                import tomli

                got = tomli.__version__
            elif name == "yaml":
                import yaml

                got = yaml.__version__
            else:
                got = subprocess.check_output([name, "--version"], text=True, timeout=5)
        except (ImportError, OSError, subprocess.SubprocessError):
            self.skipTest("试行专用工具未安装 " + name)
        if version not in got:
            self.skipTest("缺少锁定版本 " + name)

    def test_yaml_routes_duplicate_indent_form_and_eval_reference(self):
        self.require_parser("yaml", "6.0.3")
        self.put("bad.yml", "name: a\nname: b\n")
        self.put("tab.yml", "a:\n\tb: 1\n")
        form = ".github/ISSUE_TEMPLATE/example.yml"
        self.put(form, "name: 示例\ndescription: 描述\nbody:\n  - type: textarea\n    id: user\n")
        case = "skill/annotation-everything/evals/example/case.yaml"
        source = 'schema_version: "1.1"\nname: example\nexpected_outcome: |\n  stay   here\ncontext:\n  scaffold_script: place-files.sh\n'
        self.put(case, source)
        self.assertCountEqual(
            self.scan(), [("yaml.duplicate", 2), ("yaml.parse", 2), ("form.field", 4), ("eval.reference", 6)]
        )
        self.put("bad.yml", "name: a\n")
        self.put("tab.yml", "a:\n  b: 1\n")
        self.put(form, "name: 示例\ndescription: 描述\nbody:\n  - type: markdown\n    attributes: {value: 说明}\n")

        self.assertEqual(self.scan(), [("eval.reference", 6)])

    def test_toml_duplicate_and_ruff_entry_must_match(self):
        if sys.version_info < (3, 11):
            self.require_parser("tomli", "2.2.1")
        self.put("bad.toml", "a = 3\na = 4\n")
        self.put("pyproject.toml", '[tool.ruff]\nrequired-version = "==0.0.1"\n')
        self.assertCountEqual(self.scan(), [("toml.parse", 2), ("toml.ruff", 2)])
        self.put("bad.toml", "a = 3\n")
        self.put("pyproject.toml", '[tool.ruff]\nrequired-version = "==0.17.5"\n')
        self.assertEqual(self.scan(), [])

    def test_workflow_checks_expressions_references_and_run_without_executing(self):
        self.require_parser("yaml", "6.0.3")
        self.require_parser("actionlint", "1.7.12")
        self.require_parser("shellcheck", "0.11.0")
        path = ".github/workflows/demo.yml"
        marker = self.root / "ran"
        source = (
            'on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: |\n          echo "${{ github.ref }}"\n          touch "'
            + str(marker)
            + '"\n'
        )
        workflow = self.put(path, source)
        self.assertEqual(self.scan(), [])
        self.assertEqual(self.scan(), [])
        self.assertEqual(workflow.read_bytes(), source.encode())
        self.put(path, source.replace("github.ref", "unknown.ref") + "      - uses: ./oops\n      - run: echo $NAME\n")
        self.assertEqual({r for r, _ in self.scan()}, {"actions.expression", "actions.reference", "actions.shellcheck"})
        self.assertFalse(marker.exists())

    def test_workflow_accepts_go_actionlint_tag_but_blocks_version_drift(self):
        self.require_parser("yaml", "6.0.3")
        self.require_parser("actionlint", "1.7.12")
        self.require_parser("shellcheck", "0.11.0")
        self.put(
            ".github/workflows/demo.yml",
            "on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n",
        )
        run = subprocess.run

        def probe(args, **kwargs):
            if args[1:] == ["--version"] and Path(args[0]).stem == tool:
                return subprocess.CompletedProcess(args, 0, version + "\n", "")
            return run(args, **kwargs)

        with patch("subprocess.run", side_effect=probe):
            for tool, version, allowed in (
                ("actionlint", "1.7.12", True),
                ("actionlint", "v1.7.12\nbuilt with go", True),
                ("actionlint", "v1.7.120", False),
                ("actionlint", "v1.7.12-dev", False),
                ("shellcheck", "v0.11.0", False),
            ):
                with self.subTest(tool=tool, version=version):
                    report = verify_text.scan(self.root)
                    self.assertEqual(report["complete"], allowed, report["issues"])
                    self.assertEqual([item["rule"] for item in report["issues"]], [] if allowed else ["actions.tool"])
                    step = next(s for s in report["steps"] if s["tool"] == "actionlint")
                    self.assertEqual(
                        (step["status"], step["exit_code"]), ("executed", 0) if allowed else ("blocked", None)
                    )

    def test_shell_dialect_and_hook_are_read_only_with_no_side_effects(self):
        self.require_parser("shellcheck", "0.11.0")
        marker = self.root / "executed"
        source = (
            '#!/usr/bin/env bash\nitems=(a b)\nprintf "%s\\n" "${items[@]}"\ncat <<\'END\'\n  $literal   \nEND\ntouch "'
            + str(marker)
            + '"\n'
        )
        hook = self.put("tools/git-hooks/pre-push", source)
        hook.chmod(0o755)
        self.assertEqual(self.scan(), [])
        self.assertEqual(self.scan(), [])
        self.assertEqual(hook.read_bytes(), source.encode())
        self.assertEqual(hook.stat().st_mode & 0o777, 0o755)
        self.put("bad.sh", "#!/bin/sh\necho $NAME\n")
        self.assertIn(("shell.SC2086", 2), self.scan())
        self.put("bad.sh", "#!/bin/sh\necho 'broken\n")
        self.assertTrue(any(r.startswith("shell.SC") for r, _ in self.scan()))
        self.assertFalse(marker.exists())

    def test_missing_shell_checker_never_counts_as_clean(self):
        self.put("tool.sh", "#!/bin/sh\nexit 0\n")
        with patch("shutil.which", return_value=None):
            report = verify_text.scan(self.root)
        self.assertFalse(report["complete"])
        self.assertEqual(report["issues"][0]["rule"], "shell.tool")
        self.assertEqual(report["coverage"]["shell"]["blocked"], 1)

    def test_git_effective_order_attributes_and_full_commit_ids(self):
        project = Path(__file__).resolve().parents[1]
        ignore = (project / ".gitignore").read_text()
        attrs = (project / ".gitattributes").read_text()
        sha = self.git("rev-parse", "HEAD")
        self.put(".gitignore", ignore)
        self.put(".gitattributes", attrs)
        self.put(".git-blame-ignore-revs", "# synthetic\n" + sha + "\n")
        self.assertEqual(self.scan(), [])
        self.put(".gitignore", ignore + "!*.docx\nnotes.jsonl\n")
        self.put(".gitattributes", attrs + "*.sh eol=crlf\n")
        self.put(".git-blame-ignore-revs", "# synthetic\n" + sha[:8] + "\n" + "0" * 40 + "\n")
        self.assertEqual({r for r, _ in self.scan()}, {"git.protect", "git.allow", "git.attributes", "git.revision"})
        self.assertEqual((self.root / ".gitignore").read_bytes(), (ignore + "!*.docx\nnotes.jsonl\n").encode())

    def test_only_protocol_padding_is_a_shell_exception(self):
        self.require_parser("shellcheck", "0.11.0")
        text = '#!/usr/bin/env bash\nwhile read -r local_ref local_sha remote_ref remote_sha; do\n  echo "$local_sha $remote_ref"\ndone\nunrelated=1\n'
        self.put("tools/git-hooks/pre-push", text).chmod(0o755)
        report = verify_text.scan(self.root)
        self.assertCountEqual(
            [(i["line"], i["severity"]) for i in report["issues"]], [(2, "exception"), (2, "exception"), (5, "warning")]
        )

    def test_embedded_shell_location_and_literal_markdown_exception(self):
        self.require_parser("yaml", "6.0.3")
        self.require_parser("actionlint", "1.7.12")
        self.require_parser("shellcheck", "0.11.0")
        source = (
            "on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: |\n"
            '          printf \'源提交 `%s`，检出提交 `%s`\\n\\n\' "$SOURCE_SHA" "$GITHUB_SHA"\n'
            "          echo '$SOURCE_SHA'\n"
        )
        self.put(".github/workflows/ci.yml", source)
        report = verify_text.scan(self.root)
        self.assertEqual(
            [(i["line"], i["severity"], i.get("fragment")) for i in report["issues"]],
            [(7, "exception", "SC2016"), (8, "warning", "SC2016")],
        )

    def test_format_copy_only_moves_structural_spaces_and_is_idempotent(self):
        from verify_text_config import format_copy

        if sys.version_info < (3, 11):
            self.require_parser("tomli", "2.2.1")
        before = '{"b"  : 1.12345678901234567890, "a": "\\u4e2d 文"}\n'
        after = '{"b": 1.12345678901234567890, "a": "\\u4e2d 文"}\n'
        path = self.put("settings.json", before)
        self.put("config.toml", 'key   =  " x   y "\n')
        self.assertCountEqual(self.scan(), [("config.format", 1), ("config.format", 1)])
        for name, raw, expected in [
            ("settings.json", before, after),
            ("config.toml", 'key   =  " x   y "\n', 'key = " x   y "\n'),
            ("bad.json", '{"a"  :1, "a":2}\n', '{"a"  :1, "a":2}\n'),
            ("fixtures/data.json", before, before),
            ("fixtures/notes.jsonl", before, before),
            (".github/workflows/sample.yml", "on: push\nrun: |\n  echo   hi\n", "on: push\nrun: |\n  echo   hi\n"),
            ("check.sh", "#!/bin/sh\ncat <<EOF\n a   b\nEOF\n", "#!/bin/sh\ncat <<EOF\n a   b\nEOF\n"),
            (".gitignore", "*.log\n!a.log\n", "*.log\n!a.log\n"),
        ]:
            self.assertEqual(format_copy(name, raw), expected)
            self.assertEqual(format_copy(name, expected), expected)
        self.assertEqual(path.read_bytes(), before.encode())
