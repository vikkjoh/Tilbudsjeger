#!/usr/bin/env python3
"""Legg aktive KIWI-tilbud til den publiserte mobilutgaven.

KIWI-katalogene i Tjek er ikke merket med butikk eller region. Adapteren
beholder derfor alle aktive katalogvarianter, fjerner bare identiske treff og
bruker ikke KI til å fylle inn manglende opplysninger.
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


API = "https://api.etilbudsavis.dk/v2"
CATALOGS = "https://squid-api.tjek.com/v2/catalogs"
DEALER_ID = "257bxm"
STORE = "KIWI"
HEADERS = {"Accept": "application/json", "User-Agent": "Tilbudsjeger/1.2"}
OSLO = ZoneInfo("Europe/Oslo")
ORDER = [
    "Kjøtt og fjørfe",
    "Fisk og sjømat",
    "Frukt og grønt",
    "Meieriprodukter og egg",
    "Brød og bakervarer",
    "Middag og tørrvarer",
    "Frysevarer",
    "Pålegg",
    "Drikkevarer",
    "Snacks og godteri",
    "Husholdning og rengjøring",
    "Personlig pleie",
    "Barn og baby",
    "Dyremat",
    "Øvrige varer",
]


def get_json(url: str, params: dict[str, object] | None = None):
    if params:
        query = "&".join(f"{quote(str(k))}={quote(str(v))}" for k, v in params.items())
        url = f"{url}?{query}"
    with urlopen(Request(url, headers=HEADERS), timeout=40) as response:
        return json.load(response)


def as_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00").replace("+0000", "+00:00"))


def active_catalogs(now: datetime) -> list[dict]:
    offers = []
    seen_pages: set[str] = set()
    for offset in range(0, 5000, 100):
        batch = get_json(
            f"{API}/offers",
            {"dealer_id": DEALER_ID, "limit": 100, "offset": offset},
        )
        if not isinstance(batch, list):
            raise ValueError("KIWI-kilden returnerte et uventet tilbudsformat.")
        signature = hashlib.sha256(
            json.dumps(batch, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        if signature in seen_pages:
            raise ValueError("KIWI-kilden gjentok en tilbudsside.")
        seen_pages.add(signature)
        offers.extend(batch)
        if len(batch) < 100:
            break
    ids = sorted({row.get("catalog_id") for row in offers if row.get("catalog_id")})
    result = []
    for catalog_id in ids:
        metadata = get_json(f"{CATALOGS}/{quote(str(catalog_id), safe='')}")
        start = as_datetime(metadata["run_from"])
        end = as_datetime(metadata["run_till"])
        if start <= now <= end:
            local_start = start.astimezone(OSLO)
            local_end = end.astimezone(OSLO)
            result.append(
                {
                    "id": catalog_id,
                    "metadata": metadata,
                    "offers": [row for row in offers if row.get("catalog_id") == catalog_id],
                    "period": {
                        "from": local_start.date().isoformat(),
                        "to": local_end.date().isoformat(),
                    },
                }
            )
    if not result:
        raise ValueError("Fant ingen aktiv KIWI-katalog.")
    return result


def page_urls(catalog_id: str) -> dict[int, str]:
    pages = get_json(f"{CATALOGS}/{quote(catalog_id, safe='')}/pages")
    if not isinstance(pages, list) or not pages:
        raise ValueError(f"KIWI-katalogen {catalog_id} mangler sider.")
    return {
        number: page.get("zoom") or page.get("view") or page.get("thumb")
        for number, page in enumerate(pages, 1)
        if isinstance(page, dict)
    }


def clean(value: object) -> str:
    return " ".join(str(value or "").split())


def description_parts(row: dict) -> tuple[str | None, str | None, str]:
    quantity = row.get("quantity") or {}
    unit_info = quantity.get("unit") or {}
    unit = clean(unit_info.get("symbol")).lower()
    size_info = quantity.get("size") or {}
    pieces_info = quantity.get("pieces") or {}
    size_from = size_info.get("from")
    size_to = size_info.get("to")
    pieces = pieces_info.get("from")
    description = clean(row.get("description"))
    if size_from is None:
        return None, "unknown", description
    try:
        amount = float(size_from)
    except (TypeError, ValueError):
        return None, "unknown", description
    if size_to is not None and float(size_to) != amount:
        return f"{amount:g}–{float(size_to):g} {unit}", "unknown", description
    if unit in {"kg", "l"} and not pieces or (unit in {"kg", "l"} and int(pieces or 1) == 1):
        return None, unit, description
    if unit in {"kg", "l"} and pieces and int(pieces) > 1:
        return f"{int(pieces)} x {amount:g} {unit}", "package", description
    if unit in {"g", "ml", "cl", "dl"}:
        return f"{amount:g} {unit}", "package", description
    if unit in {"pcs", "stk", "st"}:
        count = int(pieces or amount)
        return f"{count} stk", "piece", description
    return f"{amount:g} {unit}".strip(), "package", description


def category(name: str, description: str) -> str:
    text = f"{name} {description}".casefold()
    rules = [
        ("Frysevarer", r"fryst|frossen|fløteis|pommes frites|pizza"),
        ("Kjøtt og fjørfe", r"ribbe|pinnekjøtt|pølse|medister|sylt|skinke|bacon|roast|salame|speke|porchetta|kjøtt"),
        ("Fisk og sjømat", r"laks|ørret|lutefisk|sild|fisk|sjømat"),
        ("Frukt og grønt", r"potet|kål|gulrot|purre|rødbet|brokkoli|ert|bønne|salat|klementin|appelsin|urter|rosenkål|spisskål|rotmiks|betemiks"),
        ("Meieriprodukter og egg", r"egg|ost|fløte|smør|melange|margarin"),
        ("Brød og bakervarer", r"brød|flatbrød|ur[k]orn"),
        ("Drikkevarer", r"kaffe|cola|julebrus|juice|øl|vørter|munkholm|clausthaler"),
        ("Snacks og godteri", r"sjokolade|marsipan|juleskum|stardust|potetgull|nw*issefest"),
        ("Middag og tørrvarer", r"saus|sennep|sukker|melis|ris|grøtris|lapskaus|majones|sursild|rødbeter|agurk|syltetøy"),
    ]
    for label, pattern in rules:
        if re.search(pattern, text, re.IGNORECASE):
            return label
    return "Øvrige varer"


def unit_price(description: str) -> str | None:
    match = re.search(r"(pr\.?\s*(?:kg|l)\s+[0-9,.]+(?:\s*[-–]\s*[0-9,.]+)?)", description, re.IGNORECASE)
    return match.group(1).replace("pr.", "Pr.") if match else None


def conditions(description: str) -> list[str]:
    result = []
    if re.search(r"\+\s*pant", description, re.IGNORECASE):
        result.append("+ pant")
    if "BILLIG PARTIVARE" in description.upper():
        result.append("Partivare")
    if "EKSTRA PRESSET" in description.upper():
        result.append("Ekstra presset pris")
    return result


def offer_from_raw(row: dict, period: dict, urls: dict[int, str]) -> dict | None:
    pricing = row.get("pricing") or {}
    try:
        price = int(round(float(pricing["price"]) * 100))
    except (KeyError, TypeError, ValueError):
        return None
    if price <= 0:
        return None
    before = pricing.get("pre_price")
    before_ore = None
    if before is not None:
        try:
            value = int(round(float(before) * 100))
            before_ore = value if value > price else None
        except (TypeError, ValueError):
            pass
    name = clean(row.get("heading")) or "Ukjent produkt"
    package, basis, description = description_parts(row)
    page = int(row["catalog_page"]) if str(row.get("catalog_page", "")).isdigit() else None
    source = urls.get(page) if page else None
    data = {
        "store": STORE,
        "name": name,
        "brand": None,
        "package": package,
        "basis": basis,
        "priceOre": price,
        "beforeOre": before_ore,
        "category": category(name, description),
        "section": "FAKTISKE TILBUD" if before_ore else "PRISHISTORIKK",
        "conditions": conditions(description),
        "period": period,
        "sourcePage": page,
        "sourceUrl": source,
        "unitPrice": unit_price(description),
        "history": None,
    }
    identity = json.dumps(
        [data[key] for key in ("store", "name", "package", "basis", "priceOre", "beforeOre", "period")],
        ensure_ascii=False,
        sort_keys=True,
    )
    data["id"] = hashlib.sha256(identity.encode()).hexdigest()
    return data


def collect(now: datetime) -> list[dict]:
    rows = []
    seen: set[str] = set()
    for catalog in active_catalogs(now):
        urls = page_urls(catalog["id"])
        for raw in catalog["offers"]:
            offer = offer_from_raw(raw, catalog["period"], urls)
            if offer and offer["id"] not in seen:
                seen.add(offer["id"])
                rows.append(offer)
    if not rows:
        raise ValueError("KIWI-kilden ga ingen brukbare tilbud.")
    return rows


def sort_key(row: dict):
    category_index = ORDER.index(row["category"]) if row["category"] in ORDER else len(ORDER)
    before = row.get("beforeOre")
    price = row.get("priceOre")
    discount = (before - price) / before if before and price and before > price else -1
    return category_index, -discount, row["name"].casefold(), row["store"]


def append_to_feed(path: Path, now: datetime) -> int:
    feed = json.loads(path.read_text(encoding="utf-8"))
    existing = [row for row in feed.get("offers", []) if row.get("store") != STORE]
    kiwi = collect(now)
    feed["offers"] = sorted(existing + kiwi, key=sort_key)
    edition = feed.setdefault("edition", {})
    period_dates = [row["period"] for row in kiwi]
    edition["from"] = min([edition.get("from", "9999-12-31")] + [p["from"] for p in period_dates])
    edition["to"] = max([edition.get("to", "0000-01-01")] + [p["to"] for p in period_dates])
    edition["isPreview"] = False
    edition["checkedAt"] = now.astimezone().isoformat(timespec="seconds")
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(feed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)
    return len(kiwi)


def main():
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--feed", type=Path, default=Path("mobil-feed/offers.json"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    if args.dry_run:
        rows = collect(now)
        print(f"KIWI: {len(rows)} tilbud fra aktiv(e) katalog(er).")
        print(json.dumps(rows[:3], ensure_ascii=False, indent=2))
        return
    count = append_to_feed(args.feed, now)
    print(f"KIWI: la til {count} tilbud i {args.feed}.")


if __name__ == "__main__":
    main()
