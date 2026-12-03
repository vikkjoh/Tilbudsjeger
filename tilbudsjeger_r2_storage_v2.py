"""Verifiserte SQLite-versjoner i privat R2 med betinget publisering.

Pekerformat V2 binder både databaseversjon og skjemafingeravtrykk. Vanlig
publisering tillater bare samme skjema som grunnrevisjonen. En fremtidig
skjemamigrering må derfor få en egen, uttrykkelig godkjent overgang.
"""

import hashlib
import json
import os
import re
import tempfile
import uuid
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from tilbudsjeger_database_backup_v2 import (
    DATABASE_NAME, MANIFEST_NAME, restore_backup, verify_backup,
)

JSON_LIMIT = 64 * 1024
SNAPSHOT_LIMIT = 1024 * 1024 * 1024
HEX_ID = re.compile(r"[0-9a-f]{32}")
HEX_DIGEST = re.compile(r"[0-9a-f]{64}")


class R2ConfigurationError(ValueError):
    pass


class MissingState(RuntimeError):
    pass


class RevisionConflict(RuntimeError):
    pass


class PublicationUncertain(RuntimeError):
    pass


@dataclass(frozen=True)
class R2Revision:
    revision: str
    previous_revision: str | None
    schema_version: int
    schema_sha256: str
    sha256: str
    manifest_sha256: str
    size_bytes: int
    etag: str


def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def _file_digest(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _recoverable(error):
    if isinstance(error, ClientError):
        status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        return status in (409, 412, 429) or status >= 500
    return isinstance(error, BotoCoreError)


def client_from_environment(environ=None):
    """Bruk bare uttrykkelig oppgitte R2-verdier og EU-endepunkt."""
    import boto3

    environ = os.environ if environ is None else environ
    names = (
        "TILBUDSJEGER_R2_ACCESS_KEY_ID", "TILBUDSJEGER_R2_SECRET_ACCESS_KEY",
        "TILBUDSJEGER_R2_ENDPOINT", "TILBUDSJEGER_R2_BUCKET",
    )
    missing = [name for name in names if not environ.get(name)]
    if missing:
        raise R2ConfigurationError("R2-oppsett mangler: " + ", ".join(missing))
    endpoint = environ[names[2]]
    if not re.fullmatch(r"https://[0-9a-f]{32}\.eu\.r2\.cloudflarestorage\.com/?", endpoint):
        raise R2ConfigurationError("R2-endepunktet må bruke HTTPS og EU-jurisdiksjon.")
    bucket = environ[names[3]]
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket):
        raise R2ConfigurationError("R2-bucketnavnet har ugyldig format.")
    client = boto3.client(
        "s3", endpoint_url=endpoint.rstrip("/"), region_name="auto",
        aws_access_key_id=environ[names[0]], aws_secret_access_key=environ[names[1]],
        # Unngå SDK-ens valgfrie S3-checksumutvidelser. Egne SHA-256-verdier
        # kontrollerer hele databasen og manifestet etter hver opplasting.
        config=Config(signature_version="s3v4", connect_timeout=5, read_timeout=30,
                      retries={"mode": "standard", "max_attempts": 2},
                      request_checksum_calculation="when_required",
                      response_checksum_validation="when_required",
                      s3={"addressing_style": "path"}),
    )
    return client, bucket


class R2Store:
    def __init__(self, client, bucket, *, prefix="v2", max_snapshot_bytes=SNAPSHOT_LIMIT):
        if (not isinstance(prefix, str) or len(prefix) > 180
                or not re.fullmatch(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", prefix)):
            raise ValueError("Ugyldig R2-prefiks.")
        if type(max_snapshot_bytes) is not int or max_snapshot_bytes <= 0:
            raise ValueError("Maksimal snapshotstørrelse må være et positivt heltall.")
        self.client = client
        self.bucket = bucket
        self.prefix = prefix
        self.max_snapshot_bytes = max_snapshot_bytes
        self.latest_key = f"{prefix}/latest.json"

    def _document(self, revision):
        root = f"{self.prefix}/snapshots/{revision.revision}"
        return {
            "format_version": 2, "schema_version": revision.schema_version,
            "schema_sha256": revision.schema_sha256,
            "revision": revision.revision, "previous_revision": revision.previous_revision,
            "snapshot_key": f"{root}/{DATABASE_NAME}",
            "manifest_key": f"{root}/{MANIFEST_NAME}",
            "sha256": revision.sha256, "manifest_sha256": revision.manifest_sha256,
            "size_bytes": revision.size_bytes,
        }

    def _parse_revision(self, payload, etag):
        if not isinstance(payload, dict):
            raise ValueError("Ugyldig R2-peker.")
        revision = payload.get("revision")
        parent = payload.get("previous_revision")
        if (not isinstance(revision, str) or HEX_ID.fullmatch(revision) is None
                or (parent is not None and (not isinstance(parent, str)
                    or HEX_ID.fullmatch(parent) is None or parent == revision))
                or type(payload.get("format_version")) is not int or payload["format_version"] != 2
                or type(payload.get("schema_version")) is not int or payload["schema_version"] < 0
                or not isinstance(payload.get("schema_sha256"), str)
                or HEX_DIGEST.fullmatch(payload["schema_sha256"]) is None
                or type(payload.get("size_bytes")) is not int
                or not 0 < payload["size_bytes"] <= self.max_snapshot_bytes
                or not isinstance(payload.get("sha256"), str)
                or HEX_DIGEST.fullmatch(payload["sha256"]) is None
                or not isinstance(payload.get("manifest_sha256"), str)
                or HEX_DIGEST.fullmatch(payload["manifest_sha256"]) is None
                or not isinstance(etag, str) or not etag):
            raise ValueError("Ugyldig R2-peker eller ETag.")
        result = R2Revision(revision, parent, payload["schema_version"], payload["schema_sha256"],
                            payload["sha256"], payload["manifest_sha256"],
                            payload["size_bytes"], etag)
        if payload != self._document(result):
            raise ValueError("R2-pekeren har feil nøkler eller felt.")
        return result

    def _get_small(self, key):
        response = self.client.get_object(Bucket=self.bucket, Key=key)
        with closing(response["Body"]) as stream:
            content = stream.read(JSON_LIMIT + 1)
        if len(content) > JSON_LIMIT:
            raise ValueError("R2-metadata overskrider størrelsesgrensen.")
        return content, response.get("ETag")

    def read_current(self):
        try:
            content, etag = self._get_small(self.latest_key)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in ("NoSuchKey", "NotFound", "404"):
                return None
            raise
        return self._parse_revision(json.loads(content), etag)

    def _download_file(self, key, destination, limit):
        response = self.client.get_object(Bucket=self.bucket, Key=key)
        with closing(response["Body"]) as stream, Path(destination).open("xb") as output:
            os.fchmod(output.fileno(), 0o600)
            total = 0
            while chunk := stream.read(1024 * 1024):
                total += len(chunk)
                if total > limit:
                    raise ValueError("R2-filen overskrider forventet størrelse.")
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())

    def download(self, revision, destination):
        # Kontroller også revisjoner gitt av bibliotekets kallere.
        revision = self._parse_revision(self._document(revision), revision.etag)
        destination = Path(destination)
        destination.mkdir(mode=0o700)
        document = self._document(revision)
        self._download_file(document["snapshot_key"], destination / DATABASE_NAME,
                            revision.size_bytes)
        self._download_file(document["manifest_key"], destination / MANIFEST_NAME, JSON_LIMIT)
        if _file_digest(destination / MANIFEST_NAME) != revision.manifest_sha256:
            raise ValueError("R2-manifestets SHA-256 stemmer ikke med pekeren.")
        manifest = verify_backup(destination)
        if (manifest["sha256"] != revision.sha256
                or manifest["size_bytes"] != revision.size_bytes
                or manifest["schema_version"] != revision.schema_version
                or manifest["schema_sha256"] != revision.schema_sha256):
            raise ValueError("R2-databasen eller skjemaet stemmer ikke med pekeren.")
        return manifest

    def restore_latest(self, destination):
        revision = self.read_current()
        if revision is None:
            raise MissingState("R2-historikken mangler. Førstegangsopprettelse må være uttrykkelig.")
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / "download"
            self.download(revision, bundle)
            restore_backup(bundle, destination)
        return revision

    def _put_immutable(self, key, path, content_type):
        with Path(path).open("rb") as body:
            try:
                self.client.put_object(
                    Bucket=self.bucket, Key=key, Body=body, ContentLength=Path(path).stat().st_size,
                    ContentType=content_type, IfNoneMatch="*",
                )
            except (ClientError, BotoCoreError) as error:
                if not _recoverable(error):
                    raise
                # Hele fjernkopien kontrolleres før latest kan publiseres.

    def _publish(self, directory, expected):
        directory = Path(directory)
        manifest = verify_backup(directory)
        if manifest["size_bytes"] > self.max_snapshot_bytes:
            raise ValueError("Databasen overskrider konfigurert maksimal snapshotstørrelse.")
        if expected is not None and (manifest["schema_version"] != expected.schema_version
                or manifest["schema_sha256"] != expected.schema_sha256):
            raise ValueError("R2-publisering krever samme databaseskjema som grunnrevisjonen.")
        proposed = R2Revision(
            uuid.uuid4().hex, None if expected is None else expected.revision,
            manifest["schema_version"], manifest["schema_sha256"],
            manifest["sha256"], _file_digest(directory / MANIFEST_NAME), manifest["size_bytes"], "pending",
        )
        document = self._document(proposed)
        self._put_immutable(document["snapshot_key"], directory / DATABASE_NAME,
                            "application/octet-stream")
        self._put_immutable(document["manifest_key"], directory / MANIFEST_NAME,
                            "application/json")
        with tempfile.TemporaryDirectory() as checked:
            self.download(proposed, Path(checked) / "verified")

        condition = {"IfNoneMatch": "*"} if expected is None else {"IfMatch": expected.etag}
        publication_error = None
        try:
            response = self.client.put_object(
                Bucket=self.bucket, Key=self.latest_key,
                Body=_json_bytes(document), ContentType="application/json", **condition,
            )
        except (ClientError, BotoCoreError) as error:
            if not _recoverable(error):
                raise
            publication_error = error
        else:
            # En senere skriver kan allerede ha avløst vår bekreftede revisjon.
            # ETag fra PUT-svaret gjelder revisjonen som faktisk ble publisert.
            etag = response.get("ETag")
            if isinstance(etag, str) and etag:
                return self._parse_revision(document, etag)

        # Et mistet svar kan etterfølges av SDK-retry med 412. Les tilbake.
        try:
            actual = self.read_current()
        except Exception as error:
            raise PublicationUncertain("R2-publiseringens utfall kunne ikke bekreftes.") from error
        if actual is not None and self._document(actual) == document:
            return actual
        if (actual is not None and isinstance(publication_error, ClientError)
                and publication_error.response.get("ResponseMetadata", {}).get("HTTPStatusCode") == 412):
            raise RevisionConflict(
                "Nyeste R2-versjon er endret. Last ned og importer på nytt før nytt forsøk."
            ) from publication_error
        raise PublicationUncertain(
            "R2-publiseringen kunne ikke bekreftes. Snapshotet er bevart."
        ) from publication_error

    def initialize(self, directory):
        if self.read_current() is not None:
            raise RevisionConflict("R2-historikken er allerede opprettet.")
        return self._publish(directory, None)

    def publish(self, directory, expected):
        if not isinstance(expected, R2Revision):
            raise ValueError("Publisering krever revisjonen fra den opprinnelige nedlastingen.")
        expected = self._parse_revision(self._document(expected), expected.etag)
        return self._publish(directory, expected)
