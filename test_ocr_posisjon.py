#!/usr/bin/env python3
"""Diagnosetest: OCR med koordinater for Extra side 1."""
import re
import subprocess
import requests
from collections import defaultdict

API_BASE = "https://api.etilbudsavis.dk/v2"
PAGES_BASE = "https://squid-api.tjek.com/v2/catalogs"
DEALER_ID = "80742m"  # Extra
HEADERS = {
    "User-Agent": "Tilbudsjeger/1.1 (personal grocery offer digest)",
    "Accept": "application/json",
}
TIMEOUT = 40


def get_json(url):
    response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def compact(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def has_before_price(offer):
    value = offer.get("pre_price")
    if value is None or value == "":
        return False
    try:
        return float(str(value).replace(",", ".")) > 0
    except (TypeError, ValueError):
        return bool(compact(value))


def main():
    offers = get_json(f"{API_BASE}/offers?dealer_id={DEALER_ID}&limit=100")
    catalog_ids = list(dict.fromkeys(
        o.get("catalog_id") for o in offers
        if o.get("catalog_id") and not has_before_price(o)
    ))

    if not catalog_ids:
        print("Fant ingen Extra-tilbud uten førpris.")
        return

    selected = None
    selected_offers = []

    # Finn en katalog der side 1 har minst ett tilbud uten førpris.
    for catalog_id in catalog_ids:
        candidates = [
            o for o in offers
            if o.get("catalog_id") == catalog_id
            and not has_before_price(o)
            and str(o.get("catalog_page", "")).strip() == "1"
        ]
        if candidates:
            selected = catalog_id
            selected_offers = candidates
            break

    if not selected:
        print("Fant ingen katalog med tilbud uten førpris på side 1.")
        print("Kataloger undersøkt:", ", ".join(catalog_ids))
        return

    print(f"Valgt Extra-katalog: {selected}")
    print("Tilbud API-et mangler førpris på, side 1:")
    for offer in selected_offers:
        print(" -", compact(offer.get("heading") or offer.get("description"))[:180])

    pages = get_json(f"{PAGES_BASE}/{selected}/pages")
    if isinstance(pages, dict):
        pages = pages.get("pages") or pages.get("items") or []
    if not pages:
        print("Fant ingen sider i katalogen.")
        return

    page = pages[0]
    image_url = page.get("zoom") or page.get("view") or page.get("thumb")
    if not image_url:
        print("Side 1 mangler bilde-URL.")
        return

    response = requests.get(
        image_url,
        headers={
            "User-Agent": HEADERS["User-Agent"],
            "Accept": "image/avif,image/webp,image/*,*/*",
        },
        timeout=TIMEOUT,
    )
    response.raise_for_status()

    filename = "extra_side_1_test.webp"
    with open(filename, "wb") as f:
        f.write(response.content)

    result = subprocess.run(
        [
            "tesseract", filename, "stdout",
            "-l", "nor+eng", "--psm", "11", "tsv",
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    # Samle ord per tekstlinje og behold koordinatene.
    rows = defaultdict(list)
    for line in result.stdout.splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) < 12:
            continue
        try:
            level = int(parts[0])
            conf = float(parts[10])
            left, top, width, height = map(int, parts[6:10])
        except (ValueError, IndexError):
            continue
        word = compact(parts[11])
        if level == 5 and word and conf >= 15:
            key = (int(parts[1]), int(parts[2]), int(parts[3]), int(parts[4]))
            rows[key].append((left, top, width, height, word, conf))

    print("\nOCR-tekst med plassering (x, y, bredde, høyde):")
    ordered = sorted(rows.values(), key=lambda items: (
        min(item[1] for item in items),
        min(item[0] for item in items),
    ))
    for items in ordered:
        items.sort(key=lambda item: item[0])
        text = " ".join(item[4] for item in items)
        x = min(item[0] for item in items)
        y = min(item[1] for item in items)
        right = max(item[0] + item[2] for item in items)
        bottom = max(item[1] + item[3] for item in items)
        print(f"x={x:4d} y={y:4d} w={right-x:4d} h={bottom-y:3d} | {text}")

    print("\nTEST FERDIG. Send hele loggen hit.")


if __name__ == "__main__":
    main()
