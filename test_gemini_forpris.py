#!/usr/bin/env python3
"""Gemini second-pass test: look specifically for missing before-prices."""
import os
import json
import base64
import time
import requests
from PIL import Image
from io import BytesIO

API_BASE = "https://api.etilbudsavis.dk/v2"
PAGES_BASE = "https://squid-api.tjek.com/v2/catalogs"
DEALER_ID = "80742m"
MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
TIMEOUT = 90
HEADERS = {
    "User-Agent": "Tilbudsjeger/1.1 (personal grocery offer digest)",
    "Accept": "application/json",
}

PROMPT = """
Oppgaven din er å finne FØRPRISER i denne norske dagligvarekundeavisen.
Ikke lag en vanlig oppsummering. Let systematisk etter små tekster som:
«Førpris», «Før pris», «Forpris», «Førpr.» og «Spar».

For hvert tilbud du finner, oppgi:
- produktnavn
- tilbudspris
- førpris, inkludert intervall hvis det står et intervall
- eventuell kilopris separat
- om tilbudet krever medlemskap
- confidence: high, medium eller low
- evidence: beskriv hvor førprisen står i forhold til produktet/prisfeltet.

VIKTIG:
- Førpris og kilopris er IKKE det samme.
- Ikke bruk kilopris som førpris.
- Ikke gjett eller finn på førpriser. Bruk null hvis du ikke kan lese den.
- Se ekstra nøye etter førpriser som står smått under eller ved siden av tilbudsprisen.
- Hvis flere produkter deler én førpris, forklar dette.
- Returner kun gyldig JSON:
{
  "offers": [
    {
      "product": "navn",
      "offer_price_text": "29,90 kr",
      "before_price_text": "Førpris 46,90-49,90",
      "unit_price_text": "Pr kg fra 149,50",
      "member_only": false,
      "confidence": "high",
      "evidence": "kort visuell begrunnelse"
    }
  ],
  "not_found_or_unclear": ["..."]
}
"""


def get_json(url):
    response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def call_gemini(api_key, image_bytes, mime_type, label):
    payload = {
        "contents": [{
            "role": "user",
            "parts": [
                {"inline_data": {
                    "mime_type": mime_type,
                    "data": base64.b64encode(image_bytes).decode("ascii"),
                }},
                {"text": PROMPT + f"\nDette bildet er: {label}."},
            ],
        }],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.1,
            "maxOutputTokens": 4096,
        },
    }

    last_error = None
    for model in MODELS:
        endpoint = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent"
        )
        print(f"\nAnalyserer {label} med {model}...", flush=True)
        for attempt in range(1, 4):
            try:
                response = requests.post(
                    endpoint,
                    headers={
                        "x-goog-api-key": api_key,
                        "Content-Type": "application/json",
                    },
                    json=payload,
                    timeout=TIMEOUT,
                )
            except requests.RequestException as exc:
                last_error = str(exc)
                if attempt < 3:
                    time.sleep(5 * attempt)
                    continue
                break

            if response.ok:
                data = response.json()
                parts = [
                    part["text"]
                    for candidate in data.get("candidates", [])
                    for part in candidate.get("content", {}).get("parts", [])
                    if part.get("text")
                ]
                if not parts:
                    raise RuntimeError("Gemini returnerte ikke tekst.")
                raw = "\n".join(parts).strip()
                try:
                    return model, json.loads(raw)
                except json.JSONDecodeError:
                    print("Ugyldig JSON fra Gemini:")
                    print(raw[:3000])
                    raise

            last_error = f"HTTP {response.status_code}: {response.text[:1200]}"
            print(f"HTTP {response.status_code}, forsøk {attempt}/3.", flush=True)
            if response.status_code not in (429, 500, 502, 503, 504):
                response.raise_for_status()
            if attempt < 3:
                time.sleep(5 * attempt)

    raise RuntimeError(f"Alle modellforsøk feilet: {last_error}")


def main():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise SystemExit("Mangler GitHub Actions secret GEMINI_API_KEY.")

    offers = get_json(f"{API_BASE}/offers?dealer_id={DEALER_ID}&limit=100")
    catalog_id = next((
        offer.get("catalog_id") for offer in offers
        if offer.get("catalog_id")
        and str(offer.get("catalog_page", "")).strip() == "1"
    ), None)
    if not catalog_id:
        raise SystemExit("Fant ingen Extra-katalog med side 1.")

    pages = get_json(f"{PAGES_BASE}/{catalog_id}/pages")
    if isinstance(pages, dict):
        pages = pages.get("pages") or pages.get("items") or []
    if not pages:
        raise SystemExit("Fant ingen sider i katalogen.")

    page = pages[0]
    image_url = page.get("zoom") or page.get("view") or page.get("thumb")
    if not image_url:
        raise SystemExit("Mangler bilde-URL for side 1.")

    response = requests.get(
        image_url,
        headers={
            "User-Agent": HEADERS["User-Agent"],
            "Accept": "image/avif,image/webp,image/*,*/*",
        },
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    original = response.content
    image = Image.open(BytesIO(original)).convert("RGB")

    # Targeted crop around the lower section, where the earlier test saw
    # the chocolate offer and its small-print before-price.
    crop = image.crop((
        0,
        int(image.height * 0.68),
        image.width,
        image.height,
    ))
    crop_buffer = BytesIO()
    crop.save(crop_buffer, format="JPEG", quality=95)

    print(f"Katalog: {catalog_id} | Extra | side 1")
    print(f"Originalbilde: {image.width} x {image.height}")

    model1, full_result = call_gemini(
        api_key, original, "image/webp", "hele kundeavissiden"
    )
    model2, crop_result = call_gemini(
        api_key, crop_buffer.getvalue(), "image/jpeg",
        "forstørret utsnitt av nederste del av siden"
    )

    print("\n===== RESULTAT: HELE SIDEN =====")
    print(f"Modell: {model1}")
    print(json.dumps(full_result, ensure_ascii=False, indent=2))

    print("\n===== RESULTAT: NEDERSTE UTSNITT =====")
    print(f"Modell: {model2}")
    print(json.dumps(crop_result, ensure_ascii=False, indent=2))

    print("\nTEST FERDIG. Send begge resultatene hit.")


if __name__ == "__main__":
    main()
