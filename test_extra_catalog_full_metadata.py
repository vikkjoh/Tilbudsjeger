#!/usr/bin/env python3
"""Read-only full Extra catalogue-list and metadata audit.

Fetches the complete catalogue list for Extra (and REMA as a control), then
fetches each catalogue's detail endpoint. It preserves all non-image metadata
fields so potential geographic fields are not lost to preview truncation.

No production imports, OpenAI calls, image downloads, DB writes, or email.
"""
import json
import os
import time
from datetime import datetime, timezone

import requests

BASES = [
    "https://api.etilbudsavis.dk/v2",
    "https://squid-api.tjek.com/v2",
]
DEALERS = {
    "Extra": "80742m",
    "REMA 1000": "faa0Ym",
}
PAUSE = float(os.getenv("REQUEST_PAUSE_SECONDS", "0.5"))
TIMEOUT = 30
HEADERS = {
    "User-Agent": "Tilbudsjeger-full-catalogue-metadata-audit/1.0",
    "Accept": "application/json",
}
# These fields can contain large image/page URL collections and are not
# needed to identify geographic scope. All other fields are retained.
DROP_KEYS = {"images", "pages", "logo", "thumb", "view", "zoom", "background"}

def strip_media(value):
    if isinstance(value, dict):
        return {
            k: strip_media(v)
            for k, v in value.items()
            if k.lower() not in DROP_KEYS
        }
    if isinstance(value, list):
        return [strip_media(v) for v in value]
    return value

def request_json(session, url):
    try:
        r = session.get(url, timeout=TIMEOUT)
        result = {"url": url, "http_status": r.status_code}
        try:
            payload = r.json()
            result["json"] = payload if r.ok else strip_media(payload)
        except ValueError:
            result["body_preview"] = r.text[:1500]
        return result
    except requests.RequestException as exc:
        return {"url": url, "error": str(exc)[:1500]}

def main():
    session = requests.Session()
    session.headers.update(HEADERS)
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "purpose": "Fetch complete dealer catalogue lists and inspect all non-media metadata for geographic scope",
        "dealers": [],
        "safety": {
            "production_script_imported": False,
            "database_modified": False,
            "email_sent": False,
            "openai_called": False,
            "catalogue_images_downloaded": False,
        },
    }

    for base in BASES:
        for dealer_name, dealer_id in DEALERS.items():
            print(f"\n--- {dealer_name} via {base} ---", flush=True)
            list_url = f"{base}/catalogs?dealer_id={dealer_id}"
            list_result = request_json(session, list_url)
            entry = {
                "dealer_name": dealer_name,
                "dealer_id": dealer_id,
                "api_base": base,
                "catalogue_list": {},
                "catalogue_details": [],
            }
            if list_result.get("http_status") == 200 and isinstance(list_result.get("json"), list):
                raw_list = list_result["json"]
                # Keep all list metadata fields except bulky media/page URLs.
                entry["catalogue_list"] = {
                    "url": list_url,
                    "http_status": 200,
                    "count": len(raw_list),
                    "items": [strip_media(item) for item in raw_list],
                }
                print(f"Fant {len(raw_list)} kataloger", flush=True)
                for item in raw_list:
                    catalog_id = item.get("id") if isinstance(item, dict) else None
                    if not catalog_id:
                        continue
                    detail_url = f"{base}/catalogs/{catalog_id}"
                    detail = request_json(session, detail_url)
                    detail_record = {
                        "catalog_id": catalog_id,
                        "url": detail_url,
                        "http_status": detail.get("http_status"),
                    }
                    if isinstance(detail.get("json"), dict):
                        detail_record["metadata"] = strip_media(detail["json"])
                    elif "error" in detail:
                        detail_record["error"] = detail["error"]
                    else:
                        detail_record["body_preview"] = detail.get("body_preview")
                    entry["catalogue_details"].append(detail_record)
                    time.sleep(PAUSE)
            else:
                entry["catalogue_list"] = {
                    k: v for k, v in list_result.items()
                    if k != "json"
                }
                if "json" in list_result:
                    entry["catalogue_list"]["response_preview"] = str(list_result["json"])[:2000]

            report["dealers"].append(entry)
            time.sleep(PAUSE)

    output = os.getenv("OUTPUT_JSON", "extra_catalog_full_metadata_audit.json")
    with open(output, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\nRapport skrevet til {output}", flush=True)
    print("Ingen database, e-post, OpenAI eller produksjonskode er berørt.", flush=True)

if __name__ == "__main__":
    main()
