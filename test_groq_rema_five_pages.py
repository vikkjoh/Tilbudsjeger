#!/usr/bin/env python3
"""Batch test five REMA 1000 catalogue pages with the improved price-field prompt."""
import os, json, time, base64
from datetime import datetime, timezone
import requests

CATALOG_ID = "pTErUdMN"
PAGE_NUMBERS = [1, 2, 3, 4, 5]
DEALER_ID = "faa0Ym"
STORE = "REMA 1000"
MODEL = "qwen/qwen3.8-27b"
REPORT = "groq_rema_five_page_test_report.json"
TIMEOUT = 120
MIN_SECONDS_BETWEEN_CALLS = 65

PROMPT = """
Analyser hele bildet av kundeavissiden systematisk. Finn alle tilbud, og gå gjennom siden
område for område. Bildet er fasiten. API-konteksten er kun hjelpetekst, ikke bevis.

VIKTIG: Skill mellom FIRE ulike prisfelt:
1. offer_price_text = kampanjeprisen kunden betaler. Eksempel: «2 for 60,00».
2. before_price_text = tidligere ordinær pris, KUN når bildet uttrykkelig merker beløpet
   «Før», «Førpris» eller tilsvarende. Hvis slik merking mangler, bruk null.
3. unit_price_text = sammenligningspris per kg eller liter, f.eks. «Fra 120,00/kg».
   Dette er ALDRI førpris.
4. single_item_price_text = prisen for én pakke/stk. ved kjøp av bare én, f.eks. «1 stk 33,50».
   Dette er verken førpris eller kilopris.

VIKTIGE EKSEMPLER:
Hvis bildet viser «2 for 60,00», «Fra 120,00/kg» og «1 stk 33,50», skal feltene være:
offer_price_text: «2 for 60,00»
before_price_text: null
unit_price_text: «Fra 120,00/kg»
single_item_price_text: «1 stk 33,50»

Ikke flytt «Fra 120,00/kg» til førpris. Ordet «Fra» i en kilopris gjør den ikke til førpris.
Ikke flytt «1 stk 33,50» til førpris eller kilopris.
Bare bruk before_price_text når det finnes en eksplisitt førprismerking ved beløpet.
Ikke regn ut priser selv. Gjengi teksten slik den står.
«2 for X» skal stå som tilbudspris, ikke som pris per stk.
Registrer member_only=true bare når kundeavisen tydelig viser medlemskrav/medlemspris; ellers false. Ikke anta medlemskrav uten tydelig merking.\nTa med pakningsstørrelse, medlemskrav bare når tydelig vist, plassering og kort ordrett
price_evidence fra prisområdet. Ikke gjett; bruk null ved usikkerhet.
Finn alle tilbud, også små tilbud ved siden av store bilder.

Returner KUN gyldig JSON med denne strukturen:
{
  "offers": [
    {
      "product": "produktnavn",
      "offer_price_text": "kampanjepris",
      "before_price_text": null,
      "unit_price_text": "kilopris/literpris eller null",
      "single_item_price_text": "pris for én pakke/stk. eller null",
      "package_text": "pakningsstørrelse eller null",
      "member_only": false,
      "location_on_page": "plassering",
      "price_evidence": "ordrett tekst fra prisområdet",
      "confidence": "high/medium/low"
    }
  ],
  "areas_checked": [],
  "not_found_or_unclear": []
}
"""

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "Tilbudsjeger/1.1", "Accept": "application/json"})

def get_json(url):
    r = SESSION.get(url, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()

def main():
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        raise SystemExit("Mangler miljøvariabelen GROQ_API_KEY.")

    pages = get_json(f"https://squid-api.tjek.com/v2/catalogs/{CATALOG_ID}/pages")
    if isinstance(pages, dict):
        pages = pages.get("pages") or pages.get("items") or []
    if max(PAGE_NUMBERS) > len(pages):
        raise SystemExit(f"Kataloget har bare {len(pages)} sider.")

    all_offers = get_json(
        f"https://api.etilbudsavis.dk/v2/offers?dealer_id={DEALER_ID}&limit=100"
    )
    results = []
    total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    last_call = None

    for index, page_no in enumerate(PAGE_NUMBERS):
        if last_call is not None:
            wait = MIN_SECONDS_BETWEEN_CALLS - (time.monotonic() - last_call)
            if wait > 0:
                print(f"\nVenter {wait:.1f} sekunder før neste Groq-kall.", flush=True)
                time.sleep(wait)

        print(f"\n{'='*18} REMA 1000 – SIDE {page_no} {'='*18}", flush=True)
        page = pages[page_no - 1]
        image_url = page.get("zoom") or page.get("view") or page.get("thumb")
        if not image_url:
            results.append({"page": page_no, "error": "Fant ingen bilde-URL"})
            continue

        try:
            img = SESSION.get(
                image_url,
                headers={"Accept": "image/avif,image/webp,image/*,*/*"},
                timeout=TIMEOUT
            )
            img.raise_for_status()
            mime = img.headers.get("Content-Type", "image/webp").split(";")[0].lower()
            if mime not in ("image/jpeg", "image/png", "image/webp"):
                mime = "image/webp"

            page_offers = [
                o for o in all_offers
                if o.get("catalog_id") == CATALOG_ID
                and str(o.get("catalog_page")) == str(page_no)
            ]
            api_context = [
                " ".join(str(o.get("heading") or o.get("description") or "").split())[:180]
                for o in page_offers
            ]
            prompt = (
                PROMPT
                + f"\nButikk: {STORE}. Katalog: {CATALOG_ID}. Side: {page_no}.\n"
                + "Tjek API-kontekst (kun hjelp, ikke fasit):\n- "
                + ("\n- ".join(api_context) if api_context else "Ingen API-kontekst.")
            )
            data_url = "data:" + mime + ";base64," + base64.b64encode(img.content).decode("ascii")
            payload = {
                "model": MODEL,
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_url}}
                ]}],
                "temperature": 0.1,
                "max_completion_tokens": 1800,
                "response_format": {"type": "json_object"}
            }
            last_call = time.monotonic()
            response = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload,
                timeout=TIMEOUT
            )
            response.raise_for_status()
            body = response.json()
            parsed = json.loads(body["choices"][0]["message"]["content"])
            usage = body.get("usage", {})
            for k in total_usage:
                total_usage[k] += usage.get(k, 0)

            entry = {
                "page": page_no,
                "api_context_count": len(page_offers),
                "result": parsed,
                "usage": usage
            }
            results.append(entry)
            print(json.dumps(parsed, ensure_ascii=False, indent=2), flush=True)
            print("TOKENBRUK:", json.dumps(usage), flush=True)

        except Exception as exc:
            results.append({"page": page_no, "error": str(exc)})
            print(f"FEIL PÅ SIDE {page_no}: {exc}", flush=True)

        report = {
            "store": STORE,
            "catalog_id": CATALOG_ID,
            "pages_requested": PAGE_NUMBERS,
            "model": MODEL,
            "prompt_version": "rema-five-pages-price-fields-v3",
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "results": results,
            "total_usage": total_usage
        }
        with open(REPORT, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)

    print("\nTEST FERDIG")
    print("Sider forsøkt:", len(results), "| Feil:", sum("error" in r for r in results))
    print("SAMLET TOKENBRUK:", json.dumps(total_usage))
    print("Rapport lagret:", REPORT)
    if any("error" in r for r in results):
        raise SystemExit(1)

if __name__ == "__main__":
    main()
