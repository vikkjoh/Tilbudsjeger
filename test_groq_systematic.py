#!/usr/bin/env python3
"""Focused Groq prompt test: Extra catalogue pages 16 and 17 only.

This is a standalone test. It does not modify tilbudsjeger.py or any existing workflow.
"""
import os
import json
import time
import base64
import requests

API_BASE = "https://api.etilbudsavis.dk/v2"
PAGES_BASE = "https://squid-api.tjek.com/v2/catalogs"
STORE = "Extra"
DEALER_ID = "80742m"
MODEL = "qwen/qwen3.8-27b"
# Confirmed catalogue/page pairs from the previous test run.
TARGET_PAGES = [
    {"catalog_id": "gRe2V5tD", "page": 16},
    {"catalog_id": "laMeYH7h", "page": 17},
]
PAUSE_SECONDS = 35
TIMEOUT = 120
REPORT = "groq_systematic_test_report.json"

PROMPT = """
Du skal gjøre en SYSTEMATISK og FULLSTENDIG visuell gjennomgang av hele kundeavis-siden.
Målet er å finne ALLE separate produkter/tilbud som faktisk vises på siden – ikke bare de
største eller mest fremtredende tilbudene.

Arbeidsmetode – følg alle trinn:
1. Del siden mentalt inn i et rutenett: øverst, midten og nederst; venstre, midten og høyre.
2. Gå gjennom hvert område i fast rekkefølge, fra øverst til venstre mot høyre, rad for rad.
3. Se etter alle produktbilder, produktnavn, prisfelt, små prisetiketter og tilbudsbokser.
   Ikke hopp over små tilbud eller tilbud som ligger ved siden av store bilder/oppskrifter.
4. Koble hvert produkt til riktig pris ved hjelp av nærhet, tekst og visuell plassering.
5. Før du svarer: ta en ny kontrollrunde over HELE siden og spør deg selv om hvert område
   inneholder et tilbud som mangler i listen.
6. Fjern eventuelle duplikater, men behold ulike varianter/størrelser dersom de har egne priser.

Viktige regler:
- Registrer bare tilbud som faktisk kan leses på bildet. Ikke finn på produkter eller priser.
- Ikke bruk API-produktlisten som fasit eller som bevis på at et tilbud finnes. Den er kun
  hjelpekontekst. Bildet er fasiten.
- Skill tilbudspris, førpris, kilopris/literpris, pant, medlemspris og flerpakning.
- En pris som står «2 for X» skal gjengis som flerpakningstilbud, ikke som stykkpris.
- Førpris skal bare oppgis når den er tydelig merket FØR/førpris.
- Hvis du er usikker på en kobling, legg den i not_found_or_unclear i stedet for å gjette.
- Ikke slå sammen flere ulike tilbud til ett produkt.
- Oppgi kort hvor på siden tilbudet befinner seg, slik at resultatet kan kontrolleres.

Returner KUN gyldig JSON med denne strukturen:
{
  "offers": [
    {
      "product": "produktnavn",
      "offer_price_text": "29,90",
      "before_price_text": null,
      "unit_price_text": "kilopris eller null",
      "member_only": false,
      "location_on_page": "øverst/midt/nederst og venstre/midt/høyre",
      "evidence": "kort visuell begrunnelse",
      "confidence": "high/medium/low"
    }
  ],
  "areas_checked": ["øverst venstre", "øverst midt", "øverst høyre",
                    "midt venstre", "midt midt", "midt høyre",
                    "nederst venstre", "nederst midt", "nederst høyre"],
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


def analyze(api_key, image_bytes, mime, catalog_id, page_no, api_offers):
    context = [
        " ".join(str(o.get("heading") or o.get("description") or "").split())[:180]
        for o in api_offers
    ]
    prompt = (
        PROMPT
        + f"\nButikk: {STORE}. Katalog: {catalog_id}. Side: {page_no}.\n"
        + "Mulig Tjek API-kontekst (kun hjelp, ikke fasit):\n- "
        + ("\n- ".join(context) if context else "Ingen API-kontekst tilgjengelig.")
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
        "prompt_version": "systematic-v1",
        "pages_attempted": 0,
        "errors": [],
        "results": [],
        "token_totals": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
    catalogue_cache = {}
    last_call = 0.0

    for target in TARGET_PAGES:
        catalog_id = target["catalog_id"]
        page_no = target["page"]
        item = {"store": STORE, "catalog_id": catalog_id, "page": page_no}
        report["pages_attempted"] += 1
        try:
            if catalog_id not in catalogue_cache:
                pages = get_json(f"{PAGES_BASE}/{catalog_id}/pages")
                if isinstance(pages, dict):
                    pages = pages.get("pages") or pages.get("items") or []
                catalogue_cache[catalog_id] = pages
            pages = catalogue_cache[catalog_id]
            if page_no < 1 or page_no > len(pages):
                raise RuntimeError(f"Katalogside {page_no} finnes ikke; katalogen har {len(pages)} sider.")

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

            # API entries are supplied only as secondary context; image remains authoritative.
            offers = get_json(f"{API_BASE}/offers?dealer_id={DEALER_ID}&limit=100")
            page_offers = [
                offer for offer in offers
                if offer.get("catalog_id") == catalog_id
                and str(offer.get("catalog_page")) == str(page_no)
            ]

            wait = PAUSE_SECONDS - (time.time() - last_call)
            if last_call and wait > 0:
                time.sleep(wait)
            result, usage = analyze(
                api_key, image_response.content, mime, catalog_id, page_no, page_offers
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
            print(f"\n{STORE} | {catalog_id} | side {page_no}", flush=True)
            print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
            print("TOKENBRUK:", json.dumps(usage), flush=True)
        except Exception as exc:
            item.update({"status": "ERROR", "error": f"{type(exc).__name__}: {exc}"})
            report["errors"].append(item["error"])
            print(f"FEIL {STORE} {catalog_id} side {page_no}: {item['error']}", flush=True)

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


if __name__ == "__main__":
    main()
