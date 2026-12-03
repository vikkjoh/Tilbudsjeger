"""Isolert R2-test med én hemmelig verdi fra et Cloudflare User API token.

R2_KEY i GitHub Secrets skal inneholde den opprinnelige API-tokenverdien.
En S3 Secret Access Key eller et Account API token støttes ikke her.
Token-ID hentes fra Cloudflares faste verifiseringsadresse. SHA-256 av den
samme tokenverdien gir S3-nøkkelen uten at prosessmiljøet endres.
"""

import hashlib
import json
import os
import re
import tempfile
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from tilbudsjeger_r2_smoke_v2 import run_smoke
from tilbudsjeger_r2_storage_v2 import (
    R2ConfigurationError, R2Store, client_from_environment,
)

VERIFY_URL = "https://api.cloudflare.com/client/v4/user/tokens/verify"
VERIFY_LIMIT = 64 * 1024
VERIFY_TIMEOUT = 10
_VERIFY_FAILED = "Et aktivt Cloudflare User API token kunne ikke bekreftes."


class MobileTokenError(ValueError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        # Bearer-tokenet skal bare sendes til den faste adressen ovenfor.
        return None


def settings_from_user_token(api_token, endpoint, bucket, *, opener=None):
    """Verifiser et User API token og returner fire uttrykkelige S3-verdier.

    Nettverksfeil, API-feil og ugyldige svar gir bare en fast feilmelding.
    Token, svartekst og underliggende feilmeldinger returneres aldri i feil.
    """
    if not isinstance(api_token, str) or not api_token.strip():
        raise MobileTokenError("R2_KEY må inneholde verdien fra et Cloudflare User API token.")
    token = api_token.strip()
    if len(token) > 4096 or any(ord(character) < 33 or ord(character) > 126 for character in token):
        raise MobileTokenError("R2_KEY har ugyldig format for et Cloudflare User API token.")
    if (not isinstance(endpoint, str)
            or not re.fullmatch(r"https://[0-9a-f]{32}\.eu\.r2\.cloudflarestorage\.com/?", endpoint.strip())):
        raise MobileTokenError("R2-endepunktet må bruke HTTPS og EU-jurisdiksjon.")
    if (not isinstance(bucket, str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket.strip())):
        raise MobileTokenError("R2-bucketnavnet har ugyldig format.")

    request = urllib.request.Request(
        VERIFY_URL, method="GET",
        headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
    )
    opener = urllib.request.build_opener(_NoRedirect()) if opener is None else opener
    try:
        with opener.open(request, timeout=VERIFY_TIMEOUT) as response:
            if response.status != 200:
                raise ValueError("Uventet HTTP-status.")
            raw = response.read(VERIFY_LIMIT + 1)
        if len(raw) > VERIFY_LIMIT:
            raise ValueError("Svaret overskrider størrelsesgrensen.")
        payload = json.loads(raw)
        result = payload.get("result") if isinstance(payload, dict) else None
        if (not isinstance(payload, dict) or payload.get("success") is not True
                or not isinstance(result, dict) or result.get("status") != "active"
                or not isinstance(result.get("id"), str)
                or not re.fullmatch(r"[0-9a-f]{32}", result["id"])):
            raise ValueError("Uventet API-svar.")
    except urllib.error.HTTPError as error:
        error.close()
        raise MobileTokenError(_VERIFY_FAILED) from None
    except Exception:
        raise MobileTokenError(_VERIFY_FAILED) from None

    return {
        "TILBUDSJEGER_R2_ACCESS_KEY_ID": result["id"],
        "TILBUDSJEGER_R2_SECRET_ACCESS_KEY": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        "TILBUDSJEGER_R2_ENDPOINT": endpoint.strip(),
        "TILBUDSJEGER_R2_BUCKET": bucket.strip(),
    }


def run_mobile_smoke(environ=None, *, opener=None, client_factory=None):
    """Kjør eksisterende V2-test i et nytt prefiks med syntetiske data."""
    environ = os.environ if environ is None else environ
    run_id = environ.get("GITHUB_RUN_ID", "local")
    if (not isinstance(run_id, str) or len(run_id) > 128
            or re.fullmatch(r"local|[0-9]+", run_id) is None):
        raise MobileTokenError("Testkjøringens ID har ugyldig format.")
    settings = settings_from_user_token(
        environ.get("TILBUDSJEGER_R2_API_TOKEN"),
        environ.get("TILBUDSJEGER_R2_ENDPOINT"),
        environ.get("TILBUDSJEGER_R2_BUCKET"), opener=opener,
    )
    factory = client_from_environment if client_factory is None else client_factory
    client, bucket = factory(settings)
    prefix = f"r2-smoke/{run_id}/{uuid.uuid4().hex}"
    try:
        with tempfile.TemporaryDirectory() as directory:
            report = run_smoke(R2Store(client, bucket, prefix=prefix), Path(directory))
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()
    return {**report, "prefix": prefix}


def main():
    try:
        report = run_mobile_smoke()
    except (MobileTokenError, R2ConfigurationError):
        raise SystemExit(
            "R2-oppsettet kunne ikke bekreftes. Kontroller R2_KEY (User API token), EU-endepunkt og bucket."
        ) from None
    except Exception:
        raise SystemExit("R2-testen feilet. Kontroller tilgang og R2-oppsett.") from None
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
