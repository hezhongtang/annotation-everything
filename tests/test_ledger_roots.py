"""通过公开操作验证台账根隔离，所有写入均使用合成目录。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "skill" / "annotation-everything" / "scripts"
sys.path.insert(0, str(SCRIPTS))
_IMPORT_HOME = tempfile.TemporaryDirectory(prefix="ae-ledger-import-")
os.environ["AE_HOME"] = _IMPORT_HOME.name
import ledger  # noqa: E402


class LedgerRootTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ae-ledger-root-")
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name).resolve()
        self.default_root = self.directory / "default-ledger"
        self.alternate_root = self.directory / "alternate-ledger"
        self.default_review = self.directory / "default-review"
        self.alternate_review = self.directory / "alternate-review"
        self.default_id = "abcd000000000001"
        self.alternate_id = "abcd000000000002"
        environment = patch.dict(os.environ, {"AE_HOME": str(self.default_root)})
        environment.start()
        self.addCleanup(environment.stop)

    def ledger_files(self, root):
        return {path.name: path.read_bytes() for path in root.iterdir()}

    def test_registration_and_lookup_use_only_the_selected_root(self):
        ledger.register(self.default_id, self.default_review)
        before = self.ledger_files(self.default_root)

        registered = ledger.register(self.alternate_id, self.alternate_review, root=str(self.alternate_root))

        self.assertEqual(registered, {"dir": str(self.alternate_review), "port": None})
        self.assertEqual(
            ledger.load(root=self.alternate_root), {"version": 1, "reviews": {self.alternate_id: registered}}
        )
        self.assertEqual(ledger.entries(root=self.alternate_root), {self.alternate_id: registered})
        self.assertEqual(ledger.get(self.alternate_id, root=self.alternate_root), registered)
        self.assertEqual(ledger.match("abcd", root=self.alternate_root), self.alternate_id)
        self.assertEqual(ledger.resolve_dir("abcd", root=self.alternate_root), self.alternate_review)
        self.assertEqual(ledger.resolve_dir("abcd"), self.default_review)
        self.assertEqual(self.ledger_files(self.default_root), before)

    def test_port_assignment_claim_and_forget_use_only_the_selected_root(self):
        ledger.claim_port(self.default_id, self.default_review, 8765)
        before = self.ledger_files(self.default_root)
        self.alternate_review.mkdir()
        (self.alternate_review / "review.json").write_text("{}", encoding="utf-8")

        self.assertIsNone(ledger.try_register(self.alternate_id, self.alternate_review, root=self.alternate_root))
        self.assertEqual(ledger.assign_port(self.alternate_id, self.alternate_review, root=self.alternate_root), 8765)
        self.assertEqual(ledger.owners(root=self.alternate_root), {8765: self.alternate_id})
        ledger.claim_port(self.alternate_id, self.alternate_review, 9200, root=self.alternate_root)
        forgotten = ledger.forget("abcd", root=self.alternate_root)

        self.assertEqual(forgotten, (self.alternate_id, {"dir": str(self.alternate_review), "port": 9200}))
        self.assertEqual(ledger.owners(root=self.alternate_root), {})
        self.assertEqual(self.ledger_files(self.default_root), before)

    def test_overview_reservations_use_only_the_selected_root(self):
        self.assertEqual(ledger.assign_overview_port(), 8765)
        before = self.ledger_files(self.default_root)

        self.assertEqual(ledger.assign_overview_port(prefer=8766, root=self.alternate_root), 8766)
        self.assertEqual(ledger.overview_reserved_port(root=self.alternate_root), 8766)
        self.assertTrue(ledger.overview_port_file(root=self.alternate_root).is_file())
        self.assertEqual(ledger.overview_host_id(root=self.default_root), ledger.overview_host_id())
        self.assertNotEqual(ledger.overview_host_id(root=self.alternate_root), ledger.overview_host_id())
        assigned = ledger.assign_port(self.alternate_id, self.alternate_review, prefer=8766, root=self.alternate_root)
        self.assertEqual(assigned, 8765)
        with self.assertRaises(ledger.LedgerError):
            ledger.claim_port(self.alternate_id, self.alternate_review, 8766, root=self.alternate_root)

        self.assertEqual(self.ledger_files(self.default_root), before)

    def test_stale_preview_and_cleanup_use_the_selected_root_and_scope(self):
        scope = self.directory / "stale-scope"
        missing = scope / "alternate-missing"
        outside_id = "abcd000000000003"
        ledger.claim_port(self.default_id, scope / "default-missing", 9101)
        ledger.claim_port(self.alternate_id, missing, 9101, root=self.alternate_root)
        ledger.claim_port(outside_id, self.alternate_review, 9102, root=self.alternate_root)
        before_default = self.ledger_files(self.default_root)
        before_alternate = self.ledger_files(self.alternate_root)
        expected = [{"reviewId": self.alternate_id, "state": "missing", "dir": str(missing), "port": 9101}]

        preview = ledger.prune_stale(all_stale=True, under=scope, dry_run=True, root=self.alternate_root)
        self.assertEqual(preview["candidates"], expected)
        self.assertEqual(self.ledger_files(self.alternate_root), before_alternate)
        result = ledger.prune_stale(all_stale=True, under=scope, root=self.alternate_root)

        self.assertEqual(result["removed"], expected)
        self.assertEqual(ledger.owners(root=self.alternate_root), {9102: outside_id})
        self.assertEqual(self.ledger_files(self.default_root), before_default)
