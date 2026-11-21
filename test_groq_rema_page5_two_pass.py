#!/usr/bin/env python3
"""Two-pass test of before-price detection on REMA 1000 page 5."""
import os
import json
import base64
import time
import re
import requests
from io import BytesIO
from PIL import Image

CATALOG_ID = "pTErUdMN"
PAGE_NO = 5
DEALER_ID = "faa0Ym"
STORE = "REMA 1000"
MODEL = "qwen/qwen3.8-27b"
REPORT = "groq_rema_page5_two_pass_report.json"
TIMEOUT = 120

EXTRACTION_PROMPT = """
Les hele kundeavissiden og finn alle tilbud. Bildet er eneste fasit.
Skill tydelig mellom:
- offer_price_text: tilbudsprisen.
- before_price_text: bare en tidligere pris som er direkte merket «FØR»/«Førpris» i bildet.
- unit_price_text: pris per kg/liter/stk. Dette er aldri førpris.
- single_item_price_text: ordinær pris ved kjøp av én ved mengdetilbud.

Ikke bruk API-kontekst eller antakelser til å fylle førpris.
Hvis du ikke tydelig ser ordet «FØR»/«Førpris» ved beløpet, sett before_price_text=null.
price_evidence skal være en ordrett avskrift av prisfeltet. Ikke skriv «FØR» i price_evidence med mindre bokstavene faktisk er synlige.
Finn alle tilbud og oppgi produkt, tilbudspris, førpris, kilopris/literpris, pakning, plassering og price_evidence.
Returner kun JSON:
{"offers":[{"product":"","offer_price_text":null,"before_price_text":null,
"unit_price_text":null,"single_item_price_text":null,"package_text":null,
"member_only":false,"location_on_page":"","price_evidence":"","confidence":"high/medium/low"}],
"areas_checked":[],"not_found_or_unclear":[]}
"""

VERIFY_PROMPT = """
Dette er et utsnitt av kundeavisen som viser produktet PEPPERKAKEDEIG.
Oppgaven er IKKE å gjette produktets vanlige pris. Les bare teksten som faktisk er synlig
i dette utsnittet.

Svar på disse spørsmålene:
1. Ser du ordet «FØR», «Førpris» eller en annen tydelig førprismerking?
2. Hvis ja: transkriber merkingen og beløpet nøyaktig.
3. Hvis nei: before_price_text skal være null.
4. Oppgi tilbudsprisen som et separat felt.
Ikke bruk kunnskap om produktet, andre sider, API-data eller antakelser.
Hvis teksten er for liten/uklar, svar null og forklar det.
Returner kun JSON:
{"product":"PEPPERKAKEDEIG","has_explicit_before_marker":false,
"before_price_text":null,"offer_price_text":null,
"visible_text_verbatim":"","reason":""}
"""

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "Tilbudsjeger/1.1", "Accept": "application/json"})

def get_json(url):
    r = SESSION.get(url, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()

def call_groq(key, prompt, image_bytes, mime="image/webp", max_tokens=1800):
    data_url = "data:" + mime + ";base64," + base64.b64encode(image_bytes).decode("ascii")
    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": data_url}},
        ]}],
        "temperature": 0,
        "max_completion_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    r = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json=payload, timeout=TIMEOUT,
    )
    # Groq free-tier output-token limits can reject the second call if the
    # first call has consumed most of the per-minute allowance. Retry 429s
    # after the wait suggested in the error message.
    for attempt in range(4):
        if r.ok:
            break
        if r.status_code == 429 and attempt < 3:
            message = r.text
            match = re.search(r"try again in ([0-9.]+)s", message, re.IGNORECASE)
            wait_seconds = float(match.group(1)) + 3 if match else 35
            print(f"Groq rate limit (429). Venter {wait_seconds:.1f} sekunder før nytt forsøk...")
            time.sleep(wait_seconds)
            r = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload, timeout=TIMEOUT,
            )
            continue
        raise RuntimeError(f"Groq HTTP {r.status_code}: {r.text[:1600]}")
    if not r.ok:
        raise RuntimeError(f"Groq HTTP {r.status_code}: {r.text[:1600]}")
    body = r.json()
    return json.loads(body["choices"][0]["message"]["content"]), body.get("usage", {})

def main():
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        raise SystemExit("Mangler miljøvariabelen GROQ_API_KEY.")

    pages = get_json(f"https://squid-api.tjek.com/v2/catalogs/{CATALOG_ID}/pages")
    if isinstance(pages, dict):
        pages = pages.get("pages") or pages.get("items") or []
    if PAGE_NO < 1 or PAGE_NO > len(pages):
        raise SystemExit(f"Side {PAGE_NO} finnes ikke i katalogen ({len(pages)} sider).")

    page = pages[PAGE_NO - 1]
    image_url = page.get("zoom") or page.get("view") or page.get("thumb")
    if not image_url:
        raise SystemExit("Fant ingen bilde-URL for siden.")
    image_response = SESSION.get(image_url, headers={"Accept": "image/avif,image/webp,image/*,*/*"}, timeout=TIMEOUT)
    image_response.raise_for_status()
    raw_image = image_response.content

    # Crop the lower-middle product card (Pepperkakedeig) from the full page.
    # Coordinates are proportional so the crop works at different source resolutions.
    im = Image.open(BytesIO(raw_image)).convert("RGB")
    w, h = im.size
    crop = im.crop((int(w * 0.28), int(h * 0.57), int(w * 0.74), int(h * 0.96)))
    crop = crop.resize((crop.width * 2, crop.height * 2))
    buf = BytesIO()
    crop.save(buf, format="JPEG", quality=95)
    crop_bytes = buf.getvalue()

    first_prompt = EXTRACTION_PROMPT + f"\nButikk: {STORE}. Side: {PAGE_NO}."
    extraction, usage1 = call_groq(key, first_prompt, raw_image,
                                  image_response.headers.get("Content-Type", "image/webp").split(";")[0], 1800)
    verification, usage2 = call_groq(key, VERIFY_PROMPT, crop_bytes, "image/jpeg", 250)

    report = {
        "store": STORE, "catalog_id": CATALOG_ID, "page": PAGE_NO,
        "model": MODEL, "prompt_version": "rema-page5-two-pass-crop-v2-retry",
        "image_dimensions": {"width": w, "height": h},
        "extraction": extraction,
        "pepperkakedeig_crop_verification": verification,
        "usage": {"extraction": usage1, "crop_verification": usage2,
                  "total_tokens": usage1.get("total_tokens", 0) + usage2.get("total_tokens", 0)}
    }
    with open(REPORT, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print("FØRSTE RUNDE – HELE SIDEN:")
    print(json.dumps(extraction, ensure_ascii=False, indent=2))
    print("\nANDRE RUNDE – FORSTØRRET UTSNITT AV PEPPERKAKEDEIG:")
    print(json.dumps(verification, ensure_ascii=False, indent=2))
    print("\nTOKENBRUK:", json.dumps(report["usage"], ensure_ascii=False))
    print(f"Rapport lagret: {REPORT}")

if __name__ == "__main__":
    main()
