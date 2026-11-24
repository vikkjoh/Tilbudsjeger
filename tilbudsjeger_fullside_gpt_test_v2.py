#!/usr/bin/env python3
"""Standalone full-page vision test for Tilbudsjeger. No database writes or email."""
import os
import json
import time
import base64
import requests

API_BASE = "https://api.etilbudsavis.dk/v2"
PAGES_BASE = "https://squid-api.tjek.com/v2/catalogs"
OPENAI_URL = "https://api.openai.com/v1/chat/completions"
MODEL = os.getenv("OPENAI_MODEL", "gpt-6.2-sol")
STORE = "Extra"
DEALER_ID = "80742m"
TARGET_PAGE = int(os.getenv("OPENAI_TEST_PAGE", "1"))
TARGET_CATALOG = os.getenv("OPENAI_TEST_CATALOG", "5wNnOfE9")
PAUSE_SECONDS = float(os.getenv("OPENAI_PAUSE_SECONDS", "3"))
OUTPUT_FILE = "gpt_sol_fullpage_audit_v2.json"

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "Tilbudsjeger/1.2", "Accept": "application/json"})

EXTRACT_PROMPT = r'''Du analyserer et HELT sidebilde fra en norsk dagligvare-kundeavis.
Finn ALLE selvstendige tilbud og priser som faktisk er synlige på hele siden.
Gå systematisk fra topp til bunn og venstre mot høyre. Ikke begrens deg til API-data.

For hvert tilbud: produkt/produktgruppe, tilbudspris, eventuell medlemspris,
eventuell ordinær pris, eventuell førpris (kun tydelig merket FØR/Førpris),
rabattprosent, enhetspris, medlemskrav og kort synlig tekstdokumentasjon.

Regler:
- Ta med alle prisede tilbud, også produktgrupper og flerpakning/«3 for».
- Ikke tell pant eller generell informasjon som eget tilbud.
- Ikke utled førpris fra rabattprosent eller ordinær pris.
- Skill medlemspris fra ordinær pris og førpris.
- Ved uleselig pris: bruk null og forklar i notes.
- Ikke gjett eller finn på priser. Bruk norsk tallformat.
- Ta med prisintervaller nøyaktig slik de står.

Returner KUN gyldig JSON med denne strukturen:
{"offers":[{"product":"","offer_price_text":null,"member_price_text":null,"ordinary_price_text":null,"before_price_text":null,"discount_text":null,"unit_price_text":null,"member_only":false,"other_price_text":null,"evidence":"","notes":"","confidence":"high/medium/low"}],"unreadable_areas":[]}'''

# The placeholder is deliberately replaced with str.replace(), never str.format().
# This prevents JSON braces in the prompt from being treated as format fields.
VERIFY_PROMPT = r'''Gjør nå en NY og uavhengig gjennomgang av HELE det samme kundeavisbildet.
Les fra topp til bunn og venstre mot høyre. Ikke stol blindt på første analyse.
Finn alle tilbud første analyse overså, og rett feil i produktnavn eller priser.
Skill tilbudspris, medlemspris, ordinær pris, førpris, rabatt og enhetspris.
Ikke utled eller gjett priser. Ta med alle synlige prisede tilbud.

FØRSTE ANALYSE (kun som sammenligningsgrunnlag):
__FIRST_ANALYSIS_JSON__

Returner KUN gyldig JSON med samme offers-struktur som første analyse og feltet
"missing_or_unclear" for eventuelle manglende eller uleselige områder:
{"offers":[{"product":"","offer_price_text":null,"member_price_text":null,"ordinary_price_text":null,"before_price_text":null,"discount_text":null,"unit_price_text":null,"member_only":false,"other_price_text":null,"evidence":"","notes":"","confidence":"high/medium/low"}],"missing_or_unclear":[]}'''


def get_json(url):
    response = SESSION.get(url, timeout=90)
    response.raise_for_status()
    return response.json()


def ask(api_key, prompt, image_bytes, mime_type):
    encoded = base64.b64encode(image_bytes).decode("ascii")
    data_url = f"data:{mime_type};base64,{encoded}"
    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": data_url}},
        ]}],
        "max_completion_tokens": 3000,
        "reasoning_effort": "low",
        "response_format": {"type": "json_object"},
    }
    response = requests.post(
        OPENAI_URL,
        headers={"Authorization": f"Bearer {api_key}"},
        json=payload,
        timeout=180,
    )
    if not response.ok:
        raise RuntimeError(f"OpenAI HTTP {response.status_code}: {response.text[:1200]}")
    body = response.json()
    content = body.get("choices", [{}])[0].get("message", {}).get("content")
    if not content:
        raise RuntimeError("OpenAI returnerte tomt svar")
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"OpenAI returnerte ugyldig JSON: {content[:1200]}") from exc
    return parsed, body.get("usage", {})


def main():
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY mangler i GitHub Secrets")

    # Resolve the requested catalog explicitly; do not silently switch catalogs.
    catalog_id = TARGET_CATALOG
    pages_data = get_json(f"{PAGES_BASE}/{catalog_id}/pages")
    if isinstance(pages_data, dict):
        pages = pages_data.get("pages") or pages_data.get("items") or []
    else:
        pages = pages_data
    page_index = TARGET_PAGE - 1
    if page_index < 0 or page_index >= len(pages):
        raise RuntimeError(
            f"Fant ikke side {TARGET_PAGE} i katalog {catalog_id}; antall sider: {len(pages)}"
        )

    page = pages[page_index]
    image_url = page.get("zoom") or page.get("view") or page.get("thumb")
    if not image_url:
        raise RuntimeError(f"Fant ingen bilde-URL på side {TARGET_PAGE}; sidefelter: {list(page)}")

    image_response = SESSION.get(image_url, timeout=90)
    image_response.raise_for_status()
    image_bytes = image_response.content
    mime_type = image_response.headers.get("Content-Type", "image/webp").split(";")[0].lower()
    if mime_type not in ("image/jpeg", "image/png", "image/webp"):
        raise RuntimeError(f"Uventet bildetype fra sidebildet: {mime_type}")

    # API data is context only. It must not limit which offers are extracted.
    api_response = get_json(f"{API_BASE}/offers?dealer_id={DEALER_ID}&limit=100")
    if isinstance(api_response, dict):
        api_offers = api_response.get("offers") or api_response.get("items") or []
    else:
        api_offers = api_response
    page_context = []
    for item in api_offers:
        if item.get("catalog_id") == catalog_id and str(item.get("catalog_page")) == str(TARGET_PAGE):
            pricing = item.get("pricing") or {}
            page_context.append({
                "name": item.get("heading") or item.get("name"),
                "price": pricing.get("price"),
                "description": item.get("description"),
                "page": item.get("catalog_page"),
            })

    page_note = f"\nButikk: {STORE}. Katalog: {catalog_id}. Side: {TARGET_PAGE}.\n"
    first, usage_first = ask(
        api_key,
        EXTRACT_PROMPT + page_note + "API-treff (kun støtte, ikke avgrensning):\n"
        + json.dumps(page_context, ensure_ascii=False),
        image_bytes,
        mime_type,
    )

    time.sleep(PAUSE_SECONDS)
    verify_prompt = VERIFY_PROMPT.replace(
        "__FIRST_ANALYSIS_JSON__", json.dumps(first, ensure_ascii=False)
    )
    second, usage_second = ask(api_key, verify_prompt, image_bytes, mime_type)

    report = {
        "model": MODEL,
        "store": STORE,
        "catalog_id": catalog_id,
        "page": TARGET_PAGE,
        "image_bytes": len(image_bytes),
        "api_offer_count_on_page": len(page_context),
        "api_offers_on_page": page_context,
        "first_pass": first,
        "verification_pass": second,
        "token_usage": {"first": usage_first, "second": usage_second},
        "safety": {"email_sent": False, "database_modified": False},
    }
    with open(OUTPUT_FILE, "w", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\nAudit lagret i {OUTPUT_FILE}. Ingen e-post sendt og ingen database endret.")


if __name__ == "__main__":
    main()
