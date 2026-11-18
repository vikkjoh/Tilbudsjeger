#!/usr/bin/env python3
"""Test whether Gemini can discover and read current REMA 1000 and Extra catalogues itself."""
import json
import os
import time
import requests

MODEL = "gemini-3.5-flash-lite"
API_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
TIMEOUT = 180

STORES = {
    "REMA 1000": "https://www.rema.no/kampanjer/",
    "Extra": "https://www.coop.no/extra/",
}

PROMPT = """
Du skal finne og analysere den gjeldende norske kundeavisen for {store}.
Start med den offisielle butikksiden: {url}

Bruk Google Search til å finne den aktive kundeavisen og URL Context til å åpne
den faktiske kundeavisen eller sidene/bildene i den. Ikke bruk gamle kundeaviser.
Dagens dato er 18. november 2026. Prioriter tilbud som er gyldige nå.

VIKTIG:
- Ikke finn på tilbud. Hvis du ikke får åpnet selve kundeavisen, si det tydelig.
- Ikke presenter vanlige nettbutikkpriser som kundeavistilbud.
- Les produktnavn, tilbudspris og eventuell tydelig merket førpris.
- Skill medlemspris, pant, kilopris og flerpakning fra vanlig tilbudspris.
- Oppgi gyldighetsperiode hvis den finnes.
- Oppgi direkte URL til kundeavisen eller den konkrete siden du faktisk analyserte.
- Ta med kort dokumentasjon på hvor prisene står.
- Hvis du bare finner nettsidens tekstutdrag/utvalgte tilbud og ikke hele kundeavisen,
  må du si det tydelig.

Returner svaret på norsk med denne strukturen:
BUTIKK:
FUNNET KUNDEAVIS:
GYLDIGHET:
KUNNE SELVE KUNDEAVISEN ÅPNES: ja/nei/delvis
ANALYSERTE TILBUD:
- Produkt | tilbudspris | førpris | vilkår | kilde-URL
BEGRENSNINGER:
"""

def extract_text(data):
    chunks = []
    for step in data.get("steps", []):
        if step.get("type") == "model_output":
            for block in step.get("content", []) or []:
                if block.get("type") == "text" and block.get("text"):
                    chunks.append(block["text"])
    # Defensive fallback in case response shape differs.
    if not chunks:
        for item in data.get("output", []) or []:
            if item.get("type") == "message":
                for block in item.get("content", []) or []:
                    if block.get("type") == "output_text":
                        chunks.append(block.get("text", ""))
    return "\n".join(chunks).strip()

def run_store(api_key, store, url):
    print(f"\n{'=' * 18} {store} {'=' * 18}", flush=True)
    payload = {
        "model": MODEL,
        "input": PROMPT.format(store=store, url=url),
        "tools": [
            {"type": "google_search"},
            {"type": "url_context"},
        ],
    }
    response = requests.post(
        API_URL,
        headers={
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
            "Api-Revision": "2026-05-20",
        },
        json=payload,
        timeout=TIMEOUT,
    )
    print("HTTP-status:", response.status_code, flush=True)
    if not response.ok:
        print(response.text[:5000], flush=True)
        response.raise_for_status()
    data = response.json()
    print(extract_text(data) or json.dumps(data, ensure_ascii=False, indent=2)[:12000], flush=True)

    # Print retrieval diagnostics, if present.
    for step in data.get("steps", []):
        if step.get("type") == "url_context_result":
            print("URL_CONTEXT_DIAGNOSTIKK:", json.dumps(step, ensure_ascii=False), flush=True)

def main():
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise SystemExit("Mangler GitHub Actions secret GEMINI_API_KEY.")
    for index, (store, url) in enumerate(STORES.items()):
        try:
            run_store(key, store, url)
        except Exception as exc:
            print(f"FEIL for {store}: {type(exc).__name__}: {exc}", flush=True)
        if index == 0:
            time.sleep(5)
    print("\nTEST FERDIG.", flush=True)

if __name__ == "__main__":
    main()
