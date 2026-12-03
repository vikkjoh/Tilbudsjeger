"""Kompakt mobilvisning av JSON-grunnlaget fra e-postforhåndsvisningen."""

import argparse
import html
import json
import re
from datetime import date
from pathlib import Path

from tilbudsjeger_email_template_v1 import (
    ANCHORS, MAIN_SECTIONS, _groups, _history, _validate_preview, money, percent, text,
)


CSS = """
*{box-sizing:border-box}body{margin:0;color:#172820;background:#fff;font:15px/1.35 Arial,sans-serif}
main{max-width:670px;margin:auto;padding:16px}header{border-top:5px solid #216044;padding-top:12px}
h1{font-size:26px;margin:0 0 4px}header p{font-size:13px;margin:6px 0;color:#374e42}
nav{display:flex;flex-wrap:wrap;gap:4px 14px;margin:12px 0 8px}a{color:#215e43}
h2{font-size:20px;margin:22px 0 4px;border-bottom:2px solid #216044;padding-bottom:4px}
h3,h4{font-size:15px;margin:13px 0 0;background:#edf4ef;padding:4px 5px}
.offer{margin:0;padding:6px 0;border-bottom:1px solid #e2e9e4;overflow-wrap:anywhere;break-inside:avoid}
.meta{font-size:.86em;color:#46574b}.price{font-weight:bold}.terms{font-size:.88em;color:#374e42}
.note{font-size:13px;color:#374e42;margin:5px 0 8px}footer{font-size:13px;margin:16px 0 0}
@media print{main{max-width:none;padding:0}body{font-size:14px;line-height:1.25}h2,h3,h4{break-after:avoid}.offer{padding:4px 0}}
"""

BASIS = {"package": " / pakke", "piece": " / stk", "kg": " / kg", "l": " / l",
         "unknown": " · prisgrunnlag ukjent"}
CAMPAIGN_SECTIONS = {"KAMPANJER", "MEDLEMSFORDELER"}
BUY_COUNT = re.compile(r"\b([2-9])\s+for\b", re.I)
BUY_PAY = re.compile(r"\b([2-9])\s+for\s+([1-8])\b(?![,.]\d)", re.I)
RESTRICTION = re.compile(
    r"pant|medlem|\bapp\b|bonus|\bmed\s+r\b|\bkun\b|gjelder|utvalg|begrens|maks|plukk|miks|avrent|billigste|inntil",
    re.I,
)
EXTRA_PRICE_TERMS = (
    "Førprisen er laveste pris siste 30 dager ved kampanjestart. Førprisen kan variere mellom "
    "butikker. Vi tar forbehold om prisendringer mellom trykk og kampanjestart"
)
FULL_DETAILS = (
    "https://raw.githubusercontent.com/vikkjoh/Tilbudsjeger/"
    "d159a8618f64e3071bf495b7d0cc7fb115362b9d/forhandsvisninger/epost_20261203.pdf"
)


def _headline(row):
    price = row.get("price_ore")
    currency = row.get("currency", "NOK")
    if row["section"] in CAMPAIGN_SECTIONS:
        if buy := row.get("multibuy"):
            return f"{buy['quantity']} for {money(buy['total_ore'], currency)} · spar {money(buy['saving_ore'], currency)} ved flerkjøp"
        claim = text(row.get("discount_text"))
        conditions = text(row.get("conditions"))
        count = BUY_COUNT.search(claim or conditions)
        if price is None:
            buy_pay = BUY_PAY.search(claim + " " + conditions)
            if buy_pay and int(buy_pay[2]) < int(buy_pay[1]):
                return f"{buy_pay[1]} for {buy_pay[2]}"
            if re.fullmatch(r"[-−]?\s*\d+(?:[,.]\d+)?\s*%", claim) and re.search(r"\binntil\b", conditions, re.I):
                return "Kampanje"
            return claim or "Pris ikke oppgitt"
        if count:
            return claim if claim else f"{count[1]} for {money(price, currency)}"
        amount = money(price, currency)
        basis = BASIS.get(row.get("basis"))
        if basis and row.get("basis") != "unknown":
            amount += basis
        return f"{amount} · {claim}" if claim else amount

    amount = money(price, currency)
    if price is not None:
        amount += BASIS.get(row.get("basis"), BASIS["unknown"])
    if row.get("before_discount_pct") is not None:
        return f"{amount} · før {money(row['before_ore'], currency)} · −{percent(row['before_discount_pct'])}"
    return amount


def _identity(row):
    name, store = row["name"].casefold(), row["store"].casefold()
    return " · ".join([row["store"], *dict.fromkeys(
        value for field in ("brand", "variant", "package")
        if (value := text(row.get(field))) and value.casefold() not in name and value.casefold() != store
    )])


def _terms(row):
    conditions = text(row.get("conditions"))
    evidence = text(row.get("evidence"))
    lines = []
    if row.get("membership") and not re.search(r"medlem|\bmed\s+r\b", conditions, re.I):
        lines.append("Medlemsvilkår")
    if conditions:
        lines.append(conditions)
    if evidence and RESTRICTION.search(evidence) and " ".join(evidence.split()).casefold() not in conditions.casefold():
        # Only repeat evidence if it adds a restriction not already stated.
        stated = set(match.group().casefold() for match in RESTRICTION.finditer(conditions + " " + row["name"]))
        added = set(match.group().casefold() for match in RESTRICTION.finditer(evidence)) - stated
        if added:
            lines.append(evidence)
    return " · ".join(lines)


def _metadata(row):
    values = []
    reasons = set(row.get("review_reasons", ()))
    if period := row.get("period"):
        start = date.fromisoformat(period["from"])
        end = date.fromisoformat(period["to"])
        start_format = "%d.%m." if start.year == end.year else "%d.%m.%y"
        values.append(start.strftime(start_format) + "–" + end.strftime("%d.%m.%y"))
    if row.get("source") == "api_unverified":
        values.append("API, til kontroll")
    elif reasons - {"possible_duplicate", "unit_price_requires_review"}:
        values.append("Til kontroll")
    if "possible_duplicate" in reasons:
        values.append("Mulig dublett")
    if "unit_price_requires_review" in reasons:
        values.append("Oppgitt enhetspris må sjekkes")
    return " · ".join(values)


def _offer(row):
    esc = html.escape
    name = esc(row["name"])
    identity = esc(_identity(row))
    price = esc(_headline(row))
    metadata = esc(_metadata(row))
    history = esc(_history(row)) if row.get("history") else ""
    terms = _terms(row)
    shared_extra_terms = row["store"] == "Extra" and EXTRA_PRICE_TERMS in text(row.get("conditions"))
    if shared_extra_terms:
        terms = terms.replace(EXTRA_PRICE_TERMS, "").strip(" .;·")
    parts = [f'<p class="offer"><b>{name}</b> <span class="meta">{identity}</span>',
             f'<br><span class="price">{price}</span>']
    if metadata:
        parts.append(f' <span class="meta">· {metadata}</span>')
    if shared_extra_terms:
        parts.append(' <span class="meta">· <a href="#extra-vilkar">Extravilkår</a></span>')
    if history:
        parts.append(f'<br><span class="terms">{history}</span>')
    if terms:
        parts.append(f'<br><span class="terms">{esc(terms)}</span>')
    return "".join(parts) + "</p>"


def render_compact(preview):
    _validate_preview(preview)
    total = preview["stats"]["total"]
    nav = "".join(f'<a href="#{ANCHORS[section]}">{section.title()}</a>' for section in MAIN_SECTIONS)
    details_link = f'<a href="{FULL_DETAILS}">Se fullversjonen</a>'
    parts = [
        '<!doctype html><html lang="nb"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        '<title>Tilbudsjeger – kort visning</title><style>', CSS, '</style></head><body><main><header>',
        '<h1>Tilbudsjeger</h1>',
        f'<p>Extra og REMA 1000 · {total} oppføringer fra lagrede kundeaviser</p>',
        '<p>Testvisning. Extra ØST sin dekning av Manglerud er uavklart. Gyldighet er uavklart der dato mangler.</p>',
        f'<nav>{nav}</nav><p>{details_link} for kilder, enhetspriser og kontrollpunkter.</p></header>',
    ]
    for section in MAIN_SECTIONS:
        parts.append(f'<section id="{ANCHORS[section]}"><h2>{section}</h2>')
        if section == "PRISHISTORIKK":
            has_history = preview["stats"].get("historical_comparisons", 0) > 0
            note = ("Historikk vises der tidligere kundeavistilbud kan sammenlignes." if has_history
                    else "Sammenlignbar historikk mangler i dette grunnlaget.")
            parts.append(f'<p class="note">{note}</p>')
        for category, rows in _groups(preview, section):
            parts.append(f'<h3>{html.escape(category)}</h3>')
            parts.extend(_offer(row) for row in rows)
        if section == "KAMPANJER":
            membership_groups = list(_groups(preview, "MEDLEMSFORDELER"))
            if membership_groups:
                parts.append('<h3>Faste medlemsfordeler</h3>')
                for category, rows in membership_groups:
                    parts.append(f'<h4>{html.escape(category)}</h4>')
                    parts.extend(_offer(row) for row in rows)
        parts.append('</section>')
    parts.append('<footer>')
    if any(row["store"] == "Extra" and EXTRA_PRICE_TERMS in text(row.get("conditions"))
           for row in preview["rows"]):
        parts.append(f'<p id="extra-vilkar"><b>Extravilkår</b><br>{EXTRA_PRICE_TERMS}.</p>')
    parts.append(f'{details_link}</footer></main></body></html>')
    return "".join(parts)


def main():
    parser = argparse.ArgumentParser(description="Lag en kort visning av alle tilbudene i epost.json.")
    parser.add_argument("preview_json", type=Path)
    parser.add_argument("output_html", type=Path)
    args = parser.parse_args()
    preview = json.loads(args.preview_json.read_text(encoding="utf-8"))
    document = render_compact(preview)
    with args.output_html.open("x", encoding="utf-8") as output:
        output.write(document)


if __name__ == "__main__":
    main()
