#!/usr/bin/env python3
"""Tester direkte nedlasting av ekte kundeavissider fra Tjek API-et.

Denne filen endrer ikke tilbuds-e-posten eller databasen. Den henter én
kundeavisside fra hver butikk og skriver ut HTTP-status, filtype og størrelse.
"""
import os
import re
import requests

API_BASE = "https://api.etilbudsavis.dk/v2"
STORES = {"REMA 1000": "faa0Ym", "Extra": "80742m"}
HEADERS = {
    "User-Agent": "Tilbudsjeger/1.1 (personal grocery offer digest)",
    "Accept": "application/json",
}
IMAGE_HEADERS = {
    "User-Agent": HEADERS["User-Agent"],
    "Accept": "image/avif,image/webp,image/*,*/*",
}
TIMEOUT = 30


def get_json(url):
    response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def safe_filename(store):
    return re.sub(r"[^a-z0-9]+", "_", store.lower()).strip("_")


def test_store(store, dealer_id):
    print(f"\n--- {store} ---")
    offers = get_json(
        f"{API_BASE}/offers?dealer_id={dealer_id}&limit=100"
    )
    if not isinstance(offers, list):
        raise RuntimeError("Tilbuds-endepunktet returnerte ikke en liste.")

    # Finn et tilbud som har katalog-ID og katalogside.
    offer = next(
        (
            item for item in offers
            if item.get("catalog_id")
            and item.get("catalog_page") is not None
        ),
        None,
    )
    if offer is None:
        print("Fant ikke tilbud med catalog_id og catalog_page.")
        return

    catalog_id = offer["catalog_id"]
    page_number = int(offer["catalog_page"])
    pages_url = (
        f"https://squid-api.tjek.com/v2/catalogs/{catalog_id}/pages"
    )
    pages = get_json(pages_url)

    if isinstance(pages, dict):
        # Tåler at API-et eventuelt pakker listen inn i et objekt.
        pages = pages.get("pages") or pages.get("items") or []

    if not isinstance(pages, list) or not pages:
        print("Katalogets /pages-endepunkt ga ingen sider.")
        return

    page_index = max(0, min(page_number - 1, len(pages) - 1))
    page = pages[page_index]
    print("Eksempeltilbud:", offer.get("heading", "(uten overskrift)"))
    print("Katalogside:", page_number, "av", len(pages))

    # Bruk den signerte URL-en nøyaktig slik API-et returnerte den.
    # Ikke fjern eller endre query-parametere.
    image_url = page.get("zoom") or page.get("view") or page.get("thumb")
    if not image_url:
        print("Fant ingen bilde-URL (zoom/view/thumb) på siden.")
        return

    image_response = requests.get(
        image_url, headers=IMAGE_HEADERS, timeout=TIMEOUT
    )
    print("HTTP-status:", image_response.status_code)
    print("Content-Type:", image_response.headers.get("Content-Type"))
    print("Antall bytes:", len(image_response.content))
    image_response.raise_for_status()

    content_type = image_response.headers.get("Content-Type", "").lower()
    if not content_type.startswith("image/"):
        raise RuntimeError(
            f"Forventet bilde, men fikk Content-Type: {content_type}"
        )

    extension = ".webp" if "webp" in content_type else ".jpg"
    filename = f"catalog_test_{safe_filename(store)}_side_{page_number}{extension}"
    with open(filename, "wb") as image_file:
        image_file.write(image_response.content)
    print("Lagret bildefilen:", filename)
    print("RESULTAT: Kundeavissiden ble lastet ned.")


def main():
    for store, dealer_id in STORES.items():
        try:
            test_store(store, dealer_id)
        except Exception as exc:
            print(f"FEIL for {store}: {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    main()
