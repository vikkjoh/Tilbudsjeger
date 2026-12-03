"""R2-test med User- eller Account-token og begrenset, trygg diagnostikk.

V1 beholdes urørt og utfører fortsatt nøkkelavledning og den isolerte testen.
Denne varianten prøver først Cloudflares User-verifisering, deretter kontoens
faste verifiseringsadresse ved en uttrykkelig autentiseringsfeil. Bare statiske
resultatkoder, HTTP-status og numeriske Cloudflare-feilkoder tas med i rapporten.
"""

import io
import json
import os
import re
import urllib.error
import urllib.request

from botocore.exceptions import ClientError

import tilbudsjeger_r2_mobile_token_v1 as previous

VERIFY_URL = previous.VERIFY_URL
VERIFY_LIMIT = previous.VERIFY_LIMIT
VERIFY_TIMEOUT = previous.VERIFY_TIMEOUT
_EU_ENDPOINT = re.compile(r"https://([0-9a-f]{32})\.eu\.r2\.cloudflarestorage\.com/?")
_AUTH_CODES = {1000, 10000, 6003, 6111, 9106, 9109}
_S3_ERROR_CODES = {
    "AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch", "NoSuchBucket",
    "NoSuchKey", "PreconditionFailed", "ConditionalRequestConflict", "SlowDown",
    "InternalError", "ServiceUnavailable", "RequestTimeout", "InvalidToken", "ExpiredToken",
}


class MobileTokenV2Error(ValueError):
    pass


class _VerificationRejected(ValueError):
    pass


class _BufferedResponse(io.BytesIO):
    status = 200


def _error_codes(payload):
    """Flat ut bare numeriske koder i errors/error_chain med faste grenser."""
    found = set()
    remaining = 64

    def visit(value, depth):
        nonlocal remaining
        if remaining <= 0 or depth > 5:
            return
        remaining -= 1
        if isinstance(value, list):
            for item in value[:32]:
                visit(item, depth + 1)
        elif isinstance(value, dict):
            code = value.get("code")
            if type(code) is int and 0 <= code <= 2**31 - 1:
                found.add(code)
            for key in ("errors", "error_chain"):
                if key in value:
                    visit(value[key], depth + 1)

    if isinstance(payload, dict):
        for key in ("errors", "error_chain"):
            if key in payload:
                visit(payload[key], 0)
    return sorted(found)[:32]


def _active(payload):
    result = payload.get("result") if isinstance(payload, dict) else None
    return (isinstance(payload, dict) and payload.get("success") is True
            and isinstance(result, dict) and result.get("status") == "active"
            and isinstance(result.get("id"), str)
            and re.fullmatch(r"[0-9a-f]{32}", result["id"]) is not None)


class AdaptiveVerifier:
    """Opener for V1 med to faste adresser og uten omdirigering."""

    def __init__(self, endpoint, *, opener=None):
        match = _EU_ENDPOINT.fullmatch(endpoint.strip()) if isinstance(endpoint, str) else None
        if match is None:
            raise MobileTokenV2Error("R2-endepunktet må bruke EU-jurisdiksjon.")
        self._account_url = "https://api.cloudflare.com/client/v4/accounts/" + match[1] + "/tokens/verify"
        self._opener = urllib.request.build_opener(previous._NoRedirect()) if opener is None else opener
        self.attempts = []
        self.failure_reason = None
        self.verified_by = None

    def _reject(self, attempt, reason):
        attempt["result"] = reason
        self.failure_reason = reason
        raise _VerificationRejected("Tokenverifiseringen kunne ikke bekreftes.") from None

    def _read(self, request, verifier):
        attempt = {"verifier": verifier, "http_status": None,
                   "cloudflare_error_codes": [], "result": "transport_error"}
        self.attempts.append(attempt)
        try:
            try:
                response = self._opener.open(request, timeout=VERIFY_TIMEOUT)
            except urllib.error.HTTPError as error:
                response = error
            with response:
                status = response.code if isinstance(response, urllib.error.HTTPError) else response.status
                if type(status) is not int or not 100 <= status <= 599:
                    self._reject(attempt, "invalid_http_status")
                attempt["http_status"] = status
                if 300 <= status < 400:
                    self._reject(attempt, "redirect_refused")
                raw = response.read(VERIFY_LIMIT + 1)
        except _VerificationRejected:
            raise
        except Exception:
            self._reject(attempt, "transport_error")
        if len(raw) > VERIFY_LIMIT:
            self._reject(attempt, "response_too_large")
        try:
            payload = json.loads(raw)
        except (ValueError, TypeError):
            self._reject(attempt, "invalid_json")
        if not isinstance(payload, dict):
            self._reject(attempt, "invalid_response")
        attempt["cloudflare_error_codes"] = _error_codes(payload)
        return status, raw, payload, attempt

    def open(self, request, *, timeout):
        # V1 må bare kunne be om den faste User-adressen. Ingen av adressene
        # kommer fra API-svaret, og bare Authorization videreføres til kontoen.
        if request.full_url != VERIFY_URL or request.get_method() != "GET":
            self.failure_reason = "unexpected_verify_request"
            raise _VerificationRejected("Uventet verifiseringsforespørsel.") from None
        status, raw, payload, attempt = self._read(request, "user")
        if status == 200:
            if not _active(payload):
                self._reject(attempt, "invalid_response")
            attempt["result"] = "active"
            self.verified_by = "user"
            return _BufferedResponse(raw)

        codes = set(attempt["cloudflare_error_codes"])
        auth_failure = status in (401, 403) or (status == 400 and bool(codes & _AUTH_CODES))
        if not auth_failure:
            self._reject(attempt, "http_rejected")
        attempt["result"] = "authentication_rejected"
        account_request = urllib.request.Request(
            self._account_url, method="GET",
            headers={"Authorization": request.get_header("Authorization"),
                     "Accept": "application/json"},
        )
        status, raw, payload, attempt = self._read(account_request, "account")
        if status != 200:
            self._reject(attempt, "authentication_rejected" if status in (400, 401, 403)
                         else "http_rejected")
        if not _active(payload):
            self._reject(attempt, "invalid_response")
        attempt["result"] = "active"
        self.verified_by = "account"
        return _BufferedResponse(raw)


def run_mobile_smoke(environ=None, *, opener=None, client_factory=None, diagnostics=None):
    """Gjenbruk V1 med trygg diagnostikk og automatisk valg av verifisering."""
    environ = os.environ if environ is None else environ
    diagnostics = {} if diagnostics is None else diagnostics
    token = environ.get("TILBUDSJEGER_R2_API_TOKEN")
    trimmed = token.strip() if isinstance(token, str) else ""
    token_kind = "legacy_or_unknown"
    for prefix, kind in (("cfut_", "user"), ("cfat_", "account"), ("cfoat_", "oauth")):
        if trimmed.startswith(prefix):
            token_kind = kind
            break
    diagnostics.update({
        "token_present": bool(trimmed),
        "token_kind": token_kind,
        "possible_s3_secret_key": re.fullmatch(r"[0-9a-fA-F]{64}", trimmed) is not None,
        "possible_access_key_id": re.fullmatch(r"[0-9a-fA-F]{32}", trimmed) is not None,
        "verification_attempts": [], "verified_by": None,
        "stage": "local_input", "reason": "invalid_or_missing_input", "result": "failure",
    })
    try:
        verifier = AdaptiveVerifier(environ.get("TILBUDSJEGER_R2_ENDPOINT"), opener=opener)
    except Exception:
        raise MobileTokenV2Error("R2-oppsettet kunne ikke bekreftes.") from None
    diagnostics["verification_attempts"] = verifier.attempts
    try:
        report = previous.run_mobile_smoke(environ, opener=verifier, client_factory=client_factory)
    except Exception as error:
        diagnostics["verified_by"] = verifier.verified_by
        if verifier.verified_by is not None:
            diagnostics.update(stage="s3_smoke", reason="s3_or_roundtrip_failed")
            diagnostics.update(s3_error_code="other", s3_http_status=None)
            if isinstance(error, ClientError):
                service = error.response.get("Error", {})
                code = service.get("Code") if isinstance(service, dict) else None
                if isinstance(code, str) and code in _S3_ERROR_CODES:
                    diagnostics["s3_error_code"] = code
                metadata = error.response.get("ResponseMetadata", {})
                status = metadata.get("HTTPStatusCode") if isinstance(metadata, dict) else None
                if type(status) is int and 100 <= status <= 599:
                    diagnostics["s3_http_status"] = status
        elif verifier.attempts or verifier.failure_reason:
            diagnostics.update(stage="verification", reason=verifier.failure_reason or "invalid_response")
        raise MobileTokenV2Error("R2-kontrollen feilet. Se de begrensede statusfeltene.") from None
    diagnostics.update(stage="complete", reason="ok", result="success", verified_by=verifier.verified_by)
    return {**report, "diagnostics": diagnostics}


def main():
    diagnostics = {}
    try:
        report = run_mobile_smoke(diagnostics=diagnostics)
    except Exception:
        print(json.dumps({"scope": "isolated_r2_test", "result": "failure",
                          "diagnostics": diagnostics}, ensure_ascii=False, indent=2))
        raise SystemExit(1) from None
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
