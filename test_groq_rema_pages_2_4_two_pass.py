#!/usr/bin/env python3
"""Two-pass Groq test for REMA 1000 catalogue pages 2 and 4.

For each page:
  1) Extract offers from the complete page.
  2) Re-check before-prices in a separately submitted enlarged page image.
The script pauses between Groq calls and retries HTTP 429 responses.
"""
import os
import re
import json
import time
import base64
from io import BytesIO

import requests
from PIL import Image

CATALOG_ID = "pTErUdMN"
PAGES_TO_TEST = [2, 4]
MODEL = "qwen/qwen3.8-27b"
REPORT = "groq_rema_pages_2_4_two_pass_report.json"
API_URL = "https://api.groq.com/openai/v1/chat/completions"
TIMEOUT = 120
PAUSE_BETWEEN_CALLS = 45

EXTRACTION_PROMPT = """
Analyser hele kundeavissiden fra REMA 1000 og finn alle tilbud.
Bildet er eneste fasit. Skill mellom:
- offer_price_text: tilbudsprisen.
- before_price_text: tidligere pris, KUN dersom beløpet er direkte merket
  «FØR», «Førpris» eller tilsvarende i bildet.
- unit_price_text: pris per kg/liter/stk. Dette er aldri førpris.
- single_item_price_text: pris for én vare ved mengdetilbud.

Ikke utled førpris fra API-data, prisforskjeller, andre sider eller antakelser.
Hvis du ikke tydelig kan lese en førprismerking ved beløpet, sett
before_price_text=null. price_evidence skal være en kort, ordrett avskrift av
det synlige prisfeltet. Ikke skriv «FØR» med mindre bokstavene faktisk er
synlige. Ikke finn på dokumentasjon.

Returner kun JSON:
{
 "offers": [{
  "product": "",
  "offer_price_text": null,
  "before_price_text": null,
  "unit_price_text": null,
  "single_item_price_text": null,
  "package_text": null,
  "member_only": false,
  "location_on_page": "",
  "price_evidence": "",
  "confidence": "high/medium/low"
 }],
 "areas_checked": [],
 "not_found_or_unclear": []
}
"""

VERIFY_PROMPT_TEMPLATE = """
Dette er en ny, separat kontroll av hele kundeavissiden REMA 1000 side {page}.
Kontroller førprisene for produktene nedenfor. Bruk bare det som faktisk er
synlig i bildet. For hvert produkt:
- before_price_text skal bare fylles ut hvis beløpet står direkte ved en
  synlig «FØR»/«Førpris»-merking.
- Hvis slik merking ikke tydelig kan leses, bruk null.
- Ikke bruk opplysninger fra første analyse, API-data, prisforskjeller eller
  antakelser som bevis.
- unit price/kilopris er aldri førpris.
Sjekk alle produktene som er listet, og ikke legg til nye produkter.

Produkter fra første analyse:
{products_json}

Returner kun JSON:
{{
 "page": {page},
 "checks": [{{
  "product": "",
  "offer_price_text": null,
  "before_price_text": null,
  "has_explicit_before_marker": false,
  "visible_price_text_verbatim": "",
  "reason": ""
 }}]
}}
"""

session = requests.Session()
session.headers.update({"User-Agent": "Tilbudsjeger-two-pass-test/1.0"})


def fetch_page_image(pages, page_number):
    if page_number < 1 or page_number > len(pages):
        raise RuntimeError(f"Kataloget har ikke side {page_number}.")
    page = pages[page_number - 1]
    image_url = page.get("zoom") or page.get("view") or page.get("thumb")
    if not image_url:
        raise RuntimeError(f"Fant ingen bilde-URL for side {page_number}.")
    response = session.get(
        image_url,
        headers={"Accept": "image/avif,image/webp,image/*,*/*"},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    return response.content, response.headers.get("Content-Type", "image/webp").split(";")[0]


def prepare_enlarged_image(image_bytes):
    image = Image.open(BytesIO(image_bytes)).convert("RGB")
    width, height = image.size
    # Trim only a narrow outer margin and enlarge the full page so that
    # all offer cards remain in frame during the independent verification.
    inset_x = int(width * 0.03)
    inset_y = int(height * 0.03)
    enlarged = image.crop((inset_x, inset_y, width - inset_x, height - inset_y))
    enlarged = enlarged.resize((int(enlarged.width * 1.5), int(enlarged.height * 1.5)))
    buffer = BytesIO()
    enlarged.save(buffer, format="JPEG", quality=94)
    return buffer.getvalue(), image.size


def groq_request(api_key, prompt, image_bytes, mime_type, max_tokens):
    data_url = f"data:{mime_type};base64,{base64.b64encode(image_bytes).decode('ascii')}"
    payload = {
        "model": MODEL,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        }],
        "temperature": 0,
        "max_completion_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    for attempt in range(1, 5):
        response = requests.post(API_URL, headers=headers, json=payload, timeout=TIMEOUT)
        if response.ok:
            body = response.json()
            content = body["choices"][0]["message"]["content"]
            return json.loads(content), body.get("usage", {})

        if response.status_code == 429 and attempt < 4:
            match = re.search(r"try again in ([0-9.]+)s", response.text, re.IGNORECASE)
            wait_seconds = float(match.group(1)) + 5 if match else 45
            print(
                f"Groq 429, forsøk {attempt}/4. Venter {wait_seconds:.1f} sekunder.",
                flush=True,
            )
            time.sleep(wait_seconds)
            continue

        raise RuntimeError(f"Groq HTTP {response.status_code}: {response.text[:1600]}")

    raise RuntimeError("Groq-kallet mislyktes etter fire forsøk.")


def main():
    api_key = os.environ.get("GROQ_API_KEY")
    if not api_key:
        raise SystemExit("Mangler GitHub-secret GROQ_API_KEY.")

    catalog_response = session.get(
        f"https://squid-api.tjek.com/v2/catalogs/{CATALOG_ID}/pages",
        timeout=TIMEOUT,
    )
    catalog_response.raise_for_status()
    catalog_data = catalog_response.json()
    pages = (
        catalog_data.get("pages") or catalog_data.get("items") or []
        if isinstance(catalog_data, dict)
        else catalog_data
    )

    results = []
    total_calls = 0

    for page_number in PAGES_TO_TEST:
        print(f"\n=== REMA SIDE {page_number}: HENTER BILDE ===", flush=True)
        full_image, mime_type = fetch_page_image(pages, page_number)
        enlarged_image, dimensions = prepare_enlarged_image(full_image)

        print(f"RUNDE 1/2 – side {page_number}: analyserer alle tilbud.", flush=True)
        extraction, usage1 = groq_request(
            api_key,
            EXTRACTION_PROMPT + f"\nButikk: REMA 1000. Side: {page_number}.",
            full_image,
            mime_type,
            1500 if page_number == 4 else 900,
        )
        total_calls += 1

        offers = extraction.get("offers", [])
        products_json = json.dumps(
            [
                {
                    "product": offer.get("product"),
                    "offer_price_text": offer.get("offer_price_text"),
                }
                for offer in offers
            ],
            ensure_ascii=False,
        )

        print(
            f"Venter {PAUSE_BETWEEN_CALLS} sekunder før uavhengig førpriskontroll.",
            flush=True,
        )
        time.sleep(PAUSE_BETWEEN_CALLS)

        print(f"RUNDE 2/2 – side {page_number}: kontrollerer førprisene separat.", flush=True)
        verification_prompt = VERIFY_PROMPT_TEMPLATE.format(
            page=page_number,
            products_json=products_json,
        )
        verification, usage2 = groq_request(
            api_key,
            verification_prompt,
            enlarged_image,
            "image/jpeg",
            650 if page_number == 4 else 300,
        )
        total_calls += 1

        results.append({
            "page": page_number,
            "image_dimensions": {"width": dimensions[0], "height": dimensions[1]},
            "first_pass_extraction": extraction,
            "second_pass_before_price_verification": verification,
            "token_usage": {
                "first_pass": usage1,
                "second_pass": usage2,
                "total_tokens": usage1.get("total_tokens", 0) + usage2.get("total_tokens", 0),
            },
        })

        print(f"\nRESULTAT SIDE {page_number} – RUNDE 1:")
        print(json.dumps(extraction, ensure_ascii=False, indent=2))
        print(f"\nRESULTAT SIDE {page_number} – RUNDE 2:")
        print(json.dumps(verification, ensure_ascii=False, indent=2))

        # Give the rolling output-token quota time to recover before the next page.
        if page_number != PAGES_TO_TEST[-1]:
            print(f"\nVenter {PAUSE_BETWEEN_CALLS} sekunder før neste side.", flush=True)
            time.sleep(PAUSE_BETWEEN_CALLS)

    report = {
        "test": "REMA pages 2 and 4 two-pass before-price verification",
        "version": "pages-2-and-4-two-pass-v1",
        "catalog_id": CATALOG_ID,
        "model": MODEL,
        "results": results,
        "total_tokens": sum(
            item["token_usage"]["total_tokens"] for item in results
        ),
        "groq_calls": total_calls,
    }

    with open(REPORT, "w", encoding="utf-8") as report_file:
        json.dump(report, report_file, ensure_ascii=False, indent=2)

    print("\nSAMLET TOKENBRUK:", report["total_tokens"])
    print(f"Rapport lagret: {REPORT}")


if __name__ == "__main__":
    main()
