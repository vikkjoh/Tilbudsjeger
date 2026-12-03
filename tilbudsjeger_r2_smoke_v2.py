"""Isolert R2-test med nye, syntetiske data og et unikt testprefiks."""

import json
import os
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from tilbudsjeger_database_backup_v2 import create_backup, restore_backup
from tilbudsjeger_database_v1 import connect
from tilbudsjeger_r2_storage_v2 import (
    R2ConfigurationError, R2Store, RevisionConflict, client_from_environment,
)


def run_smoke(store, directory):
    directory = Path(directory)
    source = directory / "initial.sqlite3"
    if source.exists():
        raise FileExistsError("Testens arbeidsfil finnes allerede.")
    with closing(connect(source)) as db, db:
        db.execute("INSERT INTO products(name) VALUES ('initial')")
    initial_bundle = directory / "initial-backup"
    create_backup(source, initial_bundle)
    initial = store.initialize(initial_bundle)
    initial_restored = directory / "initial-restored.sqlite3"
    if store.restore_latest(initial_restored) != initial:
        raise RuntimeError("R2-versjonen endret seg under den isolerte testen.")
    with closing(connect(initial_restored)) as db:
        if db.execute("SELECT name FROM products ORDER BY id").fetchall() != [("initial",)]:
            raise RuntimeError("Den første R2-gjenopprettingen inneholder uventede data.")

    proposals = {}
    for label in ("writer-A", "writer-B"):
        database = directory / (label + ".sqlite3")
        restore_backup(initial_bundle, database)
        with closing(connect(database)) as db, db:
            db.execute("INSERT INTO products(name) VALUES (?)", (label,))
        bundle = directory / (label + "-backup")
        create_backup(database, bundle)
        proposals[label] = bundle

    def publish(label):
        try:
            return label, store.publish(proposals[label], initial)
        except RevisionConflict:
            return label, None

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(publish, proposals))
    winners = [(label, revision) for label, revision in results if revision is not None]
    if len(winners) != 1:
        raise RuntimeError("R2-konkurransetesten fikk uventet antall publiserte revisjoner.")
    label, winner = winners[0]
    restored = directory / "winning-revision.sqlite3"
    actual = store.restore_latest(restored)
    if actual != winner or actual.previous_revision != initial.revision:
        raise RuntimeError("R2-pekeren viser en uventet revisjon.")
    with closing(connect(restored)) as db:
        names = [row[0] for row in db.execute("SELECT name FROM products ORDER BY id")]
    if names != ["initial", label]:
        raise RuntimeError("R2-gjenopprettingen inneholder uventede data.")
    return {"scope": "isolated_r2_test", "initialize": "pass", "verified_roundtrip": "pass",
            "concurrent_update": "pass", "writer_successes": 1, "writer_conflicts": 1,
            "retained_snapshots": 3}


def main():
    client, bucket = client_from_environment()
    run_id = os.environ.get("GITHUB_RUN_ID", "local")
    if not (run_id == "local" or run_id.isdigit()):
        raise R2ConfigurationError("Testkjøringens ID har ugyldig format.")
    prefix = f"r2-smoke/{run_id}/{uuid.uuid4().hex}"
    store = R2Store(client, bucket, prefix=prefix)
    with tempfile.TemporaryDirectory() as directory:
        report = run_smoke(store, directory)
    print(json.dumps({**report, "prefix": prefix}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except R2ConfigurationError as error:
        raise SystemExit(str(error)) from None
    except Exception as error:
        raise SystemExit(f"R2-testen feilet ({type(error).__name__}). Kontroller oppsett og tilgang.") from None
