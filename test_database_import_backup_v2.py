"""Frakoblet ende-til-ende-test med hele kandidatfilen, backup og R2-minnemodell."""

import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from test_database_import_v2 import FIXTURE_PATH, scopes_for, synthetic_fixture
from test_r2_storage_v2 import MemoryClient
from tilbudsjeger_database_backup_v2 import create_backup, restore_backup, verify_backup
from tilbudsjeger_database_import_v2 import import_fixture
from tilbudsjeger_database_v1 import connect
from tilbudsjeger_r2_storage_v2 import R2Store

TABLES = ("stores", "products", "source_records", "product_aliases", "observations",
          "observation_sources", "campaigns", "campaign_products", "identity_review")


def all_rows(db):
    return {table: sorted(db.execute(f'SELECT * FROM "{table}"').fetchall(), key=repr)
            for table in TABLES}


class DatabaseImportBackupV2Test(unittest.TestCase):
    def test_complete_fixture_backup_restore_and_reimport_preserve_every_row(self):
        fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            source = directory / "candidate.sqlite3"
            with closing(connect(source)) as db:
                report = import_fixture(db, fixture, scopes_for(fixture))
                expected = all_rows(db)
            bundle = directory / "backup"
            manifest = create_backup(source, bundle)
            self.assertEqual(verify_backup(bundle), manifest)
            self.assertEqual(manifest["row_counts"], {name: len(rows) for name, rows in expected.items()})
            restored = directory / "restored.sqlite3"
            restore_backup(bundle, restored)
            with closing(connect(restored)) as db:
                self.assertEqual(all_rows(db), expected)
                self.assertEqual(import_fixture(db, fixture, scopes_for(fixture)), report)
                self.assertEqual(all_rows(db), expected)
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_fixture_followup_import_and_r2_roundtrip_preserve_old_revision(self):
        fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        followup = synthetic_fixture(catalog="next-roundtrip", price="21,90",
                                     valid_from="2026-12-07", valid_to="2026-12-12")
        memory = MemoryClient()
        store = R2Store(memory, "synthetic-private-bucket", prefix="fixture-integration/new-history")
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            initial_path = directory / "initial.sqlite3"
            with closing(connect(initial_path)) as db:
                initial_report = import_fixture(db, fixture, scopes_for(fixture))
                expected_initial = all_rows(db)
            initial_bundle = directory / "initial-backup"
            create_backup(initial_path, initial_bundle)
            first = store.initialize(initial_bundle)

            working_path = directory / "working.sqlite3"
            self.assertEqual(store.restore_latest(working_path), first)
            with closing(connect(working_path)) as db:
                followup_report = import_fixture(db, followup, scopes_for(followup))
                self.assertEqual(followup_report["observations"], 74)
                self.assertEqual(followup_report["products"], 73)
                self.assertEqual(followup_report["source_records"], 534)
                expected_followup = all_rows(db)
            next_bundle = directory / "next-backup"
            create_backup(working_path, next_bundle)
            second = store.publish(next_bundle, first)
            self.assertEqual(second.previous_revision, first.revision)
            self.assertEqual(second.schema_sha256, first.schema_sha256)

            restored_path = directory / "latest.sqlite3"
            self.assertEqual(store.restore_latest(restored_path), second)
            with closing(connect(restored_path)) as db:
                self.assertEqual(all_rows(db), expected_followup)
                self.assertEqual(import_fixture(db, followup, scopes_for(followup)), followup_report)
                self.assertEqual(all_rows(db), expected_followup)

            old_bundle = directory / "old-revision"
            store.download(first, old_bundle)
            old_path = directory / "old.sqlite3"
            restore_backup(old_bundle, old_path)
            with closing(connect(old_path)) as db:
                self.assertEqual(all_rows(db), expected_initial)
                self.assertEqual(import_fixture(db, fixture, scopes_for(fixture)), initial_report)
            self.assertEqual(len(memory.objects), 5)


if __name__ == "__main__":
    unittest.main()
