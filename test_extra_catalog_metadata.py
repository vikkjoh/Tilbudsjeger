#!/usr/bin/env python3
"""Read-only metadata probe for Extra catalogues and one REMA control catalogue.

This diagnostic probes a small set of likely catalogue metadata endpoints and
inspects the already-known catalogue-pages response. It does not import the
production script, call OpenAI, download images, modify SQLite, or send email.
"""
import json
import os
import time
from datetime import datetime, timezone

import requests

API_HOSTS = [
    "https://api.etilbudsavis.dk/v2",
    "https://squid-api.tjek.com/v2",
]
CATALOGUES = {
    "Extra": ["wtLDqxZy", "5wNnOfE9", "SrdiGgOU", "hlun_s7A", "TtcI_sy5", "byR1nMHk"],
    "REMA 1000 (kontroll)": ["AAqIjnUl"],
}
DEALERS = {"Extra": "80742m", "REMA 1000": "faa0Ym"}
PAUSE = float(os.getenv("REQUEST_PAUSE_SECONDS", "0.5"))
TIMEOUT = 30
HEADERS = {
    "User-Agent": "Tilbudsjeger-catalogue-metadata-probe/1.0",
    "Accept": "application/json",
}

# Candidate routes are deliberately limited. 404/405 responses are useful
# evidence too; the script records them rather than treating them as failures.
def candidate_urls(base, catalog_id, dealer_id):
    root = base.rstrip("/")
    return [
        ("catalog_detail", f"{root}/catalogs/{catalog_id}"),
        ("catalog_metadata", f"{root}/catalogs/{catalog_id}/metadata"),
        ("dealer_catalogs", f"{root}/dealers/{dealer_id}/catalogs"),
        ("catalog_list_for_dealer", f"{root}/catalogs?dealer_id={dealer_id}"),
    ]

def json_shape(payload):
    if isinstance(payload, dict):
        return {"type": "object", "keys": list(payload.keys())[:100]}
    if isinstance(payload, list):
        first = payload[0] if payload else None
        return {
            "type": "array", "length": len(payload),
            "first_item_type": type(first).__name__ if first is not None else None,
            "first_item_keys": list(first.keys())[:100] if isinstance(first, dict) else None,
        }
    return {"type": type(payload).__name__}

def request_probe(session, label, url):
    result = {"probe": label, "url": url}
    try:
        response = session.get(url, timeout=TIMEOUT)
        result.update({
            "http_status": response.status_code,
            "content_type": response.headers.get("Content-Type"),
            "rate_limit_remaining": response.headers.get("X-RateLimit-Remaining"),
        })
        try:
            payload = response.json()
            result["json_shape"] = json_shape(payload)
            # Keep response data bounded and focused on metadata, not page images.
            if isinstance(payload, dict):
                result["json_preview"] = {
                    k: v for k, v in payload.items()
                    if not any(word in k.lower() for word in ("image", "thumbnail", "asset", "page"))
                }
            elif isinstance(payload, list):
                result["json_preview"] = payload[:2]
            else:
                result["json_preview"] = str(payload)[:1000]
        except ValueError:
            result["body_preview"] = response.text[:1000]
    except requests.RequestException as exc:
        result["error"] = str(exc)[:1000]
    return result

def main():
    session = requests.Session()
    session.headers.update(HEADERS)
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "purpose": "Identify catalogue metadata and possible geographic coverage",
        "catalogues": [],
        "safety": {
            "production_script_imported": False,
            "database_modified": False,
            "email_sent": False,
            "openai_called": False,
            "catalogue_images_downloaded": False,
        },
    }

    for store, ids in CATALOGUES.items():
        dealer_id = DEALERS["Extra" if store == "Extra" else "REMA 1000"]
        for catalog_id in ids:
            print(f"\n--- {store}: {catalog_id} ---", flush=True)
            item = {"store_group": store, "catalog_id": catalog_id, "probes": []}

            # Known endpoint: inspect the structure of the pages response,
            # including any metadata fields supplied outside the page list.
            pages_url = f"https://squid-api.tjek.com/v2/catalogs/{catalog_id}/pages"
            item["probes"].append(request_probe(session, "known_catalogue_pages", pages_url))
            time.sleep(PAUSE)

            for base in API_HOSTS:
                for label, url in candidate_urls(base, catalog_id, dealer_id):
                    item["probes"].append(request_probe(session, f"{label}@{base.split('/')[2]}", url))
                    time.sleep(PAUSE)

            report["catalogues"].append(item)

    out = os.getenv("OUTPUT_JSON", "extra_catalog_metadata_audit.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\nRapport skrevet til {out}", flush=True)
    print("Sikkerhet: ingen database, e-post, OpenAI eller produksjonskode berørt.", flush=True)

if __name__ == "__main__":
    main()
