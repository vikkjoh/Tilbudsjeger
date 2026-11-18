#!/usr/bin/env python3
"""Test av OCR-priskobling med tekstlinjer og koordinater. Endrer ingen produksjonsfiler."""
import re
from pathlib import Path
import subprocess
import requests
from collections import defaultdict

API_BASE = "https://api.etilbudsavis.dk/v2"
PAGES_BASE = "https://squid-api.tjek.com/v2/catalogs"
DEALER_ID = "80742m"
HEADERS = {
    "User-Agent": "Tilbudsjeger/1.1 (personal grocery offer digest)",
    "Accept": "application/json",
}
TIMEOUT = 40
PRICE_RE = re.compile(r"\b\d{1,3}[,.]\d{2}(?:\s*[-–/]\s*\d{1,3}[,.]\d{2})?\b")
BEFORE_RE = re.compile(r"før\s*pris|førpris|forpris|førpr", re.I)


def get_json(url):
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def clean(s):
    return re.sub(r"\s+", " ", str(s or "")).strip()


def has_before_price(offer):
    v = offer.get("pre_price")
    if v is None or v == "":
        return False
    try:
        return float(str(v).replace(",", ".")) > 0
    except (TypeError, ValueError):
        return bool(clean(v))


def ocr_lines(filename, psm):
    result = subprocess.run(
        ["tesseract", filename, "stdout", "-l", "nor+eng",
         "--psm", str(psm), "tsv"],
        check=True, capture_output=True, text=True,
    )
    groups = defaultdict(list)
    for raw in result.stdout.splitlines()[1:]:
        p = raw.split("\t")
        if len(p) < 12:
            continue
        try:
            level, conf = int(p[0]), float(p[10])
            left, top, width, height = map(int, p[6:10])
        except (ValueError, IndexError):
            continue
        word = clean(p[11])
        if level == 5 and word and conf >= 10:
            key = (int(p[1]), int(p[2]), int(p[3]), int(p[4]))
            groups[key].append((left, top, width, height, word, conf))

    lines = []
    for words in groups.values():
        words.sort(key=lambda x: x[0])
        x1 = min(w[0] for w in words)
        y1 = min(w[1] for w in words)
        x2 = max(w[0] + w[2] for w in words)
        y2 = max(w[1] + w[3] for w in words)
        lines.append({
            "x": x1, "y": y1, "w": x2-x1, "h": y2-y1,
            "text": " ".join(w[4] for w in words),
        })
    return sorted(lines, key=lambda z: (z["y"], z["x"]))


def main():
    offers = get_json(f"{API_BASE}/offers?dealer_id={DEALER_ID}&limit=100")
    chosen_catalog = None
    chosen_offers = []
    for cid in dict.fromkeys(
        o.get("catalog_id") for o in offers
        if o.get("catalog_id") and not has_before_price(o)
    ):
        found = [
            o for o in offers
            if o.get("catalog_id") == cid
            and not has_before_price(o)
            and str(o.get("catalog_page", "")).strip() == "1"
        ]
        if found:
            chosen_catalog, chosen_offers = cid, found
            break

    if not chosen_catalog:
        print("Fant ingen Extra-katalog med tilbud uten førpris på side 1.")
        return

    print(f"Katalog: {chosen_catalog} | Extra side 1")
    print("API-tilbud på siden:")
    for o in chosen_offers:
        print(" -", clean(o.get("heading") or o.get("description"))[:200])

    pages = get_json(f"{PAGES_BASE}/{chosen_catalog}/pages")
    if isinstance(pages, dict):
        pages = pages.get("pages") or pages.get("items") or []
    page = pages[0]
    url = page.get("zoom") or page.get("view") or page.get("thumb")
    if not url:
        print("Mangler bilde-URL.")
        return

    r = requests.get(url, headers={
        "User-Agent": HEADERS["User-Agent"],
        "Accept": "image/avif,image/webp,image/*,*/*",
    }, timeout=TIMEOUT)
    r.raise_for_status()
    filename = "extra_side_1_koblingstest.webp"
    Path(filename).write_bytes(r.content)

    for psm in (11, 6):
        lines = ocr_lines(filename, psm)
        print(f"\n===== OCR PSM {psm}: alle tekstlinjer =====")
        for line in lines:
            txt = line["text"]
            if (PRICE_RE.search(txt) or BEFORE_RE.search(txt)
                    or re.search(r"coca|cola|sjokolade|freia|nidar|urge|fanta|sprite", txt, re.I)):
                print(
                    f"x={line['x']:4d} y={line['y']:4d} "
                    f"w={line['w']:4d} | {txt}"
                )

        print(f"\n===== Mulige koblinger, PSM {psm} =====")
        product_lines = [
            z for z in lines
            if re.search(r"coca|cola|sjokolade|freia|nidar|urge|fanta|sprite", z["text"], re.I)
        ]
        price_lines = [
            z for z in lines
            if PRICE_RE.search(z["text"]) or BEFORE_RE.search(z["text"])
        ]
        for product in product_lines:
            print(f"\nPRODUKT: {product['text']} (x={product['x']}, y={product['y']})")
            ranked = sorted(
                price_lines,
                key=lambda z: abs(z["y"] - product["y"])
                + 0.12 * abs(z["x"] - product["x"])
            )
            for candidate in ranked[:5]:
                distance = abs(candidate["y"] - product["y"]) + 0.12 * abs(
                    candidate["x"] - product["x"]
                )
                print(
                    f"  mulig pris (avstand {distance:.0f}): "
                    f"x={candidate['x']} y={candidate['y']} | {candidate['text']}"
                )

    print("\nTEST FERDIG. Send loggen fra steget «Kjør koblingstest».")


if __name__ == "__main__":
    main()
