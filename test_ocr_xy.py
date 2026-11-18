#!/usr/bin/env python3
"""Tester om x- og y-koordinater skiller prisblokker bedre enn ren nærhet."""
import re
import subprocess
import requests
from collections import defaultdict
from pathlib import Path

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


def ocr_lines(filename):
    result = subprocess.run(
        ["tesseract", filename, "stdout", "-l", "nor+eng", "--psm", "11", "tsv"],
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
            groups[key].append((left, top, width, height, word))
    lines = []
    for words in groups.values():
        words.sort(key=lambda x: x[0])
        x1 = min(w[0] for w in words)
        y1 = min(w[1] for w in words)
        x2 = max(w[0] + w[2] for w in words)
        y2 = max(w[1] + w[3] for w in words)
        lines.append({
            "x": x1, "y": y1, "w": x2-x1, "h": y2-y1,
            "cx": (x1+x2)/2, "cy": (y1+y2)/2,
            "text": " ".join(w[4] for w in words),
        })
    return sorted(lines, key=lambda z: (z["y"], z["x"]))


def main():
    offers = get_json(f"{API_BASE}/offers?dealer_id={DEALER_ID}&limit=100")
    selected_catalog = None
    for cid in dict.fromkeys(
        o.get("catalog_id") for o in offers
        if o.get("catalog_id") and not has_before_price(o)
    ):
        if any(
            o.get("catalog_id") == cid and not has_before_price(o)
            and str(o.get("catalog_page", "")).strip() == "1"
            for o in offers
        ):
            selected_catalog = cid
            break
    if not selected_catalog:
        print("Fant ingen Extra-katalog med manglende førpris på side 1.")
        return

    print(f"Katalog: {selected_catalog} | Extra | side 1")
    pages = get_json(f"{PAGES_BASE}/{selected_catalog}/pages")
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
    filename = "extra_side_1_xy_test.webp"
    Path(filename).write_bytes(r.content)

    lines = ocr_lines(filename)
    before_lines = [z for z in lines if BEFORE_RE.search(z["text"])]
    price_lines = [z for z in lines if PRICE_RE.search(z["text"])]
    product_lines = [
        z for z in lines
        if re.search(
            r"klementin|coca|cola|urge|fanta|sprite|sjokolade|freia|nidar",
            z["text"], re.I
        )
    ]

    print("\nPRODUKTTEKSTER:")
    for z in product_lines:
        print(f"x={z['x']:4d} y={z['y']:4d} midtX={z['cx']:6.1f} | {z['text']}")

    print("\nFØRPRISER OG PRISLINJER:")
    for price in before_lines:
        print(f"\nPRIS: x={price['x']} y={price['y']} midtX={price['cx']:.1f} | {price['text']}")
        ranked = sorted(
            product_lines,
            key=lambda prod: (
                abs(prod["cx"] - price["cx"]) * 1.0
                + abs(prod["cy"] - price["cy"]) * 0.35
            )
        )
        for prod in ranked[:4]:
            dx = abs(prod["cx"] - price["cx"])
            dy = abs(prod["cy"] - price["cy"])
            score = dx + dy * 0.35
            print(
                f"  kandidat score={score:.1f} (x-avstand={dx:.1f}, "
                f"y-avstand={dy:.1f}): {prod['text']}"
            )

    print("\nTEST FERDIG. Send loggen fra steget «Kjør XY-test».")


if __name__ == "__main__":
    main()
