"""Frakoblede R2-regresjonstester med atomisk objektlager i minnet."""

import hashlib
import io
import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from botocore.stub import Stubber

from tilbudsjeger_database_backup_v2 import create_backup
from tilbudsjeger_database_v1 import connect
from tilbudsjeger_r2_storage_v2 import (
    JSON_LIMIT,
    MissingState,
    PublicationUncertain,
    R2ConfigurationError,
    R2Store,
    RevisionConflict,
    client_from_environment,
)


def service_error(code, status, operation="PutObject"):
    return ClientError(
        {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}},
        operation,
    )


class MemoryClient:
    """Utfører betingelsessjekk og lagring under samme lås, som R2 CAS."""

    def __init__(self):
        self.objects = {}
        self.lock = threading.RLock()
        self.streams = []
        self.put_calls = []
        self.faults = []
        self.corrupt_download_suffix = None
        self.after_pointer_commit = None
        self.latest_read_barrier = None
        self.latest_read_count = 0
        self.omit_pointer_etag = False

    def _fault(self, phase, key):
        for index, (fault_phase, suffix, error) in enumerate(self.faults):
            if phase == fault_phase and key.endswith(suffix):
                self.faults.pop(index)
                raise error

    def _store(self, key, data):
        etag = '"' + hashlib.sha256(data).hexdigest() + '"'
        self.objects[key] = (data, etag)
        return etag

    def get_object(self, *, Bucket, Key):
        with self.lock:
            self._fault("get", Key)
            entry = self.objects.get(Key)
            wait_at_barrier = False
            if Key.endswith("/latest.json"):
                self.latest_read_count += 1
                wait_at_barrier = self.latest_read_barrier is not None and self.latest_read_count <= 2
        if wait_at_barrier:
            self.latest_read_barrier.wait(timeout=5)
        if entry is None:
            raise service_error("NoSuchKey", 404, "GetObject")
        data, etag = entry
        if self.corrupt_download_suffix and Key.endswith(self.corrupt_download_suffix):
            data = bytes([data[0] ^ 1]) + data[1:]
        stream = io.BytesIO(data)
        with self.lock:
            self.streams.append(stream)
        return {"Body": stream, "ETag": etag, "ContentLength": len(data)}

    def put_object(self, *, Bucket, Key, Body, **options):
        data = Body.read() if hasattr(Body, "read") else Body
        with self.lock:
            self.put_calls.append({"Key": Key, **options})
            self._fault("before_put", Key)
            previous = self.objects.get(Key)
            if options.get("IfNoneMatch") == "*" and previous is not None:
                raise service_error("PreconditionFailed", 412)
            if "IfMatch" in options and (previous is None or options["IfMatch"] != previous[1]):
                raise service_error("PreconditionFailed", 412)
            etag = self._store(Key, data)
            self._fault("after_put", Key)
            if Key.endswith("/latest.json") and self.after_pointer_commit:
                self.after_pointer_commit(self, Key, json.loads(data))
            if Key.endswith("/latest.json") and self.omit_pointer_etag:
                return {"ResponseMetadata": {"HTTPStatusCode": 200}}
            return {"ETag": etag, "ResponseMetadata": {"HTTPStatusCode": 200}}


class R2StorageV2Test(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source.sqlite3"
        with closing(connect(self.source)) as db, db:
            db.execute("INSERT INTO products(name) VALUES ('Opprinnelig produkt')")
        self.bundle = self.root / "backup-1"
        self.manifest = create_backup(self.source, self.bundle)
        self.client = MemoryClient()
        self.store = R2Store(self.client, "private-test-bucket")

    def next_bundle(self):
        with closing(connect(self.source)) as db, db:
            db.execute("INSERT INTO products(name) VALUES ('Nytt produkt')")
        destination = self.root / "backup-2"
        create_backup(self.source, destination)
        return destination

    def assert_streams_closed(self):
        self.assertTrue(self.client.streams)
        self.assertTrue(all(stream.closed for stream in self.client.streams))

    def test_initialize_restore_and_publish_preserve_previous_snapshot(self):
        first = self.store.initialize(self.bundle)
        self.assertIsNone(first.previous_revision)
        self.assertEqual(self.store.read_current(), first)
        original_objects = dict(self.client.objects)
        restored = self.root / "restored.sqlite3"
        self.assertEqual(self.store.restore_latest(restored), first)
        with closing(connect(restored)) as db:
            self.assertEqual(db.execute("SELECT name FROM products").fetchall(),
                             [("Opprinnelig produkt",)])
        second = self.store.publish(self.next_bundle(), first)
        self.assertEqual(second.previous_revision, first.revision)
        self.assertNotEqual(second.revision, first.revision)
        self.assertEqual(self.store.read_current(), second)
        for key, entry in original_objects.items():
            if key != self.store.latest_key:
                self.assertEqual(self.client.objects[key], entry)
        for call in self.client.put_calls:
            if call["Key"] != self.store.latest_key:
                self.assertEqual(call["IfNoneMatch"], "*")
        pointer_calls = [call for call in self.client.put_calls if call["Key"] == self.store.latest_key]
        self.assertEqual(pointer_calls[0]["IfNoneMatch"], "*")
        self.assertEqual(pointer_calls[1]["IfMatch"], first.etag)
        self.assert_streams_closed()

    def test_missing_state_requires_explicit_initialization(self):
        self.assertIsNone(self.store.read_current())
        with self.assertRaises(MissingState):
            self.store.restore_latest(self.root / "missing.sqlite3")
        self.assertEqual(self.client.put_calls, [])
        self.assertFalse((self.root / "missing.sqlite3").exists())

    def test_existing_state_is_not_initialized_again(self):
        first = self.store.initialize(self.bundle)
        object_count = len(self.client.objects)
        with self.assertRaises(RevisionConflict):
            self.store.initialize(self.bundle)
        self.assertEqual(len(self.client.objects), object_count)
        self.assertEqual(self.store.read_current(), first)

    def test_same_version_with_changed_schema_is_rejected_before_any_upload(self):
        first = self.store.initialize(self.bundle)
        with closing(connect(self.source)) as db, db:
            db.execute("ALTER TABLE products ADD COLUMN another_field TEXT")
        changed = self.root / "changed-schema"
        manifest = create_backup(self.source, changed)
        self.assertEqual(manifest["schema_version"], first.schema_version)
        self.assertNotEqual(manifest["schema_sha256"], first.schema_sha256)
        put_count = len(self.client.put_calls)
        with self.assertRaises(ValueError):
            self.store.publish(changed, first)
        self.assertEqual(len(self.client.put_calls), put_count)
        self.assertEqual(self.store.read_current(), first)

    def test_changed_user_version_is_rejected_before_any_upload(self):
        first = self.store.initialize(self.bundle)
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("PRAGMA user_version=2")
        changed = self.root / "changed-version"
        manifest = create_backup(self.source, changed)
        self.assertEqual(manifest["schema_sha256"], first.schema_sha256)
        put_count = len(self.client.put_calls)
        with self.assertRaises(ValueError):
            self.store.publish(changed, first)
        self.assertEqual(len(self.client.put_calls), put_count)

    def test_pointer_schema_must_match_verified_downloaded_manifest(self):
        first = self.store.initialize(self.bundle)
        for field, value in (("schema_version", 8), ("schema_sha256", "f" * 64)):
            with self.subTest(field=field):
                altered = replace(first, **{field: value})
                with self.assertRaises(ValueError):
                    self.store.download(altered, self.root / ("mismatch-" + field))
        self.assert_streams_closed()

    def test_initialization_can_preserve_non_v1_schema(self):
        source = self.root / "version-zero.sqlite3"
        with closing(sqlite3.connect(source)) as db, db:
            db.execute("CREATE TABLE unrelated(value TEXT)")
            db.execute("INSERT INTO unrelated VALUES ('test')")
        bundle = self.root / "version-zero-backup"
        manifest = create_backup(source, bundle)
        revision = self.store.initialize(bundle)
        self.assertEqual(revision.schema_version, 0)
        self.assertEqual(revision.schema_sha256, manifest["schema_sha256"])
        restored = self.root / "version-zero-restored.sqlite3"
        self.store.restore_latest(restored)
        with closing(sqlite3.connect(restored)) as db:
            self.assertEqual(db.execute("SELECT * FROM unrelated").fetchall(), [("test",)])

    def test_stale_cas_preserves_winning_revision_and_orphan_snapshots(self):
        first = self.store.initialize(self.bundle)
        winner = self.store.publish(self.bundle, first)
        previous_count = len(self.client.objects)
        with self.assertRaises(RevisionConflict):
            self.store.publish(self.bundle, first)
        self.assertEqual(self.store.read_current(), winner)
        self.assertEqual(len(self.client.objects), previous_count + 2)
        self.assert_streams_closed()

    def test_timeout_before_pointer_commit_is_uncertain(self):
        first = self.store.initialize(self.bundle)
        self.client.faults.append(("before_put", "/latest.json", BotoCoreError()))
        with self.assertRaises(PublicationUncertain):
            self.store.publish(self.bundle, first)
        self.assertEqual(self.store.read_current(), first)
        self.assertEqual(len(self.client.objects), 5)
        self.assert_streams_closed()

    def test_timeout_after_pointer_commit_is_recovered_by_readback(self):
        first = self.store.initialize(self.bundle)
        self.client.faults.append(("after_put", "/latest.json", BotoCoreError()))
        published = self.store.publish(self.bundle, first)
        self.assertEqual(self.store.read_current(), published)
        self.assertEqual(published.previous_revision, first.revision)
        self.assert_streams_closed()

    def test_precondition_failure_after_commit_is_recovered_by_readback(self):
        first = self.store.initialize(self.bundle)
        self.client.faults.append(("after_put", "/latest.json", service_error("PreconditionFailed", 412)))
        published = self.store.publish(self.bundle, first)
        self.assertEqual(self.store.read_current(), published)

    def test_successful_commit_returns_own_revision_after_successor_writes(self):
        first = self.store.initialize(self.bundle)
        committed = []

        def publish_successor(client, key, own):
            committed.append(own)
            successor_id = "f" * 32
            successor = {
                **own,
                "revision": successor_id,
                "previous_revision": own["revision"],
                "snapshot_key": f"v2/snapshots/{successor_id}/database.sqlite3",
                "manifest_key": f"v2/snapshots/{successor_id}/manifest.json",
            }
            client._store(key, json.dumps(successor).encode())

        self.client.after_pointer_commit = publish_successor
        published = self.store.publish(self.bundle, first)
        self.assertEqual(published.revision, committed[0]["revision"])
        self.assertEqual(published.previous_revision, first.revision)
        self.assertNotEqual(published.revision, self.store.read_current().revision)

    def test_unknown_commit_followed_by_successor_stays_uncertain(self):
        first = self.store.initialize(self.bundle)

        def replace_then_timeout(client, key, own):
            successor_id = "e" * 32
            client._store(key, json.dumps({
                **own,
                "revision": successor_id,
                "previous_revision": own["revision"],
                "snapshot_key": f"v2/snapshots/{successor_id}/database.sqlite3",
                "manifest_key": f"v2/snapshots/{successor_id}/manifest.json",
            }).encode())
            raise BotoCoreError()

        self.client.after_pointer_commit = replace_then_timeout
        with self.assertRaises(PublicationUncertain):
            self.store.publish(self.bundle, first)

    def test_missing_put_etag_is_recovered_by_readback(self):
        self.client.omit_pointer_etag = True
        published = self.store.initialize(self.bundle)
        self.assertEqual(published, self.store.read_current())
        self.assert_streams_closed()

    def test_failed_readback_preserves_unknown_publication(self):
        first = self.store.initialize(self.bundle)
        self.client.faults.extend([
            ("after_put", "/latest.json", BotoCoreError()),
            ("get", "/latest.json", BotoCoreError()),
        ])
        with self.assertRaises(PublicationUncertain):
            self.store.publish(self.bundle, first)
        self.assertNotEqual(self.store.read_current().revision, first.revision)

    def test_snapshot_put_unknown_after_commit_is_verified(self):
        self.client.faults.append(("after_put", "/database.sqlite3", BotoCoreError()))
        published = self.store.initialize(self.bundle)
        self.assertEqual(self.store.read_current(), published)
        self.assert_streams_closed()

    def test_snapshot_put_failed_before_commit_never_publishes_pointer(self):
        self.client.faults.append(("before_put", "/database.sqlite3", BotoCoreError()))
        with self.assertRaises(ClientError):
            self.store.initialize(self.bundle)
        self.assertIsNone(self.store.read_current())
        self.assertFalse(any(call["Key"] == self.store.latest_key for call in self.client.put_calls))

    def test_unauthorized_put_stops_without_publishing_pointer(self):
        self.client.faults.append(("before_put", "/database.sqlite3", service_error("AccessDenied", 403)))
        with self.assertRaises(ClientError):
            self.store.initialize(self.bundle)
        self.assertEqual(self.client.objects, {})

    def test_corrupt_database_or_manifest_never_publishes_pointer(self):
        for suffix in ("/database.sqlite3", "/manifest.json"):
            with self.subTest(suffix=suffix):
                self.client.corrupt_download_suffix = suffix
                with self.assertRaises(ValueError):
                    self.store.initialize(self.bundle)
                self.assertIsNone(self.store.read_current())
                self.assert_streams_closed()
        self.assertFalse(any(call["Key"] == self.store.latest_key for call in self.client.put_calls))

    def test_corrupt_pointer_and_oversized_metadata_are_rejected(self):
        first = self.store.initialize(self.bundle)
        document = self.store._document(first)
        invalid_documents = [
            b"incomplete {",
            json.dumps({**document, "snapshot_key": "another-prefix/database.sqlite3"}).encode(),
            json.dumps({**document, "format_version": True}).encode(),
            json.dumps({**document, "schema_version": True}).encode(),
            json.dumps({**document, "schema_version": -1}).encode(),
            json.dumps({**document, "schema_sha256": "wrong"}).encode(),
            json.dumps({**document, "size_bytes": 0}).encode(),
            json.dumps({**document, "manifest_sha256": "wrong"}).encode(),
            b" " * (JSON_LIMIT + 1),
        ]
        for payload in invalid_documents:
            with self.subTest(payload_size=len(payload)):
                with self.client.lock:
                    self.client._store(self.store.latest_key, payload)
                with self.assertRaises(ValueError):
                    self.store.read_current()
        self.assert_streams_closed()

    def test_restore_preserves_existing_destination_and_respects_download_limit(self):
        revision = self.store.initialize(self.bundle)
        destination = self.root / "existing.sqlite3"
        destination.write_bytes(b"Eksisterende fil")
        with self.assertRaises(FileExistsError):
            self.store.restore_latest(destination)
        self.assertEqual(destination.read_bytes(), b"Eksisterende fil")
        small_store = R2Store(self.client, "private-test-bucket", max_snapshot_bytes=1)
        with self.assertRaises(ValueError):
            small_store.download(revision, self.root / "too-large")
        self.assertFalse((self.root / "too-large").exists())
        self.assert_streams_closed()

    def test_parallel_initialization_has_one_winner(self):
        self.client.latest_read_barrier = threading.Barrier(2)

        def attempt(_):
            try:
                return self.store.initialize(self.bundle)
            except RevisionConflict:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(attempt, range(2)))
        successful = [outcome for outcome in outcomes if outcome is not None]
        self.assertEqual(len(successful), 1)
        self.assertEqual(self.store.read_current(), successful[0])
        self.assertEqual(len(self.client.objects), 5)
        self.assert_streams_closed()

    def test_parallel_updates_have_one_winner(self):
        first = self.store.initialize(self.bundle)

        def attempt(_):
            try:
                return self.store.publish(self.bundle, first)
            except RevisionConflict:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(attempt, range(2)))
        successful = [outcome for outcome in outcomes if outcome is not None]
        self.assertEqual(len(successful), 1)
        self.assertEqual(successful[0].previous_revision, first.revision)
        self.assertEqual(self.store.read_current(), successful[0])
        self.assertEqual(len(self.client.objects), 7)
        self.assert_streams_closed()

    def test_sdk_model_accepts_conditional_put_parameters(self):
        client = boto3.client(
            "s3", region_name="auto",
            endpoint_url="https://" + "a" * 32 + ".eu.r2.cloudflarestorage.com",
            aws_access_key_id="isolated-test", aws_secret_access_key="isolated-test",
        )
        self.addCleanup(client.close)
        with Stubber(client) as stub:
            for condition in ({"IfNoneMatch": "*"}, {"IfMatch": '"old-etag"'}):
                request = {"Bucket": "private-test-bucket", "Key": "v2/latest.json", "Body": b"{}", **condition}
                stub.add_response("put_object", {"ETag": '"new-etag"'}, request)
                self.assertEqual(client.put_object(**request)["ETag"], '"new-etag"')
            stub.assert_no_pending_responses()

    def test_client_configuration_requires_explicit_eu_settings(self):
        with self.assertRaises(R2ConfigurationError):
            client_from_environment({})
        settings = {
            "TILBUDSJEGER_R2_ACCESS_KEY_ID": "isolated-test",
            "TILBUDSJEGER_R2_SECRET_ACCESS_KEY": "isolated-test",
            "TILBUDSJEGER_R2_ENDPOINT": "https://" + "a" * 32 + ".eu.r2.cloudflarestorage.com",
            "TILBUDSJEGER_R2_BUCKET": "private-test-bucket",
        }
        client, bucket = client_from_environment(settings)
        self.addCleanup(client.close)
        self.assertEqual(bucket, "private-test-bucket")
        self.assertEqual(client.meta.region_name, "auto")
        self.assertEqual(client.meta.endpoint_url, settings["TILBUDSJEGER_R2_ENDPOINT"])
        self.assertEqual(client.meta.config.request_checksum_calculation, "when_required")
        self.assertEqual(client.meta.config.response_checksum_validation, "when_required")
        settings["TILBUDSJEGER_R2_ENDPOINT"] = "https://" + "a" * 32 + ".r2.cloudflarestorage.com"
        with self.assertRaises(R2ConfigurationError):
            client_from_environment(settings)

    def test_isolated_smoke_checks_roundtrip_and_competing_writers(self):
        from tilbudsjeger_r2_smoke_v2 import run_smoke

        directory = self.root / "smoke"
        directory.mkdir()
        report = run_smoke(self.store, directory)
        self.assertEqual(report["writer_successes"], 1)
        self.assertEqual(report["writer_conflicts"], 1)
        self.assertEqual(report["verified_roundtrip"], "pass")
        self.assertEqual(len(self.client.objects), 7)


if __name__ == "__main__":
    unittest.main()
