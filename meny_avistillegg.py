"""Legg inn kontrollerte tillegg bare for aktive MENY-aviser i mobilutgaven."""
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import json
import re
from zoneinfo import ZoneInfo


def identity(row):
    def clean(k):
        return re.sub(r"[^a-z0-9æøå]", "", (row.get(k) or "").casefold())
    return (clean("name"), clean("brand"), clean("package"), clean("variant"),
            row.get("priceOre"), row.get("bundleLabel"), row.get("campaignDiscountPct"),
            row.get("memberBonusPct"))


def supplement(feed, today, directory=Path("avisdata")):
    if feed["edition"].get("isPreview"):
        return feed
    existing = [r for r in feed["offers"] if r.get("verifiedBy") != "meny-flyer-v1"]
    active = {r["catalogId"] for r in existing if r.get("store") == "MENY"
              and r.get("catalogId") and r["period"]["from"] <= today <= r["period"]["to"]}
    seen = {identity(r) for r in existing if r.get("store") == "MENY"}
    additions = []
    for key in sorted(active):
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", key):
            raise ValueError("Ugyldig avis-ID")
        path = directory / (key + ".json")
        if not path.exists():
            print(f"::warning::MENY {key} mangler visuell kontroll. Sjekk prosenttilbud og flerkjøp.")
            continue
        doc = json.loads(path.read_text(encoding="utf-8"))
        start = max(doc["from"], feed["edition"].get("from", doc["from"]))
        end = min(doc["to"], feed["edition"].get("to", doc["to"]))
        if not start <= today <= end:
            continue
        for r in doc["offers"]:
            page = r["sourcePage"]
            prefix = f"https://image-transformer-api.tjek.com/?u=s3%3A%2F%2Fsgn-prd-assets%2Fuploads%2F{key}%2Fp-{page}.webp&"
            if not r["sourceUrl"].startswith(prefix) or not r["name"].strip():
                raise ValueError("Ugyldig avishenvisning eller varenavn")
            price = r["priceOre"]
            if price is not None and (type(price) is not int or price <= 0):
                raise ValueError("Ugyldig pris")
            if price is None and not (r.get("campaignDiscountPct") or r.get("memberBonusPct") or r.get("bundleLabel")):
                raise ValueError("Mangler kampanjevilkår")
            token = identity(r)
            if token in seen:
                continue
            seen.add(token)
            code = sha256(json.dumps(["MENY", key, token]).encode()).hexdigest()
            additions.append(dict(r, store="MENY", id=code, catalogId=key, history=None,
                                  unitPrice=None, verifiedBy="meny-flyer-v1",
                                  period={"from": start, "to": end}))
    print(f"{len(additions)} kontrollerte MENY-tillegg")
    return dict(feed, offers=existing + additions)


if __name__ == "__main__":
    file = Path("mobil-feed/offers.json")
    feed = json.loads(file.read_text(encoding="utf-8"))
    result = supplement(feed, datetime.now(ZoneInfo("Europe/Oslo")).date().isoformat())
    if result != feed:
        file.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
