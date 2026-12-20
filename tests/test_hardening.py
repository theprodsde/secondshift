"""Hardening tests: Meko transport safety + dashboard headers."""

import unittest
import urllib.error
from unittest import mock

from secondshift import meko
from secondshift.meko import MekoClient


class MekoEndpointSafetyTests(unittest.TestCase):
    def test_api_key_refused_over_nonlocal_http(self):
        with self.assertRaises(ValueError):
            MekoClient(endpoint="http://mcp.example.com/mcp", api_key="secret")

    def test_api_key_allowed_over_https(self):
        client = MekoClient(endpoint="https://mcp.example.com/mcp", api_key="secret")
        self.assertEqual(client.endpoint, "https://mcp.example.com/mcp")

    def test_api_key_allowed_on_loopback_http(self):
        for url in (
            "http://127.0.0.1:7777/mcp",
            "http://localhost:7777/mcp",
            "http://[::1]:7777/mcp",
        ):
            MekoClient(endpoint=url, api_key="secret")  # must not raise

    def test_no_key_nonlocal_http_still_allowed(self):
        MekoClient(endpoint="http://meko.test/mcp")  # fake-server tests rely on this


class _FakeResponse:
    def __init__(self, body: bytes):
        self._body = body

    def read(self, amt: int = -1) -> bytes:
        return self._body if amt < 0 else self._body[:amt]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class UrllibTransportTests(unittest.TestCase):
    def test_redirect_is_refused_not_followed(self):
        handler = meko._NoRedirectHandler()
        with self.assertRaises(urllib.error.HTTPError):
            handler.redirect_request(
                mock.Mock(), mock.Mock(), 302, "Found",
                {}, "https://evil.example/mcp",
            )

    def test_oversized_response_raises(self):
        big = b"x" * (meko.MAX_RESPONSE_BYTES + 1)
        opener = mock.Mock()
        opener.open.return_value = _FakeResponse(big)
        with (
            mock.patch.object(meko.urllib.request, "build_opener", return_value=opener),
            self.assertRaises(meko.MekoError),
        ):
            meko._urllib_transport("https://mcp.example.com/mcp", {}, b"{}")

    def test_normal_response_passes_through(self):
        opener = mock.Mock()
        opener.open.return_value = _FakeResponse(b'{"ok": true}')
        with mock.patch.object(meko.urllib.request, "build_opener", return_value=opener):
            self.assertEqual(
                meko._urllib_transport("https://mcp.example.com/mcp", {}, b"{}"),
                b'{"ok": true}',
            )


class DashboardHeaderTests(unittest.TestCase):
    def test_security_headers_present_in_cli_source(self):
        # The handler is nested in cli.dashboard(); assert the headers are
        # wired by inspecting the served response via a live loopback server
        # would need threading the blocking serve loop. Source check is the
        # pragmatic regression guard for a 3-line header add.
        import inspect

        from secondshift import cli

        source = inspect.getsource(cli.dashboard)
        self.assertIn("Content-Security-Policy", source)
        self.assertIn("X-Content-Type-Options", source)
        self.assertIn("nosniff", source)


if __name__ == "__main__":
    unittest.main()
