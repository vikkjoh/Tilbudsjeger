"""Mobiltilpasset e-postforhåndsvisning fra lagrede kandidater. Ingen utsending."""

import argparse
import html
import json
import os
import re
import tempfile
from contextlib import closing
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

from tilbudsjeger_database_import_v2 import import_fixture
from tilbudsjeger_database_v1 import connect
from tilbudsjeger_email_preview_v1 import CATEGORY_ORDER, build_preview

MAIN_SECTIONS = ("FAKTISKE TILBUD", "PRISHISTORIKK", "KAMPANJER")
ANCHORS = {"FAKTISKE TILBUD": "faktiske", "PRISHISTORIKK": "historikk",
           "KAMPANJER": "kampanjer", "MEDLEMSFORDELER": "medlemsfordeler"}
CSS = """
*{box-sizing:border-box}body{margin:0;background:#f2f4f1;color:#18231d;font:16px/1.45 Arial,sans-serif}
main{max-width:740px;margin:auto;padding:22px;background:#fff}header{border-top:6px solid #215e43;padding-top:16px}
h1{font-size:30px;line-height:1.15;margin:5px 0 8px}h2{font-size:21px;border-bottom:2px solid #215e43;padding-bottom:7px;margin-top:36px}
h3{font-size:18px;margin:24px 0 6px}h4{font-size:16px;margin:18px 0 4px}.lead{color:#506055;margin:0 0 14px}
.notice{background:#fff8e8;border-left:4px solid #b87918;padding:12px 14px;margin:14px 0;font-size:14px}
.notice p{margin:4px 0}.summary{font-size:14px;color:#506055}.nav{line-height:2}a{color:#215e43;text-decoration:underline}
.o{margin:0;padding:12px 0;border-bottom:1px solid #e0e6df;overflow-wrap:anywhere;break-inside:avoid}
.o b{font-size:16px}.o small{font-size:13px;color:#536157}.o strong{font-size:17px}.price{font-size:17px;font-weight:bold}
.pct{color:#215e43;font-weight:bold}.terms{display:block;font-size:13px;margin-top:3px}
.flags{display:block;color:#7b571e;font-size:12px;margin-top:3px}.rawunit{display:block;font-size:12px;color:#536157}
.hist{display:block;font-size:13px;color:#405b49}.fixed{border-top:1px solid #d5ded4;margin-top:24px;padding-top:5px}
footer{font-size:12px;color:#536157;margin-top:28px;border-top:2px solid #d5ded4;padding-top:12px;overflow-wrap:anywhere}
@media(max-width:480px){main{padding:16px}h1{font-size:27px}.nav a{display:inline-block;margin-right:10px}}
@media print{body{background:#fff}main{max-width:none;padding:0}h1{font-size:24px}h2{break-after:avoid}h3,h4{break-after:avoid}.nav{font-size:12px}.o{padding:9px 0}.notice{break-inside:avoid}a{color:#215e43}}
"""


def text(value):
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "; ".join(filter(None, (text(item) for item in value)))
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def money(value, currency="NOK"):
    if type(value) is not int or value < 0:
        return "Pris mangler"
    amount = format(Decimal(value) / 100, ".2f").replace(".", ",")
    return amount + (" kr" if currency == "NOK" else " " + (text(currency) or "(valuta ukjent)"))


def percent(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite():
            return None
        return format(amount, ".2f").replace(".", ",") + " %"
    except (InvalidOperation, ValueError, TypeError):
        return None


def safe_url(value):
    if not isinstance(value, str) or any(ord(character) < 33 for character in value):
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            return None
        return value
    except ValueError:
        return None


def _period_label(period):
    if not period:
        return "Periode ikke bekreftet"
    return text(period.get("from")) + "–" + text(period.get("to"))


def _amount_lines(row):
    currency = row.get("currency", "NOK")
    lines = []
    multibuy = row.get("multibuy")
    if row["section"] in ("KAMPANJER", "MEDLEMSFORDELER"):
        if multibuy:
            lines.append(f"{multibuy['quantity']} for {money(multibuy['total_ore'], currency)}")
        elif row.get("discount_text"):
            lines.append(text(row["discount_text"]))
        elif row.get("campaign_discount_pct") is not None:
            lines.append(percent(row["campaign_discount_pct"]) or "Kampanje")
        elif row.get("price_ore") is not None:
            lines.append(money(row["price_ore"], currency))
        else:
            lines.append("Kampanje uten oppgitt pris")
    else:
        lines.append(money(row.get("price_ore"), currency))
        if row.get("before_ore") is not None:
            lines.append("oppgitt førpris " + money(row["before_ore"], currency))
        if row.get("before_discount_pct") is not None:
            lines.append((percent(row["before_discount_pct"]) or "") + " fra oppgitt førpris")
    if multibuy:
        lines.append("Flerkjøpsbesparelse " + money(multibuy["saving_ore"], currency)
                     + " (" + (percent(multibuy["discount_pct"]) or "ukjent prosent")
                     + ") mot " + str(multibuy["quantity"]) + " × oppgitt stykkpris "
                     + money(multibuy["single_ore"], currency))
    return [line for line in lines if line]


def _context(row):
    basis = {"package": "per pakke", "piece": "per stykk", "kg": "per kg",
             "l": "per liter", "unknown": "prisgrunnlag ukjent"}.get(row.get("basis"), "prisgrunnlag ukjent")
    parts = [text(row["store"])]
    if row["section"] not in ("KAMPANJER", "MEDLEMSFORDELER"):
        parts.append(basis)
    if row.get("page") is not None:
        parts.append("side " + text(row["page"]))
    parts.append("API – må kontrolleres" if row.get("source") == "api_unverified" else "kundeavisuttak")
    parts.append(_period_label(row.get("period")))
    return " · ".join(parts)


def _terms(row):
    parts = []
    if row.get("membership"):
        parts.append("Medlemsvilkår gjelder")
    conditions = text(row.get("conditions"))
    if conditions:
        parts.append(conditions)
    evidence = text(row.get("evidence"))
    if evidence and (row["section"] in ("KAMPANJER", "MEDLEMSFORDELER")
                     or re.search(r"pant|medlem|\bapp\b|bonus|\bMED\s*R\b|gjelder|utvalgte|begrens", evidence, re.I)):
        if evidence not in parts and evidence != conditions:
            parts.append("Fra kilden: " + evidence)
    return " · ".join(parts)


def _history(row):
    history = row.get("history")
    if row.get("history_status") == "available" and history:
        change = Decimal(history["change_pct"])
        if change == 0:
            comparison = "uendret pris"
        else:
            comparison = (percent(abs(change)) or "") + (" lavere" if change > 0 else " høyere")
        return "Tidligere kundeavistilbud " + money(history["previous_price_ore"], row.get("currency", "NOK")) + ": " + comparison
    if row["section"] == "PRISHISTORIKK":
        return "Historikk krever kontroll" if row.get("history_status") == "review" else "Sammenlignbar historikk mangler"
    return ""


def _flags(row):
    flags = []
    reasons = row.get("review_reasons", [])
    if "possible_duplicate" in reasons:
        flags.append("Mulig dublett")
    if "unit_price_requires_review" in reasons:
        flags.append("Oppgitt enhetspris må kontrolleres")
    if row.get("review_reasons") or row.get("source") == "api_unverified":
        flags.append("Til kontroll")
    return " · ".join(flags)


def _groups(preview, section):
    for category in CATEGORY_ORDER:
        rows = [row for row in preview["rows"] if row["section"] == section and row["category"] == category]
        if rows:
            yield category, rows


def _offer_html(row):
    escape = html.escape
    identity = " · ".join(filter(None, (text(row.get("brand")), text(row.get("variant")), text(row.get("package")))))
    amounts = " · ".join(_amount_lines(row))
    result = ['<p class="o">', "<b>" + escape(text(row["name"])) + "</b>"]
    if identity:
        result.append(" <small>" + escape(identity) + "</small>")
    result.append('<br><strong>' + escape(amounts) + "</strong><br><small>" + escape(_context(row)))
    for content in (_terms(row), _history(row),
                    "Oppgitt enhetspris: " + text(row["unit_price"]) if row.get("unit_price") else "",
                    _flags(row)):
        if content:
            result.append("<br>" + escape(content))
    result.append("</small></p>")
    return "".join(result)


def _validate_preview(preview):
    rows = preview["rows"]
    if (not isinstance(rows, list) or type(preview["stats"].get("total")) is not int
            or preview["stats"]["total"] != len(rows)):
        raise ValueError("Antall visningsrader stemmer ikke.")
    if any(row.get("section") not in ANCHORS or row.get("category") not in CATEGORY_ORDER for row in rows):
        raise ValueError("En rad har ukjent seksjon eller kategori.")
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Visningsrader har like identiteter.")


def render_html(preview):
    """Generer én komplett HTML-del med tre hovedseksjoner og alle rader."""
    _validate_preview(preview)
    escape = html.escape
    stats = preview["stats"]
    title = preview.get("title", "Tilbudsjeger – forhåndsvisning")
    out = ['<!doctype html><html lang="nb"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">',
           "<title>" + escape(title) + "</title><style>" + CSS + "</style></head><body><main><header>",
           "<h1>Tilbudsjeger</h1><p class=\"lead\">Forhåndsvisning fra lagrede kundeavisdata</p>",
           '<p class="summary">' + str(stats["total"]) + " oppføringer · Extra og REMA 1000 · "
           + str(stats.get("possible_duplicate_groups", 0)) + " grupper med mulige dubletter</p>"]
    if preview.get("notices"):
        out.append('<div class="notice">' + "".join("<p>" + escape(text(value)) + "</p>" for value in preview["notices"]) + "</div>")
    out.append('<nav class="nav">' + " · ".join('<a href="#' + ANCHORS[section] + '">' + section.title() + "</a>" for section in MAIN_SECTIONS) + "</nav></header>")
    descriptions = {
        "FAKTISKE TILBUD": "Prosentene er beregnet fra oppgitt førpris i kundeavisuttaket.",
        "PRISHISTORIKK": "Sammenligning krever et tidligere, avsluttet kundeavistilbud for samme vare og vilkår.",
        "KAMPANJER": "Prosentkampanjer og flerkjøp. Flerkjøpsbesparelse har eget sammenligningsgrunnlag.",
    }
    for section in MAIN_SECTIONS:
        out.append('<section id="' + ANCHORS[section] + '"><h2>' + section + "</h2><p class=\"summary\">" + descriptions[section] + "</p>")
        for category, rows in _groups(preview, section):
            out.append("<h3>" + escape(category) + "</h3>")
            out.extend(_offer_html(row) for row in rows)
        if section == "KAMPANJER":
            fixed = list(_groups(preview, "MEDLEMSFORDELER"))
            if fixed:
                out.append('<div class="fixed" id="medlemsfordeler"><h3>Faste medlemsfordeler</h3><p class="summary">Bonus og medlemsfordeler med egne vilkår.</p>')
                for category, rows in fixed:
                    out.append("<h4>" + escape(category) + "</h4>")
                    out.extend(_offer_html(row) for row in rows)
                out.append("</div>")
        out.append("</section>")
    sources = sorted({(text(row["store"]), safe_url(row.get("source_url"))) for row in preview["rows"] if safe_url(row.get("source_url"))})
    out.append("<footer><b>Kildegrunnlag</b><p>Kundeavisuttak og Tjek API. Tidligere kundeavistilbud er ikke vanlig hyllepris. Oppføringer merket «Til kontroll» har uavklarte kilde- eller identitetsforhold.</p>")
    for store, url in sources:
        out.append('<p><a href="' + escape(url, quote=True) + '" rel="noreferrer">' + escape(store) + " – kildedata (API)</a></p>")
    out.append("</footer></main></body></html>")
    return "".join(out)


def render_markdown(preview):
    """Lesbar revisjonskopi som beholder hele listen uten HTML-kode."""
    _validate_preview(preview)
    out = ["# " + _markdown_text(preview.get("title", "Tilbudsjeger – forhåndsvisning")), "",
           f"{preview['stats']['total']} oppføringer fra Extra og REMA 1000.", ""]
    out.extend("> " + _markdown_text(value) for value in preview.get("notices", []))
    for section in MAIN_SECTIONS:
        out.extend(["", "## " + section, ""])
        grouped = list(_groups(preview, section))
        for category, rows in grouped:
            out.extend(["### " + category, ""])
            out.extend(_offer_markdown(row) for row in rows)
        if section == "KAMPANJER":
            fixed = list(_groups(preview, "MEDLEMSFORDELER"))
            if fixed:
                out.extend(["", "### Faste medlemsfordeler", ""])
            for category, rows in fixed:
                out.extend(["#### " + category, ""])
                out.extend(_offer_markdown(row) for row in rows)
    return "\n".join(out).rstrip() + "\n"


def _offer_markdown(row):
    line = "- **" + _markdown_text(row["name"]) + "** · " + _markdown_text(" · ".join(_amount_lines(row)))
    details = [" · ".join(filter(None, (text(row.get("brand")), text(row.get("variant")), text(row.get("package"))))),
               _context(row), _terms(row), _history(row),
               "Oppgitt enhetspris: " + text(row["unit_price"]) if row.get("unit_price") else "", _flags(row)]
    return line + "\n" + "\n".join("  " + _markdown_text(value) for value in details if value)


def _markdown_text(value):
    value = html.escape(text(value).replace("\n", "; "), quote=False)
    return re.sub(r"([\\`*\[\]_])", r"\\\1", value)


def write_preview(fixture_path, output_directory):
    """Lag nye HTML/Markdown/JSON-filer. Eksisterende mål avvises."""
    fixture = json.loads(Path(fixture_path).read_text(encoding="utf-8"))
    scopes = {catalog["catalog"]: "fixture-only:coverage-unverified" for catalog in fixture["catalogs"]}
    with tempfile.TemporaryDirectory() as temporary:
        with closing(connect(Path(temporary) / "preview.sqlite3")) as db:
            import_fixture(db, fixture, scopes)
            preview = build_preview(fixture, db, scopes)
    output_directory = Path(output_directory)
    output_directory.mkdir(mode=0o700)
    artifacts = {"epost.html": render_html(preview), "epost.md": render_markdown(preview),
                 "epost.json": json.dumps(preview, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"}
    for filename, content in artifacts.items():
        with (output_directory / filename).open("x", encoding="utf-8") as target:
            os.fchmod(target.fileno(), 0o600)
            target.write(content)
    return {"mode": "offline_email_preview", **preview["stats"],
            "html_bytes": len(artifacts["epost.html"].encode("utf-8")),
            "artifacts": list(artifacts)}


def main():
    parser = argparse.ArgumentParser(description="Lag komplett e-postforhåndsvisning fra lagrede data.")
    parser.add_argument("fixture", type=Path)
    parser.add_argument("output_directory", type=Path)
    args = parser.parse_args()
    print(json.dumps(write_preview(args.fixture, args.output_directory), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
