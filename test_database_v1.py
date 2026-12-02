"""Frakoblede tester for Database V1."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from tilbudsjeger_database_v1 import open_database


class DatabaseV1Test(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "history-v1.sqlite3"

    def test_schema_history_and_provenance_after_reopen(self):
        with closing(open_database(self.path)) as db, db:
            db.execute("INSERT INTO stores VALUES (1, 'Extra', 'Oslo')")
            db.execute("INSERT INTO products VALUES (1, 'Melk', 'Eksempel', 'Hel', '1 l', 'Meieri')")
            db.execute("INSERT INTO source_records VALUES (1, 'vision', 'avis-1', 'side-2', NULL, '{}')")
            db.execute("""
                INSERT INTO observations VALUES
                (1, 1, 1, '2026-11-23', '2026-11-29', 'package', 0, '{}', 2500, 3000),
                (2, 1, 1, '2026-11-30', '2026-12-06', 'package', 0, '{}', 2000, NULL)
            """)
            db.execute("INSERT INTO observation_sources VALUES (1, 1)")
            db.execute("UPDATE products SET category = 'Meieriprodukter og egg' WHERE id = 1")

        with closing(open_database(self.path)) as db, db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (1,))
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("""
                SELECT price_ore, source_record_id FROM observations
                JOIN observation_sources ON observation_id = observations.id
                WHERE product_id = 1 AND store_id = 1 AND price_basis = 'package'
                  AND member_only = 0 AND valid_through < '2026-11-30'
            """).fetchall(), [(2500, 1)])
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO observation_sources VALUES (2, 999)")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO observations SELECT 3, product_id, store_id, valid_from, "
                           "valid_through, price_basis, member_only, conditions_json, price_ore, "
                           "before_price_ore FROM observations WHERE id = 2")
            db.execute("UPDATE observations SET before_price_ore = 2600 WHERE id = 2")
            db.execute("""
                INSERT INTO observations VALUES
                (3, 1, 1, '2026-11-30', '2026-12-06', 'package', 0, '{}', 2000, 2700)
            """)
            self.assertEqual(db.execute("SELECT count(*) FROM observations").fetchone(), (3,))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE observations SET price_ore = 20.5 WHERE id = 2")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE observations SET valid_from = '2026-11-31' WHERE id = 2")

    def test_legacy_filename_guard(self):
        legacy = self.root / "offers.sqlite3"
        legacy.write_bytes(b"original")
        alias = self.root / "alias.sqlite3"
        alias.symlink_to(legacy)
        for path in (legacy, alias):
            with self.assertRaisesRegex(ValueError, "offers.sqlite3"):
                open_database(path)
        self.assertEqual(legacy.read_bytes(), b"original")

    def test_future_version_guard(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA user_version = 99")
        with self.assertRaisesRegex(ValueError, "nyere skjemaversjon"):
            open_database(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (99,))

    def test_migration_rolls_back_on_failure(self):
        broken_migration = "CREATE TABLE temporary_schema (id INTEGER); INVALID SQL;"
        with patch("tilbudsjeger_database_v1.MIGRATION_V1", broken_migration):
            with self.assertRaises(sqlite3.OperationalError):
                open_database(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT name FROM sqlite_schema").fetchall(), [])
        with closing(open_database(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (1,))

    def test_unknown_unversioned_database_guard(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE unrelated (value TEXT)")
        with self.assertRaisesRegex(ValueError, "ukjent skjema"):
            open_database(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT name FROM sqlite_schema").fetchall(), [("unrelated",)])


if __name__ == "__main__":
    unittest.main()
