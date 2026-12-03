"""Frakoblet eksport av kildekontrollerte tilbud til mobilens JSON-format.

Kildekontrollen gjelder ett bestemt lagret datasett. Alle perioder tolkes som
lokale kalenderdatoer i Europe/Oslo. Eksporten er alltid en forhåndsvisning.
"""

import argparse
import hashlib
import json
import re
import tempfile
from collections import Counter
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from tilbudsjeger_database_import_v2 import canonical_json, import_fixture
from tilbudsjeger_database_v1 import connect
from tilbudsjeger_dublettkontroll_v1 import apply_review, row_fingerprint
from tilbudsjeger_email_preview_v1 import build_preview

DEFAULT_EVIDENCE = Path(__file__).with_name("mobil_kildekontroll_20261203.json")
ROW_ID = re.compile(r"[0-9a-f]{64}")


def parse_publication_date(value):
    """Krev en uttrykkelig Oslo-dato uten implisitt tidssonekonvertering."""
    if type(value) is date:
        return value
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise ValueError("Dato må være en gyldig YYYY-MM-DD-dato i Europe/Oslo.")


def _validate_evidence(fixture, evidence):
    digest = hashlib.sha256(canonical_json(fixture).encode("utf-8")).hexdigest()
    if (not isinstance(evidence, dict) or type(evidence.get("format_version")) is not int
            or evidence["format_version"] != 1
            or evidence.get("fixture_canonical_sha256") != digest):
        raise ValueError("Kildekontrollen gjelder et annet datasett. Nye data krever egen kildekontroll.")
    for field in ("fixture_sha256", "preview_row_sha256"):
        if not isinstance(evidence.get(field), str) or ROW_ID.fullmatch(evidence[field]) is None:
            raise ValueError("Kildekontrollen mangler et gyldig datasettavtrykk.")
    if not isinstance(evidence.get("scope"), str) or not evidence["scope"].strip():
        raise ValueError("Kildekontrollen mangler geografisk omfang.")
    identities = evidence.get("included_row_ids")
    if (not isinstance(identities, list) or not identities
            or any(not isinstance(identity, str) or ROW_ID.fullmatch(identity) is None
                   for identity in identities)
            or len(set(identities)) != len(identities)):
        raise ValueError("Kildekontrollen har ugyldige eller gjentatte rad-ID-er.")
    return set(identities)


def _evidence_rows(preview, evidence, included_ids):
    """Bind hver manuell beslutning til både rad-ID, navn og kildetekst."""
    if row_fingerprint(preview["rows"]) != evidence["preview_row_sha256"]:
        raise ValueError("Kildekontrollen gjelder en annen forhåndsvisning.")
    rows = {row["id"]: row for row in preview["rows"]}
    if not included_ids <= rows.keys():
        raise ValueError("Kildekontrollen refererer til ukjente tilbudsrader.")
    exclusions = evidence.get("excluded_rows")
    variants = evidence.get("variants")
    if not isinstance(exclusions, list) or not isinstance(variants, list):
        raise ValueError("Kildekontrollens utelatelser og varianter må være lister.")
    excluded = set()
    for rule in exclusions:
        if (not isinstance(rule, dict) or not isinstance(rule.get("id"), str)
                or rule["id"] not in rows or rule["id"] in excluded
                or rule["id"] in included_ids or rows[rule["id"]]["name"] != rule.get("name")
                or not isinstance(rule.get("reason"), str) or not rule["reason"].strip()):
            raise ValueError("En manuell utelatelse mangler gyldig radtilknytning eller begrunnelse.")
        excluded.add(rule["id"])
    enriched = {}
    for rule in variants:
        if not isinstance(rule, dict) or not isinstance(rule.get("id"), str):
            raise ValueError("En kontrollert variant mangler rad-ID.")
        identity = rule["id"]
        variant, fragment = rule.get("variant"), rule.get("evidence_fragment")
        if (identity not in included_ids or identity in enriched
                or rows[identity]["name"] != rule.get("name")
                or not isinstance(variant, str) or not variant.strip()
                or not isinstance(fragment, str) or not fragment
                or variant not in fragment or fragment not in (rows[identity]["evidence"] or "")
                or rows[identity]["variant"] not in (None, variant)):
            raise ValueError("En kontrollert variant stemmer ikke med den dokumenterte raden.")
        enriched[identity] = variant
    return excluded, enriched


def _pruning_reasons(row, publication_date, included_ids, excluded_ids, pending_ids):
    reasons = list(row["review_reasons"])
    if row["id"] not in included_ids:
        reasons.append("outside_snapshot_selection")
    if row["id"] in excluded_ids:
        reasons.append("manual_material_review")
    if row["source"] != "vision":
        reasons.append("unverified_source")
    if row["id"] in pending_ids:
        reasons.append("unresolved_duplicate")
    if row["history_status"] not in ("missing", "available"):
        reasons.append("history_requires_review")
    if row["currency"] != "NOK":
        reasons.append("missing_or_unsupported_currency")
    if type(row["price_ore"]) is not int or row["price_ore"] <= 0:
        reasons.append("invalid_price")
    if row["basis"] not in ("package", "piece", "kg", "l"):
        reasons.append("undocumented_price_basis")
    if row["basis"] == "package" and (not isinstance(row["package"], str) or not row["package"].strip()):
        reasons.append("missing_package")
    if row["membership"]:
        reasons.append("membership_requires_review")
    if row["section"] == "FAKTISKE TILBUD":
        if (type(row["before_ore"]) is not int or row["before_ore"] <= row["price_ore"]
                or row["before_discount_pct"] is None):
            reasons.append("unverified_before_price_discount")
    elif row["section"] != "PRISHISTORIKK" or row["before_ore"] is not None:
        reasons.append("unsupported_snapshot_section")
    period = row["period"]
    try:
        start = parse_publication_date(period["from"])
        end = parse_publication_date(period["to"])
    except (TypeError, KeyError, ValueError):
        reasons.append("missing_or_invalid_period")
    else:
        if start > end:
            reasons.append("missing_or_invalid_period")
        elif not start <= publication_date <= end:
            reasons.append("outside_validity")
    return sorted(set(reasons))


def _viewer_row(row, variant):
    conditions = row["conditions"]
    if conditions is None:
        conditions = []
    elif isinstance(conditions, str):
        conditions = [conditions]
    elif not isinstance(conditions, list) or any(not isinstance(value, str) for value in conditions):
        raise ValueError("Tilbudsvilkårene må være dokumentert tekst.")
    item = {
        "id": row["id"], "name": row["name"], "store": row["store"],
        "category": row["category"], "section": row["section"],
        "priceOre": row["price_ore"], "beforeOre": row["before_ore"], "basis": row["basis"],
        "brand": row["brand"], "variant": variant, "package": row["package"],
        "period": dict(row["period"]), "conditions": list(conditions), "history": None,
    }
    if row["unit_price"]:
        item["unitPrice"] = row["unit_price"]
    if row["history"] is not None:
        if row["history_status"] != "available":
            raise ValueError("Historisk sammenligning krever dokumentert historikk.")
        item["history"] = {
            "previous_price_ore": row["history"]["previous_price_ore"],
            "change_pct": row["history"]["change_pct"],
        }
    return item


def build_export(fixture, publication_date, *, review=None, evidence):
    """Returner visnings-JSON og kontrollrapport fra en ny midlertidig database.

    En inkludert rad må også passere alle selvstendige kilde-, pris-, periode-
    og vurderingskontroller. Kildekontrollen gir bare adgang til forhåndsvisning.
    """
    publication_date = parse_publication_date(publication_date)
    included_ids = _validate_evidence(fixture, evidence)
    scopes = {catalog["catalog"]: evidence["scope"] for catalog in fixture["catalogs"]}
    with tempfile.TemporaryDirectory() as temporary, closing(connect(Path(temporary) / "mobile.sqlite3")) as db:
        import_fixture(db, fixture, scopes)
        preview = build_preview(fixture, db, scopes)
        excluded_ids, variants = _evidence_rows(preview, evidence, included_ids)
        if review is not None:
            if (not isinstance(review, dict) or review.get("fixture_sha256") != evidence["fixture_sha256"]
                    or review.get("scope") != evidence["scope"]):
                raise ValueError("Dublettkontrollen gjelder et annet datasett eller omfang.")
            preview = apply_review(preview, review)
        pending_ids = {item["row_id"] for item in preview.get("duplicate_review_queue", ())}
        pruning = Counter()
        offers = []
        for row in preview["rows"]:
            reasons = _pruning_reasons(row, publication_date, included_ids, excluded_ids, pending_ids)
            if reasons:
                pruning.update(reasons)
                continue
            offers.append(_viewer_row(row, variants.get(row["id"], row["variant"])))
    if not offers:
        raise ValueError("Ingen kildekontrollerte tilbud er gyldige på valgt Oslo-dato.")
    monday = publication_date - timedelta(days=publication_date.weekday())
    document = {
        "edition": {"label": f"Uke {publication_date.isocalendar().week}",
                    "from": monday.isoformat(), "to": (monday + timedelta(days=6)).isoformat(),
                    "isPreview": True},
        "offers": offers,
    }
    report = {
        "date": publication_date.isoformat(), "timezone": "Europe/Oslo", "mode": "preview",
        "review_applied": review is not None, "fixture_sha256": evidence["fixture_sha256"],
        "preview_rows": len(preview["rows"]), "exported": len(offers),
        "stores": dict(Counter(item["store"] for item in offers)),
        "sections": dict(Counter(item["section"] for item in offers)),
        "pruning_reasons": dict(sorted(pruning.items())),
    }
    return document, report


def main():
    parser = argparse.ArgumentParser(description="Eksporter kontrollerte tilbud til en ny mobil-JSON-fil.")
    parser.add_argument("fixture", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--evidence", type=Path, default=DEFAULT_EVIDENCE)
    parser.add_argument("--dato", required=True, help="Publiseringsdato YYYY-MM-DD i Europe/Oslo.")
    args = parser.parse_args()
    try:
        if args.output.exists() or args.output.is_symlink():
            raise FileExistsError("Målfilen finnes allerede. Velg en ny filsti.")
        fixture_bytes = args.fixture.read_bytes()
        fixture = json.loads(fixture_bytes)
        evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
        if not isinstance(evidence, dict) or hashlib.sha256(fixture_bytes).hexdigest() != evidence.get("fixture_sha256"):
            raise ValueError("Kildekontrollen gjelder en annen kildefil. Nye data krever egen kildekontroll.")
        review = json.loads(args.review.read_text(encoding="utf-8")) if args.review else None
        document, report = build_export(fixture, args.dato, review=review, evidence=evidence)
        serialized = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as output:
            output.write(serialized)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
