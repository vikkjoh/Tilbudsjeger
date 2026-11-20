#!/usr/bin/env python3
"""Focused Groq price-classification test for Extra catalogue page 17."""
import os
import json
import time
import base64
import requests

API_BASE = "https://api.etilbudsavis.dk/v2"
PAGES_BASE = "https://squid-api.tjek.com/v2/catalogs"
STORE = "Extra"
DEALER_ID = "80742m"
CATALOG_ID = "laMeYH7h"
PAGE_NO = 17
MODEL = "qwen/qwen3.8-27b"
PAUSE_SECONDS = 35
TIMEOUT = 120
REPORT = "groq_page17_price_test_report.json"

PROMPT = """
Analyser hele kundeavis-siden systematisk og finn alle tilbud. Gå gjennom siden område for
område, fra øverst til venstre mot høyre, rad for rad. Ta en ekstra kontrollrunde før du svarer.

Denne testen handler spesielt om å klassifisere priser korrekt. Bildet er fasiten; API-listen
nedenfor er kun hjelpekontekst og må aldri brukes som bevis for en pris.

For hvert tilbud skal du skille tydelig mellom:
1. offer_price_text: prisen kunden faktisk betaler for varen/pakken.
2. before_price_text: tidligere ordinær pris, men KUN dersom den er tydelig merket «Før»,
   «Førpris» eller tilsvarende på bildet. Hvis ingen slik merking finnes, bruk null.
3. unit_price_text: kilopris, literpris, stykkpris eller annen sammenligningspris.
   En kilopris er ALDRI en førpris, selv om beløpet ligner en vanlig varepris.
4. package_text: pakningsstørrelse/antall, for eksempel «4 x 125 g».
5. member_only: true bare dersom bildet tydelig viser at prisen krever medlemskap.

Viktig kontroll for hver pris:
- Les teksten rett ved prisbeløpet og avgjør hvilken type pris det er.
- Hvis det står «Pr kg», «kr/kg», «Pr liter» eller lignende, skal beløpet bare inn i unit_price_text.
- Hvis det står «Før» eller «Førpris», skal beløpet bare inn i before_price_text.
- Ikke kopier samme beløp til både førpris og kilopris med mindre begge prisetikettene
  faktisk står separat på bildet.
- Ved «2 for X» skal hele kampanjeuttrykket registreres som tilbudspris.
- Ikke gjett. Bruk null dersom teksten ikke kan leses sikkert.
- Ta med et kort, ordrett tekstutdrag fra prisområdet i price_evidence, slik at klassifiseringen
  kan kontrolleres i etterkant.
- Oppgi plassering på siden.

Returner KUN gyldig JSON:
{
  "offers": [
    {
      "product": "produktnavn",
      "offer_price_text": "99,00",
      "before_price_text": null,
      "unit_price_text": "198,00 kr/kg",
      "package_text": "4 x 125 g",
      "member_only": false,
      "location_on_page": "øverst høyre",
      "price_evidence": "ordrett tekst fra prisområdet",
      "confidence": "high/medium/low"
    }
  ],
  "areas_checked": [],
  "not_found_or_unclear": []
}
"""

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": "Tilbudsjeger/1.1 (personal grocery offer digest)",
    "Accept": "application/json",
})


def get_json(url):
    response = SESSION.get(url, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def analyze(api_key, image_bytes, mime, api_offers):
    context = [
        " ".join(str(o.get("heading") or o.get("description") or "").split())[:180]
        for o in api_offers
    ]
    prompt = (
        PROMPT
        + f"\nButikk: {STORE}. Katalog: {CATALOG_ID}. Side: {PAGE_NO}.\n"
        + "Tjek API-kontekst (kun hjelp, ikke fasit):\n- "
        + ("\n- ".join(context) if context else "Ingen API-kontekst.")
    )
    data_url = "data:" + mime + ";base64," + base64.b64encode(image_bytes).decode("ascii")
    payload = {
        "model": MODEL,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        }],
        "temperature": 0.1,
        "max_completion_tokens": 3000,
        "response_format": {"type": "json_object"},
    }
    response = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=payload,
        timeout=TIMEOUT,
    )
    if not response.ok:
        raise RuntimeError(f"Groq HTTP {response.status_code}: {response.text[:1600]}")
    body = response.json()
    return json.loads(body["choices"][0]["message"]["content"]), body.get("usage", {})


def main():
    api_key = os.environ.get("GROQ_API_KEY")
    if not api_key:
        raise SystemExit("Mangler miljøvariabelen GROQ_API_KEY.")

    report = {
        "model": MODEL,
        "store": STORE,
        "catalog_id": CATALOG_ID,
        "page": PAGE_NO,
        "prompt_version": "price-classification-v1",
        "status": "started",
        "errors": [],
        "result": None,
        "usage": {},
    }

    try:
        pages = get_json(f"{PAGES_BASE}/{CATALOG_ID}/pages")
        if isinstance(pages, dict):
            pages = pages.get("pages") or pages.get("items") or []
        if PAGE_NO < 1 or PAGE_NO > len(pages):
            raise RuntimeError(f"Side {PAGE_NO} finnes ikke; katalogen har {len(pages)} sider.")

        page = pages[PAGE_NO - 1]
        image_url = page.get("zoom") or page.get("view") or page.get("thumb")
        if not image_url:
            raise RuntimeError("Mangler bilde-URL for siden.")

        image_response = SESSION.get(
            image_url,
            headers={"Accept": "image/avif,image/webp,image/*,*/*"},
            timeout=TIMEOUT,
        )
        image_response.raise_for_status()
        mime = image_response.headers.get("Content-Type", "image/webp").split(";")[0].lower()
        if mime not in ("image/jpeg", "image/png", "image/webp"):
            mime = "image/webp"
        if len(image_response.content) > 20 * 1024 * 1024:
            raise RuntimeError("Bildet er over 20 MB.")

        offers = get_json(f"{API_BASE}/offers?dealer_id={DEALER_ID}&limit=100")
        page_offers = [
            offer for offer in offers
            if offer.get("catalog_id") == CATALOG_ID
            and str(offer.get("catalog_page")) == str(PAGE_NO)
        ]

        result, usage = analyze(api_key, image_response.content, mime, page_offers)
        report.update({
            "status": "OK",
            "api_context_count": len(page_offers),
            "result": result,
            "usage": usage,
        })
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        print("TOKENBRUK:", json.dumps(usage), flush=True)

    except Exception as exc:
        report["status"] = "ERROR"
        report["errors"].append(f"{type(exc).__name__}: {exc}")
        print("FEIL:", report["errors"][-1], flush=True)

    with open(REPORT, "w", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)

    print(f"\nTEST FERDIG: {report['status']}", flush=True)
    print(f"Rapport: {REPORT}", flush=True)

    if report["status"] != "OK":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
