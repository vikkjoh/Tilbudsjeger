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
STORE = "REMA 1000"
DEALER_ID = "faa0Ym"
START_PAGE = int(os.getenv("OPENAI_START_PAGE", "1"))
END_PAGE = int(os.getenv("OPENAI_END_PAGE", "5"))
TARGET_CATALOG = os.getenv("OPENAI_TEST_CATALOG", "").strip()
PAUSE_SECONDS = float(os.getenv("OPENAI_PAUSE_SECONDS", "3"))
OUTPUT_FILE = "gpt_sol_fullpage_rema_5pages_audit_v1.json"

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
    if START_PAGE < 1 or END_PAGE < START_PAGE:
        raise RuntimeError("Ugyldig sideintervall")

    # Discover current REMA catalogue(s) from the dealer offers instead of
    # relying on a hard-coded catalogue ID that may have expired.
    api_response = get_json(f"{API_BASE}/offers?dealer_id={DEALER_ID}&limit=100")
    if isinstance(api_response, dict):
        api_offers = api_response.get("offers") or api_response.get("items") or []
    else:
        api_offers = api_response

    if not isinstance(api_offers, list):
        raise RuntimeError("Uventet svarformat fra offers-endepunktet")

    if TARGET_CATALOG:
        catalog_ids = [TARGET_CATALOG]
    else:
        catalog_ids = list(dict.fromkeys(
            item.get("catalog_id") for item in api_offers if item.get("catalog_id")
        ))

    catalog_candidates = []
    for candidate_id in catalog_ids:
        candidate_data = get_json(f"{PAGES_BASE}/{candidate_id}/pages")
        if isinstance(candidate_data, dict):
            candidate_pages = candidate_data.get("pages") or candidate_data.get("items") or []
        else:
            candidate_pages = candidate_data
        if isinstance(candidate_pages, list) and candidate_pages:
            candidate_offer_count = sum(
                1 for item in api_offers if item.get("catalog_id") == candidate_id
            )
            catalog_candidates.append((candidate_id, candidate_pages, candidate_offer_count))
            print(
                f"Fant REMA-katalog {candidate_id}: {len(candidate_pages)} sider, "
                f"{candidate_offer_count} API-tilbud.", flush=True
            )

    if not catalog_candidates:
        raise RuntimeError(
            "Fant ingen gyldige REMA-kataloger med sider via offers-API-et. "
            "Kontroller dealer-ID eller API-svar."
        )

    # Prefer the catalogue with the most pages, then the most associated offers.
    catalog_id, pages, _ = max(
        catalog_candidates, key=lambda item: (len(item[1]), item[2])
    )
    print(f"\nValgt REMA-katalog: {catalog_id} ({len(pages)} sider).", flush=True)

    if END_PAGE > len(pages):
        raise RuntimeError(
            f"Ba om side {START_PAGE}-{END_PAGE}, men valgt katalog {catalog_id} "
            f"har bare {len(pages)} sider"
        )

    page_reports = []
    total_first_tokens = 0
    total_second_tokens = 0

    for page_number in range(START_PAGE, END_PAGE + 1):
        page = pages[page_number - 1]
        image_url = page.get("zoom") or page.get("view") or page.get("thumb")
        if not image_url:
            raise RuntimeError(
                f"Fant ingen bilde-URL på side {page_number}; sidefelter: {list(page)}"
            )

        image_response = SESSION.get(image_url, timeout=90)
        image_response.raise_for_status()
        image_bytes = image_response.content
        mime_type = image_response.headers.get("Content-Type", "image/webp").split(";")[0].lower()
        if mime_type not in ("image/jpeg", "image/png", "image/webp"):
            raise RuntimeError(f"Uventet bildetype på side {page_number}: {mime_type}")

        page_context = []
        for item in api_offers:
            if item.get("catalog_id") == catalog_id and str(item.get("catalog_page")) == str(page_number):
                pricing = item.get("pricing") or {}
                page_context.append({
                    "name": item.get("heading") or item.get("name"),
                    "price": pricing.get("price"),
                    "description": item.get("description"),
                    "page": item.get("catalog_page"),
                })

        page_note = (
            f"\nButikk: {STORE}. Katalog: {catalog_id}. Side: {page_number}.\n"
        )
        first, usage_first = ask(
            api_key,
            EXTRACT_PROMPT + page_note
            + "API-treff (kun støtte, ikke avgrensning):\n"
            + json.dumps(page_context, ensure_ascii=False),
            image_bytes,
            mime_type,
        )

        time.sleep(PAUSE_SECONDS)
        verify_prompt = VERIFY_PROMPT.replace(
            "__FIRST_ANALYSIS_JSON__", json.dumps(first, ensure_ascii=False)
        )
        second, usage_second = ask(api_key, verify_prompt, image_bytes, mime_type)

        total_first_tokens += usage_first.get("total_tokens", 0)
        total_second_tokens += usage_second.get("total_tokens", 0)

        page_reports.append({
            "page": page_number,
            "image_bytes": len(image_bytes),
            "api_offer_count_on_page": len(page_context),
            "api_offers_on_page": page_context,
            "first_pass": first,
            "verification_pass": second,
            "token_usage": {"first": usage_first, "second": usage_second},
        })

        first_count = len(first.get("offers", []))
        second_count = len(second.get("offers", []))
        print(
            f"Side {page_number}: første analyse {first_count} tilbud; "
            f"kontroll {second_count} tilbud; API-treff {len(page_context)}."
        )
        if page_number < END_PAGE:
            time.sleep(PAUSE_SECONDS)

    report = {
        "model": MODEL,
        "store": STORE,
        "catalog_id": catalog_id,
        "pages_requested": list(range(START_PAGE, END_PAGE + 1)),
        "page_count": len(page_reports),
        "pages": page_reports,
        "token_usage_totals": {
            "first_pass_total_tokens": total_first_tokens,
            "verification_pass_total_tokens": total_second_tokens,
            "all_calls_total_tokens": total_first_tokens + total_second_tokens,
        },
        "safety": {"email_sent": False, "database_modified": False},
    }
    with open(OUTPUT_FILE, "w", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(
        f"\nAudit lagret i {OUTPUT_FILE}. "
        "Ingen e-post sendt og ingen database endret."
    )


if __name__ == "__main__":
    main()
