"""SAM.gov Get Opportunities Public API (v2).

Every search and every description fetch costs one request against the daily
allowance. Search broad, fetch descriptions only for records worth reading,
and cache the responses.
"""

from __future__ import annotations

from datetime import date, timedelta

from ..client import require_sam_destination

SEARCH_PATH = "/opportunities/v2/search"

# The API returns human-readable notice types. Profiles score by the
# single-letter codes documented for ptype.
TYPE_TO_CODE = {
    "solicitation": "o",
    "presolicitation": "p",
    "combined synopsis/solicitation": "k",
    "sources sought": "r",
    "special notice": "s",
    "award notice": "a",
    "justification": "u",
    "justification and approval": "u",
    "sale of surplus property": "g",
    "intent to bundle requirements (dod-funded)": "i",
}


def _mmddyyyy(d: date) -> str:
    return d.strftime("%m/%d/%Y")


def search(client, *, days: int = 30, ncode: str | None = None,
           ptypes: list[str] | None = None, limit: int = 100, offset: int = 0,
           state: str | None = None, title: str | None = None,
           posted_from: str | None = None, posted_to: str | None = None) -> dict:
    """One search request. `days` is a lookback from today.

    The public API rejects a postedFrom-to-postedTo span longer than one year.
    """
    base = client.profile.api["sam_base"].rstrip("/")
    url = base + SEARCH_PATH
    today = date.today()
    params = {
        "postedFrom": posted_from or _mmddyyyy(today - timedelta(days=days)),
        "postedTo": posted_to or _mmddyyyy(today),
        "limit": min(int(limit), 1000),
        "offset": int(offset),
    }
    if ncode:
        params["ncode"] = ncode
    if ptypes:
        params["ptype"] = ",".join(ptypes)
    if state:
        params["state"] = state
    if title:
        params["title"] = title
    return client.fetch("sam", url, params=params, meter=True)


def fetch_description(client, description_url: str) -> str:
    """The search field named description is a URL, not the notice text.

    The key is attached only after the URL's host matches a SAM host named
    in the profile. The client enforces the same rule on every SAM request.
    """
    require_sam_destination(description_url, client.profile)
    payload = client.fetch("sam", description_url, meter=True)
    if isinstance(payload, dict):
        return payload.get("description") or payload.get("body") or ""
    return str(payload)


def normalize(item: dict) -> dict:
    notice_id = str(item.get("noticeId") or "")
    naics = []
    if item.get("naicsCode"):
        naics.append(str(item["naicsCode"]))
    for entry in item.get("naicsCodes") or []:
        if isinstance(entry, dict):
            naics.extend(str(c) for c in (entry.get("code") or []))
        elif entry:
            naics.append(str(entry))

    org = item.get("fullParentPathName") or ""
    agency = org.split(".")[0] if org else (item.get("departmentName") or "")
    type_name = (item.get("type") or item.get("baseType") or "").strip()

    pocs = []
    for poc in item.get("pointOfContact") or []:
        pocs.append({k: poc.get(k) for k in ("fullName", "email", "phone", "type")})

    return {
        "uid": f"contract:{notice_id}",
        "source": "sam.gov",
        "kind": "contract",
        "ext_id": item.get("solicitationNumber") or notice_id,
        "title": item.get("title") or "",
        "agency": agency,
        "agency_code": item.get("organizationCode") or "",
        "naics": naics,
        "psc": item.get("classificationCode") or "",
        "setaside_code": item.get("typeOfSetAside") or "",
        "notice_type": TYPE_TO_CODE.get(type_name.lower(), ""),
        "posted": item.get("postedDate") or "",
        "deadline": item.get("responseDeadLine") or "",
        "url": item.get("uiLink") or "",
        "description": "",
        "payload": {
            "notice_id": notice_id,
            "type": type_name,
            "set_aside_description": item.get("typeOfSetAsideDescription"),
            "org_path": org,
            "description_url": item.get("description"),
            "resource_links": item.get("resourceLinks") or [],
            "place_of_performance": item.get("placeOfPerformance"),
            "award": item.get("award"),
            "point_of_contact": pocs,
            "active": item.get("active"),
        },
    }
