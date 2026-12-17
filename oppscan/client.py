"""Budget-aware, cache-first HTTP client. Standard library only.

Each metered call counts against a daily budget in SQLite. A cache hit does
not. The API key is added to the outgoing request and left out of the cache
key, so the key is never written into the database.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request

from .store import Store


class HttpError(RuntimeError):
    def __init__(self, status: int, url: str, body: str = ""):
        self.status = status
        self.url = url
        self.body = body
        super().__init__(f"HTTP {status} for {url}: {body[:200]}")


class Client:
    def __init__(self, profile, store: Store, *, api_key: str | None = None,
                 force_refresh: bool = False, verbose: bool = False):
        self.profile = profile
        self.store = store
        self.api_key = api_key
        self.force_refresh = force_refresh
        self.verbose = verbose
        api = profile.api
        self.timeout = int(api.get("timeout_seconds", 45))
        self.user_agent = api.get("user_agent", "opportunity-scan/0.1")
        self.ttl = float(profile.budget.get("cache_ttl_hours", 72))

    def _raw(self, method: str, url: str, *, params: dict | None = None,
             body: dict | None = None, user_agent: str | None = None) -> tuple[int, str]:
        if params:
            # A description field may already be a full URL with a query string.
            # Appending "?" to that URL makes a second question mark and the
            # gateway answers with an empty 404.
            sep = "&" if urllib.parse.urlparse(url).query else "?"
            url = f"{url}{sep}{urllib.parse.urlencode(params)}"
        data = json.dumps(body).encode() if body is not None else None
        headers = {"User-Agent": user_agent or self.user_agent, "Accept": "application/json"}
        if data:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")
        except urllib.error.URLError as exc:
            raise HttpError(0, url, str(exc.reason)) from exc

    def fetch(self, source: str, url: str, *, params: dict | None = None,
              body: dict | None = None, method: str = "GET",
              meter: bool = True, ttl_hours: float | None = None,
              retries: int = 2, user_agent: str | None = None) -> dict:
        """Fetch JSON, cache-first. `source` selects the budget pool."""
        cache_payload = {"params": params or {}, "body": body or {}, "method": method}
        key = self.store.cache_key(url, cache_payload)
        ttl = self.ttl if ttl_hours is None else ttl_hours

        if not self.force_refresh:
            hit = self.store.cache_get(key, ttl)
            if hit is not None:
                if self.verbose:
                    print(f"  cache hit  {source}  {url}")
                return json.loads(hit["body"])

        if meter:
            limit = int(self.profile.budget.get(f"{source}_daily_requests", 10))
            self.store.spend(source, limit)

        send_params = dict(params or {})
        if source == "sam":
            if not self.api_key:
                raise HttpError(0, url, "no SAM.gov API key configured — run './scan status'")
            send_params["api_key"] = self.api_key

        last: tuple[int, str] = (0, "")
        for attempt in range(retries + 1):
            status, text = self._raw(method, url, params=send_params, body=body,
                                      user_agent=user_agent)
            last = (status, text)
            if status == 200:
                self.store.cache_put(key, source, url, status, text)
                if self.verbose:
                    print(f"  fetched    {source}  {url}")
                return json.loads(text)
            if status in (429, 503) and attempt < retries:
                wait = 2 ** attempt * 3
                if self.verbose:
                    print(f"  {status} — backing off {wait}s")
                time.sleep(wait)
                continue
            break

        status, text = last
        if status == 429:
            raise HttpError(status, url, "rate limited — the daily allowance is likely exhausted")
        if status == 404 and source == "sam":
            raise HttpError(
                status, url,
                "empty 404 from the SAM.gov gateway. A missing or invalid api_key "
                "fails closed this way. Check the key, then run './scan doctor'.",
            )
        raise HttpError(status, url, text)
