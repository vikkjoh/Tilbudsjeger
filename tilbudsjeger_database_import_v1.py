"""Frakoblet kandidatimport til Database V1 med eksplisitt geografisk omfang.

CLI bruker en midlertidig database. Bibliotekfunksjonen import_fixture kan brukes
med en separat V1-forbindelse. Kampanjer og usikre produkter bevares med rådata.
"""

import argparse
import hashlib
import json
import re
import sqlite3
import tempfile
import unicodedata
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from test_categories_20261202 import build
from test_quality_rules_20261202 import quality
from tilbudsjeger_database_v1 import open_database


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":"))


def _text(value):
    if not isinstance(value, str):
        return ""
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def normalize_package(value):
    """Normaliser bare en entydig, positiv mengde med dokumentert enhet."""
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


def _store_source(db, source, catalog, key, raw, url=None):
    payload = canonical_json(raw)
    db.execute("""
        INSERT INTO source_records (source, catalog, record_key, source_url, raw_json)
        VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING
    """, (source, catalog, key, url, payload))
    return db.execute("""
        SELECT id FROM source_records
        WHERE source = ? AND catalog = ? AND record_key = ? AND raw_json = ?
    """, (source, catalog, key, payload)).fetchone()[0]


def _review(db, source_id, reason, product_id=None):
    existing = db.execute("""
        SELECT id FROM identity_review
        WHERE source_record_id = ? AND candidate_product_id IS ? AND reason = ?
    """, (source_id, product_id, reason)).fetchone()
    if existing is None:
        db.execute("""
            INSERT INTO identity_review (source_record_id, candidate_product_id, reason)
            VALUES (?, ?, ?)
        """, (source_id, product_id, reason))


def _period(api):
    """API-tidsstempler må ha tidssone før omregning til norske datoer."""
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
    except (KeyError, TypeError, ValueError):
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
    # Kontroller størrelsen på nytt med Decimal før kildekoblingen godtas.
    api_package = normalize_package(f"{size.get('from')} {unit}")
    if api_package is None or api_package != normalize_package(row["details"].get("package")):
        return None
    return _period(api)


def _product(db, row, scope):
    details = row["details"]
    # Eksakt kildeidentitet. Kategori og visningstekst kan endres separat.
    alias = canonical_json({
        "name": _text(row["name"]), "brand": _text(details.get("brand")),
        "package": normalize_package(details.get("package")),
        "variant": _text(details.get("variant")),
        "basis": row["price_basis"], "member_only": row["member_only"],
        "conditions": details.get("conditions"),
    })
    source = canonical_json(["candidate-vision-v1", row["store"], scope])
    existing = db.execute("""
        SELECT product_id FROM product_aliases WHERE source = ? AND alias = ?
    """, (source, alias)).fetchone()
    if existing:
        return existing[0]
    product_id = db.execute("""
        INSERT INTO products (display_name, brand, variant, package, category)
        VALUES (?, ?, ?, ?, ?) RETURNING id
    """, (row["name"], details["brand"], details.get("variant"),
          details["package"], row["category"])).fetchone()[0]
    db.execute("INSERT INTO product_aliases VALUES (?, ?, ?)", (source, alias, product_id))
    return product_id


def _store_observation(db, row, store_id, product_id, period, source_ids):
    conditions = canonical_json({"conditions": row["details"].get("conditions")})
    values = (product_id, store_id, *period, row["price_basis"], int(row["member_only"]),
              conditions, row["price_ore"], row["before_price_ore"])
    db.execute("""
        INSERT INTO observations (product_id, store_id, valid_from, valid_through,
            price_basis, member_only, conditions_json, price_ore, before_price_ore)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING
    """, values)
    observation_id = db.execute("""
        SELECT id FROM observations WHERE product_id = ? AND store_id = ?
          AND valid_from = ? AND valid_through = ? AND price_basis = ?
          AND member_only = ? AND conditions_json = ? AND price_ore = ?
          AND before_price_ore IS ?
    """, values).fetchone()[0]
    for source_id in source_ids:
        db.execute("INSERT INTO observation_sources VALUES (?, ?) ON CONFLICT DO NOTHING",
                   (observation_id, source_id))

    # Alle motstridende priser/førpriser bevares med sine respektive kilder.
    conflicts = db.execute("""
        SELECT id FROM observations WHERE product_id = ? AND store_id = ?
          AND valid_from <= ? AND valid_through >= ? AND price_basis = ?
          AND member_only = ? AND conditions_json = ?
          AND (price_ore != ? OR before_price_ore IS NOT ?)
    """, (product_id, store_id, period[1], period[0], row["price_basis"],
          int(row["member_only"]), conditions, row["price_ore"], row["before_price_ore"])).fetchall()
    if conflicts:
        for conflicting_id in [observation_id] + [item[0] for item in conflicts]:
            for (source_id,) in db.execute(
                    "SELECT source_record_id FROM observation_sources WHERE observation_id = ?",
                    (conflicting_id,)).fetchall():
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
    evidence = " ".join(str(value or "") for value in (
        details.get("evidence"), (row.get("matched_api") or {}).get("description")))
    if re.search(r"\b(?:medlem\w*|bonus|pant|app)\b|\b[2-9]\s*for\s*\d", evidence, re.I):
        reasons.append("evidence_conditions_require_review")
    if row["member_only"]:
        reasons.append("membership_requires_review")
    if not isinstance(row["price_ore"], int) or row["price_ore"] <= 0:
        reasons.append("missing_price")
    if row["before_price_ore"] is not None and row["before_price_ore"] <= 0:
        reasons.append("invalid_before_price")
    if _documented_period(row) is None:
        reasons.append("missing_documented_period")
    return reasons


def _store_campaign(db, row, store_id, source_id):
    existing = db.execute(
        "SELECT id FROM campaigns WHERE source_record_id = ? AND store_id = ?",
        (source_id, store_id)).fetchone()
    if existing is None:
        kind = "membership_benefit" if row["section"] == "MEDLEMSFORDELER" else "campaign"
        db.execute("""
            INSERT INTO campaigns (store_id, source_record_id, campaign_type, description)
            VALUES (?, ?, ?, ?)
        """, (store_id, source_id, kind, canonical_json(row["details"])))
    _review(db, source_id, "campaign_period_requires_review")
    if row["details"].get("uncertain"):
        _review(db, source_id, "uncertain_campaign")


def _retain_sources(db, fixture):
    digest = hashlib.sha256(canonical_json(fixture).encode()).hexdigest()
    _store_source(db, "candidate_fixture_v1", "fixture", digest, fixture)
    vision_sources = {}
    api_sources = {}
    for catalog in fixture["catalogs"]:
        catalog_id = catalog["catalog"]
        urls = {record.get("catalog_url") for record in catalog["api_offers"]
                if record.get("catalog_url")}
        url = next(iter(urls)) if len(urls) == 1 else None
        for index, record in enumerate(catalog["api_offers"]):
            source_id = _store_source(db, "tjek_api", catalog_id,
                                      str(record.get("id") or f"index:{index}"), record, url)
            api_sources[(catalog_id, canonical_json(record))] = source_id
        for page in catalog["pages"]:
            page_key = str(page["page"])
            page_source_id = _store_source(db, "vision_page_v1", catalog_id, page_key, page, url)
            if page["raw"].get("unclear"):
                _review(db, page_source_id, "unclear_page_items")
            for index, record in enumerate(page["unique_candidates"]):
                source_id = _store_source(db, "vision", catalog_id,
                                          f"page:{page_key}:item:{index}", record, url)
                key = (catalog_id, page_key, canonical_json(record))
                vision_sources.setdefault(key, []).append(source_id)
    return vision_sources, api_sources


def import_fixture(db, fixture, scopes):
    """Importer atomisk. scopes må angi dokumentert eller eksplisitt ubekreftet omfang.

    Prisobservasjoner krever entydig pakke og merke samt dokumentert API-periode
    fra eksisterende én-til-én-matching. Øvrige rader blir liggende til vurdering.
    En pågående transaksjon hos kalleren beholdes ved suksess og ved feil.
    """
    if db.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise ValueError("Fremmednøkler må være aktivert.")
    if db.execute("PRAGMA user_version").fetchone()[0] != 1:
        raise ValueError("Importen krever Database V1.")
    catalogs = fixture["catalogs"]
    ids = [catalog["catalog"] for catalog in catalogs]
    chains = [catalog["store"] for catalog in catalogs]
    if len(set(ids)) != len(ids) or len(set(chains)) != len(chains):
        raise ValueError("Importer én katalog per kjede om gangen.")
    if any(not isinstance(scopes.get(catalog_id), str) or not scopes[catalog_id].strip()
           for catalog_id in ids):
        raise ValueError("Eksplisitt geografisk omfang mangler.")
    prepared = quality(build(fixture))
    rows = prepared["rows"]
    by_chain = {catalog["store"]: catalog for catalog in catalogs}

    db.execute("SAVEPOINT candidate_import_v1")
    try:
        vision_sources, api_sources = _retain_sources(db, fixture)
        duplicate_keys = {
            (row["store"], str(row["page"]), canonical_json(row["details"]))
            for group in prepared["possible_duplicates"] for row in group
        }
        for row in rows:
            catalog_id = by_chain[row["store"]]["catalog"]
            scope = scopes[catalog_id]
            db.execute("INSERT INTO stores (chain, scope) VALUES (?, ?) ON CONFLICT DO NOTHING",
                       (row["store"], scope))
            store_id = db.execute("SELECT id FROM stores WHERE chain = ? AND scope = ?",
                                  (row["store"], scope)).fetchone()[0]
            if row["source"] == "vision":
                key = (catalog_id, str(row["page"]), canonical_json(row["details"]))
                source_ids = list(vision_sources[key])
                if row.get("matched_api"):
                    source_ids.append(api_sources[(catalog_id, canonical_json(row["matched_api"]))])
            else:
                source_ids = [api_sources[(catalog_id, canonical_json(row["matched_api"]))]]
            if row["section"] in ("KAMPANJER", "MEDLEMSFORDELER"):
                _store_campaign(db, row, store_id, source_ids[0])
                for source_id in source_ids[1:]:
                    _review(db, source_id, "duplicate_campaign_source")
                continue
            reasons = _eligibility(row)
            product_id = None
            if not reasons:
                product_id = _product(db, row, scope)
                _store_observation(db, row, store_id, product_id,
                                   _documented_period(row), source_ids)
            if (row["store"], str(row["page"]), canonical_json(row["details"])) in duplicate_keys:
                reasons.append("possible_duplicate")
            for reason in reasons:
                for source_id in source_ids:
                    _review(db, source_id, reason, product_id)
        report = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                  for table in ("observations", "campaigns", "source_records", "products")}
        report.update(
            rows=len(rows),
            input_vision=sum(len(page["unique_candidates"]) for catalog in catalogs
                             for page in catalog["pages"]),
            input_api=sum(len(catalog["api_offers"]) for catalog in catalogs),
            review_sources=db.execute(
                "SELECT count(DISTINCT source_record_id) FROM identity_review WHERE resolved = 0"
            ).fetchone()[0],
            review_pending=db.execute(
                "SELECT count(*) FROM identity_review WHERE resolved = 0").fetchone()[0],
        )
        db.execute("RELEASE SAVEPOINT candidate_import_v1")
        return report
    except BaseException:
        db.execute("ROLLBACK TO SAVEPOINT candidate_import_v1")
        db.execute("RELEASE SAVEPOINT candidate_import_v1")
        raise


def historical_prices(db, observation_id):
    """Hent entydige priser fra avsluttede kundeavisperioder med samme identitet."""
    current = db.execute("""
        SELECT product_id, store_id, valid_from, valid_through, price_basis,
               member_only, conditions_json FROM observations WHERE id = ?
    """, (observation_id,)).fetchone()
    if current is None:
        raise ValueError("Ukjent prisobservasjon.")
    product_id, store_id, start, end, basis, member, conditions = current
    review_exists = db.execute("""
        SELECT 1 FROM observation_sources os JOIN identity_review r
          ON r.source_record_id = os.source_record_id
        WHERE os.observation_id = ? AND r.resolved = 0
          AND (r.candidate_product_id IS NULL OR r.candidate_product_id = ?) LIMIT 1
    """, (observation_id, product_id)).fetchone()
    overlap_exists = db.execute("""
        SELECT 1 FROM observations other WHERE product_id = ? AND store_id = ?
          AND price_basis = ? AND member_only = ? AND conditions_json = ?
          AND id != ? AND valid_from <= ? AND valid_through >= ? LIMIT 1
    """, (product_id, store_id, basis, member, conditions, observation_id, end, start)).fetchone()
    has_source = db.execute(
        "SELECT 1 FROM observation_sources WHERE observation_id = ? LIMIT 1",
        (observation_id,)).fetchone()
    if review_exists or overlap_exists or not has_source:
        return []
    return [row[0] for row in db.execute("""
        SELECT old.price_ore FROM observations old
        WHERE old.product_id = ? AND old.store_id = ? AND old.valid_through < ?
          AND old.price_basis = ? AND old.member_only = ? AND old.conditions_json = ?
          AND EXISTS (SELECT 1 FROM observation_sources s WHERE s.observation_id = old.id)
          AND NOT EXISTS (
            SELECT 1 FROM observation_sources s JOIN identity_review r
              ON r.source_record_id = s.source_record_id
            WHERE s.observation_id = old.id AND r.resolved = 0
              AND (r.candidate_product_id IS NULL OR r.candidate_product_id = old.product_id)
          )
          AND NOT EXISTS (
            SELECT 1 FROM observations other
            WHERE other.product_id = old.product_id AND other.store_id = old.store_id
              AND other.price_basis = old.price_basis AND other.member_only = old.member_only
              AND other.conditions_json = old.conditions_json AND other.id != old.id
              AND other.valid_from <= old.valid_through AND other.valid_through >= old.valid_from
          )
        ORDER BY old.valid_from, old.valid_through, old.id
    """, (product_id, store_id, start, basis, member, conditions)).fetchall()]


def main():
    parser = argparse.ArgumentParser(description="Test kandidatimport i en midlertidig V1-database.")
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    fixture = json.loads(args.fixture.read_text(encoding="utf-8"))
    scopes = {catalog["catalog"]: "fixture-only:coverage-unverified"
              for catalog in fixture["catalogs"]}
    with tempfile.TemporaryDirectory() as directory:
        with closing(open_database(Path(directory) / "candidate-v1.sqlite3")) as db:
            report = import_fixture(db, fixture, scopes)
            repeated = import_fixture(db, fixture, scopes)
            if report != repeated:
                raise RuntimeError("Gjentatt import endret antall oppføringer.")
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("Integritetskontrollen feilet.")
            if db.execute("PRAGMA foreign_key_check").fetchall():
                raise RuntimeError("Fremmednøkkelkontrollen feilet.")
    print(json.dumps({"mode": "temporary_database", "repeat_import": "pass", **report},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
