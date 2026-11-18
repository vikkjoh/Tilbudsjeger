#!/usr/bin/env python3
"""Safe, read-only Gemini/Tjek matching test. Does not touch production DB or email."""
import os
import re
import json
import time
import base64
from difflib import SequenceMatcher
from datetime import datetime, timezone

import requests

API_BASE = "https://api.etilbudsavis.dk/v2"
PAGES_BASE = "https://squid-api.tjek.com/v2/catalogs"
STORES = {"REMA 1000": "faa0Ym", "Extra": "80742m"}
MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
MAX_PAGES_PER_STORE = int(os.getenv("MAX_PAGES_PER_STORE", "3"))
DELAY_BETWEEN_CALLS = 6
TIMEOUT = 90
HEADERS = {"User-Agent": "Tilbudsjeger/1.1 (personal grocery offer digest)", "Accept": "application/json"}

PROMPT = """Les kundeavissiden nøye. Returner bare tilbud som kan leses fra bildet.
For hvert tilbud: produkt, tilbudspris, eventuell førpris, confidence (high/medium/low)
og kort evidence. Førpris må være eksplisitt merket eller tydelig angitt som tidligere pris.
Ikke bruk kilopris som førpris. Ikke gjett. Bruk null hvis førpris mangler.
Returner gyldig JSON: {\"offers\":[{\"product\":\"\",\"offer_price_text\":\"\",\"before_price_text\":null,\"confidence\":\"low\",\"evidence\":\"\"}]}"""


def get_json(url):
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def price_values(value):
    if value is None:
        return []
    s = str(value).replace("kr", "").replace("NOK", "")
    found = re.findall(r"(?<!\d)(\d{1,3}(?:[ .]\d{3})*|\d+)[,.](\d{2})(?!\d)", s)
    return [float(a.replace(" ", "").replace(".", "") + "." + b) for a, b in found]


def norm(s):
    s = (s or "").lower().replace("æ", "ae").replace("ø", "o").replace("å", "a")
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def name_score(a, b):
    aa, bb = norm(a), norm(b)
    if not aa or not bb:
        return 0.0
    ta, tb = set(aa.split()), set(bb.split())
    overlap = len(ta & tb) / max(1, len(ta))
    return max(SequenceMatcher(None, aa, bb).ratio(), overlap)


def gemini_call(api_key, image_bytes, mime, store, page_no, api_offers):
    context = "\nAPI-produkter på denne siden (bruk kun som hjelp til produktidentifikasjon):\n" + "\n".join(
        f"- {(o.get('heading') or o.get('description') or '')[:180]} | tilbudspris {((o.get('pricing') or {}).get('price'))}"
        for o in api_offers
    )
    payload = {"contents": [{"role": "user", "parts": [
        {"inline_data": {"mime_type": mime, "data": base64.b64encode(image_bytes).decode("ascii")}},
        {"text": PROMPT + f"\nButikk: {store}, side {page_no}." + context}
    ]}], "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1, "maxOutputTokens": 4000}}
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
    last = None
    for attempt in range(3):
        try:
            r = requests.post(url, headers={"x-goog-api-key": api_key, "Content-Type": "application/json"}, json=payload, timeout=TIMEOUT)
            if r.ok:
                data = r.json()
                parts = [p.get("text", "") for c in data.get("candidates", []) for p in c.get("content", {}).get("parts", [])]
                text = "\n".join(x for x in parts if x).strip()
                if not text:
                    raise RuntimeError("Gemini returnerte tomt svar")
                return json.loads(text)
            last = f"HTTP {r.status_code}: {r.text[:500]}"
            if r.status_code not in (429, 500, 502, 503, 504):
                r.raise_for_status()
        except (requests.RequestException, json.JSONDecodeError) as e:
            last = str(e)
        if attempt < 2:
            time.sleep(8 * (attempt + 1))
    raise RuntimeError(last or "Gemini-kall feilet")


def evaluate(gemini_offer, api_offers):
    g_prices = price_values(gemini_offer.get("offer_price_text"))
    if not g_prices:
        return {"status": "REJECT", "reason": "Gemini-prisen kunne ikke leses", "gemini": gemini_offer}
    gp = g_prices[0]
    candidates = []
    for o in api_offers:
        api_price = (o.get("pricing") or {}).get("price")
        try:
            api_price = float(api_price)
        except (TypeError, ValueError):
            continue
        if abs(api_price - gp) > 0.011:
            continue
        title = o.get("heading") or o.get("description") or ""
        score = name_score(gemini_offer.get("product", ""), title)
        candidates.append((score, o, title, api_price))
    candidates.sort(key=lambda x: x[0], reverse=True)
    if not candidates:
        return {"status": "REJECT", "reason": "Ingen API-tilbud med samme tilbudspris", "gemini": gemini_offer}
    best = candidates[0]
    if best[0] < 0.55:
        return {"status": "REJECT", "reason": "Produktnavnet matcher for dårlig", "name_similarity": round(best[0], 3), "gemini": gemini_offer}
    if len(candidates) > 1 and best[0] - candidates[1][0] < 0.08:
        return {"status": "REVIEW", "reason": "Flere API-tilbud er nesten like gode treff", "name_similarity": round(best[0], 3), "gemini": gemini_offer}
    before = price_values(gemini_offer.get("before_price_text"))
    if not before:
        return {"status": "NO_BEFORE_PRICE", "reason": "Ingen lesbar førpris oppgitt", "matched_api_name": best[2], "name_similarity": round(best[0], 3), "gemini": gemini_offer}
    low, high = min(before), max(before)
    if low <= gp:
        return {"status": "REJECT", "reason": "Førprisen er ikke høyere enn tilbudsprisen", "matched_api_name": best[2], "gemini": gemini_offer}
    if str(gemini_offer.get("confidence", "")).lower() != "high":
        return {"status": "REVIEW", "reason": "Gemini oppgir ikke høy sikkerhet", "matched_api_name": best[2], "name_similarity": round(best[0], 3), "gemini": gemini_offer}
    return {"status": "CANDIDATE", "matched_api_name": best[2], "api_offer_price": gp, "before_price_low": low, "before_price_high": high, "name_similarity": round(best[0], 3), "evidence": gemini_offer.get("evidence", ""), "gemini": gemini_offer}


def main():
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        raise SystemExit("Mangler GEMINI_API_KEY")
    report = {"created_at": datetime.now(timezone.utc).isoformat(), "model": MODEL, "pages_attempted": 0, "page_errors": [], "results": []}
    for store, dealer_id in STORES.items():
        offers = get_json(f"{API_BASE}/offers?dealer_id={dealer_id}&limit=100")
        grouped = {}
        for o in offers:
            pricing = o.get("pricing") or {}
            api_pre = pricing.get("pre_price", o.get("pre_price"))
            if api_pre not in (None, ""):
                continue
            try:
                page_no = int(o.get("catalog_page"))
            except (TypeError, ValueError):
                continue
            if o.get("catalog_id") and page_no > 0:
                grouped.setdefault((o["catalog_id"], page_no), []).append(o)
        pages_cache = {}
        for (catalog_id, page_no), page_offers in list(grouped.items())[:MAX_PAGES_PER_STORE]:
            report["pages_attempted"] += 1
            try:
                if catalog_id not in pages_cache:
                    pages = get_json(f"{PAGES_BASE}/{catalog_id}/pages")
                    pages_cache[catalog_id] = pages.get("pages") or pages.get("items") or [] if isinstance(pages, dict) else pages
                pages = pages_cache[catalog_id]
                if page_no > len(pages):
                    raise RuntimeError(f"Side {page_no} finnes ikke")
                page = pages[page_no - 1]
                img_url = page.get("zoom") or page.get("view") or page.get("thumb")
                if not img_url:
                    raise RuntimeError("Mangler bilde-URL")
                img = requests.get(img_url, headers={"User-Agent": HEADERS["User-Agent"], "Accept": "image/avif,image/webp,image/*,*/*"}, timeout=TIMEOUT)
                img.raise_for_status()
                mime = img.headers.get("Content-Type", "image/webp").split(";")[0]
                if mime not in ("image/webp", "image/jpeg", "image/png"):
                    mime = "image/webp"
                print(f"Analyserer {store}, katalog {catalog_id}, side {page_no} ...", flush=True)
                result = gemini_call(key, img.content, mime, store, page_no, page_offers)
                for g in result.get("offers", []):
                    evaluated = evaluate(g, page_offers)
                    evaluated.update({"store": store, "catalog_id": catalog_id, "page": page_no})
                    report["results"].append(evaluated)
                    print(json.dumps(evaluated, ensure_ascii=False), flush=True)
            except Exception as e:
                report["page_errors"].append({"store": store, "catalog_id": catalog_id, "page": page_no, "error": str(e)})
                print(f"FEIL {store} side {page_no}: {e}", flush=True)
            time.sleep(DELAY_BETWEEN_CALLS)
    with open("gemini_matching_report.json", "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    counts = {}
    for x in report["results"]:
        counts[x["status"]] = counts.get(x["status"], 0) + 1
    print("\nTEST FERDIG", json.dumps({"pages": report["pages_attempted"], "errors": len(report["page_errors"]), "statuses": counts}, ensure_ascii=False), flush=True)

if __name__ == "__main__":
    main()
