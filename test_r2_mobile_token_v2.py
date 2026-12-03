"""Frakoblede tester av trygg diagnostikk og begge Cloudflare-tokenverifikatorer."""

import hashlib
import io
import json
import os
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError

import tilbudsjeger_r2_mobile_token_v1 as v1
import tilbudsjeger_r2_mobile_token_v2 as mobile
from test_r2_mobile_token_v1 import (
    ACTIVE, BUCKET, ENDPOINT, TOKEN, TOKEN_ID, RedirectHTTPSHandler, Response,
)
from test_r2_storage_v2 import MemoryClient

ACCOUNT_VERIFY = "https://api.cloudflare.com/client/v4/accounts/" + "b" * 32 + "/tokens/verify"


def rejected(code=1000, *, nested=None):
    error = {"code": code, "message": TOKEN}
    if nested is not None:
        error["error_chain"] = [{"code": nested, "message": TOKEN}]
    return {"success": False, "errors": [error]}


class QueuedOpener:
    def __init__(self, *responses):
        self.pending = list(responses)
        self.calls = []
        self.responses = []

    def open(self, request, *, timeout):
        self.calls.append((request, timeout))
        if not self.pending:
            raise AssertionError("Unexpected extra verification request")
        entry = self.pending.pop(0)
        if isinstance(entry, Exception):
            raise entry
        status, payload = entry
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        response = Response(body, status)
        self.responses.append(response)
        return response


class R2MobileTokenV2Test(unittest.TestCase):
    def environ(self, **extra):
        return {"TILBUDSJEGER_R2_API_TOKEN": TOKEN,
                "TILBUDSJEGER_R2_ENDPOINT": ENDPOINT,
                "TILBUDSJEGER_R2_BUCKET": BUCKET,
                "GITHUB_RUN_ID": "654321", **extra}

    def assert_safe(self, value):
        encoded = json.dumps(value, ensure_ascii=False)
        for sensitive in (TOKEN, TOKEN_ID, hashlib.sha256(TOKEN.encode()).hexdigest(), ENDPOINT, BUCKET):
            self.assertNotIn(sensitive, encoded)

    def smoke(self, opener, *, environ=None, diagnostics=None):
        memory = MemoryClient()
        received = []

        def factory(settings):
            received.append(settings)
            return memory, settings["TILBUDSJEGER_R2_BUCKET"]

        report = mobile.run_mobile_smoke(self.environ() if environ is None else environ,
                                        opener=opener, client_factory=factory,
                                        diagnostics=diagnostics)
        self.assertEqual(len(memory.objects), 7)
        self.assertEqual(report["verified_roundtrip"], "pass")
        self.assertEqual(report["writer_successes"], 1)
        self.assertEqual(report["writer_conflicts"], 1)
        self.assertRegex(report["prefix"], r"^r2-smoke/654321/[0-9a-f]{32}$")
        self.assertTrue(all(key.startswith(report["prefix"] + "/") for key in memory.objects))
        self.assertEqual(received[0]["TILBUDSJEGER_R2_ACCESS_KEY_ID"], TOKEN_ID)
        self.assertEqual(received[0]["TILBUDSJEGER_R2_SECRET_ACCESS_KEY"],
                         hashlib.sha256(TOKEN.encode()).hexdigest())
        self.assert_safe(report)
        return report

    def failed(self, opener, *, environ=None):
        diagnostics = {}
        factory = Mock(side_effect=AssertionError("S3 must not be reached"))
        with self.assertRaises(mobile.MobileTokenV2Error) as captured:
            mobile.run_mobile_smoke(self.environ() if environ is None else environ,
                                    opener=opener, client_factory=factory,
                                    diagnostics=diagnostics)
        factory.assert_not_called()
        self.assertNotIn(TOKEN, str(captured.exception))
        self.assert_safe(diagnostics)
        return diagnostics

    def test_user_verifier_wins_with_one_fixed_request_and_preserves_environment(self):
        before = dict(os.environ)
        opener = QueuedOpener((200, ACTIVE))
        diagnostics = {}
        self.smoke(opener, diagnostics=diagnostics)
        self.assertEqual(len(opener.calls), 1)
        request, timeout = opener.calls[0]
        self.assertEqual(request.full_url, v1.VERIFY_URL)
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + TOKEN)
        self.assertEqual(timeout, 10)
        self.assertEqual(diagnostics["stage"], "complete")
        self.assertEqual(diagnostics["verification_attempts"][0]["verifier"], "user")
        self.assertEqual(diagnostics["verification_attempts"][0]["http_status"], 200)
        self.assertEqual(dict(os.environ), before)
        self.assertTrue(opener.responses[0].closed)

    def test_account_verifier_fallback_for_authentication_status(self):
        for status in (401, 403):
            with self.subTest(status=status):
                opener = QueuedOpener((status, rejected()), (200, ACTIVE))
                diagnostics = {}
                self.smoke(opener, diagnostics=diagnostics)
                self.assertEqual([request.full_url for request, _ in opener.calls],
                                 [v1.VERIFY_URL, ACCOUNT_VERIFY])
                self.assertTrue(all(request.get_method() == "GET" for request, _ in opener.calls))
                self.assertTrue(all(request.get_header("Authorization") == "Bearer " + TOKEN
                                    for request, _ in opener.calls))
                self.assertEqual([attempt["verifier"] for attempt in diagnostics["verification_attempts"]],
                                 ["user", "account"])
                self.assertTrue(all(response.closed for response in opener.responses))

    def test_account_fallback_for_400_auth_error_including_numeric_error_chain(self):
        opener = QueuedOpener((400, rejected(6003, nested=6111)), (200, ACTIVE))
        diagnostics = {}
        self.smoke(opener, diagnostics=diagnostics)
        attempt = diagnostics["verification_attempts"][0]
        self.assertEqual(attempt["http_status"], 400)
        self.assertEqual(set(attempt["cloudflare_error_codes"]), {6003, 6111})
        self.assertEqual(len(opener.calls), 2)

    def test_http_error_objects_are_read_closed_and_allow_account_fallback(self):
        body = io.BytesIO(json.dumps(rejected(6003, nested=6111)).encode())
        error = urllib.error.HTTPError(v1.VERIFY_URL, 400, TOKEN, {}, body)
        opener = QueuedOpener(error, (200, ACTIVE))
        diagnostics = {}
        self.smoke(opener, diagnostics=diagnostics)
        self.assertTrue(body.closed)
        self.assertEqual(set(diagnostics["verification_attempts"][0]["cloudflare_error_codes"]),
                         {6003, 6111})

    def test_non_authentication_400_is_not_retried_at_account_endpoint(self):
        opener = QueuedOpener((400, rejected(123456)))
        diagnostics = self.failed(opener)
        self.assertEqual(len(opener.calls), 1)
        self.assertEqual(diagnostics["stage"], "verification")

    def test_both_verifiers_failing_produce_numeric_diagnostics_without_leaks(self):
        opener = QueuedOpener((403, rejected(1000)), (401, rejected(10000)))
        diagnostics = self.failed(opener)
        self.assertEqual(diagnostics["result"], "failure")
        self.assertEqual(diagnostics["stage"], "verification")
        self.assertEqual([item["http_status"] for item in diagnostics["verification_attempts"]],
                         [403, 401])
        self.assertEqual([item["cloudflare_error_codes"] for item in diagnostics["verification_attempts"]],
                         [[1000], [10000]])
        self.assertTrue(diagnostics["token_present"])

    def test_redirect_is_not_followed_or_used_as_authentication_fallback(self):
        handler = RedirectHTTPSHandler()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                             v1._NoRedirect(), handler)
        diagnostics = self.failed(opener)
        self.assertEqual(len(handler.calls), 1)
        self.assertEqual(handler.calls[0].full_url, v1.VERIFY_URL)
        self.assertEqual(len(diagnostics["verification_attempts"]), 1)
        self.assertEqual(diagnostics["verification_attempts"][0]["http_status"], 302)
        self.assertTrue(handler.body.closed)

    def test_malformed_and_oversized_responses_fail_without_fallback(self):
        for payload in (b"unfinished {", b"\xff", b" " * (v1.VERIFY_LIMIT + 1)):
            with self.subTest(size=len(payload)):
                opener = QueuedOpener((403, payload))
                diagnostics = self.failed(opener)
                self.assertEqual(len(opener.calls), 1)
                self.assertEqual(diagnostics["stage"], "verification")
                self.assertTrue(opener.responses[0].closed)
                self.assertTrue(all(limit <= v1.VERIFY_LIMIT + 1
                                    for limit in opener.responses[0].read_limits))

    def test_success_status_still_requires_active_id_response_schema(self):
        for payload in ([], {}, {"success": 1, "result": ACTIVE["result"]},
                        {"success": True, "result": {"id": TOKEN_ID, "status": "disabled"}},
                        {"success": True, "result": {"id": "wrong", "status": "active"}}):
            with self.subTest(payload=payload):
                opener = QueuedOpener((200, payload))
                self.failed(opener)
                self.assertEqual(len(opener.calls), 1)

    def test_local_inputs_are_validated_before_verification(self):
        for extra in ({"TILBUDSJEGER_R2_API_TOKEN": ""},
                      {"TILBUDSJEGER_R2_API_TOKEN": "bad\nvalue"},
                      {"TILBUDSJEGER_R2_ENDPOINT": "https://untrusted.invalid/"},
                      {"TILBUDSJEGER_R2_ENDPOINT": ENDPOINT + "/other"},
                      {"TILBUDSJEGER_R2_BUCKET": "bad/name"},
                      {"GITHUB_RUN_ID": "../escape"}):
            with self.subTest(fields=list(extra)):
                opener = QueuedOpener()
                diagnostics = self.failed(opener, environ=self.environ(**extra))
                self.assertEqual(opener.calls, [])
                self.assertEqual(diagnostics["stage"], "local_input")

    def test_possible_wrong_copied_field_formats_are_booleans_only(self):
        for token, possible_key, possible_id in (("f" * 64, True, False),
                                                ("e" * 32, False, True),
                                                (TOKEN, False, False),
                                                ("", False, False)):
            with self.subTest(length=len(token)):
                opener = QueuedOpener((400, rejected()), (400, rejected()))
                diagnostics = self.failed(opener,
                    environ=self.environ(TILBUDSJEGER_R2_API_TOKEN=token))
                self.assertIs(diagnostics["possible_s3_secret_key"], possible_key)
                self.assertIs(diagnostics["possible_access_key_id"], possible_id)
                if token:
                    self.assertNotIn(token, json.dumps(diagnostics))

    def test_token_kind_uses_fixed_categories_without_printing_token_prefix_or_value(self):
        cases = (("cfut_synthetic-value", "user"),
                 ("cfat_synthetic-value", "account"),
                 ("cfoat_synthetic-value", "oauth"),
                 ("synthetic-legacy-value", "legacy_or_unknown"))
        for token, expected in cases:
            with self.subTest(category=expected):
                opener = QueuedOpener()
                diagnostics = self.failed(opener, environ=self.environ(
                    TILBUDSJEGER_R2_API_TOKEN=token, GITHUB_RUN_ID="../invalid"))
                self.assertEqual(diagnostics["token_kind"], expected)
                self.assertEqual(opener.calls, [])
                serialized = json.dumps(diagnostics)
                self.assertNotIn(token, serialized)
                self.assertNotIn(token.split("_", 1)[0] + "_", serialized)

    def test_transport_failure_is_safe_and_does_not_fallback(self):
        opener = QueuedOpener(urllib.error.URLError(TOKEN))
        diagnostics = self.failed(opener)
        self.assertEqual(len(opener.calls), 1)
        self.assertEqual(diagnostics["stage"], "verification")
        self.assertIsNone(diagnostics["verification_attempts"][0]["http_status"])

    def test_s3_failure_has_own_stage_without_sensitive_exception_details(self):
        diagnostics = {}
        with self.assertRaises(mobile.MobileTokenV2Error) as captured:
            mobile.run_mobile_smoke(self.environ(), opener=QueuedOpener((200, ACTIVE)),
                                    client_factory=Mock(side_effect=RuntimeError(TOKEN)),
                                    diagnostics=diagnostics)
        self.assertEqual(diagnostics["stage"], "s3_smoke")
        self.assertNotIn(TOKEN, str(captured.exception))
        self.assert_safe(diagnostics)

    def test_s3_access_denied_exposes_only_allowlisted_code_and_status(self):
        diagnostics = {}
        error = ClientError({"Error": {"Code": "AccessDenied", "Message": TOKEN},
                             "ResponseMetadata": {"HTTPStatusCode": 403}}, "GetObject")
        with self.assertRaises(mobile.MobileTokenV2Error):
            mobile.run_mobile_smoke(self.environ(), opener=QueuedOpener((200, ACTIVE)),
                                    client_factory=Mock(side_effect=error), diagnostics=diagnostics)
        self.assertEqual(diagnostics["stage"], "s3_smoke")
        self.assertEqual(diagnostics["s3_error_code"], "AccessDenied")
        self.assertEqual(diagnostics["s3_http_status"], 403)
        self.assert_safe(diagnostics)

    def test_arbitrary_s3_error_code_is_replaced_without_leaking_value(self):
        diagnostics = {}
        error = ClientError({"Error": {"Code": TOKEN, "Message": TOKEN},
                             "ResponseMetadata": {"HTTPStatusCode": 403}}, "GetObject")
        with self.assertRaises(mobile.MobileTokenV2Error):
            mobile.run_mobile_smoke(self.environ(), opener=QueuedOpener((200, ACTIVE)),
                                    client_factory=Mock(side_effect=error), diagnostics=diagnostics)
        self.assertEqual(diagnostics["s3_error_code"], "other")
        self.assertEqual(diagnostics["s3_http_status"], 403)
        self.assert_safe(diagnostics)

    def test_main_failure_emits_only_safe_json_and_exit_one(self):
        output = io.StringIO()

        def failure(*args, **kwargs):
            kwargs["diagnostics"].update({"result": "failure", "stage": "verification"})
            raise mobile.MobileTokenV2Error(TOKEN)

        with patch.object(mobile, "run_mobile_smoke", side_effect=failure):
            with redirect_stdout(output), redirect_stderr(output):
                with self.assertRaises(SystemExit) as captured:
                    mobile.main()
        self.assertEqual(captured.exception.code, 1)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload.get("diagnostics", payload)["stage"], "verification")
        self.assert_safe(payload)
        self.assertNotIn("Traceback", output.getvalue())


if __name__ == "__main__":
    unittest.main()
