"""Frakoblet kandidatimport til det gjeldende connect()-skjemaet i Database V1.

V2 endrer ikke skjema eller eksisterende moduler. Rådata og første
innlesningstid bevares. Kampanjer uten dokumentert periode ligger bare i rådata
og vurderingskøen. CLI tester kun en ny, midlertidig database.
"""

import argparse
import hashlib
import json
import re
import tempfile
import unicodedata
import uuid
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from test_categories_20261202 import build
from test_quality_rules_20261202 import quality
from tilbudsjeger_database_v1 import connect


# Konkret sqlite_schema fra connect()-varianten publisert 3. desember 2026.
# Begge tidligere V1-varianter bruker user_version=1, som alene ikke er nok.
EXPECTED_SCHEMA_SHA256 = "78d3cf35709aa441a18cdc338a59c318f3d981b72781984d1f69f2795e4dbf70"


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":"))


def _text(value):
    if not isinstance(value, str):
        return ""
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def normalize_package(value):
    """Normaliser bare entydig, positiv mengde til gram eller milliliter."""
    match = re.fullmatch(r"\s*(\d+(?:[,.]\d+)?)\s*(kg|g|ml|cl|dl|l)\.?\s*",
                         str(value).casefold())
    if not match:
        return None
    amount = Decimal(match[1].replace(",", "."))
    if amount <= 0:
        return None
    unit = match[2]
    amount *= {"kg": 1000, "g": 1, "ml": 1, "cl": 10, "dl": 100, "l": 1000}[unit]
    return (format(amount.normalize(), "f"), "g" if unit in ("g", "kg") else "ml")


def _guard_database(db):
    for _, name, filename in db.execute("PRAGMA database_list").fetchall():
        if name == "main" and filename:
            path = Path(filename)
            if path.name.casefold() == "offers.sqlite3" or path.resolve().name.casefold() == "offers.sqlite3":
                raise ValueError("offers.sqlite3 skal bevares urørt.")


def _validate_schema(db):
    _guard_database(db)
    if db.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise ValueError("Fremmednøkler må være aktivert.")
    if db.execute("PRAGMA user_version").fetchone()[0] != 1:
        raise ValueError("Importen krever Database V1 med connect()-skjemaet.")
    rows = db.execute("""
        SELECT type, name, tbl_name, sql FROM main.sqlite_schema
        WHERE name NOT GLOB 'sqlite_*'
        ORDER BY type, name, tbl_name, coalesce(sql, '')
    """).fetchall()
    fingerprint = hashlib.sha256(canonical_json(rows).encode("utf-8")).hexdigest()
    if fingerprint != EXPECTED_SCHEMA_SHA256:
        raise ValueError("Database V1 har feil konkret skjema for import V2.")
    tables = {row[1].casefold() for row in rows if row[0] == "table"}
    temporary = db.execute("""
        SELECT type, name, tbl_name FROM sqlite_temp_schema
        WHERE type IN ('table', 'view', 'trigger')
    """).fetchall()
    if any((kind in ("table", "view") and name.casefold() in tables)
           or (kind == "trigger" and target.casefold() in tables)
           for kind, name, target in temporary):
        raise ValueError("Midlertidige objekter skygger for eller endrer Database V1.")


@contextmanager
def _atomic_import(db):
    """Reserver egen skrivetilgang tidlig, og bevar kallerens transaksjon."""
    owns_transaction = not db.in_transaction
    if owns_transaction:
        db.execute("BEGIN IMMEDIATE")
    savepoint = "candidate_import_v2_" + uuid.uuid4().hex
    try:
        db.execute(f"SAVEPOINT {savepoint}")
        try:
            yield
        except BaseException:
            db.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            db.execute(f"RELEASE SAVEPOINT {savepoint}")
            raise
        else:
            db.execute(f"RELEASE SAVEPOINT {savepoint}")
            if owns_transaction:
                db.execute("COMMIT")
    except BaseException:
        if owns_transaction and db.in_transaction:
            db.execute("ROLLBACK")
        raise


def _store_source(db, source, catalog, key, raw, captured_at, scope, url=None):
    payload = canonical_json(raw)
    external_key = canonical_json({
        "catalog": catalog, "record_key": key, "source_url": url, "scope": scope,
        "payload_sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
    })
    # captured_at er første faktiske importtid, ikke en oppdiktet hentetid.
    # BEGIN IMMEDIATE hindrer to egne importer i å opprette samme stabile nøkkel.
    existing = db.execute("""
        SELECT id, payload FROM source_records WHERE source = ? AND external_key = ?
        ORDER BY id
    """, (source, external_key)).fetchall()
    if existing:
        if any(row[1] != payload for row in existing):
            raise ValueError("En stabil kildenøkkel peker på avvikende rådata.")
        return existing[0][0]
    return db.execute("""
        INSERT INTO source_records(source, external_key, payload, captured_at)
        VALUES (?, ?, ?, ?) RETURNING id
    """, (source, external_key, payload, captured_at)).fetchone()[0]


def _review(db, source_id, reason, product_id=None):
    existing = db.execute("""
        SELECT id FROM identity_review
        WHERE source_id = ? AND candidate_product_id IS ? AND reason = ?
    """, (source_id, product_id, reason)).fetchone()
    if existing is None:
        db.execute("""
            INSERT INTO identity_review(source_id, candidate_product_id, reason, status)
            VALUES (?, ?, ?, 'pending')
        """, (source_id, product_id, reason))


def _period(api):
    """API-tidsstempler krever tidssone før omregning til norske datoer."""
    if not api:
        return None
    try:
        start = datetime.fromisoformat(api["run_from"])
        end = datetime.fromisoformat(api["run_till"])
        if start.tzinfo is None or end.tzinfo is None or start > end:
            return None
        oslo = ZoneInfo("Europe/Oslo")
        return (start.astimezone(oslo).date().isoformat(),
                end.astimezone(oslo).date().isoformat())
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def _documented_period(row):
    api = row.get("matched_api")
    if not api:
        return None
    quantity = api.get("quantity") or {}
    size = quantity.get("size") or {}
    pieces = quantity.get("pieces") or {}
    unit = (quantity.get("unit") or {}).get("symbol")
    if size.get("from") != size.get("to") or pieces.get("from") != 1 or pieces.get("to") != 1:
        return None
    api_package = normalize_package(f"{size.get('from')} {unit}")
    if api_package is None or api_package != normalize_package(row["details"].get("package")):
        return None
    return _period(api)


def _product(db, row, scope, captured_at):
    details = row["details"]
    package = normalize_package(details.get("package"))
    alias = canonical_json({
        "name": _text(row["name"]), "brand": _text(details.get("brand")),
        "package": package, "variant": _text(details.get("variant")),
        "basis": row["price_basis"], "member_only": row["member_only"],
        "conditions": details.get("conditions"),
    })
    namespace = canonical_json(["candidate-vision-v2", row["store"], scope])
    existing = db.execute("""
        SELECT product_id FROM product_aliases WHERE namespace = ? AND alias = ?
    """, (namespace, alias)).fetchone()
    if existing:
        return existing[0]
    product_id = db.execute("""
        INSERT INTO products(name, brand, variant, package_amount, package_unit, category, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id
    """, (row["name"], details["brand"], details.get("variant"),
          package[0], package[1], row["category"], captured_at)).fetchone()[0]
    db.execute("INSERT INTO product_aliases(product_id, namespace, alias) VALUES (?, ?, ?)",
               (product_id, namespace, alias))
    return product_id


def _store_observation(db, row, store_id, product_id, period, source_ids, captured_at):
    conditions = canonical_json({"conditions": row["details"].get("conditions")})
    identity = (product_id, store_id, row["price_ore"], "NOK", row["price_basis"],
                int(row["member_only"]), *period, conditions)
    existing = db.execute("""
        SELECT id, before_ore FROM observations
        WHERE product_id = ? AND store_id = ? AND price_ore = ? AND currency = ?
          AND basis = ? AND member_required = ? AND valid_from = ? AND valid_to = ?
          AND conditions = ?
    """, identity).fetchone()
    collision = existing is not None and existing[1] != row["before_price_ore"]
    if existing is None:
        observation_id = db.execute("""
            INSERT INTO observations(product_id, store_id, price_ore, currency, basis,
                member_required, valid_from, valid_to, conditions, source_id, before_ore, observed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id
        """, (*identity, source_ids[0], row["before_price_ore"], captured_at)).fetchone()[0]
    else:
        # UNIQUE omfatter ikke førpris. Behold den opprinnelige typed førprisen,
        # koble nye råkilder til samme observasjon og legg alle berørte i køen.
        observation_id = existing[0]
    for source_id in source_ids:
        db.execute("""
            INSERT INTO observation_sources(observation_id, source_id) VALUES (?, ?)
            ON CONFLICT DO NOTHING
        """, (observation_id, source_id))
    conflicts = db.execute("""
        SELECT id FROM observations WHERE product_id = ? AND store_id = ?
          AND valid_from <= ? AND valid_to >= ? AND currency = 'NOK' AND basis = ?
          AND member_required = ? AND conditions = ?
          AND (price_ore != ? OR before_ore IS NOT ?)
    """, (product_id, store_id, period[1], period[0], row["price_basis"],
          int(row["member_only"]), conditions, row["price_ore"], row["before_price_ore"])).fetchall()
    if collision or conflicts:
        conflicting_ids = {observation_id, *(item[0] for item in conflicts)}
        for conflicting_id in conflicting_ids:
            for (source_id,) in db.execute("""
                    SELECT source_id FROM observations WHERE id = ?
                    UNION SELECT source_id FROM observation_sources WHERE observation_id = ?
                    """, (conflicting_id, conflicting_id)).fetchall():
                _review(db, source_id, "conflicting_price_or_before_price", product_id)
    return observation_id


def _eligibility(row):
    details = row["details"]
    reasons = []
    if row["source"] != "vision" or row["review_required"]:
        reasons.append("source_requires_review")
    if not _text(row["name"]) or _text(details.get("brand")) in ("", "unknown", "ukjent"):
        reasons.append("missing_identity")
    if normalize_package(details.get("package")) is None:
        reasons.append("ambiguous_package")
    if row["price_basis"] != "package":
        reasons.append("unsupported_price_basis")
    if details.get("conditions"):
        reasons.append("conditions_require_review")
    api = row.get("matched_api") or {}
    evidence = " ".join(str(value or "") for value in (
        details.get("evidence"), api.get("description")))
    if re.search(r"\b(?:medlem\w*|bonus|pant|app)\b|\b[2-9]\s*for\s*\d", evidence, re.I):
        reasons.append("evidence_conditions_require_review")
    if row["member_only"]:
        reasons.append("membership_requires_review")
    if type(row["price_ore"]) is not int or row["price_ore"] <= 0:
        reasons.append("missing_price")
    before = row["before_price_ore"]
    if before is not None and (type(before) is not int or before <= 0):
        reasons.append("invalid_before_price")
    currency = (api.get("pricing") or {}).get("currency")
    if currency != "NOK":
        reasons.append("missing_or_unsupported_currency")
    if _documented_period(row) is None:
        reasons.append("missing_documented_period")
    return reasons


def _iso_period(start, end):
    if any(not isinstance(value, str) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is None
           for value in (start, end)):
        return None
    try:
        if date.fromisoformat(start).isoformat() != start or date.fromisoformat(end).isoformat() != end:
            return None
    except ValueError:
        return None
    return (start, end) if start <= end else None


def _campaign_period(row):
    """Godta kun eksplisitte, entydige ISO-datoer for akkurat kampanjeraden."""
    pairs = []
    for document in (row["details"], row):
        if "valid_from" not in document and "valid_to" not in document:
            continue
        period = _iso_period(document.get("valid_from"), document.get("valid_to"))
        if period is None:
            return None
        pairs.append(period)
    return pairs[0] if pairs and len(set(pairs)) == 1 else None


def _store_campaign(db, row, store_id, source_ids):
    period = _campaign_period(row)
    if period is None:
        for source_id in source_ids:
            _review(db, source_id, "campaign_period_requires_review")
    else:
        existing = db.execute("SELECT id FROM campaigns WHERE source_id = ? AND store_id = ?",
                              (source_ids[0], store_id)).fetchone()
        if existing is None:
            kind = "membership_benefit" if row["section"] == "MEDLEMSFORDELER" else "campaign"
            db.execute("""
                INSERT INTO campaigns(store_id, source_id, name, kind, valid_from, valid_to, terms)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (store_id, source_ids[0], row["name"], kind, *period, canonical_json(row["details"])))
    if row["details"].get("uncertain"):
        for source_id in source_ids:
            _review(db, source_id, "uncertain_campaign")
    for source_id in source_ids[1:]:
        _review(db, source_id, "duplicate_campaign_source")
    return period is not None


def _retain_sources(db, fixture, scopes, captured_at):
    digest = hashlib.sha256(canonical_json(fixture).encode("utf-8")).hexdigest()
    fixture_scope = {catalog["catalog"]: scopes[catalog["catalog"]]
                     for catalog in fixture["catalogs"]}
    _store_source(db, "candidate_fixture_v2", "fixture", digest, fixture, captured_at, fixture_scope)
    vision_sources, api_sources = {}, {}
    for catalog in fixture["catalogs"]:
        catalog_id = catalog["catalog"]
        scope = scopes[catalog_id]
        urls = {record.get("catalog_url") for record in catalog["api_offers"]
                if record.get("catalog_url")}
        catalog_url = next(iter(urls)) if len(urls) == 1 else None
        for index, record in enumerate(catalog["api_offers"]):
            source_id = _store_source(db, "tjek_api", catalog_id,
                                      str(record.get("id") or f"index:{index}"), record,
                                      captured_at, scope, record.get("catalog_url") or catalog_url)
            api_sources[(catalog_id, canonical_json(record))] = source_id
        for page in catalog["pages"]:
            page_key = str(page["page"])
            page_source_id = _store_source(db, "vision_page_v2", catalog_id, page_key,
                                          page, captured_at, scope, catalog_url)
            if page["raw"].get("unclear"):
                _review(db, page_source_id, "unclear_page_items")
            for index, record in enumerate(page["unique_candidates"]):
                source_id = _store_source(db, "vision", catalog_id,
                                          f"page:{page_key}:item:{index}", record,
                                          captured_at, scope, catalog_url)
                key = (catalog_id, page_key, canonical_json(record))
                vision_sources.setdefault(key, []).append(source_id)
    return vision_sources, api_sources


def _prepare(fixture):
    prepared = quality(build(fixture))
    rows = list(prepared["rows"])
    signatures = {canonical_json(row) for row in rows}
    # Den eldre kvalitetsnøkkelen utelater blant annet eksplisitt variant og
    # kampanjeperiode. Bare virkelig identiske, komplette rader kan slås sammen.
    # API-matching er allerede gjennomført med opprinnelige én-til-én-krav.
    for row in prepared["exact_duplicates"]:
        signature = canonical_json(row)
        if signature not in signatures:
            rows.append(row)
            signatures.add(signature)
    groups = {}
    for row in rows:
        if row["price_ore"] is not None:
            key = (row["store"], _text(row["name"]), row["price_ore"])
            groups.setdefault(key, []).append(row)
    prepared["rows"] = rows
    prepared["possible_duplicates"] = [group for group in groups.values() if len(group) > 1]
    return prepared


def import_fixture(db, fixture, scopes):
    """Importer lagrede kandidater atomisk med eksplisitt geografisk omfang.

    Egen transaksjon bruker BEGIN IMMEDIATE før kildelesing. En allerede åpen
    transaksjon hos kalleren beholdes både ved suksess og feil. Første importtid
    er faktisk UTC-innlesningstid. Gjenimport beholder kilder, tider og førpris.
    Rapportens campaign_rows og campaign_pending_period gjelder denne importens
    klargjorte rader, mens campaigns teller faktiske, periodiserte databaserader.
    """
    _guard_database(db)
    catalogs = fixture["catalogs"]
    ids = [catalog["catalog"] for catalog in catalogs]
    chains = [catalog["store"] for catalog in catalogs]
    if len(set(ids)) != len(ids) or len(set(chains)) != len(chains):
        raise ValueError("Importer én katalog per kjede om gangen.")
    if any(not isinstance(scopes.get(catalog_id), str) or not scopes[catalog_id].strip()
           for catalog_id in ids):
        raise ValueError("Eksplisitt geografisk omfang mangler.")
    prepared = _prepare(fixture)
    rows = prepared["rows"]
    by_chain = {catalog["store"]: catalog for catalog in catalogs}
    with _atomic_import(db):
        _validate_schema(db)
        captured_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        vision_sources, api_sources = _retain_sources(db, fixture, scopes, captured_at)
        duplicate_keys = {
            (row["store"], str(row["page"]), canonical_json(row["details"]))
            for group in prepared["possible_duplicates"] for row in group
        }
        campaign_rows = campaign_pending_period = 0
        for row in rows:
            catalog_id = by_chain[row["store"]]["catalog"]
            scope = scopes[catalog_id]
            db.execute("INSERT INTO stores(name, region) VALUES (?, ?) ON CONFLICT DO NOTHING",
                       (row["store"], scope))
            store_id = db.execute("SELECT id FROM stores WHERE name = ? AND region = ?",
                                  (row["store"], scope)).fetchone()[0]
            if row["source"] == "vision":
                key = (catalog_id, str(row["page"]), canonical_json(row["details"]))
                source_ids = list(vision_sources[key])
                if row.get("matched_api"):
                    source_ids.append(api_sources[(catalog_id, canonical_json(row["matched_api"]))])
            else:
                source_ids = [api_sources[(catalog_id, canonical_json(row["matched_api"]))]]
            source_ids = list(dict.fromkeys(source_ids))
            if row["section"] in ("KAMPANJER", "MEDLEMSFORDELER"):
                campaign_rows += 1
                if not _store_campaign(db, row, store_id, source_ids):
                    campaign_pending_period += 1
                continue
            reasons = _eligibility(row)
            product_id = None
            if not reasons:
                product_id = _product(db, row, scope, captured_at)
                _store_observation(db, row, store_id, product_id,
                                   _documented_period(row), source_ids, captured_at)
            if (row["store"], str(row["page"]), canonical_json(row["details"])) in duplicate_keys:
                reasons.append("possible_duplicate")
            for reason in reasons:
                for source_id in source_ids:
                    _review(db, source_id, reason, product_id)
        report = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                  for table in ("observations", "campaigns", "source_records", "products")}
        report.update(
            rows=len(rows), campaign_rows=campaign_rows,
            campaign_pending_period=campaign_pending_period,
            input_vision=sum(len(page["unique_candidates"]) for catalog in catalogs
                             for page in catalog["pages"]),
            input_api=sum(len(catalog["api_offers"]) for catalog in catalogs),
            review_sources=db.execute(
                "SELECT count(DISTINCT source_id) FROM identity_review WHERE status != 'resolved'"
            ).fetchone()[0],
            review_pending=db.execute(
                "SELECT count(*) FROM identity_review WHERE status != 'resolved'").fetchone()[0],
        )
    return report


def historical_prices(db, observation_id):
    """Hent entydige priser fra tidligere, avsluttede kundeavisperioder."""
    _validate_schema(db)
    current = db.execute("""
        SELECT product_id, store_id, valid_from, valid_to, currency, basis,
               member_required, conditions, source_id, price_ore FROM observations WHERE id = ?
    """, (observation_id,)).fetchone()
    if current is None:
        raise ValueError("Ukjent prisobservasjon.")
    product_id, store_id, start, end, currency, basis, member, conditions, primary_source, price = current
    if type(price) is not int or price <= 0 or _iso_period(start, end) is None:
        return []
    review_exists = db.execute("""
        SELECT 1 FROM identity_review r
        WHERE (r.source_id = ? OR r.source_id IN (
            SELECT source_id FROM observation_sources WHERE observation_id = ?))
          AND r.status != 'resolved'
          AND (r.candidate_product_id IS NULL OR r.candidate_product_id = ?) LIMIT 1
    """, (primary_source, observation_id, product_id)).fetchone()
    overlap_exists = db.execute("""
        SELECT 1 FROM observations other WHERE product_id = ? AND store_id = ?
          AND currency = ? AND basis = ? AND member_required = ? AND conditions = ?
          AND id != ? AND valid_from <= ? AND valid_to >= ? LIMIT 1
    """, (product_id, store_id, currency, basis, member, conditions, observation_id, end, start)).fetchone()
    has_source = db.execute("SELECT 1 FROM source_records WHERE id = ?", (primary_source,)).fetchone()
    if currency != "NOK" or review_exists or overlap_exists or not has_source:
        return []
    return [row[0] for row in db.execute("""
        SELECT old.price_ore, old.valid_from, old.valid_to FROM observations old
        WHERE old.product_id = ? AND old.store_id = ? AND old.valid_to < ?
          AND typeof(old.price_ore) = 'integer' AND old.price_ore > 0
          AND old.currency = ? AND old.basis = ? AND old.member_required = ? AND old.conditions = ?
          AND EXISTS (SELECT 1 FROM source_records s WHERE s.id = old.source_id)
          AND NOT EXISTS (
            SELECT 1 FROM identity_review r
            WHERE (r.source_id = old.source_id OR r.source_id IN (
                SELECT source_id FROM observation_sources WHERE observation_id = old.id))
              AND r.status != 'resolved'
              AND (r.candidate_product_id IS NULL OR r.candidate_product_id = old.product_id)
          )
          AND NOT EXISTS (
            SELECT 1 FROM observations other
            WHERE other.product_id = old.product_id AND other.store_id = old.store_id
              AND other.currency = old.currency AND other.basis = old.basis
              AND other.member_required = old.member_required AND other.conditions = old.conditions
              AND other.id != old.id AND other.valid_from <= old.valid_to AND other.valid_to >= old.valid_from
          )
        ORDER BY old.valid_from, old.valid_to, old.id
    """, (product_id, store_id, start, currency, basis, member, conditions)).fetchall()
        if _iso_period(row[1], row[2]) is not None]


def main():
    parser = argparse.ArgumentParser(description="Test import V2 i en ny, midlertidig Database V1.")
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    fixture = json.loads(args.fixture.read_text(encoding="utf-8"))
    scopes = {catalog["catalog"]: "fixture-only:coverage-unverified"
              for catalog in fixture["catalogs"]}
    with tempfile.TemporaryDirectory() as directory:
        with closing(connect(Path(directory) / "candidate-v2.sqlite3")) as db:
            report = import_fixture(db, fixture, scopes)
            if import_fixture(db, fixture, scopes) != report:
                raise RuntimeError("Gjentatt import endret antall oppføringer.")
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RuntimeError("Integritetskontrollen feilet.")
            if db.execute("PRAGMA foreign_key_check").fetchall():
                raise RuntimeError("Fremmednøkkelkontrollen feilet.")
    print(json.dumps({"mode": "temporary_database", "repeat_import": "pass", **report},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
