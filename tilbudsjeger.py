#!/usr/bin/env python3
"""Daily grocery-offer digest using the Tjek/eTilbudsavis v2 offers endpoint.

The upstream endpoint is undocumented and may change. This script stops on
unexpected responses rather than emailing an empty or misleading digest.
"""
import os, re, sqlite3, smtplib, time
from datetime import datetime, timezone
from email.message import EmailMessage
import requests

API_BASE = "https://api.etilbudsavis.dk/v2"
STORES = {"REMA 1000": "faa0Ym", "Extra": "80742m"}
DB_PATH = os.getenv("DB_PATH", "offers.sqlite3")
HEADERS = {"User-Agent": "Tilbudsjeger/1.1 (personal grocery offer digest)", "Accept": "application/json"}

def get_json(url):
    last_error = None
    for attempt in range(3):
        try:
            response = requests.get(url, headers=HEADERS, timeout=20)
            if response.status_code == 429 or response.status_code >= 500:
                raise requests.HTTPError(f"Upstream API returned HTTP {response.status_code}")
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(1.5 * (2 ** attempt))
    raise RuntimeError(f"Kunne ikke hente tilbud fra Tjek API: {last_error}") from last_error

def fetch_offers():
    offers = []
    for store, dealer_id in STORES.items():
        payload = get_json(f"{API_BASE}/offers?dealer_id={dealer_id}&limit=100")
        if not isinstance(payload, list):
            raise RuntimeError(f"Uventet svarformat fra tilbudskilden for {store}.")
        for raw in payload:
                    for raw in payload:
            pricing = raw.get("pricing") or {}

            if "sjokolade" in str(raw).lower():
                print("DEBUG SJOKOLADE:", raw)

            price = pricing.get("price")
            if price is None:
                continue

            price = float(price)
            pre = pricing.get("pre_price")
            pre = float(pre) if pre is not None else None
            quantity = raw.get("quantity") or {}
            size = (quantity.get("size") or {}).get("from")
            unit = (quantity.get("unit") or {}).get("symbol")
            unit_price = None
            if size and unit and float(size) > 0:
                unit_price = price / float(size)
                if unit in ("g", "ml"):
                    unit_price *= 1000
                    unit = "kg" if unit == "g" else "L"
            discount = ((pre-price)/pre*100) if pre and pre > price else 0.0
            offers.append({
                "store": store, "name": (raw.get("heading") or "Ukjent produkt").strip(),
                "description": (raw.get("description") or "").strip(),
                "price": price, "pre_price": pre, "discount_pct": discount,
                "unit_price": unit_price, "unit": unit,
                "valid_until": raw.get("run_till") or ""
            })
    if not offers:
        raise RuntimeError("Tilbudskilden returnerte ingen prisede tilbud. Avbryter e-post.")
    return offers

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
        old = conn.execute(
            "SELECT AVG(price), COUNT(*) FROM price_history WHERE product_key=? AND store=?",
            (key(item["name"]), item["store"])).fetchone()
        avg, count = old
        hist = max(0.0, (avg-item["price"])/avg*100) if count >= 3 and avg else 0.0
        item["score"] = round(max(item["discount_pct"], hist), 1)
        conn.execute("INSERT OR IGNORE INTO price_history VALUES (?, ?, ?, ?)",
                     (key(item["name"]), item["store"], now, item["price"]))
    conn.commit()
    return sorted(offers, key=lambda x: (x["score"], x["discount_pct"]), reverse=True)

def kr(value):
    return f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", " ") + " kr"

def build_email(offers):
    lines = [f"Tilbudsjeger – REMA 1000 og Extra ({datetime.now():%d.%m.%Y})", "",
             "Rangert etter oppgitt rabatt og etter hvert egne prishistoriske observasjoner.",
             "Sjekk butikkens vilkår og gyldighetsdato før handel.", ""]
    for i, o in enumerate(offers, 1):
        unit = f" | {kr(o['unit_price'])}/{o['unit']}" if o["unit_price"] is not None and o["unit"] else ""
        valid = f" | Gyldig til {o['valid_until'][:10]}" if o["valid_until"] else ""
        lines.append(f"{i}. {o['name']} – {o['store']} – {kr(o['price'])} | score {o['score']}%{unit}{valid}")
        if o["pre_price"] and o["pre_price"] > o["price"]:
            lines.append(f"   Førpris: {kr(o['pre_price'])}")
        if o["description"]:
            lines.append(f"   {o['description'][:220]}")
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
    body = build_email(ranked)
    if os.getenv("DRY_RUN", "").lower() == "true":
        print(body)
    else:
        send_email(body)
    print(f"OK: hentet {len(offers)} tilbud og fullført e-poststeget.")

if __name__ == "__main__":
    main()

