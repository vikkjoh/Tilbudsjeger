"""Én validert side per cachefil. Samme kallbudsjett som resten av kundeavisen."""
import base64
import hashlib
import json
import os
import time
from datetime import date

import requests

import tilbudsjeger_kandidat_20261202 as vision


def _object(fields):
    return dict(type="object", properties=fields, required=list(fields),
                additionalProperties=False)


TEXT = "brand package price before_price unit_price discount evidence bundle_label category valid_from valid_to".split()
BASIS = ["package", "kg", "l", "stk", "unknown"]
STRINGS = {"type": "array", "items": {"type": "string"}}
ROW = _object({
    "name": {"type": "string"},
    **{key: {"type": ["string", "null"]} for key in TEXT},
    "type": {"type": "string", "enum": ["product", "campaign"]},
    "price_basis": {"type": "string", "enum": BASIS},
    "conditions": STRINGS,
    "member": {"type": "boolean"},
    "uncertain": {"type": "boolean"},
    "bonus_pct": {"type": ["number", "null"]},
    "discount_pct": {"type": ["number", "null"]},
})
SCHEMA = _object({"offers": {"type": "array", "items": ROW}, "unclear": STRINGS})
FORMAT = dict(type="json_schema", name="mobil_side_v3", strict=True, schema=SCHEMA)
ATTEMPTS = 4
PROMPT_SUFFIX = """
Skriv conditions som en liste med vilkår og unclear som en liste med korte
tekstnotater med varenavn og hva som er uklart. Bruk [] når listen er tom.
Ved ukjent prisgrunnlag, bruk unknown. Ikke gjett manglende priser."""


def _strings(value):
    return isinstance(value, list) and all(isinstance(x, str) for x in value)


def validate(result, period):
    if not vision.valid(result, "offers") or set(result) != {"offers", "unclear"} or not _strings(result["unclear"]):
        raise ValueError("Ugyldig sidesvar")
    for row in result["offers"]:
        if (set(row) != set(ROW["properties"]) or not row["name"].strip()
                or row["price_basis"] not in BASIS or not _strings(row["conditions"])
                or not isinstance(row["member"], bool)
                or any(row[k] is not None and not isinstance(row[k], str) for k in TEXT)):
            raise ValueError("Ugyldig tilbudsrad")
        for key in ("bonus_pct", "discount_pct"):
            value = row[key]
            if value is not None and (type(value) not in (int, float) or not 0 < value <= 100):
                raise ValueError("Ugyldig prosent")
        start, end = (date.fromisoformat(row["valid_" + k] or period[k]) for k in ("from", "to"))
        if start > end:
            raise ValueError("Ugyldig tilbudsperiode")
    return result


def read_response(response, period):
    body = response.json()
    if not isinstance(body, dict):
        raise ValueError("Ugyldig API-svar")
    usage = vision.report["usage"]
    for key, value in (body.get("usage") or {}).items():
        if type(value) is int:
            usage[key] = usage.get(key, 0) + value
    if body.get("status") != "completed":
        raise ValueError("Ufullstendig svar")
    parts = [part for out in body.get("output", []) for part in out.get("content", [])]
    if any(part.get("type") == "refusal" for part in parts):
        raise RuntimeError("Sideanalyse avvist av modellen")
    raw = "".join(part["text"] for part in parts if part.get("type") == "output_text")
    return validate(json.loads(raw), period)


def analyze_page(data, prompt, store, page, period):
    prompt += PROMPT_SUFFIX
    key = hashlib.sha256(data + json.dumps([vision.MODEL, prompt, FORMAT],
                                          sort_keys=True).encode()).hexdigest()
    vision.CACHE.mkdir(exist_ok=True)
    path = vision.CACHE / (key + ".json")
    label = f"{store} side {page}"
    if path.exists():
        try:
            result = validate(json.loads(path.read_text(encoding="utf-8")), period)
        except ValueError:
            path.unlink()
        else:
            vision.report["hits"] += 1
            print(f"{label}: gjenbruker kontrollert side.", flush=True)
            return result

    payload = {
        "model": vision.MODEL, "text": {"format": FORMAT},
        "input": [{"role": "user", "content": [
            {"type": "input_text", "text": prompt},
            {"type": "input_image", "detail": "high",
             "image_url": "data:image/jpeg;base64," + base64.b64encode(data).decode()},
        ]}],
        "max_output_tokens": 6000,
    }
    for attempt in range(1, ATTEMPTS + 1):
        if vision.report["calls"] >= 70:
            raise RuntimeError(f"{label}: grensen på 70 kall per avis er nådd")
        vision.report["calls"] += 1
        try:
            response = requests.post("https://api.openai.com/v1/responses",
                                     headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]},
                                     json=payload, timeout=240)
            response.raise_for_status()
            result = read_response(response, period)
        except requests.HTTPError as exc:
            if exc.response is None:
                raise
            status = exc.response.status_code
            if status == 400 and "text" in payload:
                # Bare eksplisitt manglende modellstøtte gir reserveformat.
                error = exc.response.json().get("error", {})
                message = str(error.get("message", "")).lower()
                if not ("json_schema" in message and "model" in message
                        and ("not supported" in message or "does not support" in message)):
                    raise
                del payload["text"]
                payload["input"][0]["content"][0]["text"] += (
                    "\nSvar med ren JSON som følger dette skjemaet: " + json.dumps(SCHEMA)
                )
                reason = "Modellen støtter ikke json_schema, bruker lokal validering"
            elif status in (408, 429, 500, 502, 503, 504):
                reason = f"HTTP {status}"
            else:
                raise
        except (requests.Timeout, requests.ConnectionError, ValueError) as exc:
            reason = type(exc).__name__
        else:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
            return result
        if attempt == ATTEMPTS:
            raise RuntimeError(f"{label}: {reason} etter {attempt} forsøk. Utgaven publiseres ikke.")
        delay = 2 ** attempt
        print(f"{label}: {reason}, forsøk {attempt}/{ATTEMPTS}. Nytt forsøk om {delay} s.", flush=True)
        time.sleep(delay)
