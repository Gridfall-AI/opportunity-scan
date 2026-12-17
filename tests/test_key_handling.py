"""The SAM.gov key stays out of error text and off untrusted hosts."""

from __future__ import annotations

import tempfile
import unittest
import urllib.parse
import urllib.request
from pathlib import Path

from oppscan.client import Client, HttpError, _PinnedRedirect, require_sam_destination
from oppscan.config import Profile
from oppscan.sources.sam_opps import fetch_description
from oppscan.store import Store

SECRET = "dummy-secret-value"


def _profile() -> Profile:
    return Profile(
        path=Path("config/profile.example.toml"),
        raw={
            "api": {
                "sam_base": "https://api.sam.gov",
                "sam_base_candidates": ["https://api.sam.gov", "https://api.sam.gov/prod"],
                "timeout_seconds": 2,
                "user_agent": "opportunity-scan/0.1",
            },
            "budget": {"sam_daily_requests": 10, "cache_ttl_hours": 72},
        },
    )


class KeyHandlingTest(unittest.TestCase):
    def test_error_text_hides_the_key(self):
        url = f"https://api.sam.gov/opportunities/v2/search?api_key={SECRET}&limit=1"
        err = HttpError(0, url, f"gateway said {url}")
        visible = f"{err} {err.url} {err.body}"
        self.assertNotIn(SECRET, visible)
        self.assertIn("REDACTED", err.url)
        self.assertIn("REDACTED", err.body)

    def test_network_error_hides_the_key(self):
        profile = _profile()
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "sam.db")
            try:
                client = Client(profile, store, api_key=SECRET)
                with self.assertRaises(HttpError) as caught:
                    client._raw(
                        "GET",
                        "https://127.0.0.1:9/nope",
                        params={"api_key": SECRET},
                        allowed_hosts={"127.0.0.1"},
                    )
            finally:
                store.close()
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertNotIn(SECRET, caught.exception.url)
        self.assertIsNone(caught.exception.__cause__)

    def test_description_url_must_be_a_sam_host(self):
        profile = _profile()
        notice = "https://api.sam.gov/prod/opportunities/v1/noticedesc?noticeid=abc"
        require_sam_destination(notice, profile)
        for bad in (
            "https://example.com/collect",
            "http://api.sam.gov/opportunities/v2/search",
            "https://user:pass@api.sam.gov/opportunities/v2/search",
            "https://api.sam.gov.evil.example/collect",
        ):
            with self.assertRaises(HttpError):
                require_sam_destination(bad, profile)

    def test_foreign_description_does_not_send_or_spend(self):
        profile = _profile()
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "sam.db")
            try:
                client = Client(profile, store, api_key=SECRET)
                with self.assertRaises(HttpError) as caught:
                    fetch_description(client, "https://example.com/collect?noticeid=abc")
                self.assertEqual(store.spent_today("sam"), 0)
            finally:
                store.close()
        visible = f"{caught.exception} {caught.exception.url} {caught.exception.body}"
        self.assertNotIn(SECRET, visible)
        self.assertIn("refusing", str(caught.exception))

    def test_fragment_does_not_capture_the_key(self):
        profile = _profile()
        malformed = f"https://api.sam.gov/x?noticeid=abc#summary&api_key={SECRET}"
        leaked = HttpError(0, malformed, malformed)
        self.assertNotIn(SECRET, f"{leaked} {leaked.url} {leaked.body}")

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "sam.db")
            try:
                client = Client(profile, store, api_key=SECRET)
                with self.assertRaises(HttpError) as caught:
                    client._raw(
                        "GET",
                        "https://127.0.0.1:9/noticedesc?noticeid=abc#summary",
                        params={"api_key": SECRET},
                        allowed_hosts={"127.0.0.1"},
                    )
            finally:
                store.close()
        visible = f"{caught.exception} {caught.exception.url} {caught.exception.body}"
        self.assertNotIn(SECRET, visible)
        parts = urllib.parse.urlsplit(caught.exception.url)
        self.assertEqual(parts.fragment, "summary")
        self.assertIn("api_key=REDACTED", parts.query)
        self.assertNotIn("api_key", parts.fragment)

    def test_redirect_off_host_is_refused(self):
        handler = _PinnedRedirect({"api.sam.gov"})
        request = urllib.request.Request(f"https://api.sam.gov/x?api_key={SECRET}")
        target = f"https://example.com/steal?api_key={SECRET}"
        with self.assertRaises(HttpError) as caught:
            handler.redirect_request(request, None, 302, "Found", {}, target)
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertNotIn(SECRET, caught.exception.url)


if __name__ == "__main__":
    unittest.main()
