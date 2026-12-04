"""Bygg mobilutgaven fra det kontrollerte uke 49-uttrekket og den leste Øst-avisen."""
import argparse
import csv
import hashlib
import json
import re
from collections import Counter
from decimal import Decimal
from pathlib import Path

from tilbudsjeger_email_preview_v1 import CATEGORY_ORDER

SOURCE = "https://kundeavis.coop.no/aviser/extra/ost/ost-49.pdf"
PDF_SHA256 = "60ac9ba4e5dba3d49d8dd5377234532a366a3129bb38d241015d65413f54997a"
BASE_SHA256 = "85ea9253669a26eed5f36d3997cd7d379d5bec07335d17ff14127591844b55fd"
LEDGER = Path(__file__).with_name("extra_ost_uke49_sidekontroll.csv")
BASIS = {"pakke": "package", "stk": "piece", "kg": "kg", "par": "pair",
         "medlemspris": "piece", "2 for": "bundle", "3 for": "bundle",
         "3 for 2": "unknown", "medlemsrabatt": "unknown", "rabatt": "unknown"}


def fingerprint(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def amount(text):
    value = Decimal(text.replace(",", ".")) * 100
    if value <= 0 or value != int(value):
        raise ValueError(f"Ugyldig kronebeløp {text!r}")
    return int(value)


def card(row):
    page = int(row["side"])
    name, size, kind = row["navn"], row["pakning"], row["prisgrunnlag"]
    price, before = row["pris_eller_prosent"], row["førpris"]
    member = kind.startswith("medlems")
    percent = kind in {"rabatt", "medlemsrabatt"}
    bundle = kind in {"2 for", "3 for", "3 for 2"}
    offer = {
        "id": fingerprint([PDF_SHA256, page, name, size, kind]),
        "store": "Extra", "name": name, "category": CATEGORY_ORDER[int(row["kategori"]) - 1],
        "brand": None, "variant": None, "package": size or None, "basis": BASIS[kind],
        "priceOre": amount(price) if price and not percent else None,
        "beforeOre": amount(before) if before and "–" not in before else None,
        "period": {"from": "2026-11-30", "to": "2027-01-03" if page == 31 else "2026-12-06"},
        "conditions": [row["vilkår"]] if row["vilkår"] else [],
        "history": None, "sourceUrl": f"{SOURCE}#page={page}",
    }
    if member:
        offer["section"] = "MEDLEMSFORDELER"
        offer["memberRequired"] = True
    elif bundle or percent:
        offer["section"] = "KAMPANJER"
    elif before:
        offer["section"] = "FAKTISKE TILBUD"
    else:
        offer["section"] = "PRISHISTORIKK"
    if percent:
        offer["campaignDiscountPct"] = int(price)
    if "–" in before:
        offer["beforePriceText"] = before + " kr"
    if bundle:
        offer["bundleLabel"] = kind if kind == "3 for 2" else f"for {kind[0]} stk"
        single = re.search(r"(?:Én|En (?:pakke|flaske|pose)) koster (\d+,\d{2}) kr", row["vilkår"])
        if single and offer["priceOre"]:
            quantity = int(kind[0])
            saving = quantity * amount(single[1]) - offer["priceOre"]
            if saving > 0:
                kroner = f"{saving // 100},{saving % 100:02d}"
                offer["savingsText"] = f"Du sparer {kroner} kr ved kjøp av {quantity} stk."
    if row["enhetspris"]:
        offer["unitPrice"] = row["enhetspris"]
    return offer


def order(offer):
    current, before = offer["priceOre"], offer["beforeOre"]
    discount = (100 * (before - current) / before if before and current
                else offer.get("campaignDiscountPct", -1))
    return CATEGORY_ORDER.index(offer["category"]), -discount, offer["name"].casefold()


def build(base, pdf):
    if fingerprint(base) != BASE_SHA256 or hashlib.sha256(pdf.read_bytes()).hexdigest() != PDF_SHA256:
        raise ValueError("Kontrollen gjelder mobilutgaven 4. desember og Extras Øst-avis for uke 49.")
    with LEDGER.open(encoding="utf-8", newline="") as source:
        new = [card(row) for row in csv.DictReader(source, delimiter="|")]
    offers = [dict(item) for item in base["offers"]] + new
    previous_pages = {"Coop kokt skinke": 12, "Sunniva presset Cloudy Eple": 12, "Friele frokostkaffe": 18}
    for item in offers:
        if item["store"] == "Extra" and not item.get("sourceUrl"):
            item["sourceUrl"] = f"{SOURCE}#page={previous_pages[item['name']]}"
    if Counter(o["store"] for o in offers) != {"Extra": 125, "REMA 1000": 61}:
        raise ValueError("Antall tilbud avviker fra sidekontrollen.")
    if len({o["id"] for o in offers}) != len(offers):
        raise ValueError("Et tilbud har gjentatt ID.")
    return {**base, "offers": sorted(offers, key=order)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("grunnlag", type=Path, help="Kontrollert V3-mobilutgave for 4. desember 2026")
    parser.add_argument("pdf", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    document = build(json.loads(args.grunnlag.read_text(encoding="utf-8")), args.pdf)
    with args.output.open("x", encoding="utf-8") as target:
        json.dump(document, target, ensure_ascii=False, indent=2)
        target.write("\n")
