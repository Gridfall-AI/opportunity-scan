"""Command-line interface."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .client import Client, HttpError
from .config import REPO_ROOT, ConfigError, load_profile, redact, resolve_api_key
from .report import console, markdown
from .score import Scorer
from .sources import grants_gov, sam_opps
from .store import BudgetExceeded, Store

REPORTS_DIR = REPO_ROOT / "reports"


def persist(store: Store, scorer: Scorer, rec: dict) -> tuple[bool, int, str]:
    score, verdict, signals = scorer.score(rec)
    row = {
        "uid": rec["uid"],
        "source": rec.get("source", ""),
        "kind": rec.get("kind", ""),
        "ext_id": rec.get("ext_id", ""),
        "title": rec.get("title", ""),
        "agency": rec.get("agency", ""),
        "naics": ",".join(rec.get("naics") or []),
        "psc": rec.get("psc", ""),
        "setaside": rec.get("setaside_code", ""),
        "posted": rec.get("posted", ""),
        "deadline": rec.get("deadline", ""),
        "url": rec.get("url", ""),
        "score": score,
        "verdict": verdict,
        "signals": signals.to_json(),
        "payload": json.dumps(rec),
        "enriched": 1 if rec.get("_enriched") else 0,
    }
    is_new = store.upsert_record(row)
    return is_new, score, verdict


def summarize(label: str, seen: int, new: int, kept: int):
    print(f"{label}: {seen} scanned · {new} new · {kept} scored pursue, watch, or partner")


def _keep_enriched(store: Store, rec: dict) -> dict:
    existing = store.get_record(rec["uid"])
    if existing and existing["enriched"]:
        old = json.loads(existing["payload"])
        rec["description"] = old.get("description", "")
        rec["_enriched"] = True
    return rec


def cmd_status(args, profile, store):
    key, source = resolve_api_key(args.api_key, allow_keyvault=not args.no_keyvault)
    entity = profile.entity
    naics = [str(code) for code in entity.get("naics", []) if code]
    primary = str(entity.get("naics_primary") or "").strip()
    print(f"profile        {profile.path}")
    print(f"organization   {entity.get('legal_name') or '(unset)'}")
    if primary or naics:
        extra = ", ".join(code for code in naics if code != primary)
        line = primary or "(none)"
        if extra:
            line += f" (primary), {extra}"
        print(f"naics          {line}")
    print(f"database       {store.path}")
    print()
    print(f"SAM.gov key    {redact(key)}  [{source}]")
    if not key:
        print("               No key yet. Create a public API key in the SAM.gov")
        print("               account, then put SAM_API_KEY in .env.")
        print("               Grants.gov commands work without a key.")
        print("               Optional: set both SAM_KEYVAULT_NAME and")
        print("               SAM_KEYVAULT_SECRET to read the key from Azure Key Vault.")
    print()
    print("daily request budget (UTC day)")
    for src in ("sam", "grants"):
        limit = int(profile.budget.get(f"{src}_daily_requests", 0))
        used = store.spent_today(src)
        print(f"  {src:<8} {used}/{limit} used")
    print()
    print("cache")
    rows = store.cache_stats()
    if not rows:
        print("  (empty)")
    for row in rows:
        newest = (row["newest"] or "")[:19]
        print(f"  {row['source']:<8} {row['n']:>4} responses · newest {newest}")
    print()
    print("records")
    counts = store.counts()
    if not counts:
        print("  (none — run ./scan grants or ./scan contracts)")
    for kind, verdicts in sorted(counts.items()):
        parts = ", ".join(f"{n} {verdict}" for verdict, n in sorted(verdicts.items()))
        print(f"  {kind:<9} {parts}")
    return 0


def cmd_doctor(args, profile, store):
    """Probe configured SAM.gov base URLs. Each probe spends one request."""
    key, source = resolve_api_key(args.api_key, allow_keyvault=not args.no_keyvault)
    print(f"SAM.gov key: {redact(key)} [{source}]\n")
    if not key:
        print("No key configured. See ./scan status.")
        return 1
    client = Client(profile, store, api_key=key, force_refresh=True, verbose=args.verbose)
    candidates = profile.api.get("sam_base_candidates", [profile.api["sam_base"]])
    today = date.today()
    ok = None
    for base in candidates:
        url = base.rstrip("/") + sam_opps.SEARCH_PATH
        params = {
            "postedFrom": (today - timedelta(days=7)).strftime("%m/%d/%Y"),
            "postedTo": today.strftime("%m/%d/%Y"),
            "limit": 1,
        }
        try:
            payload = client.fetch("sam", url, params=params, meter=True, ttl_hours=0)
            total = payload.get("totalRecords", "?")
            print(f"  OK    {url}  (totalRecords={total})")
            ok = ok or base
        except BudgetExceeded as exc:
            print(f"  STOP  {exc}")
            break
        except HttpError as exc:
            print(f"  FAIL  {url}  → {exc.status} {exc.body[:120]}")
    print()
    if ok:
        print(f"Working base: {ok}")
        if ok != profile.api.get("sam_base"):
            print(f'Set  sam_base = "{ok}"  in {profile.path}')
    else:
        print("No candidate responded. An empty 404 usually means the api_key is")
        print("missing, invalid, or not yet active. Confirm the key at SAM.gov")
        print("before changing the path.")
    return 0 if ok else 1


def cmd_grants(args, profile, store):
    """Grants.gov sweep. The public search needs no API key."""
    client = Client(profile, store, force_refresh=args.refresh, verbose=args.verbose)
    scorer = Scorer(profile)
    cfg = profile.grants
    categories = "" if args.all_categories else cfg.get("funding_categories", "")
    eligibilities = "" if args.any_eligibility else cfg.get("eligibilities", "")
    if categories or eligibilities:
        print(f"filters: fundingCategories={categories or 'any'} · "
              f"eligibilities={eligibilities or 'any'}")

    seen = new = kept = 0
    pending: dict[str, dict] = {}

    def collect(hits) -> int:
        for hit in hits:
            rec = grants_gov.normalize(hit)
            existing = store.get_record(rec["uid"])
            if existing and existing["enriched"]:
                rec = json.loads(existing["payload"])
                rec["_enriched"] = True
            pending[rec["uid"]] = rec
        return len(hits)

    # A lane sweep pulls the filtered corpus with an empty keyword. It runs
    # only when the profile sets lane_sweep and the user did not pass --keyword.
    if cfg.get("lane_sweep", False) and not args.no_lane and not args.keyword:
        lane_max = int(cfg.get("lane_max", 100))
        start, total = 0, None
        while start < lane_max:
            try:
                data = grants_gov.search(
                    client, "", rows=100, start=start, statuses=args.statuses,
                    funding_categories=categories, eligibilities=eligibilities,
                )
            except BudgetExceeded as exc:
                print(f"stopped: {exc}")
                break
            except (HttpError, RuntimeError) as exc:
                print(f"  ! lane sweep: {exc}")
                break
            hits = data.get("oppHits", [])
            total = data.get("hitCount", 0) if total is None else total
            seen += collect(hits)
            start += len(hits)
            if not hits or start >= total:
                break
        print(f"  {'[lane sweep]':<45} {total or 0:>5} total, {start} pulled")

    if cfg.get("partner_sweep", False) and not args.no_partner and not args.keyword:
        partner_max = int(cfg.get("partner_max", 50))
        start, total = 0, None
        while start < partner_max:
            try:
                data = grants_gov.search(
                    client, "", rows=100, start=start, statuses=args.statuses,
                    funding_categories=cfg.get("partner_categories", ""),
                    eligibilities=cfg.get("partner_eligibilities", ""),
                )
            except BudgetExceeded as exc:
                print(f"stopped: {exc}")
                break
            except (HttpError, RuntimeError) as exc:
                print(f"  ! partner sweep: {exc}")
                break
            hits = data.get("oppHits", [])
            total = data.get("hitCount", 0) if total is None else total
            seen += collect(hits)
            start += len(hits)
            if not hits or start >= total:
                break
        print(f"  {'[partner sweep]':<45} {total or 0:>5} total, {start} pulled")

    for keyword in (args.keyword or cfg.get("default_keywords", [])):
        try:
            data = grants_gov.search(
                client, keyword, rows=args.rows, statuses=args.statuses,
                funding_categories=categories, eligibilities=eligibilities,
            )
        except BudgetExceeded as exc:
            print(f"stopped: {exc}")
            break
        except (HttpError, RuntimeError) as exc:
            print(f"  ! {keyword}: {exc}")
            continue
        hits = data.get("oppHits", [])
        print(f"  {keyword:<45} {data.get('hitCount', 0):>5} total, {len(hits)} pulled")
        seen += collect(hits)

    for rec in pending.values():
        is_new, _score, verdict = persist(store, scorer, rec)
        new += 1 if is_new else 0
        kept += 1 if verdict in ("pursue", "watch", "partner") else 0

    summarize("grants.gov", seen, new, kept)

    if args.enrich:
        cap = int(args.enrich_max or profile.budget.get("grants_enrich_max", 20))
        targets = store.unenriched(args.enrich_min_score, cap, kind="grant")
        print(f"\nenriching {len(targets)} record(s) with the full synopsis…")
        for row in targets:
            rec = json.loads(row["payload"])
            grants_id = (rec.get("payload") or {}).get("grants_id")
            if not grants_id:
                continue
            try:
                detail = grants_gov.fetch_detail(client, grants_id)
            except BudgetExceeded as exc:
                print(f"  stopped: {exc}")
                break
            except (HttpError, RuntimeError) as exc:
                print(f"  ! {rec['uid']}: {exc}")
                continue
            rec = grants_gov.merge_detail(rec, detail)
            rec["_enriched"] = True
            _is_new, score, verdict = persist(store, scorer, rec)
            print(f"  {score:>3} {verdict:<13} {rec['title'][:60]}")

    print("\nNext: ./scan report --kind grant")
    return 0


def cmd_contracts(args, profile, store):
    """SAM.gov opportunity sweep. Each search spends one metered request."""
    if args.days < 0 or args.days > 365:
        print("SAM.gov rejects a postedFrom/postedTo span longer than one year.")
        return 1
    key, _source = resolve_api_key(args.api_key, allow_keyvault=not args.no_keyvault)
    if not key:
        print("No SAM.gov API key configured. See ./scan status.")
        return 1
    client = Client(profile, store, api_key=key, force_refresh=args.refresh, verbose=args.verbose)
    scorer = Scorer(profile)
    naics = args.naics or [str(code) for code in profile.entity.get("naics", []) if code]
    contracts_cfg = profile.raw.get("contracts", {})
    ptypes = args.ptype or contracts_cfg.get("default_ptypes", ["r", "p", "k", "o"])
    titles = args.title if args.title else (
        [] if args.no_titles else contracts_cfg.get("default_titles", [])
    )
    if not naics and not titles:
        print("No NAICS codes and no title terms. Add them under [entity] and")
        print("[contracts] in the profile, or pass --naics / --title.")
        return 1

    seen = new = kept = 0
    for code in naics:
        try:
            payload = sam_opps.search(
                client, days=args.days, ncode=str(code), ptypes=ptypes, limit=args.limit,
            )
        except BudgetExceeded as exc:
            print(f"stopped: {exc}")
            break
        except HttpError as exc:
            print(f"  ! NAICS {code}: {exc}")
            continue
        items = payload.get("opportunitiesData", []) or []
        print(f"  NAICS {code:<8} {payload.get('totalRecords', 0):>5} total, {len(items)} pulled")
        for item in items:
            rec = _keep_enriched(store, sam_opps.normalize(item))
            is_new, _score, verdict = persist(store, scorer, rec)
            seen += 1
            new += 1 if is_new else 0
            kept += 1 if verdict in ("pursue", "watch", "partner") else 0

    for term in titles:
        try:
            payload = sam_opps.search(
                client, days=args.days, title=term, ptypes=ptypes, limit=args.limit,
            )
        except BudgetExceeded as exc:
            print(f"stopped: {exc}")
            break
        except HttpError as exc:
            print(f"  ! title '{term}': {exc}")
            continue
        items = payload.get("opportunitiesData", []) or []
        print(f"  title {term:<26} {payload.get('totalRecords', 0):>5} total, {len(items)} pulled")
        for item in items:
            rec = _keep_enriched(store, sam_opps.normalize(item))
            is_new, _score, verdict = persist(store, scorer, rec)
            seen += 1
            new += 1 if is_new else 0
            kept += 1 if verdict in ("pursue", "watch", "partner") else 0

    summarize("sam.gov", seen, new, kept)

    if args.enrich:
        cap = int(args.enrich_max or profile.budget.get("enrich_max", 5))
        targets = store.unenriched(args.enrich_min_score, cap, kind="contract")
        print(f"\nenriching {len(targets)} record(s) with the full description (1 request each)…")
        for row in targets:
            rec = json.loads(row["payload"])
            description_url = (rec.get("payload") or {}).get("description_url")
            if not description_url:
                continue
            try:
                rec["description"] = sam_opps.fetch_description(client, description_url)
            except BudgetExceeded as exc:
                print(f"  stopped: {exc}")
                break
            except HttpError as exc:
                print(f"  ! {rec['uid']}: {exc}")
                continue
            rec["_enriched"] = True
            _is_new, score, verdict = persist(store, scorer, rec)
            print(f"  {score:>3} {verdict:<13} {rec['title'][:60]}")

    print("\nNext: ./scan report --kind contract")
    return 0


def cmd_rescore(args, profile, store):
    """Re-score every stored record against the current profile. No network."""
    scorer = Scorer(profile)
    rows = store.query_records(min_score=-1, include_disqualified=True, limit=100000)
    changed = 0
    for row in rows:
        rec = json.loads(row["payload"])
        rec["_enriched"] = bool(row["enriched"])
        _is_new, score, verdict = persist(store, scorer, rec)
        if score != row["score"] or verdict != row["verdict"]:
            changed += 1
            if args.verbose:
                print(f"  {row['score']:>3}→{score:<3} {row['verdict']:>13}→{verdict:<13} "
                      f"{(row['title'] or '')[:50]}")
    print(f"rescored {len(rows)} records · {changed} changed")
    return 0


def cmd_report(args, profile, store):
    new_since = None
    if args.new_days:
        new_since = (datetime.now(timezone.utc) - timedelta(days=args.new_days)).isoformat()
    rows = store.query_records(
        kind=args.kind,
        min_score=args.min_score,
        include_disqualified=args.show_disqualified,
        new_since=new_since,
        limit=args.limit,
    )
    if args.format == "console":
        print(console(rows, show_signals=args.signals))
        return 0

    kind_label = {"grant": "grants", "contract": "contracts"}.get(args.kind, "opportunities")
    title = f"Federal {kind_label}"
    note = f"Filtered to records first seen in the last {args.new_days} day(s)." if new_since else ""
    text = markdown(profile, store, rows, title=title, note=note, show_signals=args.signals)
    out = Path(args.out) if args.out else REPORTS_DIR / f"{date.today().isoformat()}-{args.kind or 'all'}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    print(f"wrote {out}  ({len(rows)} records)")
    return 0


def cmd_show(args, profile, store):
    row = store.get_record(args.uid)
    matches = [row] if row else store.find_records(args.uid)
    if not matches:
        print(f"no record matching {args.uid!r}")
        return 1
    if len(matches) > 1:
        print(f"{len(matches)} matches:")
        for match in matches:
            print(f"  {match['score']:>3}  {match['uid']:<28} {(match['title'] or '')[:60]}")
        return 0
    found = matches[0]
    rec = json.loads(found["payload"])
    print(f"{found['title']}\n")
    print(f"uid       {found['uid']}")
    print(f"id        {found['ext_id']}")
    print(f"kind      {found['kind']} · {found['source']}")
    print(f"agency    {found['agency']}")
    print(f"naics     {found['naics'] or '—'}   psc {found['psc'] or '—'}   "
          f"set-aside {found['setaside'] or '—'}")
    print(f"posted    {found['posted'] or '—'}   due {found['deadline'] or '—'}")
    print(f"url       {found['url']}")
    print(f"score     {found['score']}  →  {found['verdict']}")
    print()
    for signal in json.loads(found["signals"] or "[]"):
        print(f"  {signal['delta']:+4d}  {signal['label']}")
    description = (rec.get("description") or "").strip()
    if description:
        print(f"\n{description[:2000]}")
    elif not found["enriched"]:
        print("\n(no description stored — run the scan with --enrich)")
    decision = store.disposition(found["uid"])
    if decision:
        who = decision["owner"] or "unattributed"
        print(f"\ndecision  {decision['decision']} — {decision['rationale'] or ''} "
              f"({who}, {decision['decided_at'][:10]})")
    return 0


def cmd_note(args, profile, store):
    row = store.get_record(args.uid)
    if not row:
        matches = store.find_records(args.uid)
        if len(matches) != 1:
            print(f"no unique record for {args.uid!r}")
            return 1
        row = matches[0]
    store.set_disposition(row["uid"], args.decision, args.why, args.owner)
    print(f"recorded {args.decision} for {row['uid']} — {(row['title'] or '')[:60]}")
    return 0


def cmd_register(args, profile, store):
    rows = store.register()
    if not rows:
        print("No decisions recorded. Record one with:")
        print('  ./scan note <uid> --decision pursue --why "..."')
        return 0
    print(f"{'DECISION':<12} {'DUE':<11} {'SCORE':>5}  TITLE")
    print("-" * 100)
    for row in rows:
        score = row["score"] if row["score"] is not None else 0
        print(f"{row['decision']:<12} {(row['deadline'] or '—')[:10]:<11} "
              f"{score:>5}  {(row['title'] or row['uid'])[:60]}")
        if row["rationale"]:
            print(f"{'':<12} {row['rationale'][:88]}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scan",
        description="Scan public federal opportunity APIs and score the results from a local profile.",
    )
    parser.add_argument("--profile", help="path to a profile TOML file")
    parser.add_argument("--db", help="path to the sqlite database")
    parser.add_argument("--api-key", help="SAM.gov API key (overrides env, .env, and Key Vault)")
    parser.add_argument("--no-keyvault", action="store_true", help="skip the Azure Key Vault lookup")
    parser.add_argument("--refresh", action="store_true", help="bypass the response cache and spend budget")
    parser.add_argument("--verbose", "-v", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="show the profile, redacted key, budget, cache, and counts")
    status.set_defaults(func=cmd_status)

    doctor = sub.add_parser("doctor", help="probe the configured SAM.gov base URLs")
    doctor.set_defaults(func=cmd_doctor)

    grants = sub.add_parser("grants", help="scan Grants.gov (no API key needed)")
    grants.add_argument("--keyword", "-k", action="append", help="repeatable; default is the profile list")
    grants.add_argument("--rows", type=int, default=25)
    grants.add_argument("--statuses", default="forecasted|posted")
    grants.add_argument("--all-categories", action="store_true", help="drop the funding-category filter")
    grants.add_argument("--any-eligibility", action="store_true", help="drop the eligibility filter")
    grants.add_argument("--no-partner", action="store_true", help="skip the partner sweep")
    grants.add_argument("--no-lane", action="store_true", help="skip the keyword-less lane sweep")
    grants.add_argument("--enrich", action="store_true", help="fetch the full synopsis for the top hits")
    grants.add_argument("--enrich-min-score", type=int, default=6)
    grants.add_argument("--enrich-max", type=int)
    grants.set_defaults(func=cmd_grants)

    contracts = sub.add_parser("contracts", help="scan SAM.gov opportunities (needs an API key)")
    contracts.add_argument("--days", type=int, default=30, help="lookback window, at most 365 days")
    contracts.add_argument("--naics", action="append", help="repeatable; default is the profile list")
    contracts.add_argument("--ptype", action="append", help="notice-type codes, for example r p k o")
    contracts.add_argument("--title", action="append", help="title term; default is the profile list")
    contracts.add_argument("--no-titles", action="store_true", help="skip the title sweep")
    contracts.add_argument("--limit", type=int, default=25)
    contracts.add_argument("--enrich", action="store_true",
                           help="fetch full descriptions for the top hits; each fetch spends one request")
    contracts.add_argument("--enrich-min-score", type=int, default=45)
    contracts.add_argument("--enrich-max", type=int)
    contracts.set_defaults(func=cmd_contracts)

    rescore = sub.add_parser("rescore", help="re-score stored records after a profile edit")
    rescore.set_defaults(func=cmd_rescore)

    report = sub.add_parser("report", help="write a ranked report")
    report.add_argument("--kind", choices=["grant", "contract"])
    report.add_argument("--min-score", type=int, default=0)
    report.add_argument("--limit", type=int, default=200)
    report.add_argument("--new-days", type=int, help="only records first seen in the last N days")
    report.add_argument("--show-disqualified", action="store_true")
    report.add_argument("--no-signals", dest="signals", action="store_false", default=True)
    report.add_argument("--format", choices=["md", "console"], default="md")
    report.add_argument("--out", help="output path (default reports/<date>-<kind>.md)")
    report.set_defaults(func=cmd_report)

    show = sub.add_parser("show", help="show one record and its scoring trace")
    show.add_argument("uid", help="uid, external id, or a title fragment")
    show.set_defaults(func=cmd_show)

    note = sub.add_parser("note", help="record a local decision on one record")
    note.add_argument("uid")
    note.add_argument("--decision", required=True,
                      choices=["pursue", "watch", "partner", "pass", "no-bid", "submitted", "won", "lost"])
    note.add_argument("--why")
    note.add_argument("--owner", default=None)
    note.set_defaults(func=cmd_note)

    register = sub.add_parser("register", help="list recorded decisions")
    register.set_defaults(func=cmd_register)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        profile = load_profile(args.profile)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    store = Store(args.db) if args.db else Store()
    try:
        return args.func(args, profile, store)
    except BudgetExceeded as exc:
        print(f"\nbudget: {exc}", file=sys.stderr)
        return 2
    except HttpError as exc:
        print(f"\nhttp: {exc}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        return 130
    finally:
        store.close()
