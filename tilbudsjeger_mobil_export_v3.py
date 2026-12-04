"""Eksporter tilbudene fra side 2 i Extras uke 49-avis sammen med tidligere kontrollerte tilbud."""

import argparse
import hashlib
import json
import re
from collections import Counter
from decimal import Decimal
from pathlib import Path

from tilbudsjeger_mobil_export_v1 import DEFAULT_EVIDENCE, parse_publication_date
from tilbudsjeger_mobil_export_v2 import DEFAULT_CAMPAIGN_REVIEW, _digest, _period_statement
from tilbudsjeger_mobil_export_v2 import build_export as build_previous

DEFAULT_PAGE_REVIEW = Path(__file__).with_name("mobil_sidekontroll_20261204.json")


def _ore(value):
    if not isinstance(value, str) or re.fullmatch(r"\d+,\d{2}", value) is None:
        raise ValueError("Enkeltprisen må være et dokumentert kronebeløp.")
    return int(Decimal(value.replace(",", ".")) * 100)


def _display_fields(kind, rows):
    raw = rows[0]
    common = {"name": raw["name"], "brand": raw["brand"], "package": raw["package"],
              "priceOre": None, "beforeOre": None, "basis": "unknown", "conditions": []}
    if kind == "price_range":
        if (len(rows) != 1 or raw["type"] != "campaign" or raw["price_basis"] != "stk"
                or re.fullmatch(r"\d+,\d{2}-\d+,\d{2}", raw["before_price"] or "") is None
                or raw["discount"] != "Spar fra kr 17,00" or raw["conditions"] != "Utvalget kan variere."):
            raise ValueError("Sjokoladegruppens prisgrunnlag er endret.")
        common.update(section="KAMPANJER", priceOre=_ore(raw["price"]), basis="piece",
                      beforePriceText=raw["before_price"].replace("-", "–") + " kr",
                      savingsText="Spar fra 17,00 kr", unitPrice=raw["unit_price"],
                      conditions=[raw["conditions"]])
    elif kind == "weight_price":
        if len(rows) != 1 or raw["type"] != "product" or raw["price_basis"] != "kg" or raw["conditions"]:
            raise ValueError("Kiloprisen har endrede vilkår.")
        price, before = _ore(raw["price"]), _ore(raw["before_price"])
        if not 0 < price < before:
            raise ValueError("Kiloprisrabatten mangler dokumentert førpris.")
        common.update(section="FAKTISKE TILBUD", priceOre=price, beforeOre=before,
                      basis="kg", unitPrice=raw["unit_price"])
    elif kind == "member_percentage":
        if (len(rows) != 1 or raw["type"] != "campaign" or raw["price"] is not None
                or raw["before_price"] is not None or raw["discount"] != "-30%"
                or raw["conditions"] != "coop MEDLEMS-KUPP! Ikke-medlem? Se hyllepris"):
            raise ValueError("Medlemskampanjens dokumentasjon er endret.")
        common.update(section="MEDLEMSFORDELER", memberRequired=True, campaignDiscountPct=30,
                      conditions=["Coop-medlemspris", "Ikke-medlem? Se hyllepris"])
    elif kind == "member_variant_group":
        if (len(rows) != 2 or {row["package"] for row in rows} != {"500 g", "500 ml"}
                or len({row["evidence"] for row in rows}) != 1
                or "500 g/500 ml. Pr pk/flaske. Pr kg/l 50,00. Ikke medlem: 32,90/36,90" not in raw["evidence"]
                or any(row["type"] != "product" or row["price"] != "25,00"
                       or row["before_price"] is not None or row["price_basis"] != "stk"
                       or "coop MEDLEM" not in (row["conditions"] or "") for row in rows)):
            raise ValueError("Melange-gruppens felles medlemspris er endret.")
        common.update(name="Melange margarin/flytende margarin", package="500 g / 500 ml",
                      section="MEDLEMSFORDELER", memberRequired=True, priceOre=_ore(raw["price"]),
                      basis="piece", unitPrice="Pr kg/l 50,00", conditions=["Coop-medlemspris", "Pr pk/flaske"],
                      nonMemberPriceText="32,90/36,90 kr, avhengig av variant")
    else:
        raise ValueError("Tilbudstypen mangler egen kildekontroll.")
    return common


def build_page_offers(fixture, publication_date, page_review):
    publication_date = parse_publication_date(publication_date)
    if page_review.get("format_version") != 1 or page_review.get("fixture_canonical_sha256") != _digest(fixture):
        raise ValueError("Sidekontrollen gjelder et annet datasett.")
    catalogs = [catalog for catalog in fixture["catalogs"]
                if catalog["catalog"] == page_review["catalog"] and catalog["store"] == page_review["store"]]
    if len(catalogs) != 1:
        raise ValueError("Sidekontrollens katalog mangler.")
    pages = {page["page"]: page for page in catalogs[0]["pages"]}
    start = parse_publication_date(page_review["period"]["from"])
    end = parse_publication_date(page_review["period"]["to"])
    cover = pages[page_review["period_source_page"]]
    period_evidence = _period_statement(start, end)
    if (start > end or start.year != end.year or _digest(cover["raw"]) != page_review["period_raw_sha256"]
            or not any(period_evidence in (row.get("conditions") or []) for row in cover["raw"]["offers"])):
        raise ValueError("Perioden stemmer ikke med den kontrollerte avisforsiden.")
    rows_by_digest = {_digest(row): row for row in pages[page_review["page"]]["raw"]["offers"]}
    identities, used_rows, offers = set(), set(), []
    for decision in page_review["offers"]:
        keys = decision["raw_sha256"]
        if len(set(keys)) != len(keys) or used_rows & set(keys) or not set(keys) <= rows_by_digest.keys():
            raise ValueError("Sidekontrollen har ukjente eller gjentatte kilderader.")
        rows = [rows_by_digest[key] for key in keys]
        if any(row.get("uncertain") is not False for row in rows):
            raise ValueError("En usikker kilderad krever ny kontroll.")
        used_rows.update(keys)
        identity = decision["row_id"]
        if re.fullmatch(r"[0-9a-f]{64}", identity) is None or identity in identities:
            raise ValueError("Sidekontrollen har ugyldig eller gjentatt identitet.")
        identities.add(identity)
        offer = _display_fields(decision["kind"], rows)
        if not start <= publication_date <= end:
            continue
        offer.update(id=identity, store=page_review["store"], category=decision["category"],
                     variant=None, period=dict(page_review["period"]), history=None,
                     sourceUrl=page_review["source"]["pdf_url"] + f"#page={page_review['source']['pdf_page']}")
        offers.append(offer)
    if used_rows != rows_by_digest.keys():
        raise ValueError("Sidekontrollen mangler tilbud fra den kontrollerte siden.")
    return offers


def build_export(fixture, publication_date, *, review=None, evidence, campaign_review, page_review):
    extra_offers = build_page_offers(fixture, publication_date, page_review)
    if page_review["fixture_sha256"] != evidence["fixture_sha256"]:
        raise ValueError("Sidekontrollen gjelder en annen kildefil.")
    document, report = build_previous(fixture, publication_date, review=review, evidence=evidence,
                                      campaign_review=campaign_review)
    if {offer["id"] for offer in document["offers"]} & {offer["id"] for offer in extra_offers}:
        raise ValueError("Et godkjent tilbud finnes allerede i utvalget.")
    document["offers"].extend(extra_offers)
    report.update(exported=len(document["offers"]), reviewed_page_offers=len(extra_offers),
                  stores=dict(Counter(offer["store"] for offer in document["offers"])),
                  sections=dict(Counter(offer["section"] for offer in document["offers"])))
    return document, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--evidence", type=Path, default=DEFAULT_EVIDENCE)
    parser.add_argument("--campaign-review", type=Path, default=DEFAULT_CAMPAIGN_REVIEW)
    parser.add_argument("--page-review", type=Path, default=DEFAULT_PAGE_REVIEW)
    parser.add_argument("--dato", required=True)
    args = parser.parse_args()
    try:
        if args.output.exists() or args.output.is_symlink():
            raise FileExistsError("Målfilen finnes allerede. Velg en ny filsti.")
        fixture_bytes = args.fixture.read_bytes()
        fixture = json.loads(fixture_bytes)
        evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
        campaign_review = json.loads(args.campaign_review.read_text(encoding="utf-8"))
        page_review = json.loads(args.page_review.read_text(encoding="utf-8"))
        digest = hashlib.sha256(fixture_bytes).hexdigest()
        if any(control["fixture_sha256"] != digest for control in (evidence, campaign_review, page_review)):
            raise ValueError("Kildekontrollen gjelder en annen kildefil.")
        review = json.loads(args.review.read_text(encoding="utf-8")) if args.review else None
        document, report = build_export(fixture, args.dato, review=review, evidence=evidence,
                                        campaign_review=campaign_review, page_review=page_review)
        serialized = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as output:
            output.write(serialized)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
