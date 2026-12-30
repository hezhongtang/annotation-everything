"""持续效率报告的 CLI 契约；历史、环境和 PR 事件均为合成数据。"""

from __future__ import annotations

import dataclasses
import datetime
import base64
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import verify_selection
from verify_selection import STRATEGY_VERSION

EPOCH = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)


def stamp(seconds=0):
    return (EPOCH + datetime.timedelta(seconds=seconds)).isoformat()


class EfficiencyCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ae-efficiency-synthetic-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / ".verify"
        self.root.mkdir()

    def record(
        self,
        rid,
        start=0,
        seconds=20,
        outcome="passed",
        python="3.12.1",
        fingerprint="same-input",
        reused=False,
        omissions=None,
    ):
        directory = self.root / "runs" / rid
        directory.mkdir(parents=True)
        log = b"synthetic verification output\n"
        (directory / "unit-related.log").write_bytes(log)
        group = {
            "name": "unit-related",
            "outcome": "reused" if reused else outcome,
            "started_at": None if reused else stamp(start),
            "resources": [],
            "counter": "unittest",
            "timing": {"child_seconds": 0 if reused else seconds},
            "cases": [] if reused else [{"id": "test_synthetic.T.test_ok", "status": outcome, "seconds": seconds}],
            "counts": {"cases": 0 if reused else 1, "skipped": 0},
            "scenarios": None,
        }
        record = {
            "schema": "ae-verify-run/1",
            "state": "complete",
            "run_id": rid,
            "wrapper_version": 1,
            "started_at": stamp(start),
            "ended_at": stamp(start + seconds),
            "context": {
                "phase": "development",
                "selectors_effective": ["tests/test_synthetic.py"],
                "session": {"id": "synthetic-session"},
                "selection": {"strategy_version": 2},
            },
            "input": {"fingerprint": fingerprint, "covers_final_input": True},
            "environment": {
                "os": {"system": "SyntheticOS", "release": "1", "machine": "arm64"},
                "python": {"version": python, "implementation": "CPython"},
                "ci": {"is_ci": False},
                "config_summary": {},
                "isolation": {"mechanism": "flock"},
            },
            "groups": [group],
            "timing": {
                "queued_at": stamp(start),
                "started_at": stamp(start),
                "ended_at": stamp(start + seconds),
                "queue_seconds": 2,
                "lock_wait_seconds": 3,
                "cleanup_seconds": 1,
                "wall_seconds": seconds,
            },
            "result": {
                "outcome": outcome,
                "exit_status": 0 if outcome == "passed" else 1,
                "usable_as_evidence": outcome == "passed",
            },
            "evidence": {
                "integrity": "ok",
                "record_path": "record.json",
                "cases": [],
                "notes": [],
                "logs": [
                    {
                        "group": "unit-related",
                        "path": "unit-related.log",
                        "bytes": len(log),
                        "sha256": hashlib.sha256(log).hexdigest(),
                    }
                ],
            },
            "shadow": {"comparable": True, "candidate_omissions": omissions or []},
        }
        (directory / "record.json").write_text(json.dumps(record), encoding="utf-8")
        return directory / "record.json"

    def cli(self, *args, now=3600):
        env = dict(os.environ)
        env["AE_LOCK_DIR"] = str(Path(self.tmp.name) / "locks")
        env.pop("AE_HELD_LOCKS", None)
        return subprocess.run(
            [
                sys.executable,
                str(ROOT / "verify.py"),
                "report",
                "--efficiency",
                "--out-dir",
                str(self.root),
                "--now",
                stamp(now),
                "--json",
                *args,
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
        )

    def plan(self):
        env = dict(os.environ, AE_VERIFY_DIR=str(self.root))
        result = subprocess.run(
            [sys.executable, str(ROOT / "verify.py"), "plan", "--phase", "development", "--json"],
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)["selection"]

    def test_report_distinguishes_parallel_execution_and_only_reads_history(self):
        first = self.record("one", seconds=20)
        self.record("two", start=10, seconds=20)
        original = first.read_bytes()
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["metrics"]["execution_seconds"], 40)
        self.assertEqual(report["metrics"]["execution_union_seconds"], 30)
        self.assertEqual(report["metrics"]["queue_seconds"], 4)
        self.assertEqual(report["metrics"]["lock_wait_seconds"], 6)
        self.assertEqual(report["metrics"]["cleanup_seconds"], 2)
        self.assertEqual(first.read_bytes(), original)
        self.assertFalse((self.root / "efficiency").exists())

    def test_legacy_feedback_does_not_exceed_its_recorded_verification_window(self):
        path = self.record("cross-second", seconds=8.052128)
        record = json.loads(path.read_text())
        record["groups"][0]["started_at"] = stamp(1)
        record["timing"].update(queue_seconds=0, lock_wait_seconds=0, wall_seconds=8.082984)
        path.write_text(json.dumps(record))
        feedback = json.loads(self.cli().stdout)["metrics"]["first_related_feedback_seconds"][0]
        self.assertLessEqual(feedback["seconds"], 8.082984)
        self.assertEqual(feedback["precision"], "estimated")

    def test_legacy_execution_union_is_bounded_by_the_verification_window(self):
        path = self.record("rounded-end", seconds=8.052128)
        record = json.loads(path.read_text())
        record["timing"].update(queue_seconds=0, lock_wait_seconds=0, wall_seconds=8.082984, ended_at=stamp(8))
        record["ended_at"] = stamp(8)
        path.write_text(json.dumps(record))
        metrics = json.loads(self.cli().stdout)["metrics"]
        self.assertLessEqual(metrics["execution_union_seconds"], metrics["verification_interval_union_seconds"])
        self.assertEqual(metrics["interval_precision"], "estimated")

    def test_tenth_merge_creates_one_review_and_replayed_events_stay_quiet(self):
        self.record("first")
        events = Path(self.tmp.name) / "events.json"
        events.write_text(json.dumps({"schema": "ae-verify-events/1", "merged_prs": list(range(1, 11)), "gaps": []}))
        first = self.cli("--rebuild", "--events", str(events))
        self.assertEqual(first.returncode, 0, first.stderr)
        report = json.loads(first.stdout)
        self.assertTrue(report["review"]["generated"])
        second = json.loads(self.cli("--rebuild", "--events", str(events)).stdout)
        self.assertFalse(second["review"]["generated"])
        self.assertEqual(len(list((self.root / "efficiency" / "reviews").glob("*.json"))), 1)

    def test_seven_days_consumes_pending_samples_once_even_when_both_thresholds_match(self):
        self.record("initial")
        self.cli("--rebuild")
        self.record("pending", start=4000)
        self.cli("--rebuild", now=5000)
        events = Path(self.tmp.name) / "events.json"
        events.write_text(json.dumps({"schema": "ae-verify-events/1", "merged_prs": list(range(1, 11)), "gaps": []}))
        report = json.loads(self.cli("--rebuild", "--events", str(events), now=8 * 86400).stdout)
        self.assertTrue(report["review"]["generated"])
        self.assertIn("同时", report["review"]["reason"])
        again = json.loads(self.cli("--rebuild", "--events", str(events), now=9 * 86400).stdout)
        self.assertFalse(again["review"]["generated"])

    def test_run_automatically_updates_a_summary_without_adding_test_execution(self):
        repo = Path(self.tmp.name) / "repo"
        scripts = repo / "skill" / "annotation-everything" / "scripts"
        scripts.mkdir(parents=True)
        (repo / ".gitignore").write_text(".verify/\n__pycache__/\n")
        for name in (
            "verify.py",
            "verify_evidence.py",
            "verify_selection.py",
            "verify_report.py",
            "verify_parallel.py",
            "host_isolation.py",
        ):
            shutil.copy2(ROOT / name, repo / name)
        (scripts / "serve.py").write_text("print('PASS  host\\n1/1 通过')\n")
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=synthetic",
                "-c",
                "user.email=synthetic@example.invalid",
                "-c",
                "maintenance.auto=false",
                "commit",
                "-qm",
                "synthetic",
            ],
            cwd=repo,
            check=True,
        )
        result = subprocess.run(
            [sys.executable, str(repo / "verify.py"), "run", "--group", "serve-check", "--json"],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["result"]["counts"]["checks"], 1)
        summary = json.loads((repo / ".verify" / "efficiency" / "summary.json").read_text())
        self.assertEqual(summary["metrics"]["runs"], 1)
        self.assertEqual(summary["metrics"]["first_related_feedback_seconds"][0]["precision"], "monotonic")
        self.assertEqual(len(list((repo / ".verify" / "runs").iterdir())), 1)

    def test_confirmed_omission_expands_plan_and_broken_guard_stays_conservative(self):
        self.record("finding")
        events = Path(self.tmp.name) / "events.json"
        events.write_text(
            json.dumps(
                {
                    "schema": "ae-verify-events/1",
                    "merged_prs": [],
                    "gaps": [],
                    "selection_findings": [
                        {
                            "status": "confirmed",
                            "strategy_version": STRATEGY_VERSION,
                            "reason": "合成的已确认漏选",
                            "evidence": ["runs/finding/record.json"],
                        }
                    ],
                }
            )
        )
        self.cli("--rebuild", "--events", str(events))
        env = dict(os.environ, AE_VERIFY_DIR=str(self.root))

        def plan():
            result = subprocess.run(
                [sys.executable, str(ROOT / "verify.py"), "plan", "--phase", "development", "--json"],
                capture_output=True,
                text=True,
                env=env,
                timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)["selection"]

        selection = plan()
        self.assertEqual(selection["suggested"]["groups"], ["all"])
        self.assertIn("已确认漏选", selection["fallback"]["reason"])
        (self.root / "efficiency" / "selection-guard.json").write_text("{broken")
        self.assertEqual(plan()["suggested"]["groups"], ["all"])
        (self.root / "efficiency" / "selection-guard.json").unlink()
        self.assertEqual(plan()["suggested"]["groups"], ["all"])

    def test_failures_retries_scope_groups_and_gaps_remain_visible(self):
        first = self.record("failure", outcome="failed")
        self.record("retry", start=30)
        self.record("duplicate", start=60)
        self.record("other-python", start=90, python="3.9.25")
        report = json.loads(self.cli().stdout)
        self.assertEqual(report["metrics"]["outcomes"]["failed"], 1)
        self.assertEqual(report["metrics"]["actual_duplicate_executions"], 1)
        self.assertEqual(len(report["comparison_groups"]), 2)
        self.assertIn("flaky-failure-candidate", [c["kind"] for c in report["candidates"]])
        self.assertEqual(json.loads(first.read_text())["result"]["outcome"], "failed")
        (first.parent / "unit-related.log").write_text("damaged")
        self.record("old", start=-2 * 86400)
        broken = self.root / "runs" / "broken"
        broken.mkdir()
        (broken / "record.json").write_text("{")
        report_result = self.cli()
        self.assertEqual(report_result.returncode, 1)
        self.assertGreaterEqual(len(json.loads(report_result.stdout)["gaps"]), 3)

    def test_performance_regression_needs_three_consecutive_valid_passes(self):
        for index in range(3):
            self.record("base-%d" % index, start=index * 30, seconds=20, fingerprint="base-%d" % index)
        self.record("slow-0", start=100, seconds=35, fingerprint="slow-0")
        self.record("slow-1", start=140, seconds=35, fingerprint="slow-1")
        self.record("failure", start=180, seconds=35, outcome="failed", fingerprint="failure")
        self.record("slow-2", start=220, seconds=35, fingerprint="slow-2")
        report = json.loads(self.cli().stdout)
        self.assertNotIn("performance-regression", [c["kind"] for c in report["candidates"]])
        self.record("slow-3", start=260, seconds=35, fingerprint="slow-3")
        self.record("slow-4", start=300, seconds=35, fingerprint="slow-4")
        report = json.loads(self.cli().stdout)
        self.assertIn("performance-regression", [c["kind"] for c in report["candidates"]])

    def test_imported_copies_are_deduplicated_and_conflicts_are_gaps(self):
        original = self.record("same-run")
        imported = Path(self.tmp.name) / "imported"
        shutil.copytree(self.root, imported)
        report = json.loads(self.cli("--source", str(imported)).stdout)
        self.assertEqual(report["metrics"]["runs"], 1)
        payload = json.loads((imported / "runs" / "same-run" / "record.json").read_text())
        payload["result"]["outcome"] = "failed"
        (imported / "runs" / "same-run" / "record.json").write_text(json.dumps(payload))
        result = self.cli("--source", str(imported))
        self.assertEqual(result.returncode, 1)
        self.assertIn("内容冲突", result.stdout)
        self.assertEqual(json.loads(original.read_text())["result"]["outcome"], "passed")

    @staticmethod
    def _write_fake_gh(fake_bin: Path, body: str) -> None:
        if os.name == "nt":
            (fake_bin / "gh.py").write_text(body, encoding="utf-8")
            (fake_bin / "gh.cmd").write_text(f'@echo off\r\n"{sys.executable}" "%~dp0gh.py" %*\r\n', encoding="utf-8")
        else:
            gh = fake_bin / "gh"
            gh.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
            gh.chmod(0o755)

    def test_ci_collection_failure_is_an_explicit_gap(self):
        fake_bin = Path(self.tmp.name) / "bin"
        fake_bin.mkdir()
        self._write_fake_gh(fake_bin, "import sys\nprint('HTTP 403 permission denied', file=sys.stderr)\nsys.exit(1)\n")
        env = dict(os.environ, PATH=str(fake_bin) + os.pathsep + os.environ["PATH"])
        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "collect_verify_history.py"),
                "--repo",
                "synthetic/repo",
                "--out-dir",
                str(self.root),
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 1)
        report = self.cli("--events", str(self.root / "ci-events.json"))
        self.assertEqual(report.returncode, 1)
        self.assertIn("权限", report.stdout)

    def test_ci_collection_imports_structured_artifact_and_marks_expired_artifacts(self):
        original = self.record("ci-run")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for path in original.parent.iterdir():
                archive.write(path, "runs/ci-run/" + path.name)
        shutil.rmtree(self.root / "runs")
        fake_bin = Path(self.tmp.name) / "bin"
        fake_bin.mkdir()
        script = """import base64, json, sys
endpoint = sys.argv[-1]
if '/pulls?' in endpoint:
    print(json.dumps([{'number': 1, 'merged_at': 'synthetic'}]))
elif '/actions/artifacts?' in endpoint:
    print(json.dumps({'total_count': 2, 'artifacts': [
        {'id': 1, 'name': 'verify-python3.12', 'size_in_bytes': 100, 'created_at': '2026-01-01', 'workflow_run': {'id': 1}},
        {'id': 2, 'name': 'verify-python3.9', 'expired': True, 'size_in_bytes': 100, 'created_at': '2026-01-01'}]}))
elif endpoint.endswith('/1/zip'):
    sys.stdout.buffer.write(base64.b64decode(BYTES))
else:
    sys.exit(1)
""".replace("BYTES", repr(base64.b64encode(buffer.getvalue()).decode()))
        self._write_fake_gh(fake_bin, script)
        env = dict(os.environ, PATH=str(fake_bin) + os.pathsep + os.environ["PATH"])
        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "collect_verify_history.py"),
                "--repo",
                "synthetic/repo",
                "--out-dir",
                str(self.root),
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(self.cli("--events", str(self.root / "ci-events.json")).stdout)
        self.assertEqual(report["metrics"]["runs"], 1)
        self.assertIn("过期", json.dumps(report["gaps"], ensure_ascii=False))

    def test_concurrent_rebuilds_consume_one_merge_event_batch(self):
        self.record("concurrent")
        events = Path(self.tmp.name) / "events.json"
        events.write_text(json.dumps({"schema": "ae-verify-events/1", "merged_prs": list(range(10)), "gaps": []}))
        command = [
            sys.executable,
            str(ROOT / "verify.py"),
            "report",
            "--efficiency",
            "--rebuild",
            "--out-dir",
            str(self.root),
            "--events",
            str(events),
            "--now",
            stamp(3600),
            "--json",
        ]
        env = dict(os.environ, AE_LOCK_DIR=str(Path(self.tmp.name) / "locks"))
        env.pop("AE_HELD_LOCKS", None)
        first = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        second = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        outputs = [first.communicate(timeout=20), second.communicate(timeout=20)]
        self.assertEqual(first.returncode, 0, outputs[0][1])
        self.assertEqual(second.returncode, 0, outputs[1][1])
        self.assertEqual(sum(json.loads(output[0])["review"]["generated"] for output in outputs), 1)

    def test_ci_state_restore_keeps_state_created_during_download(self):
        self.record("concurrent-local")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(
                "efficiency/state.json",
                json.dumps(
                    {
                        "schema": "ae-verify-efficiency/1",
                        "sample_ids": ["old-remote"],
                        "reviewed_prs": [],
                        "candidate_versions": {},
                        "reviewed_at": stamp(),
                    }
                ),
            )
        expected = Path(self.tmp.name) / "concurrent-state.json"
        fake_bin = Path(self.tmp.name) / "bin"
        fake_bin.mkdir()
        command = [
            sys.executable,
            str(ROOT / "verify.py"),
            "report",
            "--efficiency",
            "--rebuild",
            "--out-dir",
            str(self.root),
            "--now",
            stamp(3600),
            "--json",
        ]
        script = (
            """import base64, json, pathlib, subprocess, sys
endpoint = sys.argv[-1]
if '/pulls?' in endpoint:
    print('[]')
elif '/actions/artifacts?' in endpoint:
    print(json.dumps({'artifacts': [{'id': 42, 'name': 'verify-efficiency-history',
        'size_in_bytes': 100, 'created_at': '2026-01-01', 'workflow_run': {'id': 7}}]}))
elif endpoint == 'repos/synthetic/repo':
    result = subprocess.run(COMMAND, capture_output=True, text=True, check=True)
    pathlib.Path(EXPECTED).write_text(pathlib.Path(STATE).read_text())
    print(json.dumps({'id': 1, 'default_branch': 'main'}))
elif endpoint.endswith('/workflows/verify-efficiency.yml'):
    print(json.dumps({'id': 9}))
elif endpoint.endswith('/runs/7'):
    print(json.dumps({'workflow_id': 9, 'head_branch': 'main',
        'head_repository': {'id': 1}, 'event': 'workflow_run'}))
elif endpoint.endswith('/42/zip'):
    sys.stdout.buffer.write(base64.b64decode(BYTES))
else:
    sys.exit(1)
""".replace("COMMAND", repr(command))
            .replace("EXPECTED", repr(str(expected)))
            .replace("STATE", repr(str(self.root / "efficiency" / "state.json")))
            .replace("BYTES", repr(base64.b64encode(buffer.getvalue()).decode()))
        )
        self._write_fake_gh(fake_bin, script)
        env = dict(
            os.environ,
            PATH=str(fake_bin) + os.pathsep + os.environ["PATH"],
            AE_LOCK_DIR=str(Path(self.tmp.name) / "locks"),
        )
        env.pop("AE_HELD_LOCKS", None)
        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "collect_verify_history.py"),
                "--repo",
                "synthetic/repo",
                "--out-dir",
                str(self.root),
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(
            json.loads((self.root / "efficiency" / "state.json").read_text()), json.loads(expected.read_text())
        )

    def test_seven_day_review_without_merge_events_and_no_sample_stays_quiet(self):
        self.record("initial")
        self.cli("--rebuild")
        no_sample = json.loads(self.cli("--rebuild", now=8 * 86400).stdout)
        self.assertFalse(no_sample["review"]["generated"])
        self.record("new-sample", start=8 * 86400)
        new_sample = json.loads(self.cli("--rebuild", now=8 * 86400 + 3600).stdout)
        self.assertTrue(new_sample["review"]["generated"])
        self.assertIn("满7天", new_sample["review"]["reason"])

    def test_partial_browser_version_metadata_is_not_a_comparable_environment(self):
        path = self.record("partial-browser")
        record = json.loads(path.read_text())
        record["groups"][0].update(name="browser", browser_environment={"version": "synthetic"})
        record["evidence"]["logs"][0].update(group="browser", path="browser.log")
        (path.parent / "unit-related.log").rename(path.parent / "browser.log")
        path.write_text(json.dumps(record))
        report = json.loads(self.cli().stdout)
        self.assertFalse(report["comparison_groups"][0]["comparable"])

    def test_unconfirmed_omission_is_a_candidate_without_setting_a_guard(self):
        self.record("candidate", outcome="failed", omissions=[{"group": "unit", "target": "test_missing.T.test_case"}])
        report = json.loads(self.cli("--rebuild").stdout)
        self.assertIn("selection-omission-candidate", [item["kind"] for item in report["candidates"]])
        self.assertFalse((self.root / "efficiency" / "selection-guard.json").exists())

    def test_bounded_history_reports_omitted_samples_and_keeps_raw_evidence(self):
        for index in range(201):
            self.record("history-%03d" % index, start=index)
        report = json.loads(self.cli().stdout)
        self.assertEqual(report["metrics"]["runs"], 200)
        self.assertEqual(report["retention"]["omitted_runs"], 1)
        self.assertEqual(len(list((self.root / "runs").iterdir())), 201)

    def test_valid_json_with_broken_nested_shapes_is_a_gap_not_a_traceback(self):
        path = self.record("broken-shape")
        record = json.loads(path.read_text())
        record["groups"][0]["cases"] = ["not-a-case-object"]
        path.write_text(json.dumps(record))
        result = self.cli()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["status"], "gaps")
        self.assertNotIn("Traceback", result.stderr)

    def test_persisted_reports_redact_paths_and_keep_locatable_source_aliases(self):
        self.record("local-record")
        imported_record = self.record("imported-record", start=30)
        imported = Path(self.tmp.name) / "private-source"
        (imported / "runs").mkdir(parents=True)
        shutil.move(str(imported_record.parent), str(imported / "runs" / imported_record.parent.name))
        prior_review = self.root / "efficiency" / "reviews" / "prior.json"
        prior_review.parent.mkdir(parents=True)
        prior_review.write_text(json.dumps({"schema": "ae-verify-efficiency/1", "source": str(imported)}))
        events = Path(self.tmp.name) / "private-events.json"
        events.write_text(
            json.dumps(
                {
                    "schema": "ae-verify-events/1",
                    "merged_prs": list(range(10)),
                    "gaps": [
                        {"source": str(imported / "missing"), "reason": "cannot read " + str(imported / "missing")}
                    ],
                    "selection_findings": [
                        {
                            "status": "confirmed",
                            "strategy_version": STRATEGY_VERSION,
                            "reason": "synthetic finding in /private/synthetic-home/secret/file.json",
                            "evidence": [str(imported / "runs" / "imported-record" / "record.json")],
                        }
                    ],
                }
            )
        )
        result = self.cli("--rebuild", "--source", str(imported), "--events", str(events))
        report = json.loads(result.stdout)
        locations = [item["record_path"] for item in report["history"]]
        self.assertIn("local/runs/local-record/record.json", locations)
        self.assertTrue(
            any(item.startswith("source-") and item.endswith("/runs/imported-record/record.json") for item in locations)
        )
        for path in (self.root / "efficiency").rglob("*"):
            if path.is_file():
                content = path.read_text()
                self.assertNotIn(str(Path(self.tmp.name)), content, str(path))
                self.assertNotIn("/private/synthetic-home", content, str(path))

    def test_old_findings_cannot_downgrade_the_current_guard_in_any_order(self):
        self.record("guard-input")
        events = Path(self.tmp.name) / "guard-events.json"
        current = {
            "status": "confirmed",
            "strategy_version": STRATEGY_VERSION,
            "reason": "current guard",
            "evidence": ["runs/guard-input/record.json"],
        }
        old = dict(current, strategy_version=STRATEGY_VERSION - 1, reason="old guard")
        for findings in ([current, old], [old, current], [old]):
            with self.subTest(findings=[item["strategy_version"] for item in findings]):
                events.write_text(
                    json.dumps(
                        {"schema": "ae-verify-events/1", "merged_prs": [], "gaps": [], "selection_findings": findings}
                    )
                )
                self.cli("--rebuild", "--events", str(events))
                selection = self.plan()
                self.assertTrue(selection["policy_guard"]["active"])
                self.assertEqual(selection["suggested"]["groups"], ["all"])
                guard = json.loads((self.root / "efficiency" / "selection-guard.json").read_text())
                self.assertEqual(guard["strategy_version"], STRATEGY_VERSION)
        for findings in ([dict(current, strategy_version=STRATEGY_VERSION + 1), old], [current]):
            events.write_text(
                json.dumps(
                    {"schema": "ae-verify-events/1", "merged_prs": [], "gaps": [], "selection_findings": findings}
                )
            )
            self.cli("--rebuild", "--events", str(events))
            self.assertTrue(self.plan()["policy_guard"]["active"])
            self.assertEqual(self.plan()["suggested"]["groups"], ["all"])
            self.assertEqual(
                json.loads((self.root / "efficiency" / "selection-guard.json").read_text())["strategy_version"],
                STRATEGY_VERSION + 1,
            )

    def test_missing_evidence_and_invalid_durations_preserve_claims_but_exclude_samples(self):
        changes = [
            ("evidence-object", None),
            ("logs", None),
            ("log-file", None),
            ("duration", None),
            ("duration", -1),
            ("duration", True),
            ("duration", "20"),
            ("duration", float("nan")),
            ("duration", float("inf")),
            ("duration", 10**1000),
        ]
        for index, (kind, value) in enumerate(changes):
            with self.subTest(kind=kind, value=repr(value)[:20]):
                path = self.record("invalid-%d" % index, start=index * 30)
                record = json.loads(path.read_text())
                if kind == "evidence-object":
                    del record["evidence"]
                elif kind == "logs":
                    record["evidence"]["logs"] = []
                elif kind == "log-file":
                    (path.parent / "unit-related.log").unlink()
                else:
                    record["groups"][0]["timing"]["child_seconds"] = value
                path.write_text(json.dumps(record))
        result = self.cli()
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["metrics"]["outcomes"]["passed"], len(changes))
        self.assertTrue(report["gaps"])
        self.assertTrue(
            all(
                bucket["sample_count"] == 0 and all(not sample["valid"] for sample in bucket["samples"])
                for bucket in report["comparison_groups"]
            )
        )

    def test_missing_execution_duration_is_not_a_valid_zero_second_pass(self):
        path = self.record("missing-duration")
        record = json.loads(path.read_text())
        del record["groups"][0]["timing"]["child_seconds"]
        path.write_text(json.dumps(record))
        result = self.cli()
        self.assertEqual(result.returncode, 1)
        report = json.loads(result.stdout)
        self.assertEqual(report["metrics"]["outcomes"]["passed"], 1)
        self.assertEqual(report["comparison_groups"][0]["sample_count"], 0)
        self.assertFalse(report["comparison_groups"][0]["samples"][0]["valid"])
        raw_report = subprocess.run(
            [
                sys.executable,
                str(ROOT / "verify.py"),
                "report",
                "--out-dir",
                str(self.root),
                "--run",
                "missing-duration",
                "--json",
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(raw_report.returncode, 1)
        self.assertFalse(json.loads(raw_report.stdout)["result"]["usable_as_evidence"])

    def test_bounded_merge_history_keeps_consumption_order_and_rejects_unknown_replays(self):
        events = Path(self.tmp.name) / "merge-history.json"
        batches = [list(range(800, 900)), list(range(900, 1000)), list(range(910, 1010))]
        for index, batch in enumerate(batches):
            self.record("merge-batch-%d" % index, start=index * 60)
            events.write_text(json.dumps({"schema": "ae-verify-events/1", "merged_prs": batch, "gaps": []}))
            report = json.loads(self.cli("--rebuild", "--events", str(events), now=3600 + index * 10).stdout)
            self.assertTrue(report["review"]["generated"])
        self.record("same-events-new-sample", start=200)
        replay = json.loads(self.cli("--rebuild", "--events", str(events), now=3640).stdout)
        self.assertFalse(replay["review"]["generated"])
        self.record("evicted-events-new-sample", start=250)
        events.write_text(json.dumps({"schema": "ae-verify-events/1", "merged_prs": batches[0], "gaps": []}))
        old_replay = json.loads(self.cli("--rebuild", "--events", str(events), now=3650).stdout)
        self.assertFalse(old_replay["review"]["generated"])
        self.assertTrue(old_replay["merge_events"]["unconfirmed"])
        self.assertTrue(old_replay["gaps"])
        self.record("fresh-low-numbered-merges", start=300)
        fresh = list(range(1, 11))
        events.write_text(
            json.dumps(
                {
                    "schema": "ae-verify-events/1",
                    "merged_prs": fresh,
                    "gaps": [],
                    "merged_pr_events": [
                        {"id": identity, "merged_at": stamp(3660).replace("+00:00", "Z")} for identity in fresh
                    ],
                }
            )
        )
        newly_merged = json.loads(self.cli("--rebuild", "--events", str(events), now=3670).stdout)
        self.assertTrue(newly_merged["review"]["generated"])
        self.assertEqual(newly_merged["merge_events"]["new"], [str(identity) for identity in fresh])
        self.record("known-merge-time-replay", start=330)
        self.assertFalse(
            json.loads(self.cli("--rebuild", "--events", str(events), now=3680).stdout)["review"]["generated"]
        )

    def test_lost_review_state_does_not_describe_old_events_as_new(self):
        self.record("before-state-loss")
        events = Path(self.tmp.name) / "old-events.json"
        identities = list(range(10))
        events.write_text(json.dumps({"schema": "ae-verify-events/1", "merged_prs": identities, "gaps": []}))
        self.cli("--rebuild", "--events", str(events))
        (self.root / "efficiency" / "state.json").write_text("{broken")
        self.record("after-state-loss", start=30)
        report = json.loads(self.cli("--rebuild", "--events", str(events), now=3610).stdout)
        self.assertFalse(report["review"]["generated"])
        self.assertEqual(report["merge_events"]["new"], [])
        self.assertEqual(report["merge_events"]["unconfirmed"], [str(identity) for identity in identities])

    def test_deleted_review_state_with_existing_projections_does_not_reconsume_events(self):
        self.record("before-state-deletion")
        events = Path(self.tmp.name) / "replayed-events.json"
        identities = list(range(10))
        events.write_text(json.dumps({"schema": "ae-verify-events/1", "merged_prs": identities, "gaps": []}))
        first = self.cli("--rebuild", "--events", str(events))
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertTrue(json.loads(first.stdout)["review"]["generated"])
        directory = self.root / "efficiency"
        (directory / "state.json").unlink()
        self.record("after-state-deletion", start=30)
        for now in (3610, 3620):
            replay = self.cli("--rebuild", "--events", str(events), now=now)
            self.assertEqual(replay.returncode, 1, replay.stderr)
            report = json.loads(replay.stdout)
            self.assertTrue(report["gaps"])
            self.assertFalse(report["review"]["generated"])
            self.assertEqual(report["merge_events"]["new"], [])
            self.assertEqual(report["merge_events"]["unconfirmed"], [str(identity) for identity in identities])
            self.assertTrue(json.loads((directory / "state.json").read_text())["incomplete_history"])
            self.assertEqual(len(list((directory / "reviews").glob("*.json"))), 1)

    def test_redact_paths_normalizes_backslashes_in_relative_suffixes(self):
        import verify_report

        extra = Path(self.tmp.name) / "extra-source"
        redacted = verify_report.redact_paths(
            {
                "record_path": f"{self.root}\\runs\\local-record\\record.json",
                "reason": f"cannot read {extra}\\runs\\imported-record\\record.json",
            },
            [self.root, extra],
        )
        self.assertEqual(redacted["record_path"], "local/runs/local-record/record.json")
        self.assertTrue(redacted["reason"].startswith("cannot read source-"))
        self.assertTrue(redacted["reason"].endswith("/runs/imported-record/record.json"))

    def test_collect_verify_history_resolves_gh_executable_for_cmd_shims(self):
        tools_dir = str(ROOT / "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import collect_verify_history

        completed = subprocess.CompletedProcess(["gh"], 0, stdout=b"{}", stderr=b"")
        with (
            unittest.mock.patch.object(collect_verify_history.shutil, "which", return_value="C:\\bin\\gh.cmd"),
            unittest.mock.patch.object(collect_verify_history.subprocess, "run", return_value=completed) as run_mock,
        ):
            self.assertEqual(collect_verify_history.gh_api("repos/synthetic/repo"), {})
        self.assertEqual(run_mock.call_args.args[0], ["C:\\bin\\gh.cmd", "api", "repos/synthetic/repo"])
        self.assertNotIn("shell", run_mock.call_args.kwargs)


class StrategyFingerprintTests(unittest.TestCase):
    """STRATEGY_VERSION 与 SELECTION_RULES 指纹记录自洽检查（issue #285）。"""

    def assert_sync_guidance(self, problems, expected_fingerprint=None):
        self.assertTrue(problems, "预期自洽检查失败，实际返回空问题列表")
        text = "\n".join(problems)
        for keyword in ("STRATEGY_VERSION", "递增", "追加", "STRATEGY_RULE_FINGERPRINTS"):
            self.assertIn(keyword, text)
        if expected_fingerprint is not None:
            self.assertIn(expected_fingerprint, text)

    def test_builtin_strategy_passes_self_check(self):
        self.assertEqual(verify_selection.check_strategy_version_record(), [])
        self.assertEqual(
            verify_selection.check_strategy_version_record(
                rules=verify_selection.SELECTION_RULES,
                version=verify_selection.STRATEGY_VERSION,
                record=verify_selection.STRATEGY_RULE_FINGERPRINTS,
            ),
            [],
        )
        self.assertTrue(verify_selection.STRATEGY_RULE_FINGERPRINTS)
        last_version, last_fingerprint = verify_selection.STRATEGY_RULE_FINGERPRINTS[-1]
        self.assertEqual(last_version, verify_selection.STRATEGY_VERSION)
        self.assertEqual(
            last_fingerprint, verify_selection.selection_rules_fingerprint(verify_selection.SELECTION_RULES)
        )

    def test_rule_change_without_version_or_record_update_fails(self):
        first = verify_selection.SELECTION_RULES[0]
        mutated_first = dataclasses.replace(
            first, selectors=tuple(first.selectors) + ("tests/test_synthetic_285_added_selector.py",)
        )
        mutated_rules = (mutated_first,) + tuple(verify_selection.SELECTION_RULES[1:])
        mutated_fingerprint = verify_selection.selection_rules_fingerprint(mutated_rules)
        self.assertNotEqual(
            mutated_fingerprint, verify_selection.selection_rules_fingerprint(verify_selection.SELECTION_RULES)
        )

        problems = verify_selection.check_strategy_version_record(rules=mutated_rules)
        self.assert_sync_guidance(problems, mutated_fingerprint)
        self.assertIn("规则指纹", "\n".join(problems))
        self.assertIn("不一致", "\n".join(problems))

        with unittest.mock.patch.object(verify_selection, "SELECTION_RULES", mutated_rules):
            patched_problems = verify_selection.check_strategy_version_record()
            self.assert_sync_guidance(patched_problems, mutated_fingerprint)

        # 还原复查：patch 退出后内置规则仍与记录自洽
        self.assertEqual(verify_selection.check_strategy_version_record(), [])

    def test_version_bump_without_appending_record_fails(self):
        current_fingerprint = verify_selection.selection_rules_fingerprint(verify_selection.SELECTION_RULES)
        bumped_version = verify_selection.STRATEGY_VERSION + 1

        explicit_problems = verify_selection.check_strategy_version_record(version=bumped_version)
        self.assert_sync_guidance(explicit_problems, current_fingerprint)
        self.assertIn("不一致", "\n".join(explicit_problems))

        with unittest.mock.patch.object(verify_selection, "STRATEGY_VERSION", bumped_version):
            patched_problems = verify_selection.check_strategy_version_record()
            self.assert_sync_guidance(patched_problems, current_fingerprint)

        stale_record = tuple(verify_selection.STRATEGY_RULE_FINGERPRINTS[:-1]) + (
            (verify_selection.STRATEGY_VERSION - 1, current_fingerprint),
        )
        stale_problems = verify_selection.check_strategy_version_record(record=stale_record)
        self.assert_sync_guidance(stale_problems, current_fingerprint)
        self.assertIn("小于", "\n".join(stale_problems))

        self.assertEqual(verify_selection.check_strategy_version_record(), [])

    def test_non_monotonic_or_malformed_record_fails(self):
        version = verify_selection.STRATEGY_VERSION
        fingerprint = verify_selection.selection_rules_fingerprint(verify_selection.SELECTION_RULES)
        cases = [
            ("重复版本", ((version, fingerprint), (version, fingerprint)), "严格递增"),
            ("版本倒退", ((version + 1, fingerprint), (version, fingerprint)), "严格递增"),
            ("记录版本非整数", (("26", fingerprint),), "整数"),
            ("布尔版本不算整数", ((True, fingerprint),), "整数"),
            ("空指纹", ((version, ""),), "hex"),
            ("非 hex 指纹", ((version, "xyz-not-hex"),), "hex"),
            ("历史指纹截断", ((version - 1, "a" * 63), (version, fingerprint)), "64"),
            ("历史指纹超长", ((version - 1, "a" * 65), (version, fingerprint)), "64"),
            ("历史指纹大写", ((version - 1, "A" * 64), (version, fingerprint)), "小写"),
            ("空记录", (), "非空"),
            ("条目不是二元组", ((version,),), "二元组"),
        ]
        for label, record, keyword in cases:
            with self.subTest(case=label):
                problems = verify_selection.check_strategy_version_record(version=version, record=record)
                self.assert_sync_guidance(problems, fingerprint)
                self.assertIn(keyword, "\n".join(problems))
                self.assertIn("STRATEGY_RULE_FINGERPRINTS", "\n".join(problems))

    def test_wrong_last_fingerprint_fails_with_current_fingerprint_hint(self):
        fingerprint = verify_selection.selection_rules_fingerprint(verify_selection.SELECTION_RULES)
        wrong_fingerprint = "0" * 64
        self.assertNotEqual(wrong_fingerprint, fingerprint)
        record = tuple(verify_selection.STRATEGY_RULE_FINGERPRINTS[:-1]) + (
            (verify_selection.STRATEGY_VERSION, wrong_fingerprint),
        )
        problems = verify_selection.check_strategy_version_record(record=record)
        self.assert_sync_guidance(problems, fingerprint)
        self.assertIn("不一致", "\n".join(problems))

    def test_valid_history_entries_may_have_different_old_fingerprints(self):
        version = verify_selection.STRATEGY_VERSION
        fingerprint = verify_selection.selection_rules_fingerprint(verify_selection.SELECTION_RULES)
        record = ((version - 1, "b" * 64), (version, fingerprint))
        self.assertEqual(verify_selection.check_strategy_version_record(record=record), [])

    def test_check_runs_without_git_directory_or_subprocess(self):
        source = ROOT / "verify_selection.py"
        module_name = "ae_verify_selection_no_git_synthetic"
        previous_module = sys.modules.get(module_name)
        old_dont_write = sys.dont_write_bytecode
        old_cwd = os.getcwd()
        try:
            with tempfile.TemporaryDirectory(prefix="ae-strategy-fp-no-git-") as tmp:
                tmp_path = Path(tmp)
                shutil.copyfile(str(source), str(tmp_path / "verify_selection.py"))
                self.assertFalse((tmp_path / ".git").exists())
                sys.dont_write_bytecode = True
                sys.modules.pop(module_name, None)
                with (
                    unittest.mock.patch("subprocess.run", side_effect=AssertionError("不允许调用子进程")),
                    unittest.mock.patch("subprocess.Popen", side_effect=AssertionError("不允许调用子进程")),
                ):
                    os.chdir(str(tmp_path))
                    spec = importlib.util.spec_from_file_location(module_name, tmp_path / "verify_selection.py")
                    self.assertIsNotNone(spec)
                    module = importlib.util.module_from_spec(spec)
                    sys.modules[module_name] = module
                    spec.loader.exec_module(module)
                    self.assertEqual(module.check_strategy_version_record(), [])
                    self.assertEqual(
                        module.selection_rules_fingerprint(module.SELECTION_RULES),
                        module.STRATEGY_RULE_FINGERPRINTS[-1][1],
                    )
                    os.chdir(old_cwd)
                self.assertEqual([item.name for item in tmp_path.iterdir()], ["verify_selection.py"])
        finally:
            os.chdir(old_cwd)
            sys.dont_write_bytecode = old_dont_write
            if previous_module is None:
                sys.modules.pop(module_name, None)
            else:
                sys.modules[module_name] = previous_module

    def test_ae_selection_map_override_does_not_affect_builtin_check(self):
        payload = {
            "version": verify_selection.STRATEGY_VERSION + 100,
            "doc_allowlist": [{"prefix": "README.md", "category": "合成覆盖允许项"}],
            "rules": [
                {
                    "id": "synthetic-override-only",
                    "prefixes": ["synthetic-override/"],
                    "selectors": ["tests/test_verify_efficiency.py"],
                    "scenarios": [],
                    "serve_check": False,
                    "fallback": None,
                    "why": "环境变量临时覆盖映射，不应改变内置规则指纹",
                }
            ],
        }
        previous_override = os.environ.get(verify_selection.OVERRIDE_ENV)
        with tempfile.TemporaryDirectory(prefix="ae-strategy-fp-override-") as tmp:
            map_path = Path(tmp) / "selection-map.json"
            map_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            with unittest.mock.patch.dict(os.environ, {verify_selection.OVERRIDE_ENV: str(map_path)}):
                loaded = verify_selection.load_strategy(Path(tmp), env=os.environ)
                self.assertTrue(loaded["override_used"])
                self.assertEqual(loaded["source"], "override")
                self.assertEqual(loaded["version"], payload["version"])
                self.assertNotEqual(loaded["rules"], verify_selection.SELECTION_RULES)

                with (
                    unittest.mock.patch.object(
                        verify_selection, "load_strategy", side_effect=AssertionError("自洽检查不得调用 load_strategy")
                    ),
                    unittest.mock.patch.object(
                        verify_selection, "_parse_override", side_effect=AssertionError("自洽检查不得解析覆盖映射")
                    ),
                ):
                    self.assertEqual(verify_selection.check_strategy_version_record(), [])
                    self.assertEqual(
                        verify_selection.check_strategy_version_record(rules=verify_selection.SELECTION_RULES),
                        [],
                    )
            self.assertEqual(os.environ.get(verify_selection.OVERRIDE_ENV), previous_override)
        self.assertEqual(verify_selection.check_strategy_version_record(), [])

    def test_fingerprint_is_stable_and_covers_all_rule_fields(self):
        rules = verify_selection.SELECTION_RULES
        base = verify_selection.selection_rules_fingerprint(rules)
        self.assertEqual(len(base), 64)
        int(base, 16)
        for _ in range(3):
            self.assertEqual(verify_selection.selection_rules_fingerprint(rules), base)
            self.assertEqual(verify_selection.selection_rules_fingerprint(tuple(rules)), base)
        self.assertEqual(verify_selection.STRATEGY_RULE_FINGERPRINTS[-1][1], base)

        with unittest.mock.patch.object(verify_selection, "STRATEGY_VERSION", verify_selection.STRATEGY_VERSION + 999):
            self.assertEqual(verify_selection.selection_rules_fingerprint(rules), base)

        field_changes = {
            "rid": lambda rule: rule.rid + "-synthetic-fp",
            "prefixes": lambda rule: tuple(rule.prefixes) + ("synthetic-fp-prefix/",),
            "why": lambda rule: rule.why + "（合成指纹变更）",
            "selectors": lambda rule: tuple(rule.selectors) + ("tests/test_synthetic_fp_change.py",),
            "scenarios": lambda rule: tuple(rule.scenarios) + ("synthetic-fp-scenario",),
            "serve_check": lambda rule: not rule.serve_check,
            "fallback": lambda rule: None if rule.fallback is not None else "unknown_path",
        }
        for index, rule in enumerate(rules):
            for field, mutate in field_changes.items():
                with self.subTest(rid=rule.rid, field=field):
                    new_value = mutate(rule)
                    self.assertNotEqual(new_value, getattr(rule, field))
                    changed = rules[:index] + (dataclasses.replace(rule, **{field: new_value}),) + rules[index + 1 :]
                    self.assertNotEqual(verify_selection.selection_rules_fingerprint(changed), base)


if __name__ == "__main__":
    unittest.main()
