#!/usr/bin/env python3
"""REMA 1000 page 5: two-pass before-price verification test."""
import os
import re
import json
import time
import base64
from io import BytesIO

import requests
from PIL import Image

CATALOG_ID = "pTErUdMN"
PAGE_NO = 5
MODEL = "qwen/qwen3.8-27b"
REPORT = "groq_rema_page5_two_pass_v2_report.json"
API_URL = "https://api.groq.com/openai/v1/chat/completions"
TIMEOUT = 120

FULL_PAGE_PROMPT = """
Les hele REMA 1000-kundeavissiden og finn alle tilbud. Bildet er eneste fasit.
Skill mellom:
- offer_price_text: tilbudsprisen.
- before_price_text: tidligere pris, men KUN dersom beløpet er direkte merket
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

CROP_PROMPT = """
Dette er et forstørret utsnitt av produktet PEPPERKAKEDEIG fra kundeavisen.
Vurder bare det som faktisk kan leses i dette bildet.

1. Er «FØR», «Førpris» eller en annen tydelig førprismerking synlig?
2. Hvis ja, transkriber merkingen og beløpet nøyaktig.
3. Hvis nei eller uleselig, skal before_price_text være null.
4. Oppgi tilbudsprisen separat.

Ikke anta at en førpris finnes. Ikke bruk API-data, andre sider eller
produktkunnskap. Ikke skriv «FØR» hvis bokstavene ikke faktisk er synlige.

Returner kun JSON:
{
 "product": "PEPPERKAKEDEIG",
 "has_explicit_before_marker": false,
 "before_price_text": null,
 "offer_price_text": null,
 "visible_text_verbatim": "",
 "reason": ""
}
"""

session = requests.Session()
session.headers.update({"User-Agent": "Tilbudsjeger-test/1.0"})


def request_groq(api_key, prompt, image_bytes, mime_type, max_tokens):
    image_data = base64.b64encode(image_bytes).decode("ascii")
    data_url = f"data:{mime_type};base64,{image_data}"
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
            wait_seconds = float(match.group(1)) + 5 if match else 40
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

    print("Henter katalogside ...", flush=True)
    catalog_url = f"https://squid-api.tjek.com/v2/catalogs/{CATALOG_ID}/pages"
    response = session.get(catalog_url, timeout=TIMEOUT)
    response.raise_for_status()
    catalog_data = response.json()
    pages = catalog_data.get("pages") or catalog_data.get("items") or [] if isinstance(catalog_data, dict) else catalog_data

    if len(pages) < PAGE_NO:
        raise SystemExit(f"Kataloget har bare {len(pages)} sider; side {PAGE_NO} finnes ikke.")

    page = pages[PAGE_NO - 1]
    image_url = page.get("zoom") or page.get("view") or page.get("thumb")
    if not image_url:
        raise SystemExit("Fant ingen bilde-URL for side 5.")

    image_response = session.get(
        image_url,
        headers={"Accept": "image/avif,image/webp,image/*,*/*"},
        timeout=TIMEOUT,
    )
    image_response.raise_for_status()
    full_image = image_response.content
    mime_type = image_response.headers.get("Content-Type", "image/webp").split(";")[0]

    page_image = Image.open(BytesIO(full_image)).convert("RGB")
    width, height = page_image.size

    # The pepperkakedeig card was in the lower-middle area of page 5.
    crop = page_image.crop((
        int(width * 0.28),
        int(height * 0.57),
        int(width * 0.74),
        int(height * 0.96),
    ))
    crop = crop.resize((crop.width * 2, crop.height * 2))
    crop_buffer = BytesIO()
    crop.save(crop_buffer, format="JPEG", quality=95)
    crop_bytes = crop_buffer.getvalue()

    print("RUNDE 1: Groq analyserer hele side 5.", flush=True)
    full_result, full_usage = request_groq(
        api_key, FULL_PAGE_PROMPT, full_image, mime_type, 1800
    )

    # Leave room for the output-token-per-minute limit before call two.
    print("Venter 40 sekunder før runde 2 for å unngå Groq 429-grense.", flush=True)
    time.sleep(40)

    print("RUNDE 2: Groq kontrollerer forstørret utsnitt av pepperkakedeigen.", flush=True)
    crop_result, crop_usage = request_groq(
        api_key, CROP_PROMPT, crop_bytes, "image/jpeg", 250
    )

    report = {
        "test": "REMA page 5 two-pass before-price check",
        "version": "two-pass-v2",
        "catalog_id": CATALOG_ID,
        "page": PAGE_NO,
        "model": MODEL,
        "image_dimensions": {"width": width, "height": height},
        "full_page_result": full_result,
        "pepperkakedeig_crop_result": crop_result,
        "usage": {
            "full_page": full_usage,
            "crop_check": crop_usage,
            "total_tokens": full_usage.get("total_tokens", 0) + crop_usage.get("total_tokens", 0),
        },
    }

    with open(REPORT, "w", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)

    print("\nRESULTAT – HELE SIDEN:")
    print(json.dumps(full_result, ensure_ascii=False, indent=2))
    print("\nRESULTAT – FORSTØRRET UTSNITT:")
    print(json.dumps(crop_result, ensure_ascii=False, indent=2))
    print("\nTOKENBRUK:")
    print(json.dumps(report["usage"], ensure_ascii=False, indent=2))
    print(f"\nRapport lagret: {REPORT}")


if __name__ == "__main__":
    main()
