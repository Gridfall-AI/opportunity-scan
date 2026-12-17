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

# Query names whose values are credentials. Error text keeps the name and
# drops the value.
_KEY_PARAMS = {"api_key", "api-key", "apikey"}


def sam_hosts(profile) -> set[str]:
    """Hosts the profile already trusts for SAM.gov, plus the public API host."""
    hosts = {"api.sam.gov"}
    bases = [profile.api.get("sam_base")]
    bases.extend(profile.api.get("sam_base_candidates") or [])
    for base in bases:
        if not base:
            continue
        host = urllib.parse.urlsplit(str(base)).hostname
        if host:
            hosts.add(host.lower())
    return hosts


def _secret_pairs(text: str) -> tuple[list[tuple[str, str]], list[str], bool]:
    cleaned = []
    values = []
    changed = False
    for name, value in urllib.parse.parse_qsl(text, keep_blank_values=True):
        if name.lower() in _KEY_PARAMS:
            cleaned.append((name, "REDACTED"))
            if value:
                values.append(value)
            changed = True
        else:
            cleaned.append((name, value))
    return cleaned, values, changed


def _key_values(url: str) -> list[str]:
    """Key values in the query or the fragment.

    A fragment such as #summary sits in the middle of a naively concatenated
    URL, so api_key can land after the # and never appear in the query.
    """
    parts = urllib.parse.urlsplit(url)
    values = []
    for component in (parts.query, parts.fragment):
        _, found, _ = _secret_pairs(component)
        values.extend(found)
    return values


def _with_params(url: str, params: dict) -> str:
    """Add query parameters without disturbing a fragment."""
    parts = urllib.parse.urlsplit(url)
    pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    for name, value in params.items():
        pairs.append((str(name), "" if value is None else str(value)))
    query = urllib.parse.urlencode(pairs)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def _scrub(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        if not secret:
            continue
        for variant in (secret, urllib.parse.quote(secret, safe=""), urllib.parse.quote_plus(secret)):
            if variant:
                text = text.replace(variant, "REDACTED")
    return text


def redact_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    query_pairs, _, query_changed = _secret_pairs(parts.query)
    _, _, fragment_changed = _secret_pairs(parts.fragment)
    if not query_changed and not fragment_changed:
        return url
    query = urllib.parse.urlencode(query_pairs) if query_changed else parts.query
    fragment = parts.fragment
    if fragment_changed:
        fragment_pairs, _, _ = _secret_pairs(parts.fragment)
        fragment = urllib.parse.urlencode(fragment_pairs)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, query, fragment))


class HttpError(RuntimeError):
    def __init__(self, status: int, url: str, body: str = "", *, secret: str | None = None):
        secrets = _key_values(url)
        if secret:
            secrets.append(secret)
        self.status = status
        self.url = redact_url(url)
        self.body = _scrub(body or "", secrets)
        message = _scrub(f"HTTP {status} for {self.url}: {self.body[:200]}", secrets)
        super().__init__(message)


def require_sam_destination(url: str, profile) -> None:
    """Attach the SAM.gov key only to an https host the profile already names."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if (
        parts.scheme != "https"
        or parts.username
        or parts.password
        or not host
        or host not in sam_hosts(profile)
    ):
        raise HttpError(0, url, "refusing to send the SAM.gov API key to this destination")


class _PinnedRedirect(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only when the new URL is also an allowed SAM host."""

    def __init__(self, hosts: set[str]):
        super().__init__()
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urllib.parse.urlsplit(newurl)
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or parts.username or parts.password or host not in self.hosts:
            raise HttpError(code, newurl, "refusing to follow a redirect with the SAM.gov API key")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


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
             body: dict | None = None, user_agent: str | None = None,
             allowed_hosts: set[str] | None = None) -> tuple[int, str]:
        if params:
            # Merge into the query. Concatenating onto the raw string puts the
            # key after a #fragment, which both mis-addresses the request and
            # leaves the key outside the query redaction.
            url = _with_params(url, params)
        data = json.dumps(body).encode() if body is not None else None
        headers = {"User-Agent": user_agent or self.user_agent, "Accept": "application/json"}
        if data:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            if allowed_hosts is None:
                response = urllib.request.urlopen(req, timeout=self.timeout)
            else:
                opener = urllib.request.build_opener(_PinnedRedirect(allowed_hosts))
                response = opener.open(req, timeout=self.timeout)
            with response as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")
        except urllib.error.URLError as exc:
            # Drop the cause. Its text can repeat the URL, and that URL holds the key.
            raise HttpError(0, url, str(exc.reason)) from None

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

        allowed_hosts = None
        if source == "sam":
            if not self.api_key:
                raise HttpError(0, url, "no SAM.gov API key configured — run './scan status'")
            require_sam_destination(url, self.profile)
            allowed_hosts = sam_hosts(self.profile)

        if meter:
            limit = int(self.profile.budget.get(f"{source}_daily_requests", 10))
            self.store.spend(source, limit)

        send_params = dict(params or {})
        if source == "sam":
            send_params["api_key"] = self.api_key

        last: tuple[int, str] = (0, "")
        for attempt in range(retries + 1):
            status, text = self._raw(method, url, params=send_params, body=body,
                                      user_agent=user_agent, allowed_hosts=allowed_hosts)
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
        secret = self.api_key if source == "sam" else None
        if status == 429:
            raise HttpError(status, url, "rate limited — the daily allowance is likely exhausted",
                            secret=secret)
        if status == 404 and source == "sam":
            raise HttpError(
                status, url,
                "empty 404 from the SAM.gov gateway. A missing or invalid api_key "
                "fails closed this way. Check the key, then run './scan doctor'.",
                secret=secret,
            )
        raise HttpError(status, url, text, secret=secret)
