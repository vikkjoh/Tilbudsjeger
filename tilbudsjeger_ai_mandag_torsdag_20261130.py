#!/usr/bin/env python3
"""Tilbudsjeger: REMA 1000 + Extra, Python ranking daily logic, AI analysis on scheduled runs."""
import json
import os
import re
import sqlite3
import smtplib
import time
from datetime import datetime, timezone
from email.message import EmailMessage

import requests

API_BASE = "https://api.etilbudsavis.dk/v2"
STORES = {"REMA 1000": "faa0Ym", "Extra": "80742m"}
DB_PATH = os.getenv("DB_PATH", "offers.sqlite3")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-6.2-sol")
HEADERS = {
    "User-Agent": "Tilbudsjeger/2.0 (personal grocery offer digest)",
    "Accept": "application/json",
}
AI_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "summary": {"type": "string"},
        "products": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "integer"},
                    "category": {"type": "string"},
                    "deal_level": {
                        "type": "string",
                        "enum": ["godt_kjop", "mulig_godt_kjop", "ikke_spesielt", "usikkert"]
                    },
                    "reason": {"type": "string"}
                },
                "required": ["id", "category", "deal_level", "reason"]
            }
        },
        "best_ids": {"type": "array", "items": {"type": "integer"}}
    },
    "required": ["summary", "products", "best_ids"]
}


def get_json(url):
    last_error = None
    for attempt in range(3):
        try:
            response = requests.get(url, headers=HEADERS, timeout=25)
            if response.status_code == 429 or response.status_code >= 500:
                raise requests.HTTPError(f"Tilbudskilden svarte HTTP {response.status_code}")
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(1.5 * (2 ** attempt))
    raise RuntimeError(f"Kunne ikke hente tilbud fra Tjek API: {last_error}") from last_error


def parse_norwegian_prices(text):
    matches = re.findall(r"(?<!\d)(\d{1,3}(?:[ .]\d{3})*|\d+),(\d{2})(?!\d)", text)
    return [float(whole.replace(" ", "").replace(".", "") + "." + decimals)
            for whole, decimals in matches]


def extract_before_price_range(description):
    match = re.search(r"førpris\s*[: ]\s*(.*?)(?=\.|\\n|$)", description, re.I)
    if not match:
        return None, None
    values = parse_norwegian_prices(match.group(1))
    if not values:
        return None, None
    if len(values) == 1:
        return values[0], values[0]
    return min(values[:2]), max(values[:2])


def fetch_all_raw_offers(store, dealer_id, limit=100):
    collected, seen, offset = [], set(), 0
    while True:
        url = f"{API_BASE}/offers?dealer_id={dealer_id}&limit={limit}&offset={offset}"
        payload = get_json(url)
        if not isinstance(payload, list):
            raise RuntimeError(f"Uventet svarformat fra tilbudskilden for {store}.")
        new_count = 0
        for raw in payload:
            identity = str(raw.get("id") or raw.get("offer_id") or
                           (raw.get("heading"), raw.get("run_from"), raw.get("run_till")))
            if identity not in seen:
                seen.add(identity)
                collected.append(raw)
                new_count += 1
        if len(payload) < limit or new_count == 0:
            break
        offset += limit
    print(f"{store}: hentet {len(collected)} unike API-tilbud.", flush=True)
    return collected


def fetch_offers():
    offers = []
    for store, dealer_id in STORES.items():
        for raw in fetch_all_raw_offers(store, dealer_id):
            pricing = raw.get("pricing") or {}
            if pricing.get("price") is None:
                continue
            price = float(pricing["price"])
            description = (raw.get("description") or "").strip()
            api_pre = pricing.get("pre_price")
            pre_low, pre_high = ((float(api_pre), float(api_pre)) if api_pre is not None
                                 else extract_before_price_range(description))
            discount_low = ((pre_low - price) / pre_low * 100
                            if pre_low and pre_low > price else 0.0)
            discount_high = ((pre_high - price) / pre_high * 100
                             if pre_high and pre_high > price else 0.0)
            quantity = raw.get("quantity") or {}
            size = (quantity.get("size") or {}).get("from")
            unit = (quantity.get("unit") or {}).get("symbol")
            unit_price = None
            if size and unit and float(size) > 0:
                unit_price = price / float(size)
                if unit in ("g", "ml"):
                    unit_price *= 1000
                    unit = "kg" if unit == "g" else "L"
            offers.append({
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
                "pack_size": float(size) if size else None,
                "pack_unit": (quantity.get("unit") or {}).get("symbol"),
                "brand": (raw.get("brand") or raw.get("manufacturer") or "").strip(),
                "valid_until": raw.get("run_till") or "",
            })
    if not offers:
        raise RuntimeError("Tilbudskilden returnerte ingen prisede tilbud. Avbryter e-post.")
    return offers


def init_db(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS price_history (
        product_key TEXT, store TEXT, observed_at TEXT, price REAL,
        PRIMARY KEY(product_key, store, observed_at))""")
    conn.commit()


def key(item):
    """Product identity includes brand and package size/unit."""
    name = re.sub(r"[^a-z0-9æøå]+", " ", item["name"].lower()).strip()
    brand = re.sub(r"[^a-z0-9æøå]+", " ", item.get("brand", "").lower()).strip()
    size = item.get("pack_size")
    unit = (item.get("pack_unit") or "").lower()
    size_key = f"{size:g}{unit}" if size is not None else "unknown-size"
    return f"{name}|{brand}|{size_key}"


def rank_offers(offers, conn):
    now = datetime.now(timezone.utc).isoformat()
    actual_deals, history_items = [], []
    for item in offers:
        before = item.get("pre_price_low")
        item["documented_discount_pct"] = (
            round((before - item["price"]) / before * 100, 1)
            if before is not None and before > item["price"] else None
        )
        avg, count = conn.execute(
            """SELECT AVG(price), COUNT(*) FROM price_history
               WHERE product_key=? AND store=?""",
            (key(item), item["store"]),
        ).fetchone()
        item["history_count"] = count
        item["history_avg"] = round(avg, 2) if avg is not None else None
        item["history_change_pct"] = (
            round((avg - item["price"]) / avg * 100, 1)
            if count >= 3 and avg and avg > 0 else None
        )
        if item["documented_discount_pct"] is not None:
            item["list_category"] = "Faktiske tilbud"
            actual_deals.append(item)
        else:
            item["list_category"] = "Prishistorikk"
            history_items.append(item)
        conn.execute(
            "INSERT OR IGNORE INTO price_history VALUES (?, ?, ?, ?)",
            (key(item), item["store"], now, item["price"]),
        )
    conn.commit()
    actual_deals.sort(key=lambda x: x["documented_discount_pct"], reverse=True)
    history_items.sort(
        key=lambda x: (x["history_change_pct"] is not None,
                       x["history_change_pct"] or -999),
        reverse=True,
    )
    return actual_deals + history_items


def kr(value):
    return f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", " ") + " kr"


def openai_analysis(offers):
    """Analyze only the 60 highest Python-ranked offers to keep API use bounded."""
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY mangler. Legg nøkkelen inn som GitHub Secret før kjøring.")

    candidates = offers[:60]
    compact = []
    for idx, item in enumerate(candidates):
        compact.append({
            "id": idx,
            "product": item["name"],
            "store": item["store"],
            "price_nok": round(item["price"], 2),
            "unit_price": (f"{round(item['unit_price'], 2)} kr/{item['unit']}"
                           if item["unit_price"] is not None and item["unit"] else None),
            "list_category": item["list_category"],
            "documented_discount_percent": item["documented_discount_pct"],
            "historical_price_change_percent": item["history_change_pct"],
            "historical_observations": item["history_count"],
            "description": item["description"][:180],
        })

    payload = {
        "model": OPENAI_MODEL,
        "store": False,
        "input": [
            {
                "role": "system",
                "content": (
                    "Du er en nøktern norsk dagligvareanalytiker. Vurder kun informasjonen "
                    "som er gitt. Ikke finn på normalpriser, førpriser eller rabatter. Ikke "
                    "flytt produkter mellom list_category-kategoriene. Faktiske tilbud har "
                    "dokumentert førpris og rabattprosent beregnet av Python. Prishistorikk "
                    "er en egen kategori; prisendring mot historikken er aldri en rabatt. "
                    "Bruk kilopris/literpris når tilgjengelig. Velg maks 8 best_ids, primært "
                    "fra faktiske tilbud. Returner kun data i angitt JSON-skjema."
                )
            },
            {"role": "user", "content": "Analyser disse tilbudene:\n" + json.dumps(compact, ensure_ascii=False)}
        ],
        "text": {
            "format": {
                "type": "json_schema",
                "name": "tilbudsanalyse",
                "strict": True,
                "schema": AI_SCHEMA,
            }
        },
        "max_output_tokens": 5000,
    }
    response = requests.post(
        "https://api.openai.com/v1/responses",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=payload,
        timeout=90,
    )
    response.raise_for_status()
    data = response.json()
    output_text = []
    for output in data.get("output", []):
        if output.get("type") == "message":
            for part in output.get("content", []):
                if part.get("type") == "output_text":
                    output_text.append(part.get("text", ""))
    if not output_text:
        raise RuntimeError("OpenAI returnerte ikke en lesbar analyse.")
    result = json.loads("".join(output_text))
    valid_ids = set(range(len(candidates)))
    for product in result.get("products", []):
        if product.get("id") in valid_ids:
            candidates[product["id"]]["ai_category"] = product["category"]
            candidates[product["id"]]["ai_deal_level"] = product["deal_level"]
            candidates[product["id"]]["ai_reason"] = product["reason"]
    result["best_ids"] = [i for i in result.get("best_ids", [])
                          if isinstance(i, int) and i in valid_ids][:8]
    print(f"OpenAI-analyse ferdig: {len(result.get('products', []))} produkter vurdert.", flush=True)
    return result


def build_email(offers, analysis=None):
    lines = [
        f"Tilbudsjeger – REMA 1000 og Extra ({datetime.now():%d.%m.%Y})",
        "",
        "E-posten skiller mellom dokumenterte tilbud og prishistorikk.",
        "Prisendring i historikken er ikke det samme som en annonsert rabatt.",
        "Sjekk butikkens vilkår og gyldighetsdato før handel.",
        "",
    ]
    if analysis:
        lines += ["OPENAI-ANALYSE", analysis.get("summary", ""), ""]
    actual = [x for x in offers if x["list_category"] == "Faktiske tilbud"]
    history = [x for x in offers if x["list_category"] == "Prishistorikk"]

    def add_item(item, number, is_deal):
        unit = (f" | {kr(item['unit_price'])}/{item['unit']}"
                if item["unit_price"] is not None and item["unit"] else "")
        valid = f" | Gyldig til {item['valid_until'][:10]}" if item["valid_until"] else ""
        lines.append(f"{number}. {item['name']} – {item['store']} – {kr(item['price'])}{unit}{valid}")
        if is_deal:
            lines.append(f"   Dokumentert rabatt: {item['documented_discount_pct']:.1f}%")
            low, high = item["pre_price_low"], item["pre_price_high"]
            lines.append(f"   Førpris: {kr(low)}" + (f"–{kr(high)}" if high and high > low else ""))
        elif item["history_change_pct"] is not None:
            change = item["history_change_pct"]
            if change > 0:
                lines.append(f"   Prishistorikk: {change:.1f}% lavere enn tidligere snitt ({item['history_count']} observasjoner)")
            elif change < 0:
                lines.append(f"   Prishistorikk: {abs(change):.1f}% høyere enn tidligere snitt ({item['history_count']} observasjoner)")
            else:
                lines.append(f"   Prishistorikk: omtrent likt tidligere snitt ({item['history_count']} observasjoner)")
        else:
            lines.append(f"   Prishistorikk: bygges opp ({item['history_count']} tidligere observasjoner)")
        if item.get("ai_category"):
            lines.append(f"   Produktkategori: {item['ai_category']}")
        if item.get("ai_deal_level"):
            lines.append(f"   KI-vurdering: {item['ai_deal_level']}")
        if item.get("ai_reason"):
            lines.append(f"   {item['ai_reason']}")
        if item.get("description"):
            lines.append(f"   {item['description'][:220]}")
        lines.append("")

    lines += ["FAKTISKE TILBUD", "Produkter med oppgitt førpris som gir en reell beregnet rabatt.", ""]
    if actual:
        for i, item in enumerate(actual, 1):
            add_item(item, i, True)
    else:
        lines += ["Ingen dokumenterte tilbud i denne kjøringen.", ""]
    lines += ["PRISHISTORIKK", "Produkter uten dokumentert førpris. Prisendring vises bare når historikken gir grunnlag.", ""]
    if history:
        for i, item in enumerate(history, 1):
            add_item(item, i, False)
    else:
        lines += ["Ingen produkter i prishistorikkategorien.", ""]
    lines += [
        "Datakilde: Tjek/eTilbudsavis. Uoffisiell integrasjon; datatilgang og dekning kan endres.",
        "KI-vurderinger er veiledende. Ingen førpris eller rabatt er konstruert av KI."
    ]
    return "\n".join(lines)


def send_email(body):
    user = os.environ["SMTP_USER"]
    msg = EmailMessage()
    msg["Subject"] = "Tilbudsjeger – ukens mattilbud"
    msg["From"] = os.getenv("EMAIL_FROM", user)
    msg["To"] = os.environ["EMAIL_TO"]
    msg.set_content(body)
    with smtplib.SMTP(os.getenv("SMTP_HOST", "smtp.gmail.com"),
                      int(os.getenv("SMTP_PORT", "587")), timeout=30) as smtp:
        smtp.starttls()
        smtp.login(user, os.environ["SMTP_PASSWORD"])
        smtp.send_message(msg)


def main():
    offers = fetch_offers()
    with sqlite3.connect(DB_PATH) as conn:
        init_db(conn)
        ranked = rank_offers(offers, conn)

    # AI is enabled on the Monday/Thursday scheduled workflow. If the API call
    # fails, the job stops before sending, so a failed AI run is visible.
    analysis = openai_analysis(ranked) if os.getenv("ENABLE_OPENAI", "false").lower() == "true" else None
    body = build_email(ranked, analysis)
    if os.getenv("DRY_RUN", "").lower() == "true":
        print(body)
    else:
        send_email(body)
    print(f"OK: hentet {len(offers)} tilbud og fullført e-poststeget.", flush=True)


if __name__ == "__main__":
    main()
