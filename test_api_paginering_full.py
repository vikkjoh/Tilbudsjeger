#!/usr/bin/env python3
"""Paginated Tjek/eTilbudsavis API audit for REMA 1000 and Extra.

Manual diagnostic only. Does not import the production script, touch SQLite,
send email, download catalogue images, or call OpenAI.
"""
import hashlib
import json
import os
import time
from datetime import datetime, timezone
from urllib.parse import urlencode

import requests

API_BASE = "https://api.etilbudsavis.dk/v2"
PAGES_BASE = "https://squid-api.tjek.com/v2/catalogs"
LIMIT = 100
MAX_PAGES = int(os.getenv("MAX_API_PAGES", "10"))
PAUSE = float(os.getenv("REQUEST_PAUSE_SECONDS", "1.0"))
TIMEOUT = 45
STORES = {"REMA 1000": "faa0Ym", "Extra": "80742m"}
HEADERS = {
    "User-Agent": "Tilbudsjeger-paginated-audit/1.0",
    "Accept": "application/json",
}


def get_json(session, url):
    last_error = None
    for attempt in range(3):
        try:
            response = session.get(url, timeout=TIMEOUT)
            response.raise_for_status()
            return response.json(), response
        except (requests.RequestException, ValueError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"GET feilet etter tre forsøk: {last_error}") from last_error


def unpack_list(payload, *keys):
    if isinstance(payload, list):
        return payload, {}
    if isinstance(payload, dict):
        for key in keys:
            if isinstance(payload.get(key), list):
                return payload[key], {k: v for k, v in payload.items() if k != key}
    raise RuntimeError(
        f"Uventet svarformat: {type(payload).__name__}; "
        f"keys={list(payload) if isinstance(payload, dict) else []}"
    )


def stable_id(item):
    for key in ("id", "offer_id", "uuid", "_id"):
        if item.get(key) is not None:
            return f"{key}:{item[key]}"
    # Stable fallback when upstream does not expose a usable offer ID.
    subset = {
        "heading": item.get("heading"),
        "description": item.get("description"),
        "catalog_id": item.get("catalog_id"),
        "catalog_page": item.get("catalog_page"),
        "pricing": item.get("pricing"),
        "quantity": item.get("quantity"),
    }
    raw = json.dumps(subset, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return "fp:" + hashlib.sha256(raw).hexdigest()


def offer_summary(item):
    pricing = item.get("pricing") or {}
    quantity = item.get("quantity") or {}
    size = quantity.get("size") or {}
    unit = quantity.get("unit") or {}
    return {
        "id": stable_id(item),
        "heading": item.get("heading"),
        "description": item.get("description"),
        "price": pricing.get("price"),
        "pre_price": pricing.get("pre_price"),
        "catalog_id": item.get("catalog_id"),
        "catalog_page": item.get("catalog_page"),
        "run_from": item.get("run_from"),
        "run_till": item.get("run_till"),
        "quantity_from": size.get("from"),
        "unit": unit.get("symbol"),
    }


def fetch_all_offers(session, store, dealer_id):
    all_items = []
    seen = {}
    batches = []
    offset = 0
    page_count = 0

    while page_count < MAX_PAGES:
        params = urlencode({
            "dealer_id": dealer_id,
            "limit": LIMIT,
            "offset": offset,
        })
        url = f"{API_BASE}/offers?{params}"
        payload, response = get_json(session, url)
        batch, meta = unpack_list(payload, "offers", "items", "data", "results")

        batch_ids = [stable_id(x) for x in batch]
        unique_in_batch = len(set(batch_ids))
        new_items = 0
        duplicate_ids = []
        for item, item_id in zip(batch, batch_ids):
            if item_id in seen:
                duplicate_ids.append(item_id)
                continue
            seen[item_id] = item
            all_items.append(item)
            new_items += 1

        batch_report = {
            "offset": offset,
            "limit": LIMIT,
            "http_status": response.status_code,
            "returned": len(batch),
            "unique_ids_in_batch": unique_in_batch,
            "new_unique_offers": new_items,
            "duplicates_against_previous_batches": len(duplicate_ids),
            "rate_limit_remaining": response.headers.get("X-RateLimit-Remaining"),
            "response_meta": meta,
        }
        batches.append(batch_report)
        print(
            f"[{store}] offset={offset}: {len(batch)} treff, "
            f"{new_items} nye, {len(duplicate_ids)} duplikater",
            flush=True,
        )
        page_count += 1

        # A short page means there is no next full batch.
        if len(batch) < LIMIT:
            break
        offset += LIMIT
        time.sleep(PAUSE)
    else:
        raise RuntimeError(
            f"[{store}] Stoppet ved MAX_API_PAGES={MAX_API_PAGES}; "
            "øk grensen manuelt dersom dette er forventet."
        )

    return all_items, batches


def audit_catalogues(session, store, offers):
    catalog_ids = list(dict.fromkeys(
        item.get("catalog_id") for item in offers if item.get("catalog_id")
    ))
    catalog_reports = []

    for catalog_id in catalog_ids:
        url = f"{PAGES_BASE}/{catalog_id}/pages"
        try:
            payload, response = get_json(session, url)
            pages, meta = unpack_list(payload, "pages", "items")
            page_numbers = sorted({
                int(item["catalog_page"])
                for item in offers
                if item.get("catalog_id") == catalog_id
                and item.get("catalog_page") is not None
                and str(item.get("catalog_page")).isdigit()
            })
            catalog_reports.append({
                "catalog_id": catalog_id,
                "http_status": response.status_code,
                "catalogue_page_count": len(pages),
                "api_offer_count": sum(
                    1 for item in offers if item.get("catalog_id") == catalog_id
                ),
                "api_catalog_pages_represented": page_numbers,
                "response_meta": meta,
                "error": None,
            })
            print(
                f"[{store}] katalog {catalog_id}: {len(pages)} sider, "
                f"{catalog_reports[-1]['api_offer_count']} API-tilbud",
                flush=True,
            )
        except Exception as exc:
            catalog_reports.append({
                "catalog_id": catalog_id,
                "error": str(exc)[:1000],
            })
            print(f"[{store}] katalog {catalog_id}: FEIL {exc}", flush=True)
        time.sleep(PAUSE)

    return catalog_reports


def main():
    session = requests.Session()
    session.headers.update(HEADERS)
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "endpoint": f"{API_BASE}/offers",
        "pagination": {"limit": LIMIT, "offset_increment": LIMIT,
                       "max_pages_guard": MAX_PAGES},
        "safety": {
            "production_script_imported": False,
            "database_modified": False,
            "email_sent": False,
            "openai_called": False,
            "catalogue_images_downloaded": False,
        },
        "stores": [],
    }

    for store, dealer_id in STORES.items():
        print(f"\n--- {store} ---", flush=True)
        offers, batches = fetch_all_offers(session, store, dealer_id)
        catalogues = audit_catalogues(session, store, offers)
        report["stores"].append({
            "store": store,
            "dealer_id": dealer_id,
            "batch_count": len(batches),
            "batches": batches,
            "total_returned_across_batches": sum(x["returned"] for x in batches),
            "unique_offer_count": len(offers),
            "catalogue_count": len(catalogues),
            "catalogues": catalogues,
            "offers": [offer_summary(x) for x in offers],
        })

    report["totals"] = {
        "stores": len(report["stores"]),
        "unique_offers": sum(x["unique_offer_count"] for x in report["stores"]),
        "api_requests_for_offer_batches": sum(x["batch_count"] for x in report["stores"]),
        "catalogue_page_requests": sum(x["catalogue_count"] for x in report["stores"]),
    }
    output = os.getenv("OUTPUT_FILE", "api_paginated_audit.json")
    with open(output, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\nTotalt {report['totals']['unique_offers']} unike tilbud.")
    print(f"Rapport skrevet til {output}", flush=True)


if __name__ == "__main__":
    main()
