#!/usr/bin/env python3
"""Daily grocery-offer digest using the Tjek/eTilbudsavis v2 offers endpoint.

The upstream endpoint is undocumented and may change. This script stops on
unexpected responses rather than emailing an empty or misleading digest.
"""
import os
import re
import json
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
import sqlite3
import smtplib
import time
from datetime import datetime, timezone
from email.message import EmailMessage

import requests

API_BASE = "https://api.etilbudsavis.dk/v2"
STORES = {"REMA 1000": "faa0Ym", "Extra": "80742m"}
DB_PATH = os.getenv("DB_PATH", "offers.sqlite3")
HEADERS = {
    "User-Agent": "Tilbudsjeger/1.1 (personal grocery offer digest)",
    "Accept": "application/json",
}


def get_json(url):
    last_error = None
    for attempt in range(3):
        try:
            response = requests.get(url, headers=HEADERS, timeout=20)
            if response.status_code == 429 or response.status_code >= 500:
                raise requests.HTTPError(
                    f"Upstream API returned HTTP {response.status_code}"
                )
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(1.5 * (2 ** attempt))
    raise RuntimeError(
        f"Kunne ikke hente tilbud fra Tjek API: {last_error}"
    ) from last_error


def parse_norwegian_prices(text):
    """Return decimal prices found in Norwegian text, e.g. '46,90-49,90'."""
    # Handles ordinary Norwegian decimal prices and optional thousands spaces.
    matches = re.findall(r"(?<!\d)(\d{1,3}(?:[ .]\d{3})*|\d+),(\d{2})(?!\d)", text)
    return [
        float(whole.replace(" ", "").replace(".", "") + "." + decimals)
        for whole, decimals in matches
    ]


def extract_before_price_range(description):
    """Extract a before-price or before-price interval from offer text."""
    match = re.search(
        r"førpris\s*[: ]\s*(.*?)(?=\.|\\n|$)",
        description,
        flags=re.IGNORECASE,
    )
    if not match:
        return None, None

    values = parse_norwegian_prices(match.group(1))
    if not values:
        return None, None
    if len(values) == 1:
        return values[0], values[0]
    return min(values[0], values[1]), max(values[0], values[1])


def fetch_offers():
    offers = []
    for store, dealer_id in STORES.items():
        payload = get_json(
            f"{API_BASE}/offers?dealer_id={dealer_id}&limit=100"
        )
        if not isinstance(payload, list):
            raise RuntimeError(
                f"Uventet svarformat fra tilbudskilden for {store}."
            )

        # Midlertidig feilsøking: skriv ut bilde-/kundeavisfelter for
        # sjokoladetilbudet (hvis det finnes) og de to første tilbudene.
        debug_candidates = [
            item for item in payload
            if "sjokolade" in str(item.get("heading", "")).lower()
            or "storplate" in str(item.get("heading", "")).lower()
        ][:2]
        debug_candidates += [
            item for item in payload[:2] if item not in debug_candidates
        ]

        def find_media_fields(value, path=""):
            found = []
            interesting = (
                "image", "catalog", "page", "url", "media",
                "flyer", "campaign", "picture", "asset"
            )
            if isinstance(value, dict):
                for field, child in value.items():
                    child_path = f"{path}.{field}" if path else field
                    if any(word in field.lower() for word in interesting):
                        found.append((child_path, child))
                    found.extend(find_media_fields(child, child_path))
            elif isinstance(value, list):
                for index, child in enumerate(value[:10]):
                    found.extend(find_media_fields(child, f"{path}[{index}]"))
            return found

        # Undersøk også katalog-endepunktet én gang per butikk.
        # Vi skriver bare ut strukturen, ikke hele kataloginnholdet.
        catalog_sample = next(
            (item for item in debug_candidates if item.get("catalog_url")),
            None,
        )
        if catalog_sample:
            catalog_url = catalog_sample.get("catalog_url")
            print(f"DEBUG CATALOG URL [{store}]: {catalog_url}")
            try:
                catalog_data = get_json(catalog_url)

                # Tjek har også et eget katalogside-endepunkt:
                # /v2/catalogs/{catalog_id}/pages
                catalog_id = catalog_sample.get("catalog_id")
                if catalog_id:
                    pages_url = (
                        f"https://squid-api.tjek.com/v2/catalogs/"
                        f"{catalog_id}/pages"
                    )
                    print(f"DEBUG CATALOG PAGES URL [{store}]: {pages_url}")
                    try:
                        pages_data = get_json(pages_url)
                        print(
                            "DEBUG CATALOG PAGES RESPONSE TYPE:",
                            type(pages_data).__name__
                        )
                        if isinstance(pages_data, dict):
                            print(
                                "DEBUG CATALOG PAGES KEYS:",
                                list(pages_data.keys())
                            )
                        print(
                            "DEBUG CATALOG PAGES SAMPLE:",
                            json.dumps(
                                pages_data, ensure_ascii=False
                            )[:5000]
                        )
                    except Exception as pages_exc:
                        print(
                            "DEBUG CATALOG PAGES ERROR:",
                            repr(pages_exc)
                        )

                if isinstance(catalog_data, dict):
                    print("DEBUG CATALOG TOP KEYS:", list(catalog_data.keys()))
                    for key_name, value in catalog_data.items():
                        if isinstance(value, list):
                            print(
                                f"DEBUG CATALOG {key_name}: list length "
                                f"{len(value)}"
                            )
                            if value and isinstance(value[0], dict):
                                print(
                                    f"DEBUG CATALOG {key_name}[0] KEYS:",
                                    list(value[0].keys())
                                )
                                print(
                                    f"DEBUG CATALOG {key_name}[0] SAMPLE:",
                                    json.dumps(value[0], ensure_ascii=False)[:1200]
                                )
                        elif isinstance(value, dict):
                            print(
                                f"DEBUG CATALOG {key_name} KEYS:",
                                list(value.keys())
                            )
                            if key_name in ("pages", "images"):
                                print(
                                    f"DEBUG CATALOG {key_name} VALUES:",
                                    json.dumps(value, ensure_ascii=False)[:5000]
                                )
                        else:
                            print(
                                f"DEBUG CATALOG {key_name}:",
                                str(value)[:300]
                            )
                elif isinstance(catalog_data, list):
                    print("DEBUG CATALOG: list length", len(catalog_data))
                    if catalog_data and isinstance(catalog_data[0], dict):
                        print(
                            "DEBUG CATALOG [0] KEYS:",
                            list(catalog_data[0].keys())
                        )
                        print(
                            "DEBUG CATALOG [0] SAMPLE:",
                            json.dumps(catalog_data[0], ensure_ascii=False)[:1200]
                        )
                else:
                    print("DEBUG CATALOG TYPE:", type(catalog_data).__name__)
            except Exception as exc:
                print("DEBUG CATALOG ERROR:", repr(exc))

        for sample in debug_candidates:
            print(f"DEBUG MEDIA [{store}] {sample.get('heading', 'Ukjent')}")
            # Test om produktbildets underliggende sidebilde kan hentes uten
            # utsnitt-koordinatene. Dette er kun diagnostikk.
            image_data = sample.get("images") or {}
            zoom_url = image_data.get("zoom")
            if zoom_url:
                parsed = urlparse(zoom_url)
                params = parse_qs(parsed.query)
                source_asset = params.get("u", [None])[0]
                if source_asset:
                    full_params = {"u": source_asset, "w": "1400"}
                    candidate_url = urlunparse((
                        parsed.scheme, parsed.netloc, parsed.path, "",
                        urlencode(full_params), ""
                    ))
                    print("DEBUG FULLPAGE CANDIDATE:", candidate_url)
                    try:
                        image_response = requests.get(
                            candidate_url, headers=HEADERS, timeout=20
                        )
                        print(
                            "DEBUG FULLPAGE RESPONSE:",
                            image_response.status_code,
                            image_response.headers.get("Content-Type"),
                            len(image_response.content),
                        )
                    except requests.RequestException as exc:
                        print("DEBUG FULLPAGE ERROR:", repr(exc))
            fields = find_media_fields(sample)
            if fields:
                for field_path, field_value in fields:
                    print(
                        "DEBUG FIELD:",
                        field_path,
                        json.dumps(field_value, ensure_ascii=False)[:1500]
                    )
            else:
                print("DEBUG MEDIA: Ingen relevante bildefelt funnet.")

        for raw in payload:
            pricing = raw.get("pricing") or {}
            price = pricing.get("price")
            if price is None:
                continue

            price = float(price)
            description = (raw.get("description") or "").strip()

            # The API's pre_price is often null. Some campaign descriptions
            # contain a textual before-price, including an interval.
            api_pre = pricing.get("pre_price")
            if api_pre is not None:
                pre_low = pre_high = float(api_pre)
            else:
                pre_low, pre_high = extract_before_price_range(description)

            discount_low = 0.0
            discount_high = 0.0
            if pre_low and pre_low > price:
                discount_low = (pre_low - price) / pre_low * 100
            if pre_high and pre_high > price:
                discount_high = (pre_high - price) / pre_high * 100

            quantity = raw.get("quantity") or {}
            size_data = quantity.get("size") or {}
            unit_data = quantity.get("unit") or {}
            size = size_data.get("from")
            unit = unit_data.get("symbol")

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
                # Conservative end of the range is used for ranking.
                "discount_pct": discount_low,
                "discount_high_pct": discount_high,
                "unit_price": unit_price,
                "unit": unit,
                "valid_until": raw.get("run_till") or "",
            })

    if not offers:
        raise RuntimeError(
            "Tilbudskilden returnerte ingen prisede tilbud. Avbryter e-post."
        )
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
            """SELECT AVG(price), COUNT(*) FROM price_history
               WHERE product_key=? AND store=?""",
            (key(item["name"]), item["store"]),
        ).fetchone()
        avg, count = old
        hist = (
            max(0.0, (avg - item["price"]) / avg * 100)
            if count >= 3 and avg else 0.0
        )
        item["score"] = round(max(item["discount_pct"], hist), 1)
        conn.execute(
            "INSERT OR IGNORE INTO price_history VALUES (?, ?, ?, ?)",
            (key(item["name"]), item["store"], now, item["price"]),
        )
    conn.commit()
    return sorted(
        offers,
        key=lambda x: (x["score"], x["discount_pct"]),
        reverse=True,
    )


def kr(value):
    return (
        f"{value:,.2f}".replace(",", "X")
        .replace(".", ",").replace("X", " ") + " kr"
    )


def format_discount(item):
    low = item["discount_pct"]
    high = item["discount_high_pct"]
    if high > low + 0.05:
        return f"{low:.0f}–{high:.0f}%"
    if low > 0:
        return f"{low:.0f}%"
    return None


def build_email(offers):
    lines = [
        f"Tilbudsjeger – REMA 1000 og Extra ({datetime.now():%d.%m.%Y})",
        "",
        "Rangert etter oppgitt rabatt og etter hvert egne prishistoriske observasjoner.",
        "Sjekk butikkens vilkår og gyldighetsdato før handel.",
        "",
    ]

    for i, offer in enumerate(offers, 1):
        unit = (
            f" | {kr(offer['unit_price'])}/{offer['unit']}"
            if offer["unit_price"] is not None and offer["unit"]
            else ""
        )
        valid = (
            f" | Gyldig til {offer['valid_until'][:10]}"
            if offer["valid_until"] else ""
        )
        lines.append(
            f"{i}. {offer['name']} – {offer['store']} – "
            f"{kr(offer['price'])} | score {offer['score']}%{unit}{valid}"
        )

        if offer["pre_price_low"] is not None:
            low = offer["pre_price_low"]
            high = offer["pre_price_high"]
            if high is not None and high > low:
                lines.append(
                    f"   Førpris: {kr(low)}–{kr(high)}"
                )
            elif low > offer["price"]:
                lines.append(f"   Førpris: {kr(low)}")

        discount_text = format_discount(offer)
        if discount_text:
            lines.append(f"   Rabatt ifølge kundeavisen: {discount_text}")

        if offer["description"]:
            lines.append(f"   {offer['description'][:220]}")
        lines.append("")

    lines.append(
        "Datakilde: Tjek/eTilbudsavis. Uoffisiell integrasjon; "
        "datatilgang og dekning kan endres."
    )
    return "\n".join(lines)


def send_email(body):
    user = os.environ["SMTP_USER"]
    msg = EmailMessage()
    msg["Subject"] = "Dagens beste mattilbud"
    msg["From"] = os.getenv("EMAIL_FROM", user)
    msg["To"] = os.environ["EMAIL_TO"]
    msg.set_content(body)

    with smtplib.SMTP(
        os.getenv("SMTP_HOST", "smtp.gmail.com"),
        int(os.getenv("SMTP_PORT", "587")),
        timeout=30,
    ) as smtp:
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
    print(
        f"OK: hentet {len(offers)} tilbud og fullført e-poststeget."
    )


if __name__ == "__main__":
    main()
