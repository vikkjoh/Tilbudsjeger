"""Lokale, verifiserte SQLite-sikkerhetskopier til nye filstier.

En ferdig kopi består av database.sqlite3 og manifest.json i en ny mappe.
Manifestet publiseres sist. CLI demonstrerer alt med en midlertidig database.
"""

import argparse
import hashlib
import json
import math
import os
import shutil
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from tilbudsjeger_database_v1 import SCHEMA_VERSION

TABLES = (
    "stores", "products", "source_records", "product_aliases", "observations",
    "observation_sources", "campaigns", "campaign_products", "identity_review",
)
DATABASE_NAME = "database.sqlite3"
MANIFEST_NAME = "manifest.json"


def _guard_legacy(path):
    path = Path(path)
    if path.name.casefold() == "offers.sqlite3" or path.resolve().name.casefold() == "offers.sqlite3":
        raise ValueError("offers.sqlite3 skal bevares urørt.")
    return path


def _readonly(path):
    path = _guard_legacy(path).resolve(strict=True)
    if not path.is_file():
        raise ValueError("Databasestien må være en fil.")
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)


def _inspect(db):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version != SCHEMA_VERSION:
        raise ValueError(f"Forventet Database V1, fant skjemaversjon {version}.")
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("Databasens integritetskontroll feilet.")
    if db.execute("PRAGMA foreign_key_check").fetchall():
        raise ValueError("Databasen inneholder ugyldige fremmednøkler.")
    return {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in TABLES}


def _digest(path):
    with Path(path).open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _publish_new_file(source, destination):
    """Hardlenke publiserer en ferdig fil atomisk og avviser eksisterende mål."""
    os.link(source, destination)
    _sync_directory(Path(destination).parent)


def _reject_sidecars(path):
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(path) + suffix)
        if os.path.lexists(sidecar):
            raise FileExistsError(f"SQLite-sidefil finnes allerede: {sidecar}")


def _verify_file(path, manifest):
    if Path(path).is_symlink():
        raise ValueError("Snapshot-filen må være en vanlig fil uten symbolsk lenke.")
    _guard_legacy(path)
    _reject_sidecars(path)
    if Path(path).stat().st_size != manifest["size_bytes"] or _digest(path) != manifest["sha256"]:
        raise ValueError("Sikkerhetskopiens størrelse eller SHA-256 stemmer ikke.")
    with closing(_readonly(path)) as db:
        counts = _inspect(db)
    if counts != manifest["row_counts"]:
        raise ValueError("Sikkerhetskopiens antall rader stemmer ikke med manifestet.")


def verify_backup(directory):
    """Kontroller manifest, sjekksum, skjema, innhold og fremmednøkler."""
    directory = Path(directory)
    try:
        manifest = json.loads((directory / MANIFEST_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError("Ferdig og gyldig sikkerhetskopimanifest mangler.") from error
    if not isinstance(manifest, dict):
        raise ValueError("Ugyldig sikkerhetskopimanifest.")
    if (type(manifest.get("format_version")) is not int
            or manifest.get("format_version") != 1
            or type(manifest.get("schema_version")) is not int
            or manifest.get("schema_version") != SCHEMA_VERSION
            or manifest.get("database") != DATABASE_NAME
            or type(manifest.get("size_bytes")) is not int
            or manifest["size_bytes"] <= 0
            or not isinstance(manifest.get("sha256"), str)
            or len(manifest["sha256"]) != 64
            or not isinstance(manifest.get("row_counts"), dict)):
        raise ValueError("Ugyldig sikkerhetskopimanifest.")
    if (set(manifest["row_counts"]) != set(TABLES)
            or any(type(count) is not int or count < 0 for count in manifest["row_counts"].values())):
        raise ValueError("Ugyldige radantall i sikkerhetskopimanifestet.")
    _verify_file(directory / DATABASE_NAME, manifest)
    return manifest


def create_backup(source, destination, *, timeout_seconds=30):
    """Lag en konsistent V1-kopi i en ny mappe, med manifest som ferdigmarkør.

    Feil kan etterlate en ufullstendig ny mappe. Slike mapper avvises av verify_backup.
    SQLite-kilden åpnes skrivebeskyttet. Timeout begrenser venting i backup-API-et.
    """
    if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds) or timeout_seconds <= 0):
        raise ValueError("Timeout må være et positivt, endelig antall sekunder.")
    source = _guard_legacy(source)
    destination = Path(destination)
    with closing(_readonly(source)) as original:
        _inspect(original)
        destination.mkdir(mode=0o700)
        with tempfile.TemporaryDirectory(prefix=".staging-", dir=destination) as staging:
            staging = Path(staging)
            snapshot = staging / DATABASE_NAME
            deadline = time.monotonic() + timeout_seconds

            def check_progress(status, remaining, total):
                if time.monotonic() >= deadline:
                    raise TimeoutError("Tidsgrensen for SQLite-sikkerhetskopiering ble nådd.")

            with closing(sqlite3.connect(snapshot)) as copied:
                original.backup(copied, pages=256, progress=check_progress, sleep=0.05)
                copied.execute("PRAGMA journal_mode = DELETE")
                counts = _inspect(copied)
            os.chmod(snapshot, 0o600)
            with snapshot.open("rb") as handle:
                os.fsync(handle.fileno())
            manifest = {
                "format_version": 1,
                "schema_version": SCHEMA_VERSION,
                "database": DATABASE_NAME,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "size_bytes": snapshot.stat().st_size,
                "sha256": _digest(snapshot),
                "row_counts": counts,
            }
            staged_manifest = staging / MANIFEST_NAME
            with staged_manifest.open("x", encoding="utf-8") as handle:
                os.fchmod(handle.fileno(), 0o600)
                json.dump(manifest, handle, ensure_ascii=False, sort_keys=True, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            _publish_new_file(snapshot, destination / DATABASE_NAME)
            _publish_new_file(staged_manifest, destination / MANIFEST_NAME)
        _sync_directory(destination.parent)
    return verify_backup(destination)


def restore_backup(directory, destination):
    """Gjenopprett til en ny fil. Verifiser den kopierte filen før publisering."""
    destination = _guard_legacy(destination)
    if os.path.lexists(destination):
        raise FileExistsError(f"Målfilen finnes allerede: {destination}")
    _reject_sidecars(destination)
    manifest = verify_backup(directory)
    with tempfile.TemporaryDirectory(prefix=".restore-", dir=destination.parent) as staging:
        copied = Path(staging) / DATABASE_NAME
        shutil.copyfile(Path(directory) / DATABASE_NAME, copied)
        os.chmod(copied, 0o600)
        with copied.open("rb") as handle:
            os.fsync(handle.fileno())
        _verify_file(copied, manifest)
        _reject_sidecars(destination)
        _publish_new_file(copied, destination)
    _verify_file(destination, manifest)
    return manifest


def main():
    # Kandidatmodulens import gjøres bare ved eksplisitt CLI-demonstrasjon.
    from tilbudsjeger_database_import_v1 import import_fixture
    from tilbudsjeger_database_v1 import open_database

    parser = argparse.ArgumentParser(description="Test lokal backup og gjenoppretting av kandidatdata.")
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    fixture = json.loads(args.fixture.read_text(encoding="utf-8"))
    scopes = {catalog["catalog"]: "fixture-only:coverage-unverified"
              for catalog in fixture["catalogs"]}
    with tempfile.TemporaryDirectory() as directory:
        directory = Path(directory)
        source = directory / "candidate.sqlite3"
        with closing(open_database(source)) as db:
            report = import_fixture(db, fixture, scopes)
        manifest = create_backup(source, directory / "backup-1")
        restored = directory / "restored.sqlite3"
        restore_backup(directory / "backup-1", restored)
        with closing(open_database(restored)) as db:
            if import_fixture(db, fixture, scopes) != report:
                raise RuntimeError("Import etter gjenoppretting endret datagrunnlaget.")
        print(json.dumps({"mode": "temporary_database", "restore": "pass",
                          "reimport_after_restore": "pass", **manifest},
                         ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
