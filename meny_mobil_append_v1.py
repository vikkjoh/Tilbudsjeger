"""Legg dokumenterte MENY-priser fra kundeavisen for Manglerud til mobilutgaven."""
import argparse
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote

from kiwi_mobil_append_v1 import CATALOGS, OSLO, as_datetime, clean, get_json
from kiwi_mobil_append_v2 import OFFERS, order
from test_categories_20261202 import category

DEALER_ID = "4333pm"
MANGLERUD = "fOAr_n6Mu5gzeff9oQ7mR"
IMAGE_BASE = "https://image-transformer-api.tjek.com/"
BRANDS = {name.casefold(): name for name in (
    "Norgården", "TINE", "Gilde", "Leiv Vidar", "Hennig-Olsen", "MENY", "MENYs Kjøkken",
    "Grønn&Frisk", "Garnvik", "Fjordland", "KIMS", "Bringebærlandet", "Epleblomsten",
    "Freia", "Den lille nøttefabrikken", "Klokk & Co", "Unik", "Cevita", "Jacobs Utvalgte",
)}
CATEGORIES = {
    "Drikkevarer": r"juice|eplemost|musserende drikke|fripa",
    "Middag og tørrvarer": r"lasagne|stroganof|pizzadeig",
    "Frysevarer": r"frosne|fløteis",
    "Pålegg": r"roastbiff|spekeskinke",
    "Fisk og sjømat": r"hummer|fiskesuppe",
    "Frukt og grønt": r"pærer|poteter|blåbær|epler",
    "Meieriprodukter og egg": r"vacherin|brie",
    "Kjøtt og fjørfe": r"burger",
    "Husholdning og rengjøring": r"toalettpapir",
    "Snacks og godteri": r"totenflak",
    "Brød og bakervarer": r"skolebolle",
}
SIZE = re.compile(r"^(ca\.?\s*)?((?:\d+\s*[x×]\s*)?\d+(?:[.,]\d+)?(?:\s*[-–]\s*\d+(?:[.,]\d+)?)?)\s*(kg|g|ml|cl|dl|l|stk|ruller)\b", re.I)
UNIT = re.compile(r"\(([\d,.\-– ]+)/(kg|l|stk|100m)\)", re.I)


def ore(value):
    try:
        amount = Decimal(str(value).replace(",", ".")) * 100
        if amount.is_finite() and 0 < amount < 100_000_000 and abs(amount - round(amount)) < Decimal("0.00001"):
            return round(amount)
    except InvalidOperation:
        pass
    return None


def quantity_fields(quantity, size):
    """Tjek angir salgsmengden. 1 kg kilopris kan ha en annen veiledende pakningsvekt."""
    unit = (quantity.get("unit") or {}).get("symbol")
    weight = quantity.get("size") or {}
    pieces = quantity.get("pieces") or {}
    package = None
    if size:
        prefix = "Ca. " if size[1] else ""
        package = prefix + re.sub(r"\s*[x×]\s*", " x ", size[2]).replace("-", "–") + " " + size[3].lower()
    count = pieces.get("from")
    if count != pieces.get("to") or not count:
        return package, "unknown"
    if count == 1 and weight.get("from") == weight.get("to") == 1:
        if unit in ("kg", "l") and (not size or package != f"1 {unit}"):
            return package, unit
        if unit == "pcs" and not package:
            return None, "piece"
    if not package and unit in {"g", "kg", "ml", "cl", "dl", "l", "pcs"}:
        first, last = weight.get("from"), weight.get("to")
        if first and last and 0 < first <= last:
            amount = f"{first:g}" if first == last else f"{first:g}–{last:g}"
            package = (f"{count:g} x " if count > 1 else "") + amount.replace(".", ",") + " " + ("stk" if unit == "pcs" else unit)
    return package, "package" if package else "unknown"


def convert(raw, period, urls):
    pricing = raw.get("pricing") or {}
    price = ore(pricing.get("price"))
    name = clean(raw.get("heading"))
    page = raw.get("catalog_page")
    if raw.get("dealer_id") != DEALER_ID or pricing.get("currency") != "NOK" or not price or not name:
        return None
    if not str(urls.get(page)).startswith(IMAGE_BASE):
        raise ValueError("Mangler gyldig kildeside for MENY")
    before = ore(pricing.get("pre_price"))
    before = before if before and before > price else None
    desc = raw.get("description") or ""
    lines = [clean(line) for line in desc.splitlines() if clean(line)]
    detail = next((line for line in lines if SIZE.match(line) or UNIT.search(line)), "")
    size = SIZE.match(detail)
    package, basis = quantity_fields(raw.get("quantity") or {}, size)
    unit = UNIT.search(detail)
    unit_price = f"Pr. {unit[2].lower()} {unit[1]}" if unit else None
    label = detail[:unit.start()] if unit else detail
    label = re.split(r"\+\s*pant|\*|førpris", label[size.end():] if size else label, flags=re.I)[0]
    parts = [part.strip(" .,") for part in re.split(r",\s+", label) if part.strip(" .,")]
    brand = next((BRANDS[p.casefold()] for p in parts if p.casefold() in BRANDS), None)
    variant = ", ".join(p for p in parts if p.casefold() != (brand or "").casefold()) or None
    if not variant and len(lines) == 1 and len(desc) < 60 and not detail and not re.search(r"pant|medlem|trumf", desc, re.I):
        variant = clean(desc) or None
    conditions = []
    if re.search(r"\bpant\b", desc, re.I):
        conditions.append("+ pant" if re.search(r"\+\s*pant", desc, re.I) else clean(desc))
    if "partivare" in desc.casefold():
        conditions.append("Partivare")
    for line in lines:
        if re.search(r"medlem|trumf|kupong|maks\.?|begrenset|kan ikke|gjelder|forbehold|kun (?:for|ved|i )|ved kjøp|per kunde", line, re.I):
            if line not in conditions:
                conditions.append(line)
    member = bool(re.search(r"medlemspris|kun (?:for )?(?:meny[ +]*|trumf[- ]*)?medlemmer|krever medlemskap", name + " " + desc, re.I))
    group = next((cat for cat, pattern in CATEGORIES.items() if re.search(pattern, name, re.I)), category(name))
    result = dict(store="MENY", name=name, brand=brand, variant=variant, package=package,
                  basis=basis, priceOre=price, beforeOre=before, category=group, conditions=conditions,
                  memberRequired=member, period=period, unitPrice=unit_price, history=None)
    if not before:
        match = re.search(r"\bførpris\s+(\d+,\d{2})\s*[-–]\s*(\d+,\d{2})\b", desc, re.I)
        if match:
            low, high = map(ore, match.groups())
            if low and high and price < low < high:
                result["beforeRangeOre"] = [low, high]
    bundle = re.search(r"\b\d+\s+for\s+\d+(?:,\d+)?\b", name + " " + desc, re.I)
    if bundle:
        result.update(basis="bundle", bundleLabel=bundle[0], section="KAMPANJER", beforeOre=None)
        result.pop("beforeRangeOre", None)
    else:
        result["section"] = "FAKTISKE TILBUD" if before or result.get("beforeRangeOre") else "PRISHISTORIKK"
    identity = json.dumps(result, sort_keys=True, ensure_ascii=False).casefold()
    result["id"] = hashlib.sha256(re.sub(r"\s*/\s*", "/", identity).encode()).hexdigest()
    result.update(catalogId=raw["catalog_id"], sourcePage=page, sourceUrl=urls[page], sourceOfferId=raw["id"])
    image = (raw.get("images") or {}).get("view")
    if isinstance(image, str) and image.startswith(IMAGE_BASE):
        result["imageUrl"] = image
    return result


def active_period(catalog, row, now):
    start = max(as_datetime(item["run_from"]) for item in (catalog, row))
    end = min(as_datetime(item["run_till"]) for item in (catalog, row))
    if start <= now < end:
        return {"from": start.astimezone(OSLO).date().isoformat(),
                "to": (end - timedelta(microseconds=1)).astimezone(OSLO).date().isoformat()}


def catalog_offers(key):
    seen = set()
    for offset in range(0, 5000, 100):
        batch = get_json(OFFERS, {"catalog_id": key, "limit": 100, "offset": offset})
        if not isinstance(batch, list) or len(batch) > 100:
            raise ValueError("Ugyldig side med MENY-tilbud")
        if batch and all(row["id"] in seen for row in batch):
            raise ValueError("Gjentatt tilbudsside fra MENY")
        for row in batch:
            if row["catalog_id"] != key or row["dealer_id"] != DEALER_ID:
                raise ValueError("Feil kundeavis eller kjede i MENY-svar")
            if row.get("store_id") not in (None, MANGLERUD):
                continue
            if row["id"] not in seen:
                seen.add(row["id"])
                yield row
        if len(batch) < 100:
            return
    raise ValueError("Ufullstendig liste med MENY-tilbud")


def collect(now):
    catalogs = get_json(CATALOGS, {"dealer_id": DEALER_ID, "store_id": MANGLERUD})
    result = {}
    for catalog in catalogs:
        if catalog["dealer_id"] != DEALER_ID or not active_period(catalog, catalog, now):
            continue
        if catalog.get("store_id") not in (None, MANGLERUD):
            continue
        if catalog.get("all_stores") is not True and catalog.get("store_id") != MANGLERUD:
            raise ValueError("Kan ikke bekrefte at MENY-avisen gjelder for Manglerud")
        key = catalog["id"]
        pages = get_json(f"{CATALOGS}/{quote(key, safe='')}/pages")
        if not pages or len(pages) != catalog["page_count"]:
            raise ValueError("Ufullstendig sideoversikt for MENY")
        urls = {i: page["zoom"] for i, page in enumerate(pages, 1)}
        count = 0
        for row in catalog_offers(key):
            period = active_period(catalog, row, now)
            if not period:
                continue
            offer = convert(row, period, urls)
            if offer:
                count += 1
                result[offer["id"]] = offer
        print(f"MENY {key} har {count} aktive prisrader, katalogen oppgir {catalog.get('offer_count')} oppføringer")
    if not result:
        raise ValueError("Ingen aktive priser fra MENY Manglerud")
    return list(result.values())


def merge(feed, offers, now):
    if not offers or any(r["store"] != "MENY" for r in offers):
        raise ValueError("Ugyldige MENY-data")
    others = [r for r in feed["offers"] if r["store"] != "MENY"]
    if not others or feed["edition"].get("isPreview"):
        raise ValueError("Mangler publisert mobilutgave")
    edition = dict(feed["edition"])
    edition["checkedAt"] = now.isoformat(timespec="seconds")
    return dict(feed, edition=edition, offers=sorted(others + offers, key=order))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--feed", type=Path, help="Utelat for å kontrollere kilden uten å skrive")
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    rows = collect(now)
    print(len(rows), "unike tilbud fra MENY Manglerud")
    if args.feed:
        feed = merge(json.loads(args.feed.read_text(encoding="utf-8")), rows, now)
        with NamedTemporaryFile("w", dir=args.feed.parent, encoding="utf-8", delete=False) as tmp:
            json.dump(feed, tmp, indent=2, ensure_ascii=False, allow_nan=False)
            tmp.write("\n")
        Path(tmp.name).replace(args.feed)


if __name__ == "__main__":
    main()
