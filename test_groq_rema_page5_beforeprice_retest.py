#!/usr/bin/env python3
"""Retest REMA 1000 page 5 with an extra-strict rule for before prices."""
import os
import json
import time
import base64
import requests

CATALOG_ID = "pTErUdMN"
PAGE_NO = 5
DEALER_ID = "faa0Ym"
STORE = "REMA 1000"
MODEL = "qwen/qwen3.8-27b"
REPORT = "groq_rema_page5_beforeprice_retest.json"
TIMEOUT = 120

PROMPT = """
Analyser hele bildet av kundeavissiden systematisk. Finn alle tilbud, og gå gjennom siden
område for område. Bildet er fasiten. API-konteksten er kun hjelpetekst, ikke bevis.

VIKTIG: Skill mellom FIRE ulike prisfelt:
1. offer_price_text = kampanjeprisen kunden betaler. Eksempel: «2 for 60,00».
2. before_price_text = tidligere ordinær pris, KUN når selve bildet tydelig viser
   en eksplisitt merking som «FØR», «Førpris» eller tilsvarende direkte knyttet til beløpet.
   Hvis du ikke kan peke på denne merkingen i bildet, SKAL before_price_text være null.
   Ikke utled førpris fra produktets vanlige pris, API-data, prisforskjell, andre sider
   eller antakelser. En pris uten eksplisitt førmerking er aldri førpris.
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
Bare bruk before_price_text når det finnes en eksplisitt førprismerking ved beløpet. Price_evidence må inneholde selve «FØR»/«Førpris»-merkingen og beløpet som dokumenterer førprisen. Hvis price_evidence ikke viser slik merking, skal before_price_text være null.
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
    response = SESSION.get(url, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()

def main():
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        raise SystemExit("Mangler miljøvariabelen GROQ_API_KEY.")

    pages = get_json(f"https://squid-api.tjek.com/v2/catalogs/{CATALOG_ID}/pages")
    if isinstance(pages, dict):
        pages = pages.get("pages") or pages.get("items") or []
    if PAGE_NO < 1 or PAGE_NO > len(pages):
        raise SystemExit(f"Side {PAGE_NO} finnes ikke i katalogen ({len(pages)} sider).")

    page = pages[PAGE_NO - 1]
    image_url = page.get("zoom") or page.get("view") or page.get("thumb")
    if not image_url:
        raise SystemExit("Fant ingen bilde-URL for siden.")

    image_response = SESSION.get(
        image_url, headers={"Accept": "image/avif,image/webp,image/*,*/*"}, timeout=TIMEOUT
    )
    image_response.raise_for_status()
    mime = image_response.headers.get("Content-Type", "image/webp").split(";")[0].lower()
    if mime not in ("image/jpeg", "image/png", "image/webp"):
        mime = "image/webp"

    offers = get_json(
        f"https://api.etilbudsavis.dk/v2/offers?dealer_id={DEALER_ID}&limit=100"
    )
    page_offers = [
        o for o in offers
        if o.get("catalog_id") == CATALOG_ID
        and str(o.get("catalog_page")) == str(PAGE_NO)
    ]
    api_context = [
        " ".join(str(o.get("heading") or o.get("description") or "").split())[:180]
        for o in page_offers
    ]
    prompt = (
        PROMPT
        + f"\nButikk: {STORE}. Katalog: {CATALOG_ID}. Side: {PAGE_NO}.\n"
        + "Tjek API-kontekst (kun hjelp, ikke fasit):\n- "
        + ("\n- ".join(api_context) if api_context else "Ingen API-kontekst.")
    )
    data_url = "data:" + mime + ";base64," + base64.b64encode(image_response.content).decode("ascii")
    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": data_url}},
        ]}],
        "temperature": 0.1,
        "max_completion_tokens": 1800,
        "response_format": {"type": "json_object"},
    }

    response = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json=payload,
        timeout=TIMEOUT,
    )
    if not response.ok:
        raise SystemExit(f"Groq HTTP {response.status_code}: {response.text[:1600]}")

    body = response.json()
    result = json.loads(body["choices"][0]["message"]["content"])
    report = {
        "store": STORE,
        "catalog_id": CATALOG_ID,
        "page": PAGE_NO,
        "model": MODEL,
        "prompt_version": "rema-page5-beforeprice-strict-v4",
        "api_context_count": len(page_offers),
        "result": result,
        "usage": body.get("usage", {}),
    }
    with open(REPORT, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print(json.dumps(result, ensure_ascii=False, indent=2))
    print("TOKENBRUK:", json.dumps(body.get("usage", {})))
    print(f"Rapport lagret: {REPORT}")

if __name__ == "__main__":
    main()
