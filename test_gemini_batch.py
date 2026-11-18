#!/usr/bin/env python3
"""Batch-test Gemini on up to 10 catalogue pages per store where API lacks before-prices."""
import os
import json
import base64
import time
import requests

API_BASE = "https://api.etilbudsavis.dk/v2"
PAGES_BASE = "https://squid-api.tjek.com/v2/catalogs"
STORES = {"REMA 1000": "faa0Ym", "Extra": "80742m"}
MODEL = "gemini-3.5-flash-lite"
TIMEOUT = 90
MAX_PAGES_PER_STORE = 10
DELAY_BETWEEN_CALLS = 5

HEADERS = {
    "User-Agent": "Tilbudsjeger/1.1 (personal grocery offer digest)",
    "Accept": "application/json",
}

PROMPT = """
Analyser denne norske dagligvarekundeavisen visuelt. Finn tilbudene som står på siden.
Koble hvert produkt til riktig tilbudspris og eventuell førpris ved å bruke
produktbilde, tekstblokk, prisfelt og plassering samlet.

VIKTIG:
- Se spesielt etter «Førpris», «Før pris», «Forpris», «Førpr.» og «Spar».
- Førpris er ikke det samme som kilopris. Oppgi kilopris separat.
- Ikke gjett. Bruk null når pris eller førpris ikke kan leses sikkert.
- Ikke koble en førpris til et annet produkt bare fordi teksten står nærmest.
- Skill medlemspris, pant og vanlige priser.
- Hvis flere produkter deler én pris, forklar det.
- Beregn rabattprosent kun når tilbudspris og førpris er sammenlignbare
  og tydelig lest. Ved intervall for førpris, oppgi rabattintervall.
- Oppgi confidence: high, medium eller low.
- Returner kun gyldig JSON i dette formatet:
{
  "offers": [
    {
      "product": "produktnavn",
      "offer_price_text": "29,90",
      "before_price_text": "46,90-49,90",
      "discount_percent_text": "36-40%",
      "unit_price_text": "Pr kg fra 149,50",
      "member_only": false,
      "deposit_text": null,
      "confidence": "high",
      "evidence": "kort visuell begrunnelse"
    }
  ],
  "not_found_or_unclear": ["kort beskrivelse"]
}
"""


def get_json(url):
    response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def has_before_price(offer):
    value = offer.get("pre_price")
    if value is None or value == "":
        return False
    try:
        return float(str(value).replace(",", ".")) > 0
    except (TypeError, ValueError):
        return bool(str(value).strip())


def compact(value):
    return " ".join(str(value or "").split())


def gemini_analyze(api_key, image_bytes, mime_type, store, catalog_id, page_no, api_offers):
    api_context = [
        compact(o.get("heading") or o.get("description"))[:220]
        for o in api_offers
    ]
    context_text = (
        f"\nButikk: {store}. Katalog-ID: {catalog_id}. Side: {page_no}.\n"
        "Dette er tilbud som API-et knytter til denne siden, men der API-et "
        "mangler førpris. Bruk dem som produktkontekst, men les priser fra bildet:\n- "
        + "\n- ".join(api_context)
    )

    payload = {
        "contents": [{
            "role": "user",
            "parts": [
                {"inline_data": {
                    "mime_type": mime_type,
                    "data": base64.b64encode(image_bytes).decode("ascii"),
                }},
                {"text": PROMPT + context_text},
            ],
        }],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.1,
            "maxOutputTokens": 5000,
        },
    }

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{MODEL}:generateContent"
    )
    last_error = None
    for attempt in range(1, 4):
        try:
            response = requests.post(
                url,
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
                time.sleep(8 * attempt)
                continue
            break

        if response.ok:
            data = response.json()
            texts = [
                part["text"]
                for candidate in data.get("candidates", [])
                for part in candidate.get("content", {}).get("parts", [])
                if part.get("text")
            ]
            if not texts:
                raise RuntimeError("Gemini returnerte ikke tekst.")
            return json.loads("\n".join(texts).strip())

        last_error = f"HTTP {response.status_code}: {response.text[:1200]}"
        if response.status_code not in (429, 500, 502, 503, 504):
            response.raise_for_status()
        if attempt < 3:
            time.sleep(8 * attempt)

    raise RuntimeError(last_error or "Ukjent Gemini-feil")


def main():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise SystemExit("Mangler GitHub Actions secret GEMINI_API_KEY.")

    total = 0
    errors = 0
    print("Starter kontrollert batch-test. Maks 10 sider per butikk.", flush=True)

    for store, dealer_id in STORES.items():
        print(f"\n{'=' * 20} {store} {'=' * 20}", flush=True)
        offers = get_json(f"{API_BASE}/offers?dealer_id={dealer_id}&limit=100")

        # Select catalog pages with one or more API offers missing before-price.
        grouped = {}
        for offer in offers:
            if has_before_price(offer):
                continue
            catalog_id = offer.get("catalog_id")
            try:
                page_no = int(offer.get("catalog_page"))
            except (TypeError, ValueError):
                continue
            if catalog_id and page_no > 0:
                grouped.setdefault((catalog_id, page_no), []).append(offer)

        selected = list(grouped.items())[:MAX_PAGES_PER_STORE]
        print(
            f"Fant {len(grouped)} aktuelle katalogsider med manglende førpris. "
            f"Tester {len(selected)}.",
            flush=True,
        )

        pages_cache = {}
        for (catalog_id, page_no), page_offers in selected:
            total += 1
            try:
                if catalog_id not in pages_cache:
                    pages = get_json(f"{PAGES_BASE}/{catalog_id}/pages")
                    if isinstance(pages, dict):
                        pages = pages.get("pages") or pages.get("items") or []
                    pages_cache[catalog_id] = pages

                pages = pages_cache[catalog_id]
                if page_no > len(pages):
                    raise RuntimeError(f"Side {page_no} finnes ikke i katalogen.")

                page = pages[page_no - 1]
                image_url = page.get("zoom") or page.get("view") or page.get("thumb")
                if not image_url:
                    raise RuntimeError("Mangler bilde-URL.")

                image_response = requests.get(
                    image_url,
                    headers={
                        "User-Agent": HEADERS["User-Agent"],
                        "Accept": "image/avif,image/webp,image/*,*/*",
                    },
                    timeout=TIMEOUT,
                )
                image_response.raise_for_status()
                content_type = image_response.headers.get(
                    "Content-Type", "image/webp"
                ).split(";")[0]
                if content_type not in ("image/webp", "image/jpeg", "image/png"):
                    content_type = "image/webp"

                print(
                    f"\n[{total}] {store} | katalog {catalog_id} | side {page_no} "
                    f"| {len(page_offers)} API-tilbud uten førpris",
                    flush=True,
                )
                result = gemini_analyze(
                    api_key, image_response.content, content_type,
                    store, catalog_id, page_no, page_offers
                )
                print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)

            except Exception as exc:
                errors += 1
                print(
                    f"FEIL på {store}, {catalog_id}, side {page_no}: "
                    f"{type(exc).__name__}: {exc}",
                    flush=True,
                )

            if total < sum(min(MAX_PAGES_PER_STORE, len(grouped)) for grouped in []):
                pass
            time.sleep(DELAY_BETWEEN_CALLS)

    print(
        f"\nBATCH FERDIG: {total} sider forsøkt, {errors} feil.",
        flush=True,
    )


if __name__ == "__main__":
    main()
