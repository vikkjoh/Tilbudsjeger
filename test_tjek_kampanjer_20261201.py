#!/usr/bin/env python3
"""Read-only diagnostic for Tjek catalog campaign data.

Fetches existing offers for REMA 1000 and Extra, discovers their catalog IDs,
then checks catalog metadata, pages, hotspots and page decorations for text
about campaign ads (e.g. Toro). It does not write to the database or send mail.
"""
import json
import re
import sys
from collections import defaultdict

import requests

OFFERS_API = "https://api.etilbudsavis.dk/v2"
CATALOG_API = "https://squid-api.tjek.com/v2"
STORES = {"REMA 1000": "faa0Ym", "Extra": "80742m"}
HEADERS = {
    "User-Agent": "Tilbudsjeger-campaign-diagnostic/1.0",
    "Accept": "application/json",
}
TIMEOUT = 25
KEYWORDS = re.compile(r"toro|suppe|saus|sauser|gryte|ovnsrett|bearnaise|40\s*%", re.I)


def get_json(url):
    response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def pages_from(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        return payload.get("pages") or payload.get("items") or []
    return []


def find_keyword_strings(value, path="$", found=None):
    if found is None:
        found = []
    if isinstance(value, dict):
        for key, child in value.items():
            find_keyword_strings(child, f"{path}.{key}", found)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            find_keyword_strings(child, f"{path}[{index}]", found)
    elif isinstance(value, str) and KEYWORDS.search(value):
        found.append((path, value[:350].replace("\n", " ")))
    return found


def main():
    catalog_sources = defaultdict(lambda: defaultdict(list))
    errors = []

    for store, dealer_id in STORES.items():
        print(f"\n=== {store}: offers ===")
        offset = 0
        total = 0
        while True:
            url = f"{OFFERS_API}/offers?dealer_id={dealer_id}&limit=100&offset={offset}"
            try:
                data = get_json(url)
            except Exception as exc:
                errors.append(f"{store} offers offset={offset}: {type(exc).__name__}: {exc}")
                break
            if not isinstance(data, list):
                errors.append(f"{store}: unexpected offers payload type {type(data).__name__}")
                break
            total += len(data)
            for offer in data:
                catalog_id = offer.get("catalog_id")
                if catalog_id:
                    catalog_sources[catalog_id][store].append(offer)
            if len(data) < 100:
                break
            offset += len(data)
        print(f"Offers read: {total}")

    if not catalog_sources:
        print("\nNo catalog_id values were found in the offers response.")

    for catalog_id, by_store in catalog_sources.items():
        stores = ", ".join(by_store)
        print(f"\n=== CATALOG {catalog_id} ({stores}) ===")
        for endpoint in ("", "/pages", "/hotspots", "/page_decorations"):
            url = f"{CATALOG_API}/catalogs/{catalog_id}{endpoint}"
            try:
                payload = get_json(url)
                if endpoint == "/pages":
                    pages = pages_from(payload)
                    print(f"{endpoint}: {len(pages)} pages")
                    for i, page in enumerate(pages, start=1):
                        strings = find_keyword_strings(page)
                        if strings:
                            print(f"  PAGE {i}: keyword text found")
                            for path, snippet in strings[:12]:
                                print(f"    {path}: {snippet}")
                        image_fields = {k: page.get(k) for k in ("zoom", "view", "thumb") if page.get(k)}
                        if image_fields:
                            print(f"  PAGE {i} image fields: {', '.join(image_fields)}")
                else:
                    matches = find_keyword_strings(payload)
                    print(f"{endpoint or '/metadata'}: response={type(payload).__name__}; keyword matches={len(matches)}")
                    for path, snippet in matches[:30]:
                        print(f"  {path}: {snippet}")
            except Exception as exc:
                print(f"{endpoint or '/metadata'}: unavailable ({type(exc).__name__}: {exc})")

    print("\n=== SUMMARY ===")
    print(f"Catalogs discovered: {len(catalog_sources)}")
    print("If Toro is absent from hotspot/page-decoration text but the catalog pages have image URLs, the next test is OCR/image reading of the relevant flyer pages.")
    if errors:
        print("Errors:")
        for error in errors:
            print(" -", error)
        sys.exit(1)


if __name__ == "__main__":
    main()
