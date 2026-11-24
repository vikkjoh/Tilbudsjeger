#!/usr/bin/env python3
"""One-page full-flyer vision test for Tilbudsjeger. No database writes or email."""
import os, json, time, base64
import requests

API_BASE = "https://api.etilbudsavis.dk/v2"
PAGES_BASE = "https://squid-api.tjek.com/v2/catalogs"
OPENAI_URL = "https://api.openai.com/v1/chat/completions"
MODEL = os.getenv("OPENAI_MODEL", "gpt-6.2-sol")
STORE = "Extra"
DEALER_ID = "80742m"
TARGET_PAGE = int(os.getenv("OPENAI_TEST_PAGE", "1"))
TARGET_CATALOG = os.getenv("OPENAI_TEST_CATALOG", "5wNnOfE9")
PAUSE = int(os.getenv("OPENAI_PAUSE_SECONDS", "3"))
OUT = "gpt_sol_fullpage_audit.json"
S = requests.Session()
S.headers.update({"User-Agent": "Tilbudsjeger/1.1", "Accept": "application/json"})

EXTRACT_PROMPT = '''Du analyserer et HELT sidebilde fra en norsk dagligvare-kundeavis.
Oppgaven er å finne ALLE selvstendige tilbud og priser som er synlige på siden.
Ikke begrens deg til API-data eller en liste med forhåndsvalgte produkter.
Gå systematisk gjennom hele bildet fra topp til bunn og venstre mot høyre.

For hvert tilbud skal du lese:
- produkt eller produktgruppe
- tilbudspris / medlemspris / stykkpris slik den står
- eventuell førpris (bare hvis den er tydelig merket FØR/Førpris)
- eventuell rabattprosent og enhetspris
- om tilbudet krever medlemskap
- kort ordrett synlig tekst som dokumentasjon

VIKTIG:
- Ta med alle prisede tilbud, også produktgrupper og «3 for»-tilbud.
- Ikke tell vanlig informasjons- eller pantetekst som et eget tilbud.
- Ikke utled førpris fra rabattprosent eller normalpris.
- Skill medlemspris fra ordinær pris. Ikke kall ordinær pris førpris.
- Dersom en pris er uklar, sett den til null og forklar i merknad.
- Ikke finn på priser. Bruk norsk tallformat i tekstfeltene.
- Hvis flere varianter har ulike priser, ta med hele prisintervallet/teksten.

Returner KUN gyldig JSON i dette formatet:
{"offers":[{"product":"","offer_price_text":null,"before_price_text":null,"discount_text":null,"unit_price_text":null,"member_only":false,"other_price_text":null,"evidence":"","notes":"","confidence":"high/medium/low"}],"unreadable_areas":[]}'''

VERIFY_PROMPT = '''Du skal nå gjøre en uavhengig kontroll av HELE kundeavissiden.
Les bildet på nytt fra topp til bunn og venstre mot høyre. Ikke stol blindt på første svar.
Kontroller om ALLE synlige prisede tilbud er med, og om produktnavn og priser er korrekt lest.
Legg til tilbud første analyse eventuelt overså. Ikke utled priser.
Skill medlemspris, ordinær pris, førpris, rabatt og enhetspris.

Første analyse:
{first_json}

Returner KUN gyldig JSON:
{"offers":[{"product":"","offer_price_text":null,"before_price_text":null,"discount_text":null,"unit_price_text":null,"member_only":false,"other_price_text":null,"evidence":"","notes":"","confidence":"high/medium/low"}],"missing_or_unclear":[]}'''

def get_json(url):
    r = S.get(url, timeout=90); r.raise_for_status(); return r.json()

def ask(api_key, prompt, image_bytes, mime):
    data_url = f"data:{mime};base64," + base64.b64encode(image_bytes).decode("ascii")
    payload = {"model": MODEL, "messages": [{"role":"user", "content":[
        {"type":"text","text":prompt},
        {"type":"image_url","image_url":{"url":data_url}}
    ]}], "max_completion_tokens": 1800, "reasoning_effort":"low", "response_format":{"type":"json_object"}}
    r = requests.post(OPENAI_URL, headers={"Authorization":f"Bearer {api_key}"}, json=payload, timeout=180)
    if not r.ok: raise RuntimeError(f"OpenAI HTTP {r.status_code}: {r.text[:1000]}")
    body = r.json(); content = body["choices"][0]["message"].get("content")
    if not content: raise RuntimeError("OpenAI returnerte tomt svar")
    return json.loads(content), body.get("usage", {})

def main():
    key = os.getenv("OPENAI_API_KEY")
    if not key: raise RuntimeError("OPENAI_API_KEY mangler")
    offers = get_json(f"{API_BASE}/offers?dealer_id={DEALER_ID}&limit=100")
    catalog_ids = sorted({x.get("catalog_id") for x in offers if x.get("catalog_id")})
    if not catalog_ids: raise RuntimeError("Fant ingen aktive Extra-kataloger i tilbuds-API-et")
    # Use the catalog attached to an API offer on the requested page if possible.
    page_catalogs = sorted({x.get("catalog_id") for x in offers if x.get("catalog_id") and str(x.get("catalog_page")) == str(TARGET_PAGE)})
    catalog_id = TARGET_CATALOG if TARGET_CATALOG in catalog_ids else (page_catalogs[0] if page_catalogs else catalog_ids[0])
    pages_data = get_json(f"{PAGES_BASE}/{catalog_id}/pages")
    pages = (pages_data.get("pages") or pages_data.get("items") or []) if isinstance(pages_data, dict) else pages_data
    idx = TARGET_PAGE - 1
    if idx < 0 or idx >= len(pages): raise RuntimeError(f"Fant ikke side {TARGET_PAGE} i katalog {catalog_id} (sider: {len(pages)})")
    page = pages[idx]
    image_url = page.get("zoom") or page.get("view") or page.get("thumb")
    if not image_url: raise RuntimeError("Fant ingen bilde-URL for siden")
    img = S.get(image_url, timeout=90); img.raise_for_status()
    mime = img.headers.get("Content-Type", "image/webp").split(";")[0].lower()
    if mime not in ("image/jpeg", "image/png", "image/webp"): mime = "image/webp"
    context = [{"name":x.get("heading"),"price":(x.get("pricing") or {}).get("price"),"description":x.get("description"),"page":x.get("catalog_page")} for x in offers if x.get("catalog_id")==catalog_id and str(x.get("catalog_page"))==str(TARGET_PAGE)]
    first, usage1 = ask(key, EXTRACT_PROMPT + f"\nButikk: Extra. Katalog: {catalog_id}. Side: {TARGET_PAGE}.\nAPI-treff (kun støtte, ikke avgrensning):\n" + json.dumps(context,ensure_ascii=False), img.content, mime)
    time.sleep(PAUSE)
    second, usage2 = ask(key, VERIFY_PROMPT.replace("{first_json}", json.dumps(first,ensure_ascii=False)), img.content, mime)
    report = {"model":MODEL,"store":STORE,"catalog_id":catalog_id,"page":TARGET_PAGE,"image_bytes":len(img.content),"api_offer_count_on_page":len(context),"api_offers_on_page":context,"first_pass":first,"verification_pass":second,"token_usage":{"first":usage1,"second":usage2}}
    with open(OUT,"w",encoding="utf-8") as f: json.dump(report,f,ensure_ascii=False,indent=2)
    print(json.dumps(report,ensure_ascii=False,indent=2))
    print(f"\nAudit lagret i {OUT}. Ingen e-post sendt og ingen database endret.")

if __name__ == "__main__": main()
