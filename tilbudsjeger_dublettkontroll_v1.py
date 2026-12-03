"""Bruk en kildevurdert dublettliste på én bestemt forhåndsvisning."""

import argparse
import copy
import hashlib
import json
from collections import Counter
from pathlib import Path

from tilbudsjeger_email_kort_v1 import render_compact
from tilbudsjeger_email_template_v1 import _validate_preview


def row_fingerprint(rows):
    return hashlib.sha256("\n".join(sorted(row["id"] for row in rows)).encode("utf-8")).hexdigest()


def apply_review(preview, review):
    """Slå sammen kontrollerte treff. Behold uavklarte rader i gjennomgangskopien."""
    _validate_preview(preview)
    if review["preview_row_sha256"] != row_fingerprint(preview["rows"]):
        raise ValueError("Dublettkontrollen gjelder et annet datasett.")
    result = copy.deepcopy(preview)
    rows = {row["id"]: row for row in result["rows"]}
    pending_by_id = {}
    merged_away = set()
    covered = set()
    unresolved_groups = 0

    for group in review["groups"]:
        members = set(group["row_ids"])
        status = group["status"]
        merges = group["merges"]
        if (len(members) < 2 or len(members) != len(group["row_ids"])
                or not members <= rows.keys() or covered & members
                or status not in {"confirmed", "distinct", "unresolved"}
                or bool(merges) != (status == "confirmed")):
            raise ValueError("Ugyldig dublettgruppe.")
        covered.update(members)
        used = set()
        for merge in merges:
            cluster = set(merge)
            if len(cluster) < 2 or len(cluster) != len(merge) or not cluster <= members or used & cluster:
                raise ValueError("En sammenslåing har ugyldige eller overlappende rader.")
            used.update(cluster)
            primary, *copies = (rows[row_id] for row_id in merge)
            for other in copies:
                if any(primary[key] != other[key] for key in ("store", "price_ore", "before_ore", "currency")):
                    raise ValueError("Motstridende beløp eller butikker kan ikke samles.")
            bases = {row["basis"] for row in (primary, *copies)} - {"unknown"}
            periods = {(row["period"]["from"], row["period"]["to"])
                       for row in (primary, *copies) if row["period"]}
            if len(bases) > 1 or len(periods) > 1:
                raise ValueError("Ulike prisgrunnlag eller perioder kan ikke samles.")
            primary["duplicate_source_rows"] = copy.deepcopy(copies)
            merged_away.update(cluster - {primary["id"]})

        remaining = members - merged_away
        pending = status == "unresolved" or (status == "confirmed" and len(remaining) > 1)
        if pending:
            unresolved_groups += 1
            for row_id in remaining:
                pending_by_id[row_id] = group["group"]
        else:
            for row_id in remaining:
                rows[row_id]["review_reasons"] = [
                    reason for reason in rows[row_id]["review_reasons"] if reason != "possible_duplicate"
                ]

    flagged = {row["id"] for row in preview["rows"] if "possible_duplicate" in row["review_reasons"]}
    if covered != flagged:
        raise ValueError("Dublettlisten dekker ikke de merkede radene.")
    result["rows"] = [row for row in result["rows"] if row["id"] not in merged_away]
    counts = Counter(row["section"] for row in result["rows"])
    result["stats"].update(
        total=len(result["rows"]),
        section_counts={section: counts[section] for section in preview["stats"]["section_counts"]},
        possible_duplicate_groups=unresolved_groups,
        historical_comparisons=sum(row["history_status"] == "available" for row in result["rows"]),
        duplicate_rows_combined=len(merged_away),
    )
    result["notices"] = [notice for notice in result["notices"] if not notice.startswith("Mulige dubletter er beholdt.")]
    result["notices"].append(f"{len(merged_away)} ekstra forekomster er samlet. {unresolved_groups} grupper er til vurdering.")
    result["duplicate_review_queue"] = [
        {"group": pending_by_id[row["id"]], "row_id": row["id"]}
        for row in result["rows"] if row["id"] in pending_by_id
    ]
    return result


def main():
    parser = argparse.ArgumentParser(description="Lag en gjennomgangskopi med bekreftede dubletter samlet.")
    parser.add_argument("preview_json", type=Path)
    parser.add_argument("review_json", type=Path)
    parser.add_argument("output_html", type=Path)
    args = parser.parse_args()
    preview = json.loads(args.preview_json.read_text(encoding="utf-8"))
    review = json.loads(args.review_json.read_text(encoding="utf-8"))
    document = render_compact(apply_review(preview, review))
    with args.output_html.open("x", encoding="utf-8") as output:
        output.write(document)


if __name__ == "__main__":
    main()
