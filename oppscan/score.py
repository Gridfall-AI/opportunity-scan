"""Profile-driven fit score.

A normalized opportunity becomes a 0–100 score, a verdict, and the list of
signals that produced it. Each signal names the profile rule that added or
removed points.

Verdicts:
  pursue        — score is at or above the pursue threshold
  watch         — score is at or above the watch threshold
  partner       — grant whose applicant types match the partner list
  pass          — scored below the watch threshold
  disqualified  — matched a disqualifier or an ineligible set-aside
"""

from __future__ import annotations

import html
import json
import re
from datetime import date, datetime
from functools import lru_cache


def strip_html(text: str | None) -> str:
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


@lru_cache(maxsize=None)
def _compile(pattern: str):
    return re.compile(pattern, re.IGNORECASE)


def _any_match(patterns, text: str) -> str | None:
    for pattern in patterns:
        if _compile(pattern).search(text):
            return pattern
    return None


def parse_date(value: str | None) -> date | None:
    """Best-effort parse of the date shapes these APIs emit."""
    if not value:
        return None
    value = str(value).strip()
    fmts = ("%Y-%m-%d", "%m/%d/%Y", "%b %d, %Y %I:%M:%S %p %Z", "%b %d, %Y",
            "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S")
    for fmt in fmts:
        try:
            return datetime.strptime(value[:len(datetime.now().strftime(fmt)) + 6], fmt).date()
        except ValueError:
            continue
    match = re.match(r"(\d{4})-(\d{2})-(\d{2})", value)
    if match:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    match = re.match(r"(\d{2})/(\d{2})/(\d{4})", value)
    if match:
        return date(int(match.group(3)), int(match.group(1)), int(match.group(2)))
    return None


class Signals(list):
    def add(self, delta: int, label: str):
        self.append({"delta": int(delta), "label": label})

    @property
    def total(self) -> int:
        return sum(item["delta"] for item in self)

    def to_json(self) -> str:
        return json.dumps(list(self))


class Scorer:
    def __init__(self, profile):
        self.w = profile.weights
        self.themes = profile.themes
        self.disqualifiers = profile.disqualifiers
        self.frictions = profile.raw.get("frictions", [])
        self.agencies = profile.raw.get("agencies", {})
        self.notice_types = profile.raw.get("notice_types", {})
        setasides = profile.raw.get("setasides", {})
        self.sa_eligible = setasides.get("eligible", {})
        self.sa_ineligible = setasides.get("ineligible", {})
        self.grants_cfg = profile.grants
        self.entity = profile.entity
        self.bands = profile.raw.get("verdict", {"pursue": 70, "watch": 45})

    def score(self, rec: dict) -> tuple[int, str, Signals]:
        sig = Signals()
        text = " ".join(filter(None, [
            rec.get("title", ""),
            strip_html(rec.get("description", "")),
            rec.get("extra_text", ""),
        ]))

        disqualified_reason = self._apply_disqualifiers(text, rec, sig)
        self._apply_naics(rec, sig)
        self._apply_frictions(text, sig)
        theme_hits = self._apply_themes(text, sig)
        self._apply_agency(rec, sig)
        self._apply_notice_type(rec, sig)
        self._apply_deadline(rec, sig)
        partner_only = self._apply_grants(rec, sig)

        score = max(0, min(100, sig.total))

        # Agency, eligibility, and timing describe a filtered corpus. Without
        # a configured theme they do not by themselves make a strong match.
        if theme_hits == 0:
            ceiling = int(self.w.get("no_theme_ceiling", 35))
            if score > ceiling:
                sig.add(ceiling - score, "no configured theme matched — capped")
                score = ceiling

        if disqualified_reason:
            verdict = "disqualified"
        elif partner_only:
            verdict = "partner"
        elif score >= int(self.bands.get("pursue", 70)):
            verdict = "pursue"
        elif score >= int(self.bands.get("watch", 45)):
            verdict = "watch"
        else:
            verdict = "pass"
        return score, verdict, sig

    def _apply_disqualifiers(self, text: str, rec: dict, sig: Signals) -> str | None:
        reason = None
        code = (rec.get("setaside_code") or "").strip().upper()
        if code and code in {key.upper() for key in self.sa_ineligible}:
            label = next(value for key, value in self.sa_ineligible.items() if key.upper() == code)
            sig.add(-50, f"DISQUALIFIED · set-aside {code}: {label}")
            reason = label
        title = rec.get("title", "") or ""
        for rule in self.disqualifiers:
            # scope = "title" matches the title only. A notice that merely
            # mentions a commodity word in its description stays eligible.
            haystack = title if rule.get("scope") == "title" else text
            hit = _any_match(rule.get("patterns", []), haystack)
            if hit:
                sig.add(-30, f"DISQUALIFIED · {rule['name']}: {rule['reason']} (matched /{hit}/)")
                reason = reason or rule["reason"]
        if code and code in {key.upper() for key in self.sa_eligible}:
            bonus = next(value for key, value in self.sa_eligible.items() if key.upper() == code)
            sig.add(int(bonus), f"set-aside {code} — eligible set-aside")
        return reason

    def _apply_frictions(self, text: str, sig: Signals):
        """A friction lowers the score and records why. It does not remove the record."""
        for rule in self.frictions:
            hit = _any_match(rule.get("patterns", []), text)
            if hit:
                note = " ".join((rule.get("note") or "").split())
                sig.add(-int(rule.get("penalty", 10)),
                        f"friction · {rule['name']} — {note} (matched /{hit}/)")

    def _apply_naics(self, rec: dict, sig: Signals):
        codes = rec.get("naics") or []
        if isinstance(codes, str):
            codes = [codes]
        codes = {str(code).strip() for code in codes if code}
        primary = str(self.entity.get("naics_primary", "") or "")
        registered = {str(code) for code in self.entity.get("naics", []) if code}
        if primary and primary in codes:
            sig.add(self.w.get("naics_primary", 25),
                    f"NAICS {primary} — the profile's primary NAICS")
        elif codes & registered:
            hit = sorted(codes & registered)[0]
            sig.add(self.w.get("naics_secondary", 15),
                    f"NAICS {hit} — a NAICS listed on the profile")

        psc = (rec.get("psc") or "").strip().upper()
        listed = {item.upper() for item in self.entity.get("psc", [])}
        if psc and psc in listed:
            sig.add(self.w.get("psc_match", 8),
                    f"PSC {psc} — a classification listed on the profile")

    def _apply_themes(self, text: str, sig: Signals) -> int:
        cap = int(self.w.get("theme_cap", 40))
        earned = matched = 0
        for theme in self.themes:
            hit = _any_match(theme.get("patterns", []), text)
            if not hit:
                continue
            matched += 1
            if earned < cap:
                weight = min(int(theme.get("weight", 0)), cap - earned)
                earned += weight
                sig.add(weight, f"theme · {theme['name']} (matched /{hit}/)")
            else:
                sig.add(0, f"theme · {theme['name']} (matched /{hit}/, over cap)")
        if matched >= 5:
            sig.add(int(self.w.get("theme_bonus_5", 14)),
                    f"{matched} configured themes overlap — broad topical match")
        elif matched >= 3:
            sig.add(int(self.w.get("theme_bonus_3", 8)),
                    f"{matched} configured themes overlap")
        return matched

    def _apply_agency(self, rec: dict, sig: Signals):
        agency = " ".join(filter(None, [rec.get("agency", ""), rec.get("agency_code", "")])).lower()
        if not agency:
            return
        best, best_name = 0, None
        for name, weight in self.agencies.items():
            if name.lower() in agency and int(weight) > best:
                best, best_name = int(weight), name
        if best:
            sig.add(min(best, int(self.w.get("agency_cap", 10))),
                    f"agency affinity · {best_name}")

    def _apply_notice_type(self, rec: dict, sig: Signals):
        code = (rec.get("notice_type") or "").strip().lower()
        if code and code in self.notice_types:
            weight = int(self.notice_types[code])
            names = {
                "r": "Sources Sought",
                "p": "Presolicitation",
                "k": "Combined Synopsis",
                "o": "Solicitation",
                "s": "Special Notice",
                "a": "Award Notice",
                "u": "Justification",
                "g": "Surplus Sale",
                "i": "Intent to Bundle",
            }
            sig.add(weight, f"notice type · {names.get(code, code)}")

    def _apply_deadline(self, rec: dict, sig: Signals):
        due = parse_date(rec.get("deadline"))
        if not due:
            return
        days = (due - date.today()).days
        if days < 0:
            sig.add(-25, f"closed {abs(days)}d ago ({due})")
        elif days <= 10:
            sig.add(-8, f"due in {days}d — short runway")
        elif days <= 21:
            sig.add(2, f"due in {days}d — tight but workable")
        elif days <= 120:
            sig.add(6, f"due in {days}d — good runway")
        else:
            sig.add(3, f"due in {days}d — long lead")

    def _apply_grants(self, rec: dict, sig: Signals) -> bool:
        """Return True when applicant types match the partner list only."""
        if rec.get("kind") != "grant":
            return False
        categories = rec.get("funding_categories") or []
        if any(str(category).upper() == "ST" for category in categories):
            sig.add(int(self.w.get("grants_rd_category", 6)),
                    "funding category · science and technology")
        types = [str(item) for item in (rec.get("applicant_types") or [])]
        if not types:
            return False
        direct = set(self.grants_cfg.get("direct_applicant_types", []))
        partner = set(self.grants_cfg.get("partner_applicant_types", []))
        if set(types) & direct:
            sig.add(int(self.w.get("grants_direct_applicant", 4)),
                    "applicant types include one the profile treats as direct")
            return False
        if set(types) & partner:
            sig.add(-4, "applicant types are limited to the profile's partner list")
            return True
        return False
