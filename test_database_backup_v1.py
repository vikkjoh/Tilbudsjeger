"""Frakoblede regresjonstester for V1-sikkerhetskopiering og gjenoppretting."""

import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import tilbudsjeger_database_backup_v1 as backup
from tilbudsjeger_database_import_v1 import import_fixture
from tilbudsjeger_database_v1 import open_database


class DatabaseBackupV1Test(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / "source.sqlite3"
        self.bundle = self.root / "backup-1"
        self.restored = self.root / "restored.sqlite3"
        with closing(open_database(self.source)) as db, db:
            db.execute("INSERT INTO products (display_name) VALUES ('Utgangspunkt')")

    def test_actual_fixture_complete_restore_and_reimport(self):
        fixture = json.loads(Path(__file__).with_name("candidate_fixture_20261202.json").read_text())
        scopes = {catalog["catalog"]: "fixture-only:coverage-unverified"
                  for catalog in fixture["catalogs"]}
        with closing(open_database(self.source)) as db:
            report = import_fixture(db, fixture, scopes)
            original = {table: db.execute(f"SELECT * FROM {table}").fetchall()
                        for table in backup.TABLES}
        source_hash = backup._digest(self.source)
        manifest = backup.create_backup(self.source, self.bundle)
        self.assertEqual(backup.verify_backup(self.bundle), manifest)
        self.assertEqual(backup.restore_backup(self.bundle, self.restored), manifest)
        with closing(open_database(self.restored)) as db:
            restored = {table: db.execute(f"SELECT * FROM {table}").fetchall()
                        for table in backup.TABLES}
            self.assertEqual(restored, original)
            self.assertEqual(import_fixture(db, fixture, scopes), report)
        self.assertEqual(manifest["row_counts"]["observations"], 73)
        self.assertEqual(manifest["row_counts"]["source_records"], 530)
        self.assertEqual(backup._digest(self.source), source_hash)

    def test_wal_backup_includes_commits_and_excludes_pending_transaction(self):
        with closing(open_database(self.source)) as writer:
            self.assertEqual(writer.execute("PRAGMA journal_mode = WAL").fetchone(), ("wal",))
            writer.execute("PRAGMA wal_autocheckpoint = 0")
            writer.execute("INSERT INTO products (display_name) VALUES ('Bekreftet WAL-rad')")
            writer.commit()
            writer.execute("INSERT INTO products (display_name) VALUES ('Ubekreftet rad')")
            manifest = backup.create_backup(self.source, self.bundle)
            self.assertTrue(writer.in_transaction)
            self.assertEqual(manifest["row_counts"]["products"], 2)
            backup.restore_backup(self.bundle, self.restored)
            with closing(open_database(self.restored)) as db:
                self.assertEqual(db.execute("SELECT display_name FROM products ORDER BY id").fetchall(),
                                 [("Utgangspunkt",), ("Bekreftet WAL-rad",)])
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone(), ("delete",))

    def test_corruption_rejected_before_restore_publishes(self):
        backup.create_backup(self.source, self.bundle)
        snapshot = self.bundle / backup.DATABASE_NAME
        with snapshot.open("r+b") as handle:
            handle.seek(100)
            original = handle.read(1)
            handle.seek(100)
            handle.write(bytes([original[0] ^ 1]))
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            backup.restore_backup(self.bundle, self.restored)
        self.assertFalse(self.restored.exists())

    def test_invalid_manifests_rejected(self):
        backup.create_backup(self.source, self.bundle)
        path = self.bundle / backup.MANIFEST_NAME
        original = json.loads(path.read_text())
        cases = [
            {**original, "database": "../source.sqlite3"},
            {**original, "format_version": True},
            {**original, "schema_version": 99},
            {**original, "size_bytes": True},
            {**original, "row_counts": {"products": 1}},
            {**original, "row_counts": {name: 0.0 for name in backup.TABLES}},
            {**original, "row_counts": {**original["row_counts"], "products": 999}},
            [],
        ]
        for case in cases:
            with self.subTest(manifest=case):
                path.write_text(json.dumps(case))
                with self.assertRaises(ValueError):
                    backup.verify_backup(self.bundle)
        path.write_text("unfinished {")
        with self.assertRaises(ValueError):
            backup.verify_backup(self.bundle)

    def test_interrupted_publication_keeps_source_and_rejects_incomplete_bundle(self):
        source_hash = backup._digest(self.source)
        original_publish = backup._publish_new_file

        def fail_at_manifest(source, destination):
            if destination.name == backup.MANIFEST_NAME:
                raise OSError("Syntetisk publiseringsfeil")
            return original_publish(source, destination)

        with patch.object(backup, "_publish_new_file", side_effect=fail_at_manifest):
            with self.assertRaisesRegex(OSError, "Syntetisk publiseringsfeil"):
                backup.create_backup(self.source, self.bundle)
        self.assertTrue((self.bundle / backup.DATABASE_NAME).is_file())
        self.assertFalse((self.bundle / backup.MANIFEST_NAME).exists())
        with self.assertRaises(ValueError):
            backup.verify_backup(self.bundle)
        self.assertEqual(backup._digest(self.source), source_hash)
        backup.create_backup(self.source, self.root / "backup-2")

    def test_existing_paths_and_dangling_symlinks_are_preserved(self):
        backup.create_backup(self.source, self.bundle)
        original = (self.bundle / backup.MANIFEST_NAME).read_bytes()
        with self.assertRaises(FileExistsError):
            backup.create_backup(self.source, self.bundle)
        self.assertEqual((self.bundle / backup.MANIFEST_NAME).read_bytes(), original)
        self.restored.write_bytes(b"Brukerens fil")
        with self.assertRaises(FileExistsError):
            backup.restore_backup(self.bundle, self.restored)
        self.assertEqual(self.restored.read_bytes(), b"Brukerens fil")
        link = self.root / "dangling.sqlite3"
        link.symlink_to(self.root / "missing.sqlite3")
        with self.assertRaises(FileExistsError):
            backup.restore_backup(self.bundle, link)
        self.assertTrue(link.is_symlink())

    def test_existing_sqlite_sidecars_rejected_for_backup_and_restore(self):
        backup.create_backup(self.source, self.bundle)
        for suffix in ("-wal", "-shm", "-journal"):
            with self.subTest(suffix=suffix):
                destination = self.root / ("target" + suffix + ".sqlite3")
                sidecar = Path(str(destination) + suffix)
                sidecar.write_bytes(b"Tidligere SQLite-data")
                with self.assertRaises(FileExistsError):
                    backup.restore_backup(self.bundle, destination)
                self.assertFalse(destination.exists())
                self.assertEqual(sidecar.read_bytes(), b"Tidligere SQLite-data")
        snapshot_sidecar = self.bundle / (backup.DATABASE_NAME + "-wal")
        snapshot_sidecar.write_bytes(b"Uvedkommende WAL")
        with self.assertRaises(FileExistsError):
            backup.verify_backup(self.bundle)

    def test_snapshot_symlink_is_rejected_before_sqlite_opens_target(self):
        backup.create_backup(self.source, self.bundle)
        snapshot = self.bundle / backup.DATABASE_NAME
        real = self.bundle / "relocated.sqlite3"
        snapshot.rename(real)
        snapshot.symlink_to(real)
        Path(str(real) + "-wal").write_text("Uvedkommende WAL ved lenkemålet")
        with self.assertRaisesRegex(ValueError, "symbolsk lenke"):
            backup.verify_backup(self.bundle)
        with self.assertRaises(ValueError):
            backup.restore_backup(self.bundle, self.restored)
        self.assertFalse(self.restored.exists())

    def test_concurrent_backup_same_destination_has_one_winner(self):
        def attempt(_):
            try:
                backup.create_backup(self.source, self.bundle)
                return "created"
            except FileExistsError:
                return "already_exists"

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(attempt, range(2)))
        self.assertCountEqual(outcomes, ["created", "already_exists"])
        self.assertEqual(backup.verify_backup(self.bundle)["row_counts"]["products"], 1)

    def test_concurrent_restore_same_destination_has_one_winner(self):
        backup.create_backup(self.source, self.bundle)

        def attempt(_):
            try:
                backup.restore_backup(self.bundle, self.restored)
                return "created"
            except FileExistsError:
                return "already_exists"

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(attempt, range(2)))
        self.assertCountEqual(outcomes, ["created", "already_exists"])
        with closing(open_database(self.restored)) as db:
            self.assertEqual(db.execute("SELECT display_name FROM products").fetchall(),
                             [("Utgangspunkt",)])

    def test_legacy_guard_for_source_restore_and_symlink(self):
        legacy = self.root / "offers.sqlite3"
        legacy.write_bytes(b"Legacy innhold")
        alias = self.root / "legacy-alias.sqlite3"
        alias.symlink_to(legacy)
        for source in (legacy, alias):
            with self.assertRaises(ValueError):
                backup.create_backup(source, self.bundle)
        backup.create_backup(self.source, self.bundle)
        for destination in (legacy, alias):
            with self.assertRaises(ValueError):
                backup.restore_backup(self.bundle, destination)
        self.assertEqual(legacy.read_bytes(), b"Legacy innhold")

    def test_missing_unknown_and_future_sources_are_rejected(self):
        missing = self.root / "missing.sqlite3"
        with self.assertRaises(FileNotFoundError):
            backup.create_backup(missing, self.bundle)
        self.assertFalse(missing.exists())
        for version in (0, 99):
            source = self.root / f"unknown-{version}.sqlite3"
            with closing(sqlite3.connect(source)) as db:
                db.execute(f"PRAGMA user_version = {version}")
            with self.assertRaises(ValueError):
                backup.create_backup(source, self.bundle)
        self.assertFalse(self.bundle.exists())

    def test_foreign_key_violation_is_rejected(self):
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("INSERT INTO product_aliases VALUES ('test', 'invalid', 9999)")
        with self.assertRaisesRegex(ValueError, "fremmednøkler"):
            backup.create_backup(self.source, self.bundle)
        self.assertFalse(self.bundle.exists())

    def test_backup_timeout_and_invalid_timeouts(self):
        for timeout in (0, -1, float("nan"), float("inf"), True):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ValueError):
                    backup.create_backup(self.source, self.bundle, timeout_seconds=timeout)
        with patch.object(backup.time, "monotonic", side_effect=[0, 2]):
            with self.assertRaises(TimeoutError):
                backup.create_backup(self.source, self.bundle, timeout_seconds=1)
        self.assertFalse((self.bundle / backup.MANIFEST_NAME).exists())


if __name__ == "__main__":
    unittest.main()
