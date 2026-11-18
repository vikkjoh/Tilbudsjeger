#!/usr/bin/env python3
"""Test Gemini vision on one current Extra catalogue page. No production files changed."""
import os
import json
import base64
import time
import requests

API_BASE = "https://api.etilbudsavis.dk/v2"
PAGES_BASE = "https://squid-api.tjek.com/v2/catalogs"
DEALER_ID = "80742m"  # Extra
MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
HEADERS = {
    "User-Agent": "Tilbudsjeger/1.1 (personal grocery offer digest)",
    "Accept": "application/json",
}
TIMEOUT = 90

PROMPT = """
Du skal lese en norsk dagligvarekundeavis som et menneske ville gjort.
Finn ALLE tilbud du tydelig kan lese på denne siden. Koble hvert produkt til
riktig tilbudspris og eventuell førpris ved å bruke den visuelle plasseringen,
produktbildet, tekstblokken og prisboblen samlet.

VIKTIGE REGLER:
- Ikke gjett. Bruk null hvis pris eller førpris ikke kan leses sikkert.
- Ikke koble en førpris til et annet produkt bare fordi teksten står nærmest.
- Skill mellom førpris, tilbudspris, kilopris, pant og medlemspris.
- Hvis prisen gjelder medlemmer, oppgi dette i member_only.
- Oppgi pant separat hvis det står «+ pant».
- Hvis flere produktvarianter deler samme pris, samle dem i ett produktnavn.
- Beregn rabattprosent bare når både tilbudspris og førpris er tydelige,
  sammenlignbare priser. Ikke bruk kilopris som førpris.
- confidence skal være "high", "medium" eller "low".
- I evidence forklar kort hvilke synlige elementer som viser koblingen.
- Returner kun gyldig JSON i formatet som er beskrevet under.

JSON-format:
{
  "offers": [
    {
      "product": "produktnavn",
      "offer_price_nok": 0.0,
      "before_price_nok": 0.0,
      "discount_percent": 0,
      "member_only": false,
      "deposit_nok": null,
      "unit_price_text": null,
      "confidence": "high",
      "evidence": "kort forklaring"
    }
  ],
  "page_notes": "kort kommentar om eventuelle uklarheter"
}
"""


def get_json(url):
    response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def main():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise SystemExit(
            "FEIL: Mangler GEMINI_API_KEY. Legg API-nøkkelen inn som "
            "GitHub Actions secret med navnet GEMINI_API_KEY."
        )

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
        raise SystemExit("Katalogside 1 mangler bilde-URL.")

    image_response = requests.get(
        image_url,
        headers={
            "User-Agent": HEADERS["User-Agent"],
            "Accept": "image/avif,image/webp,image/*,*/*",
        },
        timeout=TIMEOUT,
    )
    image_response.raise_for_status()
    image_bytes = image_response.content

    # The catalog images have been WebP in our previous tests.
    content_type = image_response.headers.get("Content-Type", "").split(";")[0]
    if content_type not in ("image/webp", "image/jpeg", "image/png"):
        content_type = "image/webp"

    payload = {
        "contents": [{
            "role": "user",
            "parts": [
                {
                    "inline_data": {
                        "mime_type": content_type,
                        "data": base64.b64encode(image_bytes).decode("ascii"),
                    }
                },
                {"text": PROMPT},
            ],
        }],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.1,
            "maxOutputTokens": 4096,
        },
    }

    data = None
    used_model = None
    last_error = None

    for model in MODELS:
        endpoint = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent"
        )
        print(f"Prøver Gemini-modell: {model}", flush=True)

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
                print(f"Nettverksfeil (forsøk {attempt}/3): {exc}", flush=True)
                if attempt < 3:
                    time.sleep(5 * attempt)
                    continue
                break

            if response.ok:
                data = response.json()
                used_model = model
                break

            last_error = f"HTTP {response.status_code}: {response.text[:1500]}"
            print(
                f"Gemini svarte HTTP {response.status_code} "
                f"(forsøk {attempt}/3).",
                flush=True,
            )

            # 503/429 kan være midlertidig. 400/401/403 er normalt
            # konfigurasjons- eller tilgangsfeil og bør ikke gjentas.
            if response.status_code not in (429, 500, 502, 503, 504):
                print(response.text[:3000])
                response.raise_for_status()

            if attempt < 3:
                wait_seconds = 5 * attempt
                print(f"Venter {wait_seconds} sekunder før nytt forsøk.", flush=True)
                time.sleep(wait_seconds)

        if data is not None:
            break

        print(f"Modellen {model} ga ikke svar. Prøver eventuell reserve.", flush=True)

    if data is None:
        raise SystemExit(
            "Alle Gemini-forsøk mislyktes. Siste feil: " + str(last_error)
        )
    text_parts = []
    for candidate in data.get("candidates", []):
        for part in candidate.get("content", {}).get("parts", []):
            if part.get("text"):
                text_parts.append(part["text"])

    if not text_parts:
        print("Fant ikke tekstsvar fra Gemini.")
        print(json.dumps(data, ensure_ascii=False, indent=2)[:5000])
        raise SystemExit(1)

    raw = "\n".join(text_parts).strip()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        print("Gemini returnerte ikke gyldig JSON. Rått svar:")
        print(raw)
        raise SystemExit(1)

    print(f"Modell brukt: {used_model}")
    print(f"Katalog: {catalog_id} | Extra | side 1")
    print(f"Bilde: {len(image_bytes)} byte | {content_type}")
    print("\n===== GEMINI-RESULTAT =====")
    print(json.dumps(parsed, ensure_ascii=False, indent=2))
    print("\nTEST FERDIG. Send hele resultatet hit.")


if __name__ == "__main__":
    main()
