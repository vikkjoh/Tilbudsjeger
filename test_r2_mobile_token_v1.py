"""Frakoblede kontrakttester for R2-oppsett med ett User API token."""

import hashlib
import io
import json
import os
import traceback
import unittest
import urllib.error
import urllib.request
import urllib.response
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from unittest.mock import Mock, patch

import tilbudsjeger_r2_mobile_token_v1 as mobile
from test_r2_storage_v2 import MemoryClient

TOKEN = "synthetic-user-token-not-a-real-credential"
TOKEN_ID = "a" * 32
ENDPOINT = "https://" + "b" * 32 + ".eu.r2.cloudflarestorage.com"
BUCKET = "private-test-bucket"
ACTIVE = {"success": True, "result": {"id": TOKEN_ID, "status": "active"}}


class Response(io.BytesIO):
    def __init__(self, body, status=200):
        super().__init__(body)
        self.status = status
        self.read_limits = []

    def read(self, size=-1):
        self.read_limits.append(size)
        return super().read(size)


class Opener:
    def __init__(self, payload=ACTIVE, *, body=None, status=200, error=None):
        self.body = json.dumps(payload).encode() if body is None else body
        self.status = status
        self.error = error
        self.calls = []
        self.responses = []

    def open(self, request, *, timeout):
        self.calls.append((request, timeout))
        if self.error is not None:
            raise self.error
        response = Response(self.body, self.status)
        self.responses.append(response)
        return response


class RedirectHTTPSHandler(urllib.request.HTTPSHandler):
    """Simuler HTTPS og reell urllib-redirectbehandling uten nettverk."""

    def __init__(self):
        super().__init__()
        self.calls = []
        self.body = io.BytesIO(TOKEN.encode())

    def https_open(self, request):
        self.calls.append(request)
        headers = Message()
        headers["Location"] = "https://untrusted.invalid/capture"
        response = urllib.response.addinfourl(self.body, headers, request.full_url, 302)
        response.msg = "Found"
        return response


class R2MobileTokenV1Test(unittest.TestCase):
    def settings(self, opener):
        return mobile.settings_from_user_token(TOKEN, ENDPOINT, BUCKET, opener=opener)

    def environ(self, **extra):
        return {"TILBUDSJEGER_R2_API_TOKEN": TOKEN,
                "TILBUDSJEGER_R2_ENDPOINT": ENDPOINT,
                "TILBUDSJEGER_R2_BUCKET": BUCKET,
                "GITHUB_RUN_ID": "123456", **extra}

    def test_derives_credentials_from_trimmed_token_and_fixed_verify_request(self):
        opener = Opener()
        settings = mobile.settings_from_user_token(" \n" + TOKEN + "\t ", ENDPOINT, BUCKET,
                                                   opener=opener)
        self.assertEqual(settings, {
            "TILBUDSJEGER_R2_ACCESS_KEY_ID": TOKEN_ID,
            "TILBUDSJEGER_R2_SECRET_ACCESS_KEY": hashlib.sha256(TOKEN.encode()).hexdigest(),
            "TILBUDSJEGER_R2_ENDPOINT": ENDPOINT,
            "TILBUDSJEGER_R2_BUCKET": BUCKET,
        })
        request, timeout = opener.calls[0]
        self.assertEqual(request.full_url, "https://api.cloudflare.com/client/v4/user/tokens/verify")
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + TOKEN)
        self.assertEqual(timeout, 10)
        self.assertEqual(opener.responses[0].read_limits, [64 * 1024 + 1])
        self.assertTrue(opener.responses[0].closed)
        self.assertNotIn(TOKEN, settings.values())

    def test_missing_or_invalid_local_inputs_do_not_send_request(self):
        cases = [(None, ENDPOINT, BUCKET), ("", ENDPOINT, BUCKET),
                 (" \t", ENDPOINT, BUCKET), (123, ENDPOINT, BUCKET),
                 ("bad\nvalue", ENDPOINT, BUCKET), ("x" * 4097, ENDPOINT, BUCKET),
                 (TOKEN, None, BUCKET), (TOKEN, "http://example.invalid", BUCKET),
                 (TOKEN, ENDPOINT.replace(".eu.", "."), BUCKET),
                 (TOKEN, ENDPOINT + "/other", BUCKET), (TOKEN, ENDPOINT, None),
                 (TOKEN, ENDPOINT, "bad/name")]
        for token, endpoint, bucket in cases:
            with self.subTest(token_type=type(token).__name__, endpoint=endpoint, bucket=bucket):
                opener = Opener()
                with self.assertRaises(mobile.MobileTokenError):
                    mobile.settings_from_user_token(token, endpoint, bucket, opener=opener)
                self.assertEqual(opener.calls, [])

    def test_invalid_response_schema_status_and_id_are_rejected(self):
        cases = [[], None, {}, {"success": False, "result": ACTIVE["result"]},
                 {"success": 1, "result": ACTIVE["result"]},
                 {"success": True, "result": []},
                 {"success": True, "result": {"id": TOKEN_ID, "status": "disabled"}},
                 {"success": True, "result": {"id": TOKEN_ID, "active": True}},
                 {"success": True, "result": {"id": "wrong", "status": "active"}},
                 {"success": True, "result": {"id": 123, "status": "active"}}]
        for payload in cases:
            with self.subTest(payload=payload):
                opener = Opener(payload)
                with self.assertRaises(mobile.MobileTokenError) as captured:
                    self.settings(opener)
                self.assertEqual(str(captured.exception), mobile._VERIFY_FAILED)
                self.assertTrue(opener.responses[0].closed)

    def test_oversized_invalid_json_and_invalid_http_status_are_rejected(self):
        for opener in (Opener(body=b" " * (mobile.VERIFY_LIMIT + 1)),
                       Opener(body=TOKEN.encode()), Opener(body=b"\xff"),
                       Opener(status=403), Opener(status=302)):
            with self.subTest(status=opener.status, size=len(opener.body)):
                with self.assertRaises(mobile.MobileTokenError) as captured:
                    self.settings(opener)
                self.assertNotIn(TOKEN, str(captured.exception))
                self.assertTrue(opener.responses[0].closed)

    def test_http_errors_are_closed_and_do_not_expose_response_or_token(self):
        body = io.BytesIO(TOKEN.encode())
        error = urllib.error.HTTPError(mobile.VERIFY_URL, 403, TOKEN, {}, body)
        with self.assertRaises(mobile.MobileTokenError) as captured:
            self.settings(Opener(error=error))
        self.assertTrue(body.closed)
        self.assertNotIn(TOKEN, str(captured.exception))
        rendered = "".join(traceback.format_exception(captured.exception))
        self.assertNotIn(TOKEN, rendered)

    def test_transport_failure_does_not_expose_exception_or_token(self):
        with self.assertRaises(mobile.MobileTokenError) as captured:
            self.settings(Opener(error=urllib.error.URLError(TOKEN)))
        self.assertEqual(str(captured.exception), mobile._VERIFY_FAILED)
        self.assertTrue(captured.exception.__suppress_context__)

    def test_redirect_handler_rejects_cross_origin_location_without_second_request(self):
        handler = RedirectHTTPSHandler()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                             mobile._NoRedirect(), handler)
        with self.assertRaises(mobile.MobileTokenError):
            self.settings(opener)
        self.assertEqual(len(handler.calls), 1)
        self.assertEqual(handler.calls[0].full_url, mobile.VERIFY_URL)
        self.assertEqual(handler.calls[0].get_header("Authorization"), "Bearer " + TOKEN)
        self.assertTrue(handler.body.closed)

    def test_mobile_smoke_roundtrip_and_conflict_use_derived_credentials(self):
        memory = MemoryClient()
        received = []

        def factory(settings):
            received.append(settings)
            return memory, settings["TILBUDSJEGER_R2_BUCKET"]

        report = mobile.run_mobile_smoke(self.environ(), opener=Opener(), client_factory=factory)
        self.assertEqual(received[0]["TILBUDSJEGER_R2_ACCESS_KEY_ID"], TOKEN_ID)
        self.assertEqual(received[0]["TILBUDSJEGER_R2_SECRET_ACCESS_KEY"],
                         hashlib.sha256(TOKEN.encode()).hexdigest())
        self.assertEqual(report["verified_roundtrip"], "pass")
        self.assertEqual(report["writer_successes"], 1)
        self.assertEqual(report["writer_conflicts"], 1)
        self.assertRegex(report["prefix"], r"^r2-smoke/123456/[0-9a-f]{32}$")
        self.assertEqual(len(memory.objects), 7)
        self.assertTrue(all(key.startswith(report["prefix"] + "/") for key in memory.objects))
        output = json.dumps(report)
        for sensitive in (TOKEN, TOKEN_ID, ENDPOINT, BUCKET, received[0]["TILBUDSJEGER_R2_SECRET_ACCESS_KEY"]):
            self.assertNotIn(sensitive, output)

    def test_each_smoke_gets_own_prefix_without_environment_changes(self):
        before = dict(os.environ)
        memory = MemoryClient()
        factory = lambda settings: (memory, BUCKET)
        first = mobile.run_mobile_smoke(self.environ(), opener=Opener(), client_factory=factory)
        second = mobile.run_mobile_smoke(self.environ(), opener=Opener(), client_factory=factory)
        self.assertNotEqual(first["prefix"], second["prefix"])
        self.assertEqual(len(memory.objects), 14)
        self.assertEqual(dict(os.environ), before)

    def test_invalid_run_id_stops_before_verification(self):
        for run_id in ("../escape", " ", "1" * 129, None):
            with self.subTest(run_id=run_id):
                opener = Opener()
                with self.assertRaises(mobile.MobileTokenError):
                    mobile.run_mobile_smoke(self.environ(GITHUB_RUN_ID=run_id), opener=opener)
                self.assertEqual(opener.calls, [])

    def test_client_is_closed_on_smoke_failure(self):
        memory = MemoryClient()
        memory.close = Mock()
        with patch.object(mobile, "run_smoke", side_effect=RuntimeError(TOKEN)):
            with self.assertRaises(RuntimeError):
                mobile.run_mobile_smoke(self.environ(), opener=Opener(),
                                        client_factory=lambda settings: (memory, BUCKET))
        memory.close.assert_called_once_with()

    def test_main_suppresses_sensitive_exception_details_and_traceback_context(self):
        for error in (mobile.MobileTokenError(TOKEN), mobile.R2ConfigurationError(TOKEN),
                      RuntimeError(TOKEN)):
            with self.subTest(error_type=type(error).__name__):
                output = io.StringIO()
                with patch.object(mobile, "run_mobile_smoke", side_effect=error):
                    with redirect_stdout(output), redirect_stderr(output):
                        with self.assertRaises(SystemExit) as captured:
                            mobile.main()
                rendered = output.getvalue() + "".join(traceback.format_exception(captured.exception))
                self.assertNotIn(TOKEN, rendered)
                self.assertNotIn(ENDPOINT, rendered)
                self.assertTrue(captured.exception.__suppress_context__)

    def test_main_prints_only_safe_report(self):
        report = {"scope": "isolated_r2_test", "verified_roundtrip": "pass",
                  "prefix": "r2-smoke/local/" + "c" * 32}
        output = io.StringIO()
        with patch.object(mobile, "run_mobile_smoke", return_value=report), redirect_stdout(output):
            mobile.main()
        self.assertEqual(json.loads(output.getvalue()), report)
        self.assertNotIn(TOKEN, output.getvalue())


if __name__ == "__main__":
    unittest.main()
