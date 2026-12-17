"""Grants.gov search of open funding notices.

The public search needs no API key. Assistance listings on SAM.gov are the
program catalog, not the open notices.
"""

from __future__ import annotations

from ..score import strip_html

SEARCH_PATH = "/search2"
FETCH_PATH = "/fetchOpportunity"
DETAIL_URL = "https://grants.gov/search-results-detail/{id}"


def search(client, keyword: str, *, rows: int = 50, statuses: str = "forecasted|posted",
           agencies: str = "", start: int = 0, funding_categories: str = "",
           eligibilities: str = "") -> dict:
    url = client.profile.api["grants_base"] + SEARCH_PATH
    body = {
        "keyword": keyword,
        "rows": rows,
        "startRecordNum": start,
        "oppStatuses": statuses,
        "agencies": agencies,
        "fundingCategories": funding_categories,
        "eligibilities": eligibilities,
        "sortBy": "openDate|desc",
    }
    payload = client.fetch("grants", url, body=body, method="POST", meter=True)
    if payload.get("errorcode", 0) != 0:
        raise RuntimeError(f"Grants.gov error: {payload.get('msg')}")
    return payload.get("data", {})


def fetch_detail(client, opportunity_id) -> dict:
    url = client.profile.api["grants_base"] + FETCH_PATH
    payload = client.fetch("grants", url, body={"opportunityId": int(opportunity_id)},
                           method="POST", meter=True)
    if payload.get("errorcode", 0) != 0:
        raise RuntimeError(f"Grants.gov error: {payload.get('msg')}")
    return payload.get("data", {})


def normalize(hit: dict) -> dict:
    opp_id = str(hit.get("id"))
    return {
        "uid": f"grant:{opp_id}",
        "source": "grants.gov",
        "kind": "grant",
        "ext_id": hit.get("number") or opp_id,
        "title": hit.get("title") or "",
        "agency": hit.get("agency") or "",
        "agency_code": hit.get("agencyCode") or "",
        "naics": [],
        "psc": "",
        "setaside_code": "",
        "notice_type": "",
        "posted": hit.get("openDate") or "",
        "deadline": hit.get("closeDate") or "",
        "url": DETAIL_URL.format(id=opp_id),
        "description": "",
        "applicant_types": [],
        "funding_categories": [],
        "payload": {
            "cfda": hit.get("cfdaList", []),
            "oppStatus": hit.get("oppStatus"),
            "docType": hit.get("docType"),
            "grants_id": opp_id,
        },
    }


def merge_detail(rec: dict, detail: dict) -> dict:
    syn = detail.get("synopsis") or {}
    rec["description"] = strip_html(syn.get("synopsisDesc"))
    rec["applicant_types"] = [str(t.get("id")) for t in (syn.get("applicantTypes") or [])]
    rec["funding_categories"] = [str(c.get("id")) for c in (syn.get("fundingActivityCategories") or [])]
    rec["deadline"] = syn.get("responseDate") or rec.get("deadline") or ""
    rec["posted"] = syn.get("postingDate") or rec.get("posted") or ""
    rec.setdefault("payload", {}).update({
        "award_ceiling": syn.get("awardCeiling"),
        "award_floor": syn.get("awardFloor"),
        "cost_sharing": syn.get("costSharing"),
        "funding_instruments": [i.get("description") for i in (syn.get("fundingInstruments") or [])],
        "applicant_type_descriptions": [t.get("description") for t in (syn.get("applicantTypes") or [])],
        "contact": syn.get("agencyContactName"),
        "contact_email": syn.get("agencyContactEmail"),
        "response_date_desc": strip_html(syn.get("responseDateDesc")),
    })
    return rec
