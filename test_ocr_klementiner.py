#!/usr/bin/env python3
"""Diagnosetest: leser produktteksten ved klementinene med oppskalering og utsnitt."""
import re
import subprocess
import requests
from pathlib import Path
from PIL import Image

API_BASE = "https://api.etilbudsavis.dk/v2"
PAGES_BASE = "https://squid-api.tjek.com/v2/catalogs"
DEALER_ID = "80742m"
HEADERS = {
    "User-Agent": "Tilbudsjeger/1.1 (personal grocery offer digest)",
    "Accept": "application/json",
}
TIMEOUT = 40


def get_json(url):
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def main():
    offers = get_json(f"{API_BASE}/offers?dealer_id={DEALER_ID}&limit=100")
    catalog_id = next((
        o.get("catalog_id") for o in offers
        if o.get("catalog_id")
        and str(o.get("catalog_page", "")).strip() == "1"
    ), None)
    if not catalog_id:
        print("Fant ingen Extra-katalog med side 1.")
        return

    pages = get_json(f"{PAGES_BASE}/{catalog_id}/pages")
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
    source = "extra_side_1_original.webp"
    Path(source).write_bytes(r.content)

    image = Image.open(source).convert("RGB")
    print(f"Katalog: {catalog_id}")
    print(f"Bildeformat: {image.width} x {image.height}")

    # Øvre venstre produktfelt: klementiner og førpris.
    # Prosentbaserte grenser tåler at katalogbildet endrer oppløsning.
    left = image.crop((
        0,
        int(image.height * 0.30),
        int(image.width * 0.58),
        int(image.height * 0.66),
    ))
    left = left.resize((left.width * 3, left.height * 3))
    crop_name = "extra_klementiner_utsnitt.png"
    left.save(crop_name)

    # Kjør flere OCR-oppsett på utsnittet.
    for psm in (6, 11, 12):
        result = subprocess.run(
            ["tesseract", crop_name, "stdout", "-l", "nor+eng",
             "--psm", str(psm)],
            check=True, capture_output=True, text=True,
        )
        print(f"\n===== UTSNITT, PSM {psm} =====")
        print(result.stdout.strip() or "(ingen tekst funnet)")

    # Full side, oppskalert, for å se om produktnavnet fanges uten utsnitt.
    full = image.resize((image.width * 2, image.height * 2))
    full_name = "extra_side_1_oppskalert.png"
    full.save(full_name)
    result = subprocess.run(
        ["tesseract", full_name, "stdout", "-l", "nor+eng", "--psm", "11"],
        check=True, capture_output=True, text=True,
    )
    print("\n===== HELE SIDEN, DOBBEL OPPLØSNING, PSM 11 =====")
    for line in result.stdout.splitlines():
        if re.search(r"klement|førpris|forpris|39[,.]90|coca|cola", line, re.I):
            print(line)

    print("\nTEST FERDIG. Send loggen fra steget «Kjør klementintest».")


if __name__ == "__main__":
    main()
