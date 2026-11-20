#!/usr/bin/env python3
"""Expanded Groq vision test on up to 10 current catalogue pages per store."""
import os, json, time, base64, requests

API_BASE = "https://api.etilbudsavis.dk/v2"
PAGES_BASE = "https://squid-api.tjek.com/v2/catalogs"
STORES = {"REMA 1000": "faa0Ym", "Extra": "80742m"}
MODEL = "qwen/qwen3.8-27b"
MAX_PAGES_PER_STORE = 10
PAUSE_SECONDS = 30
TIMEOUT = 120
REPORT = "groq_batch_test_report.json"

PROMPT = """
Analyser denne norske dagligvarekundeavis-side visuelt. Finn tilbudene som faktisk står på siden.
Koble produktnavn, tilbudspris og eventuell førpris ved å bruke plassering, tekst og prisfelt samlet.
Ikke gjett. Bruk null hvis pris eller førpris ikke kan leses sikkert.
Førpris er ikke kilopris. Skill medlemspris, pant, kilopris og flerpakning fra ordinær tilbudspris.
Ikke koble en pris til feil produkt. Oppgi førpris bare når den er tydelig merket som førpris/FØR.
Oppgi confidence som high, medium eller low.
Returner KUN gyldig JSON:
{"offers":[{"product":"produktnavn","offer_price_text":"29,90","before_price_text":"46,90-49,90 eller null","unit_price_text":"kilopris eller null","member_only":false,"evidence":"kort visuell begrunnelse","confidence":"high"}],"not_found_or_unclear":[]}
"""

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "Tilbudsjeger/1.1 (personal grocery offer digest)", "Accept": "application/json"})

def get_json(url):
    r = SESSION.get(url, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()

def analyze(key, image_bytes, mime, store, catalog_id, page_no, api_offers):
    context = [" ".join(str(o.get("heading") or o.get("description") or "").split())[:180] for o in api_offers]
    prompt = (PROMPT + f"\nButikk: {store}. Katalog: {catalog_id}. Side: {page_no}.\n"
              "Tjek API knytter disse tilbud til siden, men mangler førpris. Bruk dem som produktkontekst, ikke fasit:\n- "
              + "\n- ".join(context))
    data_url = f"data:{mime};base64," + base64.b64encode(image_bytes).decode("ascii")
    payload = {"model": MODEL, "messages": [{"role": "user", "content": [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": data_url}}
    ]}], "temperature": 0.1, "max_completion_tokens": 3000,
        "response_format": {"type": "json_object"}}
    r = requests.post("https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json=payload, timeout=TIMEOUT)
    if not r.ok:
        raise RuntimeError(f"Groq HTTP {r.status_code}: {r.text[:1600]}")
    body = r.json()
    return json.loads(body["choices"][0]["message"]["content"]), body.get("usage", {})

def main():
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        raise SystemExit("Mangler GitHub Actions secret GROQ_API_KEY.")
    report = {"model": MODEL, "pages_attempted": 0, "errors": [], "results": [], "token_totals": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}
    print(f"Starter Groq-test med {MODEL}; maks {MAX_PAGES_PER_STORE} sider per butikk.")
    last_call = 0.0
    for store, dealer_id in STORES.items():
        print(f"\n{'='*16} {store} {'='*16}", flush=True)
        offers = get_json(f"{API_BASE}/offers?dealer_id={dealer_id}&limit=100")
        grouped = {}
        for offer in offers:
            if offer.get("pre_price") not in (None, ""):
                continue
            try: page_no = int(offer.get("catalog_page"))
            except (TypeError, ValueError): continue
            cid = offer.get("catalog_id")
            if cid and page_no > 0: grouped.setdefault((cid, page_no), []).append(offer)
        selected = list(grouped.items())[:MAX_PAGES_PER_STORE]
        print(f"Fant {len(grouped)} sider med API-tilbud uten førpris; tester {len(selected)}.", flush=True)
        cache = {}
        for (cid, page_no), page_offers in selected:
            item = {"store": store, "catalog_id": cid, "page": page_no,
                "api_offer_names": [str(o.get("heading") or o.get("description") or "")[:200] for o in page_offers]}
            report["pages_attempted"] += 1
            try:
                if cid not in cache:
                    pages = get_json(f"{PAGES_BASE}/{cid}/pages")
                    if isinstance(pages, dict): pages = pages.get("pages") or pages.get("items") or []
                    cache[cid] = pages
                pages = cache[cid]
                if page_no > len(pages): raise RuntimeError(f"Katalogside {page_no} finnes ikke.")
                page = pages[page_no - 1]
                image_url = page.get("zoom") or page.get("view") or page.get("thumb")
                if not image_url: raise RuntimeError("Mangler bilde-URL.")
                ir = SESSION.get(image_url, headers={"Accept": "image/avif,image/webp,image/*,*/*"}, timeout=TIMEOUT)
                ir.raise_for_status()
                mime = (ir.headers.get("Content-Type", "image/webp").split(";")[0].lower())
                if mime not in ("image/jpeg", "image/png", "image/webp"): mime = "image/webp"
                if len(ir.content) > 20 * 1024 * 1024: raise RuntimeError("Bildet er over 20 MB.")
                wait = PAUSE_SECONDS - (time.time() - last_call)
                if last_call and wait > 0: time.sleep(wait)
                result, usage = analyze(key, ir.content, mime, store, cid, page_no, page_offers)
                last_call = time.time()
                item.update({"status": "OK", "groq_result": result, "usage": usage})
                for token_key in report["token_totals"]:
                    report["token_totals"][token_key] += int(usage.get(token_key, 0) or 0)
                print(f"\n{store} | {cid} | side {page_no}", flush=True)
                print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
                print("TOKENBRUK:", json.dumps(usage), flush=True)
            except Exception as exc:
                item.update({"status": "ERROR", "error": f"{type(exc).__name__}: {exc}"})
                report["errors"].append(item["error"])
                print(f"FEIL {store} {cid} side {page_no}: {item['error']}", flush=True)
            report["results"].append(item)
    with open(REPORT, "w", encoding="utf-8") as f: json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\nTEST FERDIG: {report['pages_attempted']} sider forsøkt, {len(report['errors'])} feil.", flush=True)
    print("SAMLET TOKENBRUK:", json.dumps(report["token_totals"]), flush=True)
    print(f"Rapport: {REPORT}", flush=True)

if __name__ == "__main__": main()
