#!/usr/bin/env python3
"""Isolated pagination probe for Tjek/eTilbudsavis v2 offers endpoint.

Does not import or modify tilbudsjeger.py, the SQLite database, or email.
Run manually via GitHub Actions. Saves raw response summaries only.
"""
import json
import os
import hashlib
from datetime import datetime, timezone
from urllib.parse import urlencode

import requests

API_BASE = "https://api.etilbudsavis.dk/v2/offers"
STORES = {"REMA 1000": "faa0Ym", "Extra": "80742m"}
HEADERS = {
    "User-Agent": "Tilbudsjeger-pagination-probe/1.0",
    "Accept": "application/json",
}
TIMEOUT = 45

# Test one dimension at a time. The endpoint is undocumented, so these are
# diagnostic probes, not assumptions about supported pagination parameters.
PROBES = [
    ("baseline_limit_100", {"limit": 100}),
    ("limit_200", {"limit": 200}),
    ("limit_500", {"limit": 500}),
    ("limit_1000", {"limit": 1000}),
    ("offset_100", {"limit": 100, "offset": 100}),
    ("offset_200", {"limit": 100, "offset": 200}),
    ("page_2", {"limit": 100, "page": 2}),
    ("page_3", {"limit": 100, "page": 3}),
    ("skip_100", {"limit": 100, "skip": 100}),
    ("skip_200", {"limit": 100, "skip": 200}),
]


def unpack(payload):
    if isinstance(payload, list):
        return payload, {}
    if isinstance(payload, dict):
        for key in ("offers", "items", "data", "results"):
            if isinstance(payload.get(key), list):
                meta = {k: v for k, v in payload.items() if k != key}
                return payload[key], meta
    return None, {"unexpected_payload_type": type(payload).__name__,
                  "top_level_keys": list(payload) if isinstance(payload, dict) else []}


def item_id(item):
    for key in ("id", "offer_id", "uuid", "_id"):
        value = item.get(key)
        if value is not None:
            return f"{key}:{value}"
    # Fallback fingerprint lets us compare result sets without exposing full data.
    stable = {
        "heading": item.get("heading"),
        "catalog_id": item.get("catalog_id"),
        "catalog_page": item.get("catalog_page"),
        "description": item.get("description"),
        "price": (item.get("pricing") or {}).get("price"),
    }
    raw = json.dumps(stable, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return "fp:" + hashlib.sha256(raw).hexdigest()[:20]


def summarize(items):
    ids = [item_id(x) for x in items]
    catalogs = {}
    for item in items:
        cid = item.get("catalog_id") or "(none)"
        catalogs[cid] = catalogs.get(cid, 0) + 1
    return {
        "count": len(items),
        "unique_ids": len(set(ids)),
        "duplicate_ids_in_response": len(ids) - len(set(ids)),
        "id_sample": ids[:8],
        "catalog_counts": catalogs,
        "has_more_like_fields": sorted({k for x in items for k in x.keys()
                                         if any(t in k.lower() for t in ("next", "cursor", "page", "total"))}),
    }, set(ids)


def main():
    session = requests.Session()
    session.headers.update(HEADERS)
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "endpoint": API_BASE,
        "note": "Each query is independent; compare returned ID sets to detect supported pagination.",
        "stores": [],
    }

    for store, dealer_id in STORES.items():
        print(f"\n--- {store} ---", flush=True)
        store_report = {"store": store, "dealer_id": dealer_id, "probes": []}
        baseline_ids = set()
        for name, params in PROBES:
            url = f"{API_BASE}?{urlencode({'dealer_id': dealer_id, **params})}"
            entry = {"name": name, "params": params}
            try:
                response = session.get(url, timeout=TIMEOUT)
                entry["http_status"] = response.status_code
                entry["content_type"] = response.headers.get("Content-Type")
                entry["response_bytes"] = len(response.content)
                entry["link_header"] = response.headers.get("Link")
                entry["rate_limit_remaining"] = response.headers.get("X-RateLimit-Remaining")
                response.raise_for_status()
                payload = response.json()
                items, meta = unpack(payload)
                if items is None:
                    entry["payload_meta"] = meta
                    entry["error"] = "Could not locate offers list in response"
                else:
                    summary, ids = summarize(items)
                    entry.update(summary)
                    entry["response_meta"] = meta
                    if name == "baseline_limit_100":
                        baseline_ids = ids
                    entry["new_vs_baseline"] = len(ids - baseline_ids) if baseline_ids else None
                    entry["overlap_with_baseline"] = len(ids & baseline_ids) if baseline_ids else None
                    print(f"{name}: HTTP {response.status_code}, {len(items)} tilbud, "
                          f"{len(ids - baseline_ids) if baseline_ids else 0} nye vs baseline",
                          flush=True)
            except Exception as exc:
                entry["error"] = str(exc)[:1000]
                print(f"{name}: FEIL {entry['error']}", flush=True)
            store_report["probes"].append(entry)
        report["stores"].append(store_report)

    output = os.getenv("OUTPUT_FILE", "api_pagination_probe.json")
    with open(output, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\nRapport skrevet til {output}", flush=True)


if __name__ == "__main__":
    main()
