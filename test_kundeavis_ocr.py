#!/usr/bin/env python3
"""OCR-test av utvalgte sider fra REMA 1000 og Extra.

Krever at Tesseract er installert, inkludert norsk språkdata:
  sudo apt-get install tesseract-ocr tesseract-ocr-nor
"""
import re
import subprocess
import requests

API_BASE = "https://api.etilbudsavis.dk/v2"
STORES = {"REMA 1000": "faa0Ym", "Extra": "80742m"}
HEADERS = {
    "User-Agent": "Tilbudsjeger/1.1 (personal grocery offer digest)",
    "Accept": "application/json",
}
TIMEOUT = 30


def get_json(url):
    response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def safe_filename(store):
    return re.sub(r"[^a-z0-9]+", "_", store.lower()).strip("_")


def main():
    for store, dealer_id in STORES.items():
        print(f"\n{'=' * 15} {store} {'=' * 15}")
        try:
            offers = get_json(
                f"{API_BASE}/offers?dealer_id={dealer_id}&limit=100"
            )
            offer = next(
                (
                    item for item in offers
                    if item.get("catalog_id")
                    and item.get("catalog_page") is not None
                ),
                None,
            )
            if offer is None:
                print("Fant ikke et tilbud med katalogside.")
                continue

            catalog_id = offer["catalog_id"]
            page_number = int(offer["catalog_page"])
            pages = get_json(
                f"https://squid-api.tjek.com/v2/catalogs/{catalog_id}/pages"
            )
            if isinstance(pages, dict):
                pages = pages.get("pages") or pages.get("items") or []

            page = pages[max(0, min(page_number - 1, len(pages) - 1))]
            image_url = page.get("zoom") or page.get("view") or page.get("thumb")
            if not image_url:
                print("Fant ingen bildeadresse for siden.")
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
                f"ocr_test_{safe_filename(store)}_side_{page_number}.webp"
            )
            with open(filename, "wb") as image_file:
                image_file.write(image_response.content)

            print("Eksempeltilbud:", offer.get("heading", "(uten overskrift)"))
            print("Katalogside:", page_number)
            print("Bilde lagret:", filename)

            result = subprocess.run(
                [
                    "tesseract",
                    filename,
                    "stdout",
                    "-l",
                    "nor+eng",
                    "--psm",
                    "6",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            print("\n--- OCR-TEKST ---")
            print(result.stdout[:12000] or "(Ingen tekst gjenkjent)")
            print("--- SLUTT OCR ---")
        except FileNotFoundError:
            print(
                "Tesseract er ikke installert. Installer med: "
                "sudo apt-get install tesseract-ocr tesseract-ocr-nor"
            )
        except subprocess.CalledProcessError as exc:
            print("Tesseract-feil:", exc.stderr[:2000])
        except Exception as exc:
            print(f"FEIL: {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    main()
