"""Verifiserte SQLite-sikkerhetskopier uten binding til ett databaseskjema.

V2-manifestet binder både innhold og det konkrete skjemaet. Et manifest publisert
sist markerer en ferdig kopi. Kilde, kataloger og filer må være lokalt betrodde.
Modulen endrer aldri en eksisterende målfil og utfører ingen skjemamigrering.
"""

import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

DATABASE_NAME = "database.sqlite3"
MANIFEST_NAME = "manifest.json"
MANIFEST_LIMIT = 64 * 1024
_HEX_DIGEST = re.compile(r"[0-9a-f]{64}")
_MANIFEST_FIELDS = {
    "format_version", "schema_version", "schema_sha256", "database",
    "created_at", "size_bytes", "sha256", "row_counts",
}


def _guard_legacy(path):
    path = Path(path)
    if path.name.casefold() == "offers.sqlite3" or path.resolve().name.casefold() == "offers.sqlite3":
        raise ValueError("offers.sqlite3 skal bevares urørt.")
    return path


def _plain_file(path):
    path = Path(path)
    if path.is_symlink():
        raise ValueError("Filen må være en vanlig fil uten symbolsk lenke.")
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError("Stien må vise til en vanlig fil.")
    return path


def _readonly(path):
    path = _plain_file(_guard_legacy(path)).resolve(strict=True)
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
    db.execute("PRAGMA query_only = ON")
    return db


def _inspect(db):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if type(version) is not int or version < 0:
        raise ValueError("SQLite-skjemaversjonen må være et ikke-negativt heltall.")
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("Databasens integritetskontroll feilet.")
    if db.execute("PRAGMA foreign_key_check").fetchall():
        raise ValueError("Databasen inneholder ugyldige fremmednøkler.")
    # SQLite reserverer sqlite_* for interne objekter. Autoindekser utelates,
    # mens constraint-definisjonene fremdeles finnes i tabellenes SQL.
    schema = db.execute("""
        SELECT type, name, tbl_name, sql FROM sqlite_schema
        WHERE name NOT GLOB 'sqlite_*'
        ORDER BY type, name, tbl_name, coalesce(sql, '')
    """).fetchall()
    encoded = json.dumps(schema, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    counts = {}
    for kind, name, _, _ in schema:
        if kind == "table":
            quoted = '"' + name.replace('"', '""') + '"'
            counts[name] = db.execute(f"SELECT count(*) FROM {quoted}").fetchone()[0]
    return {
        "schema_version": version,
        "schema_sha256": hashlib.sha256(encoded).hexdigest(),
        "row_counts": counts,
    }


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
    """Hardlenke publiserer en ferdig fil atomisk uten å erstatte et mål."""
    os.link(source, destination)
    _sync_directory(Path(destination).parent)


def _reject_sidecars(path):
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(path) + suffix)
        if os.path.lexists(sidecar):
            raise FileExistsError(f"SQLite-sidefil finnes allerede: {sidecar}")


def _verify_file(path, manifest):
    path = _plain_file(_guard_legacy(path))
    _reject_sidecars(path)
    if path.stat().st_size != manifest["size_bytes"] or _digest(path) != manifest["sha256"]:
        raise ValueError("Sikkerhetskopiens størrelse eller SHA-256 stemmer ikke.")
    with closing(_readonly(path)) as db:
        actual = _inspect(db)
    if actual["schema_version"] != manifest["schema_version"]:
        raise ValueError("Sikkerhetskopiens skjemaversjon stemmer ikke med manifestet.")
    if actual["schema_sha256"] != manifest["schema_sha256"]:
        raise ValueError("Sikkerhetskopiens skjemafingeravtrykk stemmer ikke med manifestet.")
    if actual["row_counts"] != manifest["row_counts"]:
        raise ValueError("Sikkerhetskopiens tabeller eller antall rader stemmer ikke med manifestet.")


def verify_backup(directory):
    """Kontroller V2-manifest, innhold, konkret skjema og fremmednøkler."""
    directory = Path(directory)
    if directory.is_symlink():
        raise ValueError("Backupmappen må være uten symbolsk lenke.")
    try:
        path = _plain_file(directory / MANIFEST_NAME)
        with path.open("rb") as handle:
            raw = handle.read(MANIFEST_LIMIT + 1)
        if len(raw) > MANIFEST_LIMIT:
            raise ValueError("Manifestet overskrider størrelsesgrensen.")
        manifest = json.loads(raw)
    except (OSError, ValueError) as error:
        raise ValueError("Ferdig og gyldig sikkerhetskopimanifest mangler.") from error
    if (not isinstance(manifest, dict) or set(manifest) != _MANIFEST_FIELDS
            or type(manifest.get("format_version")) is not int or manifest["format_version"] != 2
            or type(manifest.get("schema_version")) is not int or manifest["schema_version"] < 0
            or manifest.get("database") != DATABASE_NAME
            or type(manifest.get("size_bytes")) is not int or manifest["size_bytes"] <= 0
            or not isinstance(manifest.get("created_at"), str)
            or not isinstance(manifest.get("row_counts"), dict)):
        raise ValueError("Ugyldig V2-sikkerhetskopimanifest.")
    for field in ("sha256", "schema_sha256"):
        if not isinstance(manifest.get(field), str) or _HEX_DIGEST.fullmatch(manifest[field]) is None:
            raise ValueError("Ugyldig SHA-256 i sikkerhetskopimanifestet.")
    try:
        timestamp = datetime.fromisoformat(manifest["created_at"])
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("Tidssone mangler.")
    except ValueError as error:
        raise ValueError("Ugyldig opprettelsestid i sikkerhetskopimanifestet.") from error
    if any(not isinstance(name, str) or not name or name.casefold().startswith("sqlite_")
           or type(count) is not int or count < 0
           for name, count in manifest["row_counts"].items()):
        raise ValueError("Ugyldige tabeller eller radantall i sikkerhetskopimanifestet.")
    _verify_file(directory / DATABASE_NAME, manifest)
    return manifest


def create_backup(source, destination, *, timeout_seconds=30):
    """Lag en WAL-konsistent kopi i en ny mappe med manifestet publisert sist.

    Timeout begrenser SQLite-backupoperasjonen. Feil kan etterlate en ufullstendig
    ny mappe, som verify_backup avviser. Kilden åpnes bare skrivebeskyttet.
    """
    if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds) or timeout_seconds <= 0):
        raise ValueError("Timeout må være et positivt, endelig tall.")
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
                metadata = _inspect(copied)
            os.chmod(snapshot, 0o600)
            with snapshot.open("rb") as handle:
                os.fsync(handle.fileno())
            manifest = {
                "format_version": 2, **metadata, "database": DATABASE_NAME,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "size_bytes": snapshot.stat().st_size, "sha256": _digest(snapshot),
            }
            encoded = json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
            if len(encoded) > MANIFEST_LIMIT:
                raise ValueError("Manifestet overskrider størrelsesgrensen.")
            staged_manifest = staging / MANIFEST_NAME
            with staged_manifest.open("xb") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            _publish_new_file(snapshot, destination / DATABASE_NAME)
            _publish_new_file(staged_manifest, destination / MANIFEST_NAME)
        _sync_directory(destination.parent)
    return verify_backup(destination)


def restore_backup(directory, destination):
    """Gjenopprett til en ny fil og kontroller kopien før atomisk publisering."""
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
