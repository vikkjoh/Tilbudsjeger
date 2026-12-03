"""Rent, frakoblet datagrunnlag for komplett e-postforhåndsvisning.

Alle klargjorte rader beholdes. Modulen sender ingen e-post, skriver ikke til
databasen og matcher ingen nye produktidentiteter. Tekst er råtekst som en
HTML-renderer må escape. Kildelenker må valideres av rendereren.
"""

import copy
import hashlib
import json
import re
from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP

import tilbudsjeger_database_import_v2 as importer
from test_categories_20261202 import ORDER

CATEGORY_ORDER = tuple(ORDER)
SECTION_ORDER = ("FAKTISKE TILBUD", "PRISHISTORIKK", "KAMPANJER", "MEDLEMSFORDELER")
_BASIS = {"package": "package", "stk": "piece", "piece": "piece", "kg": "kg",
          "l": "l", "litre": "l", "liter": "l"}


def _string(value):
    return value if isinstance(value, str) else None


def _positive_ore(value):
    return value if type(value) is int and value > 0 else None


def _percent(numerator, denominator):
    value = Decimal(numerator) * 100 / Decimal(denominator)
    return format(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f")


def _row_signature(row):
    return importer.canonical_json(row)


def _raw_sources(db):
    index = defaultdict(list)
    for source_id, source, external, payload in db.execute(
            "SELECT id, source, external_key, payload FROM source_records"):
        if source not in ("vision", "tjek_api"):
            continue
        try:
            key = json.loads(external)
            raw = importer.canonical_json(json.loads(payload))
        except (TypeError, ValueError):
            continue
        if (not isinstance(key, dict) or not isinstance(key.get("scope"), str)
                or key.get("payload_sha256") != hashlib.sha256(raw.encode("utf-8")).hexdigest()):
            continue
        index[(source, key.get("catalog"), key["scope"], raw)].append((source_id, key))
    return index


def _database_state(db):
    observations = {}
    source_to_observations = defaultdict(set)
    for row in db.execute("""
        SELECT o.id, o.product_id, o.source_id, o.price_ore, o.currency, o.basis,
               o.member_required, o.valid_from, o.valid_to, o.conditions,
               p.category, s.name, s.region
        FROM observations o JOIN products p ON p.id = o.product_id
        JOIN stores s ON s.id = o.store_id
    """):
        (identity, product, source, price, currency, basis, member, start, end,
         conditions, category, store, scope) = row
        observations[identity] = {
            "product_id": product, "price_ore": price, "currency": currency,
            "basis": basis, "member": member, "start": start, "end": end,
            "conditions": conditions, "category": category, "store": store,
            "scope": scope, "sources": {source},
        }
        source_to_observations[source].add(identity)
    for observation, source in db.execute("SELECT observation_id, source_id FROM observation_sources"):
        if observation in observations:
            observations[observation]["sources"].add(source)
            source_to_observations[source].add(observation)
    reviews = defaultdict(list)
    for source, product, reason in db.execute("""
            SELECT source_id, candidate_product_id, reason FROM identity_review
            WHERE status != 'resolved'"""):
        reviews[source].append((product, reason))
    return observations, source_to_observations, reviews


def _source_ids(row, catalog, scope, index):
    source_ids = set()
    if row["source"] == "vision":
        key = ("vision", catalog, scope, importer.canonical_json(row["details"]))
        prefix = f"page:{row['page']}:item:"
        source_ids.update(identity for identity, metadata in index.get(key, ())
                          if isinstance(metadata.get("record_key"), str)
                          and metadata["record_key"].startswith(prefix))
    api = row.get("matched_api")
    if api:
        key = ("tjek_api", catalog, scope, importer.canonical_json(api))
        source_ids.update(identity for identity, _ in index.get(key, ()))
    return source_ids


def _currency(row):
    api = row.get("matched_api") or {}
    if row["source"] == "api_unverified":
        return _string((api.get("pricing") or {}).get("currency"))
    explicit = row["details"].get("currency")
    if explicit is not None:
        return _string(explicit)
    # Norsk kundeavisgrunnlag. Et eksplisitt API-valutafelt får forrang.
    return _string((api.get("pricing") or {}).get("currency")) if api else "NOK"


def _before_discount(row, basis, price, before, currency):
    if (row["section"] == "FAKTISKE TILBUD" and row["source"] == "vision"
            and basis != "unknown" and not row["details"].get("uncertain")
            and currency == "NOK" and price is not None and before is not None
            and before > price):
        return _percent(before - price, before)
    return None


def _multibuy(row, price, currency):
    values = row.get("multibuy")
    if (row["section"] != "KAMPANJER" or row["source"] != "vision"
            or row["details"].get("uncertain") or currency != "NOK"
            or not isinstance(values, dict)):
        return None
    quantity, total, single = (values.get(key) for key in ("quantity", "total_ore", "single_ore"))
    if (type(quantity) is not int or quantity < 2 or quantity > 9
            or _positive_ore(total) is None or _positive_ore(single) is None
            or total != price or not 0 < total < quantity * single):
        return None
    saving = quantity * single - total
    return {"quantity": quantity, "total_ore": total, "single_ore": single,
            "saving_ore": saving, "discount_pct": _percent(saving, quantity * single)}


def _campaign_discount(row, currency):
    if (row["section"] != "KAMPANJER" or row["source"] != "vision"
            or row["details"].get("uncertain") or currency != "NOK"
            or row.get("discount_pct") is None):
        return None
    text = row["details"].get("discount")
    if not isinstance(text, str):
        return None
    match = re.fullmatch(r"\s*(?:[-−]\s*)?(\d{1,3}(?:[,.]\d+)?)\s*%\s*(?:rabatt)?\s*", text, re.I)
    if not match:
        return None
    value = Decimal(match[1].replace(",", "."))
    if not 0 < value <= 100:
        return None
    return format(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f")


def _unit_price_mismatch(row, price, basis):
    raw = row["details"].get("unit_price")
    package = importer.normalize_package(row["details"].get("package"))
    if not isinstance(raw, str) or price is None or basis != "package" or package is None:
        return False
    match = re.fullmatch(r"\s*(\d+(?:[,.]\d{1,2})?)\s*(?:kr\.?\s*)?(?:pr\.?|/)\s*(kg|l|liter)\s*", raw, re.I)
    if not match:
        return False
    unit = match[2].casefold()
    if (unit == "kg") != (package[1] == "g"):
        return False
    quoted_ore = Decimal(match[1].replace(",", ".")) * 100
    calculated_ore = Decimal(price) * 1000 / Decimal(package[0])
    return abs(quoted_ore - calculated_ore) > 1


def _period(row):
    period = (importer._campaign_period(row) if row["section"] in ("KAMPANJER", "MEDLEMSFORDELER")
              else importer._period(row.get("matched_api")))
    return {"from": period[0], "to": period[1]} if period else None


def _history(db, row, source_ids, observations, source_map, reviews, reasons,
             scope, price, basis, currency, period):
    mapped = set().union(*(source_map.get(identity, set()) for identity in source_ids)) if source_ids else set()
    observation = observations[next(iter(mapped))] if len(mapped) == 1 else None
    product = observation["product_id"] if observation else None
    all_sources = source_ids | (observation["sources"] if observation else set())
    for source in all_sources:
        reasons.update(reason for candidate, reason in reviews.get(source, ())
                       if candidate is None or product is None or candidate == product)
    if len(mapped) > 1:
        reasons.add("ambiguous_database_observation")
    if (row["section"] in ("KAMPANJER", "MEDLEMSFORDELER") or row["source"] != "vision"
            or price is None or basis != "package" or currency != "NOK"):
        return "ineligible", None, observation
    if observation is None:
        reasons.add("unmapped_database_observation")
        return "review", None, None
    expected_conditions = importer.canonical_json({"conditions": row["details"].get("conditions")})
    if (observation["store"] != row["store"] or observation["scope"] != scope
            or type(observation["price_ore"]) is not int or observation["price_ore"] != price
            or observation["currency"] != currency or observation["basis"] != basis
            or observation["member"] != int(row["member_only"])
            or observation["conditions"] != expected_conditions or period is None
            or (observation["start"], observation["end"]) != (period["from"], period["to"])):
        reasons.add("observation_metadata_mismatch")
    if reasons or row["review_required"] or row["details"].get("uncertain"):
        return "review", None, observation
    history = importer.historical_prices(db, next(iter(mapped)))
    if not history:
        return "missing", None, observation
    previous = history[-1]
    if _positive_ore(previous) is None:
        reasons.add("invalid_historical_price")
        return "review", None, observation
    return "available", {"previous_price_ore": previous,
                          "change_pct": _percent(previous - price, previous)}, observation


def _sort_key(row):
    metric = row["before_discount_pct"] if row["section"] == "FAKTISKE TILBUD" else None
    if row["section"] == "PRISHISTORIKK" and row["history"]:
        metric = row["history"]["change_pct"]
    elif row["section"] == "KAMPANJER":
        metric = row["campaign_discount_pct"]
        if metric is None and row["multibuy"]:
            metric = row["multibuy"]["discount_pct"]
    return (SECTION_ORDER.index(row["section"]), CATEGORY_ORDER.index(row["category"]),
            metric is None, -Decimal(metric) if metric is not None else Decimal(0),
            importer._text(row["name"]), importer._text(row["store"]), row["page"] or "", row["id"])


def build_preview(fixture, db, scopes):
    """Bygg hele visningsgrunnlaget med SELECT-kall mot allerede importert DB."""
    importer._validate_schema(db)
    catalogs = fixture["catalogs"]
    by_chain = {catalog["store"]: catalog for catalog in catalogs}
    if len(by_chain) != len(catalogs) or len({catalog["catalog"] for catalog in catalogs}) != len(catalogs):
        raise ValueError("Forhåndsvisningen krever én katalog per kjede.")
    if any(not isinstance(scopes.get(catalog["catalog"]), str) or not scopes[catalog["catalog"]].strip()
           for catalog in catalogs):
        raise ValueError("Eksplisitt geografisk omfang mangler.")
    prepared = importer._prepare(fixture)
    duplicate_signatures = {_row_signature(row) for group in prepared["possible_duplicates"] for row in group}
    sources = _raw_sources(db)
    observations, source_map, reviews = _database_state(db)
    rows = []
    for raw in prepared["rows"]:
        details = raw["details"]
        catalog = by_chain[raw["store"]]
        scope = scopes[catalog["catalog"]]
        reasons = set()
        if _row_signature(raw) in duplicate_signatures:
            reasons.add("possible_duplicate")
        if raw["review_required"] or details.get("uncertain"):
            reasons.add("source_requires_review")
        basis = _BASIS.get(raw["price_basis"], "unknown")
        currency = _currency(raw)
        price, before = _positive_ore(raw["price_ore"]), _positive_ore(raw["before_price_ore"])
        if raw["price_ore"] is not None and price is None:
            reasons.add("invalid_price")
        if raw["before_price_ore"] is not None and before is None:
            reasons.add("invalid_before_price")
        if currency != "NOK":
            reasons.add("missing_or_unsupported_currency")
        if _unit_price_mismatch(raw, price, basis):
            reasons.add("unit_price_requires_review")
        period = _period(raw)
        source_ids = _source_ids(raw, catalog["catalog"], scope, sources)
        status, history, observation = _history(
            db, raw, source_ids, observations, source_map, reviews, reasons,
            scope, price, basis, currency, period)
        category = raw["category"] if raw["category"] in CATEGORY_ORDER else "Øvrige varer"
        if observation and observation["category"] in CATEGORY_ORDER:
            category = observation["category"]
        discount = _before_discount(raw, basis, price, before, currency)
        section = raw["section"]
        if section == "FAKTISKE TILBUD" and discount is None:
            section = "PRISHISTORIKK"
            reasons.add("unverified_before_price_discount")
        urls = {record.get("catalog_url") for record in catalog["api_offers"] if record.get("catalog_url")}
        api_url = (raw.get("matched_api") or {}).get("catalog_url")
        source_url = api_url if isinstance(api_url, str) and api_url else (next(iter(urls)) if len(urls) == 1 else None)
        membership_text = " ".join(str(details.get(key) or "") for key in ("name", "conditions", "evidence"))
        identity = importer.canonical_json([
            catalog["catalog"], scope, raw["store"], raw["source"], raw["page"], details, raw.get("matched_api")])
        rows.append({
            "id": hashlib.sha256(identity.encode("utf-8")).hexdigest(),
            "section": section, "category": category, "name": raw["name"], "store": raw["store"],
            "page": None if raw["page"] is None else str(raw["page"]),
            "brand": _string(details.get("brand")), "variant": _string(details.get("variant")),
            "package": _string(details.get("package")), "basis": basis, "currency": currency,
            "price_ore": price, "before_ore": before, "before_discount_pct": discount,
            "campaign_discount_pct": _campaign_discount(raw, currency),
            "multibuy": _multibuy(raw, price, currency),
            "membership": bool(raw["member_only"] or section == "MEDLEMSFORDELER"
                               or re.search(r"\bmedlem\w*\b", membership_text, re.I)),
            "conditions": copy.deepcopy(details.get("conditions")),
            "discount_text": _string(details.get("discount")),
            "unit_price": _string(details.get("unit_price")),
            "history_status": status, "history": history, "period": period,
            "review_reasons": sorted(reasons), "source": raw["source"],
            "source_url": source_url, "evidence": _string(details.get("evidence")),
        })
    rows.sort(key=_sort_key)
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("To ulike visningsrader fikk samme kildeidentitet.")
    counts = Counter(row["section"] for row in rows)
    comparisons = sum(row["history_status"] == "available" for row in rows)
    notices = [
        "Dette er et testgrunnlag fra lagrede kundeaviser. Kilder, vilkår og tvetydige treff må kontrolleres manuelt før utsending.",
        "Extra ØST er en kandidat. Dekningen av Manglerud er fortsatt ikke bekreftet.",
        "Historikk gjelder tidligere, avsluttede kundeavistilbud og beskriver ikke butikkens ordinære prisnivå.",
        ("Ingen sammenlignbar tidligere kundeavispris er dokumentert for radene i dette datasettet."
         if comparisons == 0 else f"{comparisons} rader har en sammenlignbar tidligere kundeavispris. Øvrige rader merkes med manglende eller uavklart historikk."),
        f"Mulige dubletter er beholdt. {len(prepared['possible_duplicates'])} grupper krever kontroll.",
    ]
    return {"format_version": 1, "title": "Tilbudsjeger – komplett e-postforhåndsvisning", "rows": rows,
            "stats": {"total": len(rows), "section_counts": {section: counts[section] for section in SECTION_ORDER},
                      "possible_duplicate_groups": len(prepared["possible_duplicates"]),
                      "historical_comparisons": comparisons}, "notices": notices}
