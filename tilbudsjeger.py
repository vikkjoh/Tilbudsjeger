#!/usr/bin/env python3
"""Daily grocery-offer digest for REMA 1000 and Extra.

Data source: publicly visible offer listings on eTilbudsavis/Tjek.
This is an unofficial integration; page structure and access may change.
"""
from __future__ import annotations
import json, os, re, sqlite3, smtplib
from datetime import datetime, timezone
from email.message import EmailMessage
from urllib.parse import quote
import requests

SOURCES = {
    "REMA 1000": "https://etilbudsavis.no/soek/REMA%201000",
    "Extra": "https://etilbudsavis.no/soek/coop%20extra",
}
DB_PATH = os.getenv("DB_PATH", "offers.sqlite3")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; Tilbudsjeeger/1.0; personal price comparison)"}


def extract_offer_data(html: str) -> list[dict]:
    """Extract the embedded JSON data object without depending on JS execution."""
    match = re.search(r'\{"data":\s*\[', html)
    if not match:
        raise ValueError("Fant ikke tilbudsdata i nettsiden – kildeformatet kan ha endret seg.")
    obj, _ = json.JSONDecoder().raw_decode(html[match.start():])
    return obj.get("data", [])


def fetch_offers() -> list[dict]:
    all_offers = []
    for store, url in SOURCES.items():
        response = requests.get(url, headers=HEADERS, timeout=30)
        response.raise_for_status()
        rows = extract_offer_data(response.text)
        for row in rows:
            business = (row.get("business") or {}).get("name", "")
            # Search pages can contain related merchants; retain the intended chain only.
            if store == "REMA 1000" and "rema" not in business.lower():
                continue
            if store == "Extra" and "extra" not in business.lower():
                continue
            price = row.get("price")
            member_price = row.get("membershipPrice")
            if price is None and member_price is not None:
                price = member_price
            if price is None and not row.get("relativeSavings"):
                continue
            all_offers.append({
                "store": store,
                "name": (row.get("name") or "Ukjent produkt").strip(),
                "description": (row.get("description") or "").strip(),
                "price": float(price) if price is not None else None,
                "unit_price": float(row.get("unitPrice") or 0),
                "unit": row.get("baseUnit") or "",
                "savings": float(row.get("savings") or 0),
                "discount_pct": float(row.get("relativeSavings") or 0),
                "membership_price": member_price,
                "valid_from": row.get("validFrom") or "",
                "valid_until": row.get("validUntil") or "",
                "product_id": row.get("publicId") or "",
                "url": url,
            })
    return all_offers


def init_db(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS price_history (
        product_key TEXT, store TEXT, observed_at TEXT, price REAL,
        unit_price REAL, PRIMARY KEY(product_key, store, observed_at)
    )""")
    conn.commit()


def product_key(offer):
    return re.sub(r"[^a-z0-9]+", " ", offer["name"].lower()).strip()


def enrich_and_rank(offers, conn):
    now = datetime.now(timezone.utc).isoformat()
    ranked = []
    for item in offers:
        key = product_key(item)
        previous = conn.execute(
            "SELECT MIN(price), MAX(price), AVG(price), COUNT(*) FROM price_history "
            "WHERE product_key=? AND store=? AND price IS NOT NULL",
            (key, item["store"])
        ).fetchone()
        min_old, max_old, avg_old, count = previous
        price = item["price"]
        # Use historical comparison only after at least 3 observations.
        history_pct = 0.0
        if price is not None and count >= 3 and avg_old and avg_old > 0:
            history_pct = max(0.0, (avg_old - price) / avg_old * 100)
        # Ranking combines advertised savings and observed price-vs-history.
        score = max(item["discount_pct"], history_pct)
        if item["savings"] > 0 and price is not None:
            score = max(score, item["savings"] / (price + item["savings"]) * 100)
        item.update({"score": round(score, 1), "history_count": count,
                     "historical_avg": round(avg_old, 2) if avg_old else None})
        ranked.append(item)
        if price is not None:
            conn.execute(
                "INSERT OR IGNORE INTO price_history VALUES (?, ?, ?, ?, ?)",
                (key, item["store"], now, price, item["unit_price"])
            )
    conn.commit()
    return sorted(ranked, key=lambda x: (x["score"], x["savings"]), reverse=True)


def money(value):
    return f"{value:.2f}".replace(".", ",") + " kr"


def build_email(offers):
    today = datetime.now().strftime("%d.%m.%Y")
    lines = [f"Tilbudsjeger – beste tilbud ({today})", "",
             "Rangeringen bruker oppgitt rabatt og, etter hvert, egne historiske observasjoner.",
             "Kontroller alltid pris, medlemsvilkår og gyldighet i butikken.", ""]
    if not offers:
        lines.append("Fant ingen tilbud i dag.")
    for i, item in enumerate(offers[:40], 1):
        price = money(item["price"]) if item["price"] is not None else "Pris ikke oppgitt"
        unit = f" | {money(item['unit_price'])}/{item['unit']}" if item["unit_price"] else ""
        valid = f" | Gyldig til {item['valid_until'][:10]}" if item["valid_until"] else ""
        lines.append(f"{i}. {item['name']} – {item['store']} – {price}{unit}")
        lines.append(f"   Tilbudsscore: {item['score']}/100{valid}")
        if item["description"]:
            lines.append(f"   {item['description'][:220]}")
        lines.append(f"   Kilde: {item['url']}")
        lines.append("")
    return "\n".join(lines)


def send_email(body):
    host = os.environ["SMTP_HOST"]
    port = int(os.getenv("SMTP_PORT", "587"))
    user = os.environ["SMTP_USER"]
    password = os.environ["SMTP_PASSWORD"]
    sender = os.getenv("EMAIL_FROM", user)
    recipient = os.environ["EMAIL_TO"]
    msg = EmailMessage()
    msg["Subject"] = "Dagens beste mattilbud"
    msg["From"] = sender
    msg["To"] = recipient
    msg.set_content(body)
    with smtplib.SMTP(host, port, timeout=30) as smtp:
        smtp.starttls()
        smtp.login(user, password)
        smtp.send_message(msg)


def main():
    offers = fetch_offers()
    with sqlite3.connect(DB_PATH) as conn:
        init_db(conn)
        ranked = enrich_and_rank(offers, conn)
    email_body = build_email(ranked)
    if os.getenv("DRY_RUN", "").lower() == "true":
        print(email_body)
    else:
        send_email(email_body)
    print(f"Fant {len(offers)} tilbud; behandlet {len(ranked)}.")


if __name__ == "__main__":
    main()
