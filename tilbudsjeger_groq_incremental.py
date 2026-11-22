#!/usr/bin/env python3
"""Candidate Tilbudsjeger with strict, two-pass Groq flyer before-price checks.

This is a separate candidate. It does not replace tilbudsjeger.py.
Only API offers without an existing before-price are considered. A before-price
is accepted only when both image passes agree on an explicit FØR/Førpris marker.
"""
import os
import re
import json
import time
import base64
import sqlite3
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage

import requests

API_BASE = "https://api.etilbudsavis.dk/v2"
PAGES_BASE = "https://squid-api.tjek.com/v2/catalogs"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b")
STORES = {"REMA 1000": "faa0Ym", "Extra": "80742m"}
DB_PATH = os.getenv("DB_PATH", "offers.sqlite3")
TIMEOUT = 120
# Free-tier TPM was previously observed to need roughly 65 seconds between calls.
GROQ_PAUSE_SECONDS = int(os.getenv("GROQ_PAUSE_SECONDS", "65"))
MAX_GROQ_RETRIES = 4
MAX_PAGES_PER_RUN = int(os.getenv("GROQ_MAX_PAGES_PER_RUN", "2"))
CHECKPOINT_PATH = os.getenv("GROQ_CHECKPOINT_PATH", "groq_before_price_checkpoint.json")
HEADERS = {
    "User-Agent": "Tilbudsjeger/1.1 (personal grocery offer digest)",
    "Accept": "application/json",
}
SESSION = requests.Session()
SESSION.headers.update(HEADERS)

EXTRACT_PROMPT = """
Du ser en hel side fra en norsk kundeavis. Undersøk siden systematisk fra topp
 til bunn og venstre mot høyre. API-listen nedenfor inneholder bare produkter
 som mangler førpris i API-dataene. Finn hvilke av disse produktene som faktisk
 finnes på siden, og les førpris kun når bildet viser en eksplisitt merking
 «FØR», «Førpris» eller tilsvarende direkte knyttet til beløpet.

VIKTIG:
- Bildet er eneste bevis. API-tekst er kun hjelp til å identifisere produktene.
- Ikke utled førpris fra tilbudspris, rabattprosent, normalpris, andre sider
  eller kunnskap om produktet.
- Kilopris/literpris, «Fra»-pris og pris per stk er aldri førpris.
- Hvis du ikke tydelig kan lese både førprisbeløpet og førmerking ved beløpet,
  bruk null.
- Ta bare med produkter fra API-listen. Ikke finn opp nye produkter.
- Evidence må gjengi synlig tekst og inkludere både førmerking og beløp.

Returner kun JSON:
{"offers":[{"api_name":"","before_price_text":null,
"explicit_marker_visible":false,"evidence":"","confidence":"high/medium/low"}]}
"""

VERIFY_PROMPT = """
Dette er en HELT NY og uavhengig kontroll av samme kundeavisside.
Kontroller hvert produkt nedenfor mot selve bildet. Ikke stol på første analyse.
Fyll bare inn førpris dersom bildet tydelig viser et beløp direkte knyttet til
«FØR», «Førpris» eller tilsvarende eksplisitt førmerking.

- Hvis merkingen eller beløpet er uklart: null.
- Kilopris/literpris, «Fra»-pris og pris per stk er aldri førpris.
- Ikke utled eller regn ut noen pris.
- Ikke legg til produkter.
- Evidence må inneholde ordrett synlig førmerking og beløp.

Produkter som skal kontrolleres:
{products_json}

Returner kun JSON:
{{"checks":[{{"api_name":"","before_price_text":null,
"explicit_marker_visible":false,"evidence":"","confidence":"high/medium/low"}}]}}
"""


def get_json(url):
    last_error = None
    for attempt in range(3):
        try:
            response = SESSION.get(url, timeout=TIMEOUT)
            if response.status_code == 429 or response.status_code >= 500:
                raise requests.HTTPError(f"HTTP {response.status_code}")
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(1.5 * (2 ** attempt))
    raise RuntimeError(f"Kunne ikke hente data: {last_error}") from last_error


def parse_norwegian_prices(text):
    matches = re.findall(r"(?<!\d)(\d{1,3}(?:[ .]\d{3})*|\d+),(\d{2})(?!\d)", str(text or ""))
    return [float(a.replace(" ", "").replace(".", "") + "." + b) for a, b in matches]


def extract_before_price_range(description):
    match = re.search(r"førpris\s*[: ]\s*(.*?)(?=\.|\\n|$)", description or "", re.I)
    if not match:
        return None, None
    values = parse_norwegian_prices(match.group(1))
    if not values:
        return None, None
    return (values[0], values[0]) if len(values) == 1 else (min(values[:2]), max(values[:2]))


def normalize_offer(raw, store):
    pricing = raw.get("pricing") or {}
    if pricing.get("price") is None:
        return None
    price = float(pricing["price"])
    description = (raw.get("description") or "").strip()
    api_pre = pricing.get("pre_price")
    if api_pre is not None:
        pre_low = pre_high = float(api_pre)
    else:
        pre_low, pre_high = extract_before_price_range(description)
    quantity = raw.get("quantity") or {}
    size_data = quantity.get("size") or {}
    unit_data = quantity.get("unit") or {}
    size, unit = size_data.get("from"), unit_data.get("symbol")
    unit_price = None
    if size and unit and float(size) > 0:
        unit_price = price / float(size)
        if unit in ("g", "ml"):
            unit_price *= 1000
            unit = "kg" if unit == "g" else "L"
    discount_low = ((pre_low - price) / pre_low * 100) if pre_low and pre_low > price else 0.0
    discount_high = ((pre_high - price) / pre_high * 100) if pre_high and pre_high > price else 0.0
    return {
        "store": store,
        "name": (raw.get("heading") or "Ukjent produkt").strip(),
        "description": description,
        "price": price,
        "pre_price_low": pre_low,
        "pre_price_high": pre_high,
        "discount_pct": discount_low,
        "discount_high_pct": discount_high,
        "unit_price": unit_price,
        "unit": unit,
        "valid_until": raw.get("run_till") or "",
        # Keep the exact flyer references so missing before-prices can be checked.
        "catalog_id": raw.get("catalog_id"),
        "catalog_page": raw.get("catalog_page"),
        "before_price_source": "api" if api_pre is not None else ("description" if pre_low is not None else None),
    }


def fetch_offers():
    offers = []
    for store, dealer_id in STORES.items():
        payload = get_json(f"{API_BASE}/offers?dealer_id={dealer_id}&limit=100")
        if not isinstance(payload, list):
            raise RuntimeError(f"Uventet svarformat fra tilbudskilden for {store}.")
        for raw in payload:
            item = normalize_offer(raw, store)
            if item:
                offers.append(item)
    if not offers:
        raise RuntimeError("Tilbudskilden returnerte ingen prisede tilbud. Avbryter e-post.")
    return offers


def groq_request(api_key, prompt, image_bytes, mime_type, max_tokens):
    data_url = f"data:{mime_type};base64,{base64.b64encode(image_bytes).decode('ascii')}"
    payload = {
        "model": GROQ_MODEL,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": data_url}},
        ]}],
        "temperature": 0,
        "max_completion_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    for attempt in range(1, MAX_GROQ_RETRIES + 1):
        response = requests.post(GROQ_URL, headers=headers, json=payload, timeout=TIMEOUT)
        if response.ok:
            body = response.json()
            return json.loads(body["choices"][0]["message"]["content"]), body.get("usage", {})
        if response.status_code == 429:
            error_text = response.text
            if "Requested" in error_text and "output tokens per minute" in error_text:
                raise RuntimeError(
                    "Groq avviste forespørselen fordi max_completion_tokens "
                    "overskrider OTPM-grensen. Venting og nye forsøk løser ikke "
                    "denne typen 429. " + error_text[:900]
                )
        if response.status_code == 429 and attempt < MAX_GROQ_RETRIES:
            match = re.search(r"try again in ([0-9.]+)s", response.text, re.I)
            wait = float(match.group(1)) + 8 if match else GROQ_PAUSE_SECONDS
            print(f"Groq 429 – venter {wait:.0f} sekunder før nytt forsøk.", flush=True)
            time.sleep(wait)
            continue
        raise RuntimeError(f"Groq HTTP {response.status_code}: {response.text[:1200]}")
    raise RuntimeError("Groq-kallet mislyktes etter flere forsøk.")


def parse_verified_price(text):
    values = parse_norwegian_prices(text)
    if len(values) == 1:
        return values[0]
    if len(values) >= 2:
        return min(values[:2]), max(values[:2])
    return None


def strict_evidence_ok(entry):
    if not entry or entry.get("explicit_marker_visible") is not True:
        return False
    evidence = str(entry.get("evidence") or "")
    if not re.search(r"\b(før|førpris)\b", evidence, re.I):
        return False
    if not parse_norwegian_prices(evidence):
        return False
    if not parse_norwegian_prices(str(entry.get("before_price_text") or "")):
        return False
    return True



def analyze_missing_before_prices(offers):
    """Analyse at most N current flyer pages per run and persist completed pages.

    The current catalogue IDs are taken from the live offers API response.
    Therefore a newly published flyer is picked up automatically when the API
    starts returning its new catalog_id. Completed-page keys include that ID.
    """
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        print("GROQ_API_KEY mangler – hopper over bildeanalyse; eksisterende tilbud beholdes.")
        return

    groups = {}
    for item in offers:
        if item["pre_price_low"] is None and item.get("catalog_id") and item.get("catalog_page") is not None:
            key = (item["store"], item["catalog_id"], str(item["catalog_page"]))
            groups.setdefault(key, []).append(item)

    # Only process pages belonging to catalogs currently referenced by live offers.
    ordered_groups = sorted(groups.items(), key=lambda pair: (pair[0][0], pair[0][1], int(pair[0][2]) if pair[0][2].isdigit() else pair[0][2]))

    try:
        with open(CHECKPOINT_PATH, "r", encoding="utf-8") as f:
            checkpoint = json.load(f)
        if not isinstance(checkpoint, dict):
            checkpoint = {}
    except FileNotFoundError:
        checkpoint = {"completed": [], "updated_at": None}
    except (json.JSONDecodeError, OSError):
        print(f"Advarsel: kunne ikke lese {CHECKPOINT_PATH}; starter uten tidligere fremdrift.")
        checkpoint = {"completed": [], "updated_at": None}

    completed = set(checkpoint.get("completed", []))
    pending = [
        (group_key, page_offers) for group_key, page_offers in ordered_groups
        if "|".join(group_key) not in completed
    ]
    if not pending:
        print("Groq: Ingen nye sider å analysere i aktive kundeaviser.")
        return

    print(
        f"Groq: {len(pending)} sider gjenstår i aktive kundeaviser. "
        f"Behandler maks {MAX_PAGES_PER_RUN} sider denne kjøringen."
    )

    report = {
        "model": GROQ_MODEL,
        "max_pages_per_run": MAX_PAGES_PER_RUN,
        "current_catalogs": sorted({f"{store}:{catalog}" for (store, catalog, _), _offers in ordered_groups}),
        "pages": [],
        "accepted_before_prices": 0,
    }

    def save_checkpoint():
        checkpoint["completed"] = sorted(completed)
        checkpoint["updated_at"] = datetime.now(timezone.utc).isoformat()
        tmp_path = CHECKPOINT_PATH + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(checkpoint, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, CHECKPOINT_PATH)
        with open("groq_before_price_audit.json", "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)

    processed = 0
    for (store, catalog_id, page_no), page_offers in pending:
        if processed >= MAX_PAGES_PER_RUN:
            break

        page_key = "|".join((store, catalog_id, page_no))
        print(
            f"Groq: {store}, katalog {catalog_id}, side {page_no} – "
            f"{len(page_offers)} tilbud uten førpris.",
            flush=True,
        )

        try:
            pages_data = get_json(f"{PAGES_BASE}/{catalog_id}/pages")
            pages = (pages_data.get("pages") or pages_data.get("items") or []) if isinstance(pages_data, dict) else pages_data
            page_index = int(page_no) - 1
            if page_index < 0 or page_index >= len(pages):
                print(f"  Hopper over: side {page_no} finnes ikke i katalogresponsen.")
                continue

            page = pages[page_index]
            image_url = page.get("zoom") or page.get("view") or page.get("thumb")
            if not image_url:
                print("  Hopper over: fant ingen sidebilde-URL.")
                continue

            image_response = SESSION.get(
                image_url,
                headers={"Accept": "image/avif,image/webp,image/*,*/*"},
                timeout=TIMEOUT,
            )
            image_response.raise_for_status()
            image_bytes = image_response.content
            mime = image_response.headers.get("Content-Type", "image/webp").split(";")[0].lower()
            if mime not in ("image/jpeg", "image/png", "image/webp"):
                mime = "image/webp"

            context = [
                {"api_name": x["name"], "offer_price": x["price"], "description": x["description"][:140]}
                for x in page_offers
            ]
            prompt = (
                EXTRACT_PROMPT
                + f"\nButikk: {store}. Side: {page_no}.\nAPI-produkter:\n"
                + json.dumps(context, ensure_ascii=False)
            )

            first, usage1 = groq_request(api_key, prompt, image_bytes, mime, 700)
            first_entries = first.get("offers", []) if isinstance(first, dict) else []
            products_json = json.dumps(context, ensure_ascii=False)

            time.sleep(GROQ_PAUSE_SECONDS)
            second, usage2 = groq_request(
                api_key,
                VERIFY_PROMPT.format(products_json=products_json),
                image_bytes,
                mime,
                450,
            )
            checks = second.get("checks", []) if isinstance(second, dict) else []

            def norm(s):
                return re.sub(r"[^a-z0-9æøå]+", " ", str(s or "").lower()).strip()

            first_by_name, second_by_name = {}, {}
            for entry in first_entries:
                first_by_name.setdefault(norm(entry.get("api_name")), []).append(entry)
            for entry in checks:
                second_by_name.setdefault(norm(entry.get("api_name")), []).append(entry)

            accepted = 0
            for item in page_offers:
                normalized_name = norm(item["name"])
                a_list = first_by_name.get(normalized_name, [])
                b_list = second_by_name.get(normalized_name, [])
                if len(a_list) != 1 or len(b_list) != 1:
                    continue

                a, b = a_list[0], b_list[0]
                if not strict_evidence_ok(a) or not strict_evidence_ok(b):
                    continue

                price_a = parse_verified_price(a.get("before_price_text"))
                price_b = parse_verified_price(b.get("before_price_text"))
                evidence_a = parse_norwegian_prices(a.get("evidence", ""))
                evidence_b = parse_norwegian_prices(b.get("evidence", ""))
                if price_a is None or price_b is None or price_a != price_b:
                    continue

                def evidence_matches(parsed_price, evidence_prices):
                    if isinstance(parsed_price, tuple):
                        return all(
                            round(v, 2) in [round(x, 2) for x in evidence_prices]
                            for v in parsed_price
                        )
                    return round(parsed_price, 2) in [round(x, 2) for x in evidence_prices]

                if not evidence_matches(price_a, evidence_a) or not evidence_matches(price_b, evidence_b):
                    continue

                if isinstance(price_a, tuple):
                    item["pre_price_low"], item["pre_price_high"] = price_a
                else:
                    item["pre_price_low"] = item["pre_price_high"] = price_a

                item["before_price_source"] = "groq_two_pass_explicit_marker"
                item["before_price_evidence"] = b.get("evidence")
                item["discount_pct"] = (
                    (item["pre_price_low"] - item["price"]) / item["pre_price_low"] * 100
                    if item["pre_price_low"] > item["price"] else 0.0
                )
                item["discount_high_pct"] = (
                    (item["pre_price_high"] - item["price"]) / item["pre_price_high"] * 100
                    if item["pre_price_high"] > item["price"] else 0.0
                )
                accepted += 1

            report["pages"].append({
                "store": store,
                "catalog_id": catalog_id,
                "page": page_no,
                "api_offer_count": len(page_offers),
                "accepted": accepted,
                "first_pass": first,
                "verification_pass": second,
                "token_usage": {"first": usage1, "second": usage2},
            })
            report["accepted_before_prices"] += accepted

            # Persist only after both passes and all local validation completed.
            completed.add(page_key)
            save_checkpoint()
            processed += 1
            print(
                f"  Godkjente førpriser etter to uavhengige kontroller: "
                f"{accepted}/{len(page_offers)}",
                flush=True,
            )

            if processed < min(MAX_PAGES_PER_RUN, len(pending)):
                time.sleep(GROQ_PAUSE_SECONDS)

        except RuntimeError as exc:
            message = str(exc)
            if "HTTP 429" in message or "tokens per day" in message or "rate_limit_exceeded" in message:
                print(f"Groq-kvoten er nådd. Stopper kontrollert og beholder fremdriften: {message[:500]}")
                break
            raise
        except requests.RequestException as exc:
            print(f"Side {page_no} kunne ikke hentes ({exc}). Den prøves igjen neste kjøring.")
            break

    save_checkpoint()
    remaining = len(pending) - processed
    print(
        f"Groq ferdig for denne kjøringen: {processed} sider behandlet, "
        f"{remaining} av de ventende sidene gjenstår."
    )


def init_db(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS price_history (
        product_key TEXT, store TEXT, observed_at TEXT, price REAL,
        PRIMARY KEY(product_key, store, observed_at))""")
    conn.commit()


def key(name):
    return re.sub(r"[^a-z0-9æøå]+", " ", name.lower()).strip()


def rank_offers(offers, conn):
    now = datetime.now(timezone.utc).isoformat()
    for item in offers:
        old = conn.execute("""SELECT AVG(price), COUNT(*) FROM price_history
            WHERE product_key=? AND store=?""", (key(item["name"]), item["store"])).fetchone()
        avg, count = old
        hist = max(0.0, (avg - item["price"]) / avg * 100) if count >= 3 and avg else 0.0
        item["score"] = round(max(item["discount_pct"], hist), 1)
        conn.execute("INSERT OR IGNORE INTO price_history VALUES (?, ?, ?, ?)",
                     (key(item["name"]), item["store"], now, item["price"]))
    conn.commit()
    return sorted(offers, key=lambda x: (x["score"], x["discount_pct"]), reverse=True)


def kr(value):
    return f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", " ") + " kr"


def format_discount(item):
    low, high = item["discount_pct"], item["discount_high_pct"]
    if high > low + 0.05:
        return f"{low:.0f}–{high:.0f}%"
    if low > 0:
        return f"{low:.0f}%"
    return None


def build_email(offers):
    lines = [f"Tilbudsjeger – REMA 1000 og Extra ({datetime.now():%d.%m.%Y})", "",
             "Rangert etter oppgitt rabatt og etter hvert egne prishistoriske observasjoner.",
             "Sjekk butikkens vilkår og gyldighetsdato før handel.", ""]
    for i, offer in enumerate(offers, 1):
        unit = f" | {kr(offer['unit_price'])}/{offer['unit']}" if offer["unit_price"] is not None and offer["unit"] else ""
        valid = f" | Gyldig til {offer['valid_until'][:10]}" if offer["valid_until"] else ""
        lines.append(f"{i}. {offer['name']} – {offer['store']} – {kr(offer['price'])} | score {offer['score']}%{unit}{valid}")
        if offer["pre_price_low"] is not None:
            low, high = offer["pre_price_low"], offer["pre_price_high"]
            if high is not None and high > low:
                lines.append(f"   Førpris: {kr(low)}–{kr(high)}")
            elif low > offer["price"]:
                lines.append(f"   Førpris: {kr(low)}")
        discount_text = format_discount(offer)
        if discount_text:
            lines.append(f"   Rabatt ifølge kundeavisen: {discount_text}")
        if offer["description"]:
            lines.append(f"   {offer['description'][:220]}")
        lines.append("")
    lines.append("Datakilde: Tjek/eTilbudsavis. Uoffisiell integrasjon; datatilgang og dekning kan endres.")
    return "\n".join(lines)


def send_email(body):
    user = os.environ["SMTP_USER"]
    msg = EmailMessage()
    msg["Subject"] = "Dagens beste mattilbud"
    msg["From"] = os.getenv("EMAIL_FROM", user)
    msg["To"] = os.environ["EMAIL_TO"]
    msg.set_content(body)
    with smtplib.SMTP(os.getenv("SMTP_HOST", "smtp.gmail.com"), int(os.getenv("SMTP_PORT", "587")), timeout=30) as smtp:
        smtp.starttls()
        smtp.login(user, os.environ["SMTP_PASSWORD"])
        smtp.send_message(msg)


def main():
    offers = fetch_offers()
    analyze_missing_before_prices(offers)
    with sqlite3.connect(DB_PATH) as conn:
        init_db(conn)
        ranked = rank_offers(offers, conn)
    body = build_email(ranked)
    if os.getenv("DRY_RUN", "").lower() == "true":
        print(body)
    else:
        send_email(body)
    print(f"OK: hentet {len(offers)} tilbud og fullført e-poststeget.")


if __name__ == "__main__":
    main()
