#!/usr/bin/env python3
"""Full catalogue vision audit for REMA 1000 and Extra.

This is a standalone test: it does not import the production application,
write to offers.sqlite3, or send email. It scans every page in the currently
active catalogue selected from each dealer's API offers, using two model passes
per page and retaining API matches as comparison context only.
"""
import os
import json
import time
import base64
from datetime import datetime, timezone

import requests

API_BASE = "https://api.etilbudsavis.dk/v2"
PAGES_BASE = "https://squid-api.tjek.com/v2/catalogs"
OPENAI_URL = "https://api.openai.com/v1/chat/completions"
MODEL = os.getenv("OPENAI_MODEL", "gpt-6.2-sol")
PAUSE_SECONDS = float(os.getenv("OPENAI_PAUSE_SECONDS", "3"))
OUTPUT_FILE = os.getenv("OPENAI_OUTPUT_FILE", "gpt_sol_full_catalogue_audit.json")
DEALERS = [
    {"store": "REMA 1000", "dealer_id": "faa0Ym"},
    {"store": "Extra", "dealer_id": "80742m"},
]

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
- Ikke tell oppskriftens sluttsum/makspris som et eget produkttilbud.
- Ikke utled førpris fra rabattprosent eller ordinær pris.
- Skill medlemspris fra ordinær pris og førpris.
- Les kilopris/literpris nøyaktig slik den står. Ikke regn den ut hvis den mangler.
- Ved uleselig pris: bruk null og forklar i notes.
- Ikke gjett eller finn på priser. Bruk norsk tallformat.
- Ta med prisintervaller nøyaktig slik de står.

Returner KUN gyldig JSON med denne strukturen:
{"offers":[{"product":"","offer_price_text":null,"member_price_text":null,"ordinary_price_text":null,"before_price_text":null,"discount_text":null,"unit_price_text":null,"member_only":false,"other_price_text":null,"evidence":"","notes":"","confidence":"high/medium/low"}],"unreadable_areas":[]}'''

VERIFY_PROMPT = r'''Gjør nå en NY og uavhengig gjennomgang av HELE det samme kundeavisbildet.
Les fra topp til bunn og venstre mot høyre. Ikke stol blindt på første analyse.
Finn alle tilbud første analyse overså, og rett feil i produktnavn eller priser.
Skill tilbudspris, medlemspris, ordinær pris, førpris, rabatt og enhetspris.
Ikke utled eller gjett priser. Les kilopris/literpris nøyaktig slik den står.
Ikke tell oppskriftens sluttsum/makspris som et eget produkttilbud.
Ta med alle synlige prisede tilbud.

FØRSTE ANALYSE (kun som sammenligningsgrunnlag):
__FIRST_ANALYSIS_JSON__

Returner KUN gyldig JSON med samme offers-struktur som første analyse og feltet
"missing_or_unclear" for eventuelle manglende eller uleselige områder:
{"offers":[{"product":"","offer_price_text":null,"member_price_text":null,"ordinary_price_text":null,"before_price_text":null,"discount_text":null,"unit_price_text":null,"member_only":false,"other_price_text":null,"evidence":"","notes":"","confidence":"high/medium/low"}],"missing_or_unclear":[]}'''


def get_json(url):
    response = SESSION.get(url, timeout=90)
    response.raise_for_status()
    return response.json()


def unpack_list(payload, *keys):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, list):
                return value
    raise RuntimeError(f"Uventet API-svarformat: {type(payload).__name__}")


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
        timeout=240,
    )
    if not response.ok:
        raise RuntimeError(f"OpenAI HTTP {response.status_code}: {response.text[:1500]}")
    body = response.json()
    content = body.get("choices", [{}])[0].get("message", {}).get("content")
    if not content:
        raise RuntimeError("OpenAI returnerte tomt svar")
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"OpenAI returnerte ugyldig JSON: {content[:1500]}") from exc
    return parsed, body.get("usage", {})


def discover_catalogue(store, dealer_id):
    api_payload = get_json(f"{API_BASE}/offers?dealer_id={dealer_id}&limit=100")
    api_offers = unpack_list(api_payload, "offers", "items")
    catalog_ids = list(dict.fromkeys(
        item.get("catalog_id") for item in api_offers if item.get("catalog_id")
    ))
    candidates = []
    catalogue_errors = []
    for catalog_id in catalog_ids:
        try:
            pages_payload = get_json(f"{PAGES_BASE}/{catalog_id}/pages")
            pages = unpack_list(pages_payload, "pages", "items")
            if pages:
                associated = sum(1 for item in api_offers if item.get("catalog_id") == catalog_id)
                candidates.append((catalog_id, pages, associated))
                print(
                    f"[{store}] Fant katalog {catalog_id}: {len(pages)} sider, "
                    f"{associated} API-tilbud.", flush=True
                )
        except Exception as exc:
            catalogue_errors.append({"catalog_id": catalog_id, "error": str(exc)})
    if not candidates:
        raise RuntimeError(
            f"[{store}] Fant ingen gyldige kataloger. Katalog-ID-er fra API: {catalog_ids}. "
            f"Feil: {catalogue_errors}"
        )
    catalog_id, pages, associated = max(candidates, key=lambda row: (len(row[1]), row[2]))
    print(
        f"[{store}] Valgt aktiv katalog: {catalog_id} ({len(pages)} sider; "
        f"{associated} API-tilbud).", flush=True
    )
    return catalog_id, pages, api_offers, catalogue_errors


def analyse_store(api_key, store, dealer_id):
    catalog_id, pages, api_offers, catalogue_errors = discover_catalogue(store, dealer_id)
    page_reports = []
    first_tokens = 0
    second_tokens = 0
    total_pages = len(pages)

    for page_number, page in enumerate(pages, start=1):
        image_url = page.get("zoom") or page.get("view") or page.get("thumb")
        if not image_url:
            raise RuntimeError(
                f"[{store}] Ingen bilde-URL på side {page_number}; sidefelter: {list(page)}"
            )
        image_response = SESSION.get(image_url, timeout=90)
        image_response.raise_for_status()
        image_bytes = image_response.content
        mime_type = image_response.headers.get("Content-Type", "image/webp").split(";")[0].lower()
        if mime_type not in ("image/jpeg", "image/png", "image/webp"):
            raise RuntimeError(f"[{store}] Uventet bildetype på side {page_number}: {mime_type}")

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

        page_note = f"\nButikk: {store}. Katalog: {catalog_id}. Side: {page_number}.\n"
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

        first_used = usage_first.get("total_tokens", 0)
        second_used = usage_second.get("total_tokens", 0)
        first_tokens += first_used
        second_tokens += second_used
        first_count = len(first.get("offers", []))
        second_count = len(second.get("offers", []))
        page_reports.append({
            "page": page_number,
            "image_bytes": len(image_bytes),
            "api_offer_count_on_page": len(page_context),
            "api_offers_on_page": page_context,
            "first_pass": first,
            "verification_pass": second,
            "token_usage": {"first": usage_first, "second": usage_second},
            "counts": {
                "first_pass": first_count,
                "verification_pass": second_count,
                "api_offers": len(page_context),
            },
        })
        print(
            f"[{store}] Side {page_number}/{total_pages}: første {first_count}; "
            f"kontroll {second_count}; API {len(page_context)}; "
            f"tokens {first_used + second_used}.", flush=True
        )
        if page_number < total_pages:
            time.sleep(PAUSE_SECONDS)

    return {
        "store": store,
        "dealer_id": dealer_id,
        "catalog_id": catalog_id,
        "catalogue_page_count": total_pages,
        "pages_scanned": list(range(1, total_pages + 1)),
        "api_offer_count_for_dealer_response": len(api_offers),
        "catalogue_discovery_errors": catalogue_errors,
        "pages": page_reports,
        "token_usage_totals": {
            "first_pass_total_tokens": first_tokens,
            "verification_pass_total_tokens": second_tokens,
            "all_calls_total_tokens": first_tokens + second_tokens,
        },
    }


def main():
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY mangler i GitHub Secrets")

    started = datetime.now(timezone.utc)
    store_reports = []
    for store_config in DEALERS:
        store_reports.append(analyse_store(
            api_key, store_config["store"], store_config["dealer_id"]
        ))

    totals = {
        "catalogue_pages": sum(item["catalogue_page_count"] for item in store_reports),
        "model_calls": sum(item["catalogue_page_count"] * 2 for item in store_reports),
        "first_pass_tokens": sum(item["token_usage_totals"]["first_pass_total_tokens"] for item in store_reports),
        "verification_pass_tokens": sum(item["token_usage_totals"]["verification_pass_total_tokens"] for item in store_reports),
    }
    totals["all_calls_total_tokens"] = totals["first_pass_tokens"] + totals["verification_pass_tokens"]
    report = {
        "model": MODEL,
        "started_at_utc": started.isoformat(),
        "finished_at_utc": datetime.now(timezone.utc).isoformat(),
        "stores": store_reports,
        "totals": totals,
        "safety": {
            "email_sent": False,
            "database_modified": False,
            "production_script_imported": False,
        },
    }
    with open(OUTPUT_FILE, "w", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
    print("\nFULLKATALOG-TEST FERDIG", flush=True)
    print(json.dumps(totals, ensure_ascii=False, indent=2), flush=True)
    print(f"Audit lagret i {OUTPUT_FILE}.", flush=True)
    print("Ingen e-post sendt. Ingen database eller produksjonskode endret.", flush=True)


if __name__ == "__main__":
    main()
