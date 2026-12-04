"""Eksporter produktrader og særskilt kildekontrollerte prosentkampanjer."""

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from tilbudsjeger_database_import_v2 import canonical_json
from tilbudsjeger_mobil_export_v1 import DEFAULT_EVIDENCE, build_export as build_products
from tilbudsjeger_mobil_export_v1 import parse_publication_date

DEFAULT_CAMPAIGN_REVIEW = Path(__file__).with_name("mobil_kampanjekontroll_20261204.json")
MONTHS = ("januar", "februar", "mars", "april", "mai", "juni", "juli", "august",
          "september", "oktober", "november", "desember")
WEEKDAYS = ("mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag", "søndag")


def _digest(value):
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _period_statement(start, end):
    return (
        f"Prisene gjelder f.o.m. {WEEKDAYS[start.weekday()]} {start.day}. {MONTHS[start.month - 1]} "
        f"t.o.m. {WEEKDAYS[end.weekday()]} {end.day}. {MONTHS[end.month - 1]} {end.year}"
    )


def build_campaigns(fixture, publication_date, campaign_review):
    """Godkjenn bare oppføringer med egen kontroll mot nøyaktig samme rådata."""
    publication_date = parse_publication_date(publication_date)
    if (campaign_review.get("format_version") != 1
            or campaign_review.get("fixture_canonical_sha256") != _digest(fixture)):
        raise ValueError("Kampanjekontrollen gjelder et annet datasett.")
    offers = []
    identities = set()
    for decision in campaign_review["campaigns"]:
        catalogs = [catalog for catalog in fixture["catalogs"]
                    if catalog["catalog"] == decision["catalog"] and catalog["store"] == decision["store"]]
        if len(catalogs) != 1:
            raise ValueError("Kampanjens katalog eller butikk er endret.")
        pages = [page for page in catalogs[0]["pages"] if page["page"] == decision["page"]]
        if len(pages) != 1:
            raise ValueError("Kampanjens kildeside mangler.")
        candidates = [row for row in pages[0]["raw"]["offers"] if _digest(row) == decision["raw_sha256"]]
        if len(candidates) != 1 or candidates[0] not in pages[0]["unique_candidates"]:
            raise ValueError("Kampanjens rådata er endret eller gjentatt.")
        raw = candidates[0]
        percentage = decision["discount_pct"]
        if (raw["type"] != "campaign" or raw["uncertain"] is not False
                or raw["price"] is not None or raw["before_price"] is not None
                or raw["price_basis"] != "unknown"
                or type(percentage) is not int or not 0 < percentage <= 100
                or raw["discount"] != f"-{percentage}%"
                or raw["discount"] not in raw["evidence"]):
            raise ValueError("Kampanjen mangler en entydig, dokumentert prosentrabatt.")
        start = parse_publication_date(decision["period"]["from"])
        end = parse_publication_date(decision["period"]["to"])
        if (start > end or start.year != end.year or not isinstance(raw["conditions"], list)
                or any(not isinstance(value, str) for value in raw["conditions"])
                or _period_statement(start, end) not in raw["conditions"]):
            raise ValueError("Kampanjeperioden stemmer ikke med kildens datotekst.")
        identity = decision["row_id"]
        if not isinstance(identity, str) or re.fullmatch(r"[0-9a-f]{64}", identity) is None or identity in identities:
            raise ValueError("Kampanjen har ugyldig eller gjentatt identitet.")
        identities.add(identity)
        if not start <= publication_date <= end:
            continue
        offers.append({
            "id": identity, "name": raw["name"], "store": decision["store"],
            "category": decision["category"], "section": "KAMPANJER",
            "priceOre": None, "beforeOre": None, "basis": "unknown",
            "brand": raw["brand"], "variant": None, "package": raw["package"],
            "period": dict(decision["period"]), "conditions": list(raw["conditions"]),
            "history": None, "campaignDiscountPct": percentage,
            "sourceUrl": decision["source"]["pdf_url"] + f"#page={decision['source']['pdf_page']}",
        })
    return offers


def build_export(fixture, publication_date, *, review=None, evidence, campaign_review):
    campaigns = build_campaigns(fixture, publication_date, campaign_review)
    if campaign_review["fixture_sha256"] != evidence["fixture_sha256"]:
        raise ValueError("Produkt- og kampanjekontrollen gjelder ulike kildefiler.")
    document, report = build_products(fixture, publication_date, review=review, evidence=evidence)
    if {offer["id"] for offer in document["offers"]} & {offer["id"] for offer in campaigns}:
        raise ValueError("Kampanjen finnes allerede i produktutvalget.")
    document["offers"].extend(campaigns)
    report.update(
        exported=len(document["offers"]),
        verified_campaigns=len(campaigns),
        stores=dict(Counter(offer["store"] for offer in document["offers"])),
        sections=dict(Counter(offer["section"] for offer in document["offers"])),
    )
    return document, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--evidence", type=Path, default=DEFAULT_EVIDENCE)
    parser.add_argument("--campaign-review", type=Path, default=DEFAULT_CAMPAIGN_REVIEW)
    parser.add_argument("--dato", required=True)
    args = parser.parse_args()
    try:
        if args.output.exists() or args.output.is_symlink():
            raise FileExistsError("Målfilen finnes allerede. Velg en ny filsti.")
        fixture_bytes = args.fixture.read_bytes()
        fixture = json.loads(fixture_bytes)
        evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
        campaign_review = json.loads(args.campaign_review.read_text(encoding="utf-8"))
        digest = hashlib.sha256(fixture_bytes).hexdigest()
        if digest != evidence["fixture_sha256"] or digest != campaign_review["fixture_sha256"]:
            raise ValueError("Kildekontrollen gjelder en annen kildefil.")
        review = json.loads(args.review.read_text(encoding="utf-8")) if args.review else None
        document, report = build_export(fixture, args.dato, review=review, evidence=evidence,
                                        campaign_review=campaign_review)
        serialized = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as output:
            output.write(serialized)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
