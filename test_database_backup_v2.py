"""Frakoblede tester av skjemauavhengig, bevarende SQLite-backup V2."""

import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import tilbudsjeger_database_backup_v2 as backup
from tilbudsjeger_database_v1 import connect


class DatabaseBackupV2Test(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / "source.sqlite3"
        self.bundle = self.root / "backup-1"
        self.restored = self.root / "restored.sqlite3"
        with closing(connect(self.source)) as db, db:
            db.execute("INSERT INTO products(name) VALUES ('Utgangspunkt')")

    def test_latest_project_schema_roundtrip_preserves_source_and_all_rows(self):
        with closing(connect(self.source)) as db, db:
            db.execute("INSERT INTO stores(name,region) VALUES ('Extra','test-only')")
            db.execute("INSERT INTO source_records(source,external_key,payload,captured_at) "
                       "VALUES ('synthetic','one','{}','2026-12-03')")
            db.execute("INSERT INTO observations(product_id,store_id,source_id,price_ore,basis,"
                       "member_required,valid_from,valid_to,observed_at) VALUES "
                       "(1,1,1,1990,'package',0,'2026-12-01','2026-12-07','2026-12-03')")
            original = {row[0]: db.execute('SELECT * FROM "' + row[0] + '"').fetchall()
                        for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        source_hash = backup._digest(self.source)
        manifest = backup.create_backup(self.source, self.bundle)
        self.assertEqual(manifest["format_version"], 2)
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(len(manifest["schema_sha256"]), 64)
        self.assertEqual(backup.verify_backup(self.bundle), manifest)
        self.assertEqual(backup.restore_backup(self.bundle, self.restored), manifest)
        with closing(connect(self.restored)) as db:
            for name, rows in original.items():
                self.assertEqual(db.execute('SELECT * FROM "' + name + '"').fetchall(), rows)
        self.assertEqual(backup._digest(self.source), source_hash)
        self.assertEqual((self.bundle / backup.DATABASE_NAME).stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.bundle / backup.MANIFEST_NAME).stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.restored.stat().st_mode & 0o777, 0o600)

    def test_generic_schema_versions_and_quoted_names_are_preserved(self):
        for version in (0, 99):
            with self.subTest(version=version):
                source = self.root / f"generic-{version}.sqlite3"
                with closing(sqlite3.connect(source)) as db, db:
                    db.execute(f"PRAGMA user_version = {version}")
                    db.execute('CREATE TABLE "a weird \"\" table" (id INTEGER PRIMARY KEY AUTOINCREMENT, value TEXT UNIQUE)')
                    db.execute('INSERT INTO "a weird \"\" table" (value) VALUES (\'one\')')
                    db.execute('CREATE VIEW contents AS SELECT value FROM "a weird \"\" table"')
                manifest = backup.create_backup(source, self.root / f"generic-backup-{version}")
                self.assertEqual(manifest["schema_version"], version)
                self.assertEqual(manifest["row_counts"], {'a weird " table': 1})
                self.assertNotIn("sqlite_sequence", manifest["row_counts"])

    def test_same_version_different_schema_cannot_impersonate_manifest(self):
        original = backup.create_backup(self.source, self.bundle)
        alternate = self.root / "alternate.sqlite3"
        with closing(sqlite3.connect(alternate)) as db, db:
            db.executescript("PRAGMA user_version=1; CREATE TABLE products(name TEXT, extra TEXT);")
            db.execute("INSERT INTO products(name) VALUES ('Utgangspunkt')")
        alternate_bundle = self.root / "alternate-backup"
        changed = backup.create_backup(alternate, alternate_bundle)
        self.assertEqual(changed["schema_version"], original["schema_version"])
        self.assertNotEqual(changed["schema_sha256"], original["schema_sha256"])
        changed["schema_sha256"] = original["schema_sha256"]
        (alternate_bundle / backup.MANIFEST_NAME).write_text(json.dumps(changed))
        with self.assertRaisesRegex(ValueError, "skjemafingeravtrykk"):
            backup.restore_backup(alternate_bundle, self.restored)
        self.assertFalse(self.restored.exists())

    def test_indexes_views_and_triggers_affect_schema_fingerprint(self):
        before = backup.create_backup(self.source, self.bundle)
        with closing(connect(self.source)) as db, db:
            db.executescript("CREATE VIEW product_names AS SELECT name FROM products; "
                             "CREATE INDEX product_name ON products(name); "
                             "CREATE TRIGGER ignore_empty BEFORE INSERT ON products WHEN new.name='' "
                             "BEGIN SELECT RAISE(IGNORE); END;")
        after = backup.create_backup(self.source, self.root / "changed-schema")
        self.assertNotEqual(before["schema_sha256"], after["schema_sha256"])
        self.assertEqual(before["row_counts"], after["row_counts"])

    def test_schema_fingerprint_does_not_depend_on_rows_or_root_pages(self):
        first = backup.create_backup(self.source, self.bundle)
        with closing(connect(self.source)) as db, db:
            db.execute("INSERT INTO products(name) VALUES ('Ny rad')")
        second = backup.create_backup(self.source, self.root / "backup-2")
        self.assertEqual(first["schema_sha256"], second["schema_sha256"])
        self.assertNotEqual(first["sha256"], second["sha256"])

    def test_wal_backup_includes_commits_excludes_pending_and_preserves_source(self):
        with closing(connect(self.source)) as writer:
            self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("INSERT INTO products(name) VALUES ('Bekreftet WAL-rad')")
            writer.commit()
            writer.execute("INSERT INTO products(name) VALUES ('Ubekreftet rad')")
            source_hash = backup._digest(self.source)
            wal_hash = backup._digest(Path(str(self.source) + "-wal"))
            manifest = backup.create_backup(self.source, self.bundle)
            self.assertTrue(writer.in_transaction)
            self.assertEqual(manifest["row_counts"]["products"], 2)
            self.assertEqual(backup._digest(self.source), source_hash)
            self.assertEqual(backup._digest(Path(str(self.source) + "-wal")), wal_hash)
            backup.restore_backup(self.bundle, self.restored)
            with closing(connect(self.restored)) as db:
                self.assertEqual(db.execute("SELECT name FROM products ORDER BY id").fetchall(),
                                 [("Utgangspunkt",), ("Bekreftet WAL-rad",)])
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone(), ("delete",))

    def test_corruption_rejected_before_restore_publishes(self):
        backup.create_backup(self.source, self.bundle)
        snapshot = self.bundle / backup.DATABASE_NAME
        with snapshot.open("r+b") as handle:
            handle.seek(100)
            value = handle.read(1)
            handle.seek(100)
            handle.write(bytes([value[0] ^ 1]))
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            backup.restore_backup(self.bundle, self.restored)
        self.assertFalse(self.restored.exists())

    def test_invalid_manifests_rejected(self):
        original = backup.create_backup(self.source, self.bundle)
        path = self.bundle / backup.MANIFEST_NAME
        cases = [
            {**original, "database": "../source.sqlite3"},
            {**original, "format_version": True},
            {**original, "schema_version": -1},
            {**original, "schema_version": True},
            {**original, "schema_version": 9},
            {**original, "schema_sha256": "x" * 64},
            {**original, "sha256": "y" * 64},
            {**original, "size_bytes": True},
            {**original, "created_at": "2026-12-03"},
            {**original, "row_counts": {"products": 1}},
            {**original, "row_counts": {name: 0.0 for name in original["row_counts"]}},
            {**original, "row_counts": {**original["row_counts"], "products": 999}},
            {**original, "row_counts": {**original["row_counts"], "sqlite_sequence": 0}},
            {**original, "unexpected": "field"}, [],
        ]
        for case in cases:
            with self.subTest(manifest=case):
                path.write_text(json.dumps(case))
                with self.assertRaises(ValueError):
                    backup.verify_backup(self.bundle)
        for content in (b"unfinished {", b" " * (backup.MANIFEST_LIMIT + 1)):
            path.write_bytes(content)
            with self.assertRaises(ValueError):
                backup.verify_backup(self.bundle)

    def test_interrupted_publication_leaves_rejected_incomplete_bundle(self):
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

    def test_existing_paths_and_dangling_symlinks_preserved(self):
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

    def test_existing_sidecars_rejected_for_verify_and_restore(self):
        backup.create_backup(self.source, self.bundle)
        for suffix in ("-wal", "-shm", "-journal"):
            with self.subTest(suffix=suffix):
                target = self.root / ("target" + suffix + ".sqlite3")
                sidecar = Path(str(target) + suffix)
                sidecar.write_bytes(b"Tidligere SQLite-data")
                with self.assertRaises(FileExistsError):
                    backup.restore_backup(self.bundle, target)
                self.assertFalse(target.exists())
                self.assertEqual(sidecar.read_bytes(), b"Tidligere SQLite-data")
        (self.bundle / (backup.DATABASE_NAME + "-wal")).write_bytes(b"Uvedkommende WAL")
        with self.assertRaises(FileExistsError):
            backup.verify_backup(self.bundle)

    def test_snapshot_manifest_source_and_bundle_symlinks_rejected(self):
        backup.create_backup(self.source, self.bundle)
        for name in (backup.DATABASE_NAME, backup.MANIFEST_NAME):
            with self.subTest(name=name):
                original = self.bundle / name
                relocated = self.bundle / ("real-" + name)
                original.rename(relocated)
                original.symlink_to(relocated)
                with self.assertRaises(ValueError):
                    backup.verify_backup(self.bundle)
                original.unlink()
                relocated.rename(original)
        source_alias = self.root / "source-alias.sqlite3"
        source_alias.symlink_to(self.source)
        with self.assertRaises(ValueError):
            backup.create_backup(source_alias, self.root / "alias-backup")
        bundle_alias = self.root / "bundle-alias"
        bundle_alias.symlink_to(self.bundle, target_is_directory=True)
        with self.assertRaises(ValueError):
            backup.verify_backup(bundle_alias)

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
        with closing(connect(self.restored)) as db:
            self.assertEqual(db.execute("SELECT name FROM products").fetchall(), [("Utgangspunkt",)])

    def test_legacy_guard_for_source_restore_and_alias(self):
        legacy = self.root / "offers.sqlite3"
        legacy.write_bytes(b"Legacy innhold")
        alias = self.root / "legacy-alias.sqlite3"
        alias.symlink_to(legacy)
        for source in (legacy, alias):
            with self.assertRaises(ValueError):
                backup.create_backup(source, self.bundle)
        backup.create_backup(self.source, self.bundle)
        for target in (legacy, alias):
            with self.assertRaises(ValueError):
                backup.restore_backup(self.bundle, target)
        self.assertEqual(legacy.read_bytes(), b"Legacy innhold")

    def test_missing_and_invalid_sources_rejected_without_creating_target(self):
        missing = self.root / "missing.sqlite3"
        with self.assertRaises(FileNotFoundError):
            backup.create_backup(missing, self.bundle)
        self.assertFalse(missing.exists())
        invalid = self.root / "invalid.sqlite3"
        invalid.write_bytes(b"Not a database")
        with self.assertRaises(sqlite3.DatabaseError):
            backup.create_backup(invalid, self.bundle)
        self.assertFalse(self.bundle.exists())

    def test_foreign_key_violation_is_rejected(self):
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("INSERT INTO product_aliases(product_id,namespace,alias) VALUES(9999,'test','invalid')")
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
