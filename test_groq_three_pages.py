#!/usr/bin/env python3
"""Systematic Groq validation on three selected flyer pages."""
import os
import json
import time
import base64
import requests

API_BASE = "https://api.etilbudsavis.dk/v2"
PAGES_BASE = "https://squid-api.tjek.com/v2/catalogs"
STORES = {
    "Extra": "80742m",
    "REMA 1000": "faa0Ym",
}
MODEL = "qwen/qwen3.8-27b"
# Deliberately spread calls out to respect the free-tier output-token rate limit.
PAUSE_SECONDS = 65
TIMEOUT = 120
REPORT = "groq_three_page_validation_report.json"

TARGETS = [
    {"store": "Extra", "dealer_id": STORES["Extra"], "catalog_id": "gRe2V5tD", "page": 16,
     "purpose": "Systematic full-page coverage; previously missed small offers"},
    {"store": "Extra", "dealer_id": STORES["Extra"], "catalog_id": "gRe2V5tD", "page": 26,
     "purpose": "Multi-buy offers and price association"},
    {"store": "REMA 1000", "dealer_id": STORES["REMA 1000"], "catalog_id": "pTErUdMN", "page": 4,
     "purpose": "Before-price versus unit-price classification"},
]

PROMPT = """
Analyser hele kundeavis-siden systematisk og finn alle tilbud. Gå gjennom siden område for
område, fra øverst til venstre mot høyre, rad for rad. Ta en ekstra kontrollrunde over hele siden.

Bildet er fasiten. API-listen nedenfor er kun hjelpekontekst og må aldri brukes som bevis for at
et tilbud eller en pris finnes.

For hvert tilbud skal du skille tydelig mellom:
1. offer_price_text: prisen kunden faktisk betaler for varen/pakken.
2. before_price_text: tidligere ordinær pris, KUN dersom den er tydelig merket «Før»,
   «Førpris» eller tilsvarende på bildet. Ellers null.
3. unit_price_text: kilopris, literpris, stykkpris eller annen sammenligningspris.
   Kilopris/literpris er ALDRI førpris.
4. package_text: pakningsstørrelse/antall, f.eks. «4 x 125 g».
5. member_only: true bare dersom bildet tydelig viser at prisen krever medlemskap.

Prisregler:
- Les etiketten ved hvert beløp. «Pr kg», «kr/kg», «Pr liter» osv. betyr unit_price_text.
- «Før» eller «Førpris» betyr before_price_text.
- Ikke kopier samme beløp til både førpris og kilopris med mindre begge etikettene faktisk står
  separat på bildet.
- «2 for X» skal registreres som hele kampanjeuttrykket i offer_price_text.
- Ikke forveksle pant, medlemspris, kilopris eller flerpakning med ordinær tilbudspris.
- Ikke gjett. Bruk null dersom teksten ikke kan leses sikkert.
- Ikke slå sammen ulike produkter/varianter.
- Ta med kort, ordrett tekst fra prisområdet i price_evidence.
- Oppgi plassering på siden.
- Kontroller at alle synlige tilbud er med, også små tilbud som ligger ved siden av store bilder.

Returner KUN gyldig JSON:
{
  "offers": [
    {
      "product": "produktnavn",
      "offer_price_text": "29,90 eller 2 for 30,00",
      "before_price_text": null,
      "unit_price_text": "kilopris/literpris eller null",
      "package_text": "pakningsstørrelse eller null",
      "member_only": false,
      "location_on_page": "øverst/midt/nederst og venstre/midt/høyre",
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


def get_pages(catalog_id, cache):
    if catalog_id not in cache:
        pages = get_json(f"{PAGES_BASE}/{catalog_id}/pages")
        if isinstance(pages, dict):
            pages = pages.get("pages") or pages.get("items") or []
        cache[catalog_id] = pages
    return cache[catalog_id]


def analyze(api_key, image_bytes, mime, target, api_offers):
    context = [
        " ".join(str(o.get("heading") or o.get("description") or "").split())[:180]
        for o in api_offers
    ]
    prompt = (
        PROMPT
        + f"\nButikk: {target['store']}. Katalog: {target['catalog_id']}. Side: {target['page']}.\n"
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
        "max_completion_tokens": 1800,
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
        "prompt_version": "systematic-price-classification-v2",
        "pages_attempted": 0,
        "errors": [],
        "results": [],
        "token_totals": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
    page_cache = {}
    offers_cache = {}
    last_call = 0.0

    for target in TARGETS:
        store = target["store"]
        catalog_id = target["catalog_id"]
        page_no = target["page"]
        item = {**target, "status": "PENDING"}
        report["pages_attempted"] += 1

        try:
            pages = get_pages(catalog_id, page_cache)
            if page_no < 1 or page_no > len(pages):
                raise RuntimeError(
                    f"Katalogside {page_no} finnes ikke; katalogen har {len(pages)} sider."
                )
            page = pages[page_no - 1]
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

            if store not in offers_cache:
                offers_cache[store] = get_json(
                    f"{API_BASE}/offers?dealer_id={target['dealer_id']}&limit=100"
                )
            page_offers = [
                offer for offer in offers_cache[store]
                if offer.get("catalog_id") == catalog_id
                and str(offer.get("catalog_page")) == str(page_no)
            ]

            wait = PAUSE_SECONDS - (time.time() - last_call)
            if last_call and wait > 0:
                print(f"Venter {wait:.1f} sekunder for å holde avstand mellom Groq-kall.", flush=True)
                time.sleep(wait)

            result, usage = analyze(
                api_key, image_response.content, mime, target, page_offers
            )
            last_call = time.time()
            item.update({
                "status": "OK",
                "api_context_count": len(page_offers),
                "groq_result": result,
                "usage": usage,
            })
            for key in report["token_totals"]:
                report["token_totals"][key] += int(usage.get(key, 0) or 0)

            print(f"\n{store} | {catalog_id} | side {page_no}", flush=True)
            print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
            print("TOKENBRUK:", json.dumps(usage), flush=True)

        except Exception as exc:
            item.update({"status": "ERROR", "error": f"{type(exc).__name__}: {exc}"})
            report["errors"].append(item["error"])
            print(f"FEIL {store} {catalog_id} side {page_no}: {item['error']}", flush=True)

        report["results"].append(item)
        with open(REPORT, "w", encoding="utf-8") as file:
            json.dump(report, file, ensure_ascii=False, indent=2)

    print(
        f"\nTEST FERDIG: {report['pages_attempted']} sider forsøkt, "
        f"{len(report['errors'])} feil.",
        flush=True,
    )
    print("SAMLET TOKENBRUK:", json.dumps(report["token_totals"]), flush=True)
    print(f"Rapport: {REPORT}", flush=True)

    if report["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
