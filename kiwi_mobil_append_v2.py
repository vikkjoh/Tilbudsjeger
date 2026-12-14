"""KIWI for Oslo (Ryen). Bruk dokumentert salgsenhet og skill bonus fra førpris."""
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from kiwi_mobil_append_v1 import (
    CATALOGS, DEALER_ID, ORDER, OSLO, STORE, as_datetime, clean, get_json,
    offer_from_raw, page_urls, sort_key,
)

RYEN = "451e1Gy"
OFFERS = "https://squid-api.tjek.com/v2/offers"
SIZE = re.compile(
    r"\b(?:ca[.,]?\s*)?(?:\d+\s*[x×]\s*)?\d+(?:[.,]\d+)?"
    r"(?:\s*[-–]\s*\d+(?:[.,]\d+)?)?\s*(?:kg|g|liter|l|ml|cl|dl|stk|cm)\b", re.I
)
UNIT = re.compile(r"\bpr\.?\s*(kg|liter|l|stk|bukett|plate|pose|pk|boks)\b\.?", re.I)
BRANDS = set("""Gartner|Folkets|Gilde|First Price|Vilje|Vossakjøt|Stranda|Fiskemannen|Lerøy|Grilstad|Tine|Arla|Bakerens utvalgte|Fersk&Ferdig|Toro|Fjordland|Mills|Mors hjemmebakte|Bjærtnes&Hoel|Grønn&Frisk|Nidar|Freia|Maarud|Hennig-Olsen|Unil|Oskar Sylte|Cevita|Eldorado|Brynild|Cloetta|Haribo|Nora|Idun""".split("|"))
RULES = [
    (6, r"fryst|frossen|fløteis|pommes frites"),
    (9, r"potetgull|sjokolade|marsipan|juleskum|stardust|nissefest|supermix"),
    (8, r"kaffe|cola|brus|juice|øl|munkholm|clausthaler"),
    (5, r"saus|sennep|sukker|melis|grøt|lapskaus|majones|surkål|agurk|syltetøy|stappe|stuing|fløtepotet|juletallerken"),
    (7, r"roastbiff|sylte|prosciutto|jamon|salame|spekeskinke|julestek|porchetta|brie|selbu blå|ost\b"),
    (0, r"ribbe|pinnekjøtt|pølse|medister|skinke|bacon|kjøtt|vossakorv"),
    (1, r"laks|ørret|lutefisk|sild|fisk|sjømat"),
    (2, r"potet|kål|gulrot|purre|rødbet|brokkoli|^erter\b|bønne|salat|klementin|appelsin|urter|rotmiks|betemiks|rødløk"),
    (3, r"^egg\b|fløte|smør|melange|margarin"),
    (4, r"brød"),
]


def details(description):
    size = SIZE.search(description)
    package = re.sub(r"^ca,\s*", "Ca. ", size[0], flags=re.I) if size else None
    if package:
        package = re.sub(r"\bliter\b", "l", package, flags=re.I)
    basis = "package" if package and not package.endswith("cm") else "unknown"
    # «Pr. kg 9,85» er sammenligningspris. «Pr. kg» uten beløp er salgspris.
    for match in UNIT.finditer(description):
        if not re.match(r"\s*\d", description[match.end():]):
            basis = {"kg": "kg", "l": "l", "liter": "l", "stk": "piece",
                     "bukett": "piece"}.get(match[1].lower(), "package")
    rest = description[size.end():] if size else description
    rest = re.split(r"(?i)\bpr\.?\s|BILLIG PARTIVARE|EKSTRA PRESSET|\+\s*pant", rest)[0]
    parts = [s.strip(" .") for s in re.split(r",\s+", rest.strip(" ,.")) if s.strip(" .")]
    brand = next((p for p in parts if p in BRANDS), None)
    variant = ", ".join(p for p in parts if p != brand) or None
    return package, basis, brand, variant


def convert(raw, period, urls):
    if raw.get("dealer_id") != DEALER_ID or (raw.get("pricing") or {}).get("currency") != "NOK":
        return None
    offer = offer_from_raw(raw, period, urls)
    if not offer or not offer["sourceUrl"] or not clean(raw.get("heading")):
        return None
    desc = clean(raw.get("description"))
    package, basis, brand, variant = details(desc)
    name = offer["name"]
    page = offer["sourcePage"]
    catalog = raw["catalog_id"]
    category = next((ORDER[i] for i, pattern in RULES if re.search(pattern, name, re.I)), ORDER[-1])
    if re.search(r"\b(fryst|frossen)\b", desc, re.I):
        category = "Frysevarer"
    offer.update(package=package, basis=basis, brand=brand, variant=variant,
                 category=category, catalogId=catalog)
    # Manuelt kontrollert mot de konkrete sidene i Oslo-avisen, uke 51 2026.
    if catalog == "mkGLVksu":
        if page == 30:
            offer["category"] = "Frysevarer"
        if page in (14, 15, 16, 17) or (page == 1 and name == "MANDELPOTETER"):
            offer["optionalBonus"] = "15 % Trumf-bonus med KIWI PLUSS"
        if page in (23, 26) or (page == 21 and name == "COCA-COLA ZERO"):
            if "+ pant" not in offer["conditions"]:
                offer["conditions"].append("+ pant")
        if (page == 20 and raw["id"] == "-bJ8xTMwI8D94PKpCvYId" and package == "500 g"
                and offer["priceOre"] == 7790 and not offer["beforeOre"]):
            offer.update(beforeRangeOre=[12290, 12900], section="FAKTISKE TILBUD")
    identity = {key: value for key, value in offer.items()
                if key not in ("id", "sourcePage", "sourceUrl", "catalogId")}
    offer["id"] = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return offer


def collect(now):
    result = {}
    catalogs = get_json(CATALOGS, {"dealer_id": DEALER_ID, "store_id": RYEN})
    for catalog in catalogs:
        if catalog["dealer_id"] != DEALER_ID or not (
            as_datetime(catalog["run_from"]) <= now <= as_datetime(catalog["run_till"])
        ):
            continue
        key = catalog["id"]
        urls = page_urls(key)
        seen = set()
        for offset in range(0, 5000, 100):
            batch = get_json(OFFERS, {"catalog_id": key, "limit": 100, "offset": offset})
            if not isinstance(batch, list) or (batch and all(r["id"] in seen for r in batch)):
                raise ValueError("Ugyldig eller gjentatt tilbudsside")
            for raw in batch:
                seen.add(raw["id"])
                if raw["catalog_id"] != key:
                    raise ValueError("Feil katalog i KIWI-svar")
                start = max(as_datetime(r["run_from"]) for r in (catalog, raw))
                end = min(as_datetime(r["run_till"]) for r in (catalog, raw))
                if start <= now <= end:
                    period = {"from": start.astimezone(OSLO).date().isoformat(),
                              "to": end.astimezone(OSLO).date().isoformat()}
                    offer = convert(raw, period, urls)
                    if offer:
                        result.setdefault(offer["id"], offer)
            if len(batch) < 100:
                break
        else:
            raise ValueError("Ufullstendig KIWI-katalog")
    if not result:
        raise ValueError("Ingen aktive KIWI-tilbud for Ryen i Oslo")
    return list(result.values())


def order(row):
    category, discount, name, store = sort_key(row)
    if row.get("beforeRangeOre"):
        discount = row["priceOre"] / row["beforeRangeOre"][0] - 1
    return category, discount, name, store


def merge(feed, now):
    others = [r for r in feed["offers"] if r["store"] != STORE]
    kiwi = collect(now)
    feed["offers"] = sorted(others + kiwi, key=order)
    feed["edition"]["checkedAt"] = now.isoformat(timespec="seconds")
    return feed


if __name__ == "__main__":
    path = Path("mobil-feed/offers.json")
    data = merge(json.loads(path.read_text()), datetime.now(timezone.utc))
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    print(sum(r["store"] == STORE for r in data["offers"]), "KIWI-tilbud fra Oslo")
