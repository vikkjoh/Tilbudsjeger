"""Utfyll strukturerte KIWI- og MENY-rader med kontrollerte annonsefunn."""
import json
import os
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from difflib import SequenceMatcher

import requests
import kiwi_mobil_append_v2 as kiwi
import meny_mobil_append_v1 as meny
import mobil_sideanalyse_v3 as reader
from tilbudsjeger_mobil_automatisk import OSLO, PROMPT, card, fingerprint, vision, price

ROOT = Path("mobil-feed/offers.json")
SOURCES = {"KIWI": (kiwi.DEALER_ID, kiwi.RYEN), "MENY": (meny.DEALER_ID, meny.MANGLERUD)}
INSTRUCTION = PROMPT + """
Les også små prisskilt og priser i undertekst. Bruk komma i desimaltall.
Ta med alle prosentkampanjer, flerkjøp og medlemsfordeler, også uten kronepris.
Bruk bare bonus_pct for bonus, aldri rabatt. Ikke sett enhetspris som salgspris.
Ta med navn, salgspris, førpris, prosent og flerkjøp fra skiltet i evidence. Bruk desimalkomma.
Ikke fyll inn datoer fra generell avisperiode som individuelle unntak.
"""


def scheduled(now):
    return now.astimezone(OSLO).weekday() in (0, 3)


def catalogs(store, feed, now):
    dealer, branch = SOURCES[store]
    ids = {r.get("catalogId") for r in feed["offers"] if r["store"] == store}
    for c in kiwi.get_json(kiwi.CATALOGS, {"dealer_id": dealer, "store_id": branch}):
        key = c["id"]
        if key not in ids or c["dealer_id"] != dealer or c.get("store_id") not in (None, branch):
            continue
        if store == "MENY" and not c.get("all_stores") and c.get("store_id") != branch:
            continue
        period = meny.active_period(c, c, now)
        if not period:
            continue
        pages = kiwi.get_json(f"{kiwi.CATALOGS}/{quote(key, safe='')}/pages")
        if not pages or len(pages) != c["page_count"]:
            raise ValueError("Ufullstendig sideoversikt")
        yield key, period, pages


def norm(s):
    return re.sub(r"[^a-zæøå0-9]", "", (s or "").casefold())


def overlap(a, b):
    return (a["store"] == b["store"] and a["period"]["from"] <= b["period"]["to"]
            and b["period"]["from"] <= a["period"]["to"])


def match(a, b):
    if not overlap(a,b):
        return None
    if a["id"] == b["id"] and a.get("variant")==b.get("variant"):
        return "duplikat"
    def label(o):
        name, brand = norm(o["name"]), norm(o.get("brand"))
        return name.removeprefix(brand).removesuffix(brand) or name
    x, y = label(a), label(b)
    if not x or not y:
        return "kontroll"
    if not (x in y or y in x or SequenceMatcher(None,x,y).ratio() >= .82):
        return None
    u,v = norm(a.get("brand")),norm(b.get("brand"))
    if u and v and u not in v and v not in u and x==y:
        return None
    def size(r):
        return "".join((r.get("package") or "").casefold().replace(",",".").split())
    terms = ("basis","priceOre","beforeOre","beforeRangeOre","beforePriceText","variant",
             "campaignDiscountPct","bundleLabel","memberBonusPct","conditions","period")
    if (x == y and u == v and size(a) == size(b)
            and bool(a.get("memberRequired")) == bool(b.get("memberRequired"))
            and all(a.get(k) == b.get(k) for k in terms)):
        return "duplikat"
    return "kontroll"


def accept(raw, store, key, page, url, period, today, rows, review):
    def flag(reason):
        review.append(dict(store=store, catalog=key, page=page, reason=reason,
                           source=url, item=raw))
    try:
        row = card(raw, store, page, url, period)
    except (ValueError, TypeError):
        return flag("ugyldige felt")
    if not row or not (raw.get("evidence") or "").strip():
        return flag("usikkert")
    bounds = row["period"]
    bounds["from"] = max(bounds["from"],period["from"])
    bounds["to"] = min(bounds["to"],period["to"])
    if not bounds["from"] <= today <= bounds["to"]:
        return flag("utenfor periode")
    amount = row["priceOre"]
    evidence = raw["evidence"].casefold()
    amounts = {price(n) for n in re.findall(r"(?<!\d)\d+(?:[.,]\d{1,2})?(?!\d)",evidence)}
    if amount and (amount > 10000000 or amount not in amounts):
        return flag("pris mangler i avskrift")
    if raw.get("before_price") and not row["beforeOre"]:
        interval = re.fullmatch(r"\s*(\d+[,.]\d\d)\s*[-–]\s*(\d+[,.]\d\d)\s*",raw["before_price"])
        if not interval or not amount:
            return flag("uklar førpris")
        lo,hi = map(price,interval.groups())
        if not amount < lo < hi or not {lo,hi} <= amounts:
            return flag("uklart førprisintervall")
        row.pop("beforePriceText",None)
        row["beforeRangeOre"] = [lo,hi]
        if row["section"]=="PRISHISTORIKK":
            row["section"]="FAKTISKE TILBUD"
    if row.get("beforeOre") is not None and row["beforeOre"] not in amounts:
        return flag("førpris mangler i avskrift")
    if row.get("bundleLabel") and (not norm(row["bundleLabel"]) or norm(row["bundleLabel"]) not in norm(evidence)):
        return flag("uklart flerkjøp")
    pct = row.get("memberBonusPct") or row.get("campaignDiscountPct")
    if pct and pct not in [float(n.replace(",",".")) for n in re.findall(r"(\d+(?:[.,]\d+)?)\s*%",evidence)]:
        return flag("prosent mangler i avskrift")
    if (raw.get("price") and not amount or amount and (amount < 1 or row["basis"]=="unknown" and not row.get("bundleLabel"))
            or not amount and not any(row.get(k) for k in ("campaignDiscountPct","bundleLabel","memberBonusPct"))
            or row["beforeOre"] and (not amount or row["beforeOre"] <= amount)
            or row.get("memberBonusPct") and row.get("campaignDiscountPct")):
        return flag("uklar pris eller fordel")
    row.update(catalogId=key, extraction="aviski-v1")
    row["id"] = fingerprint(["aviski-v1",row["id"],row["package"],row["conditions"],bounds])
    for old in rows:
        decision = match(row, old)
        if decision == "duplikat":
            return
        if decision:
            return flag("mulig overlapp eller avvik fra eksisterende tilbud")
    rows.append(row)


def enhance(feed, now, review):
    today = now.astimezone(OSLO).date().isoformat()
    rows = list(feed["offers"])
    visited = set()
    successful = 0
    for store in SOURCES:
        try:
            for key,period,pages in catalogs(store,feed,now):
                for page,source in enumerate(pages,1):
                    if (store,key,page) in visited:
                        continue
                    visited.add((store,key,page))
                    url = source.get("zoom") or source.get("view") or ""
                    try:
                        if not url.startswith(meny.IMAGE_BASE):
                            raise ValueError("Ukjent bildekilde")
                        data = vision.image({"zoom":url})
                        result = reader.analyze_page(data,INSTRUCTION,store,page,period)
                        successful += 1
                        review.extend(dict(store=store,catalog=key,page=page,source=url,
                                           reason="uklart",item=s) for s in result["unclear"])
                        for raw in result["offers"]:
                            accept(raw,store,key,page,url,period,today,rows,review)
                    except (requests.RequestException,ValueError,RuntimeError,OSError) as exc:
                        if getattr(getattr(exc,"response",None),"status_code",None) in (401,403,429):
                            raise RuntimeError("API avviste tilgang eller begrenset trafikken") from None
                        review.append(dict(store=store,catalog=key,page=page,reason=type(exc).__name__))
                        print(f"::warning::{store} side {page} må kontrolleres")
        except (OSError,KeyError,ValueError,TypeError) as exc:
            review.append(dict(store=store,reason=type(exc).__name__))
        if not any(v[0]==store for v in visited):
            print(f"::warning::Ingen aktiv avis for {store} i tilbudsfilen")
    if not successful:
        raise RuntimeError("Ingen avissider kunne kontrolleres")
    return dict(feed,offers=rows)


def main():
    now = datetime.now(OSLO)
    feed = json.loads(ROOT.read_text())
    if not scheduled(now) or feed["edition"].get("isPreview") or os.getenv("APPROVED_RUN")!="yes":
        print("Ingen betalt bildeanalyse utenom planlagt mandag eller torsdag.")
        return
    if vision.MODEL != "gpt-6.2-sol":
        raise ValueError("Kontroller modell og pris")
    check = requests.get("https://api.openai.com/v1/models/"+vision.MODEL,
                         headers={"Authorization":"Bearer "+os.environ["OPENAI_API_KEY"]},timeout=20)
    check.raise_for_status()
    if check.json().get("id") != vision.MODEL:
        raise ValueError("Modelltilgang mangler")
    vision.CACHE = Path(".aviski-cache")
    reader.ATTEMPTS = 1
    review = []
    try:
        result = enhance(feed,now,review)
    finally:
        Path("aviski-kontroll.json").write_text(json.dumps(review,ensure_ascii=False,indent=2))
    usage = vision.report["usage"]
    cost = (usage.get("input_tokens",0)*2 + usage.get("output_tokens",0)*10)/1000000
    summary = (f"KIWI og MENY · {vision.report['calls']} kall · {vision.report['hits']} gjenbrukte sider · "
               f"{len(result['offers'])-len(feed['offers'])} tillegg · {len(review)} til kontroll · anslag {cost:.3f} USD")
    print(summary,usage)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"],"a") as f:
            print(summary,file=f)
    if result != feed:
        tmp = ROOT.with_suffix(".tmp")
        tmp.write_text(json.dumps(result,ensure_ascii=False,allow_nan=False,indent=2)+"\n")
        tmp.replace(ROOT)


if __name__=="__main__":
    main()
