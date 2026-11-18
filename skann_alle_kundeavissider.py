#!/usr/bin/env python3
"""Skanner bare kundeavissider der API-et mangler førpris."""
import re
import subprocess
import requests

API_BASE = "https://api.etilbudsavis.dk/v2"
PAGES_BASE = "https://squid-api.tjek.com/v2/catalogs"
STORES = {"REMA 1000": "faa0Ym", "Extra": "80742m"}
HEADERS = {
    "User-Agent": "Tilbudsjeger/1.1 (personal grocery offer digest)",
    "Accept": "application/json",
}
TIMEOUT = 40
PRICE_WORDS = re.compile(
    r"førpris|før pris|forpris|førpr|spar|%|"
    r"\b\d{1,3}[,.]\d{2}\b",
    re.IGNORECASE,
)


def get_json(url):
    response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def compact(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def has_before_price(offer):
    """Returnerer True bare når API-et faktisk har en førpris."""
    value = offer.get("pre_price")
    if value is None or value == "":
        return False
    try:
        return float(str(value).replace(",", ".")) > 0
    except (TypeError, ValueError):
        return bool(compact(value))


def main():
    total_pages = 0
    scanned_pages = 0

    for store, dealer_id in STORES.items():
        print(f"\n{'=' * 18} {store} {'=' * 18}", flush=True)
        try:
            offers = get_json(
                f"{API_BASE}/offers?dealer_id={dealer_id}&limit=100"
            )
            catalog_ids = list(dict.fromkeys(
                o.get("catalog_id") for o in offers if o.get("catalog_id")
            ))

            if not catalog_ids:
                print("Fant ingen katalog-ID-er i tilbudene.")
                continue

            for catalog_id in catalog_ids:
                catalog_offers = [
                    o for o in offers if o.get("catalog_id") == catalog_id
                ]
                missing = [
                    o for o in catalog_offers if not has_before_price(o)
                ]

                # Bare sider der minst ett tilbud mangler førpris.
                target_pages = {}
                for offer in missing:
                    try:
                        page_no = int(offer.get("catalog_page"))
                    except (TypeError, ValueError):
                        continue
                    if page_no > 0:
                        target_pages.setdefault(page_no, []).append(offer)

                if not target_pages:
                    print(
                        f"\nKatalog {catalog_id}: Ingen tilbud uten førpris "
                        "med gyldig sidetall."
                    )
                    continue

                pages = get_json(f"{PAGES_BASE}/{catalog_id}/pages")
                if isinstance(pages, dict):
                    pages = pages.get("pages") or pages.get("items") or []
                if not isinstance(pages, list):
                    print("Uventet format fra /pages:", type(pages).__name__)
                    continue

                total_pages += len(pages)
                print(
                    f"\nKatalog {catalog_id}: {len(pages)} sider totalt, "
                    f"{len(target_pages)} sider å OCR-lese, "
                    f"{len(missing)} tilbud uten førpris.",
                    flush=True,
                )

                for page_no in sorted(target_pages):
                    if page_no > len(pages):
                        print(f"Side {page_no}: sidetallet finnes ikke i katalogen.")
                        continue

                    page = pages[page_no - 1]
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
                    scanned_pages += 1

                    print(f"\n--- SIDE {page_no}/{len(pages)} ---")
                    print("API-tilbud uten førpris:")
                    for offer in target_pages[page_no]:
                        title = compact(
                            offer.get("heading") or offer.get("description")
                        )
                        print("  -", title[:180])

                    lines = [compact(line) for line in result.stdout.splitlines()]
                    hits = []
                    for i, line in enumerate(lines):
                        if line and PRICE_WORDS.search(line):
                            for candidate in lines[max(0, i - 1):min(len(lines), i + 2)]:
                                if candidate and candidate not in hits:
                                    hits.append(candidate)

                    if hits:
                        print("OCR-linjer med mulige priser:")
                        for line in hits[:45]:
                            print("  ", line[:240])
                    else:
                        print("Ingen tydelige prislinjer funnet.")

        except Exception as exc:
            print(f"FEIL for {store}: {type(exc).__name__}: {exc}", flush=True)

    print(
        f"\nFERDIG: OCR leste {scanned_pages} sider av "
        f"{total_pages} katalogsider som ble hentet.",
        flush=True,
    )


if __name__ == "__main__":
    main()
