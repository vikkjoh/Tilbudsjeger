#!/usr/bin/env python3
"""Focused Groq verification of REMA 1000 page 4 cream offer."""
import os
import re
import json
import time
import base64
from io import BytesIO

import requests
from PIL import Image

CATALOG_ID = "pTErUdMN"
PAGE_NO = 4
MODEL = "qwen/qwen3.8-27b"
REPORT = "groq_rema_page4_kremflote_verification.json"
API_URL = "https://api.groq.com/openai/v1/chat/completions"
TIMEOUT = 120

PROMPT = """
Dette er et forstørret utsnitt fra REMA 1000 kundeavis, side 4.
Utsnittet skal vise tilbudet på TINE KREMFLØTE 37 %, 3 dl.

Les kun det som faktisk er synlig i bildet. Ikke bruk informasjon fra tidligere
analyser, API-data, andre sider eller antakelser.

Svar på følgende:
1. Er tilbudsprisen synlig? Transkriber den nøyaktig.
2. Er en førprismerking som «FØR» eller «Førpris» synlig rett ved et beløp?
3. Hvis ja, transkriber førprismerkingen og beløpet nøyaktig.
4. Hvis ingen tydelig førprismerking kan leses, sett before_price_text=null.
5. Transkriber eventuell literpris separat. Literpris er ikke førpris.

Ikke anta at førpris finnes bare fordi et slikt felt vanligvis forekommer.
Ikke skriv «FØR» hvis bokstavene ikke faktisk er synlige.
Hvis utsnittet ikke viser kremfløten tydelig nok, si fra i reason.

Returner kun JSON:
{
 "product": "TINE KREMFLØTE 37 %, 3 dl",
 "offer_price_text": null,
 "before_price_text": null,
 "has_explicit_before_marker": false,
 "unit_price_text": null,
 "visible_price_text_verbatim": "",
 "reason": ""
}
"""

session = requests.Session()
session.headers.update({"User-Agent": "Tilbudsjeger-focused-check/1.0"})


def main():
    api_key = os.environ.get("GROQ_API_KEY")
    if not api_key:
        raise SystemExit("Mangler GitHub-secret GROQ_API_KEY.")

    print("Henter REMA-katalogen ...", flush=True)
    response = session.get(
        f"https://squid-api.tjek.com/v2/catalogs/{CATALOG_ID}/pages",
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    data = response.json()
    pages = (data.get("pages") or data.get("items") or []) if isinstance(data, dict) else data

    if len(pages) < PAGE_NO:
        raise SystemExit(f"Kataloget har ikke side {PAGE_NO}.")

    page = pages[PAGE_NO - 1]
    image_url = page.get("zoom") or page.get("view") or page.get("thumb")
    if not image_url:
        raise SystemExit("Fant ingen bilde-URL for side 4.")

    image_response = session.get(
        image_url,
        headers={"Accept": "image/avif,image/webp,image/*,*/*"},
        timeout=TIMEOUT,
    )
    image_response.raise_for_status()

    page_image = Image.open(BytesIO(image_response.content)).convert("RGB")
    width, height = page_image.size

    # Cream offer was reported in the bottom-right card on page 4.
    crop = page_image.crop((
        int(width * 0.53),
        int(height * 0.55),
        int(width * 0.98),
        int(height * 0.97),
    ))
    crop = crop.resize((crop.width * 3, crop.height * 3))
    buffer = BytesIO()
    crop.save(buffer, format="JPEG", quality=96)
    crop_bytes = buffer.getvalue()

    image_data = base64.b64encode(crop_bytes).decode("ascii")
    data_url = f"data:image/jpeg;base64,{image_data}"
    payload = {
        "model": MODEL,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": PROMPT},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        }],
        "temperature": 0,
        "max_completion_tokens": 300,
        "response_format": {"type": "json_object"},
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    print("Sender ett Groq-kall for å kontrollere kremfløten ...", flush=True)
    result = None
    usage = {}
    for attempt in range(1, 5):
        api_response = requests.post(
            API_URL, headers=headers, json=payload, timeout=TIMEOUT
        )
        if api_response.ok:
            body = api_response.json()
            result = json.loads(body["choices"][0]["message"]["content"])
            usage = body.get("usage", {})
            break
        if api_response.status_code == 429 and attempt < 4:
            match = re.search(
                r"try again in ([0-9.]+)s", api_response.text, re.IGNORECASE
            )
            wait = float(match.group(1)) + 5 if match else 40
            print(f"Groq 429. Venter {wait:.1f} sekunder.", flush=True)
            time.sleep(wait)
            continue
        raise RuntimeError(
            f"Groq HTTP {api_response.status_code}: {api_response.text[:1600]}"
        )

    report = {
        "test": "Focused verification of REMA page 4 cream offer",
        "catalog_id": CATALOG_ID,
        "page": PAGE_NO,
        "model": MODEL,
        "crop_dimensions": {"width": crop.width, "height": crop.height},
        "verification": result,
        "token_usage": usage,
    }
    with open(REPORT, "w", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)

    print("\nRESULTAT – KREMFLØTE:")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print("\nTOKENBRUK:")
    print(json.dumps(usage, ensure_ascii=False, indent=2))
    print(f"\nRapport lagret: {REPORT}")


if __name__ == "__main__":
    main()
