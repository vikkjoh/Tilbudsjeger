#!/usr/bin/env python3
"""Skanner alle kundeavissider med Tesseract og viser prisrelaterte OCR-treff."""
import re
import subprocess
import requests

API_BASE = "https://api.etilbudsavis.dk/v2"
STORES = {"REMA 1000": "faa0Ym", "Extra": "80742m"}
HEADERS = {
    "User-Agent": "Tilbudsjeger/1.1 (personal grocery offer digest)",
    "Accept": "application/json",
}
TIMEOUT = 40
PRICE_WORDS = re.compile(
    r"førpris|før pris|forpris|spar|%|pr\.?\s*kg|pr\.?\s*stk|"
    r"\b\d{1,3}[,.]\d{2}\b",
    re.IGNORECASE,
)


def get_json(url):
    response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def compact(text):
    return re.sub(r"\s+", " ", text).strip()


def main():
    for store, dealer_id in STORES.items():
        print(f"\n{'=' * 18} {store} {'=' * 18}")
        try:
            offers = get_json(
                f"{API_BASE}/offers?dealer_id={dealer_id}&limit=100"
            )
            catalog_ids = []
            for offer in offers:
                cid = offer.get("catalog_id")
                if cid and cid not in catalog_ids:
                    catalog_ids.append(cid)

            if not catalog_ids:
                print("Fant ingen katalog-ID-er i tilbudene.")
                continue

            for catalog_id in catalog_ids:
                pages = get_json(
                    f"https://squid-api.tjek.com/v2/catalogs/{catalog_id}/pages"
                )
                if isinstance(pages, dict):
                    pages = pages.get("pages") or pages.get("items") or []
                if not isinstance(pages, list):
                    print("Uventet format fra /pages:", type(pages).__name__)
                    continue

                catalog_offers = [
                    o for o in offers if o.get("catalog_id") == catalog_id
                ]
                print(
                    f"\nKatalog {catalog_id}: {len(pages)} sider, "
                    f"{len(catalog_offers)} tilbud"
                )

                for page_index, page in enumerate(pages):
                    page_no = page_index + 1
                    image_url = (
                        page.get("zoom") or page.get("view") or page.get("thumb")
                    )
                    if not image_url:
                        print(f"Side {page_no}: mangler bilde-URL")
                        continue

                    image_response = requests.get(
                        image_url,
                        headers={
                            "User-Agent": HEADERS["User-Agent"],
                            "Accept": "image/avif,image/webp,image/*,*/*",
                        },
                        timeout=TIMEOUT,
                    )
                    image_response.raise_for_status()
                    filename = (
                        f"scan_{re.sub(r'[^a-z0-9]+', '_', store.lower())}_"
                        f"{catalog_id}_side_{page_no}.webp"
                    )
                    with open(filename, "wb") as image_file:
                        image_file.write(image_response.content)

                    result = subprocess.run(
                        [
                            "tesseract", filename, "stdout",
                            "-l", "nor+eng", "--psm", "6",
                        ],
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                    ocr_text = result.stdout
                    hits = []
                    lines = [compact(line) for line in ocr_text.splitlines()]
                    for i, line in enumerate(lines):
                        if line and PRICE_WORDS.search(line):
                            start = max(0, i - 1)
                            end = min(len(lines), i + 2)
                            for candidate in lines[start:end]:
                                if candidate and candidate not in hits:
                                    hits.append(candidate)

                    page_offers = [
                        compact(str(o.get("heading") or o.get("description") or ""))
                        for o in catalog_offers
                        if str(o.get("catalog_page", "")) == str(page_no)
                    ]

                    print(f"\n--- SIDE {page_no}/{len(pages)} ---")
                    if page_offers:
                        print("API-tilbud på siden:")
                        for title in page_offers:
                            print("  -", title[:180])
                    if hits:
                        print("OCR-linjer med mulige priser:")
                        for line in hits[:35]:
                            print("  ", line[:240])
                    else:
                        print("Ingen tydelige pris-/rabattlinjer funnet.")
        except Exception as exc:
            print(f"FEIL for {store}: {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    main()
