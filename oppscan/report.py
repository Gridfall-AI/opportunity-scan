"""Console and Markdown rendering."""

from __future__ import annotations

import json
from datetime import date

VERDICT_ORDER = ["pursue", "watch", "partner", "pass", "disqualified"]
VERDICT_TITLE = {
    "pursue": "Pursue — at or above the pursue threshold",
    "watch": "Watch — at or above the watch threshold",
    "partner": "Partner — applicant types are limited to the partner list",
    "pass": "Pass — below the watch threshold",
    "disqualified": "Disqualified — matched a profile rule",
}


def _fmt_deadline(value: str | None) -> str:
    if not value:
        return "—"
    return str(value)[:10]


def console(rows, *, show_signals: bool = False) -> str:
    if not rows:
        return "No records matched. Run a scan first: ./scan grants   or   ./scan contracts"
    lines = [f"{'SCORE':>5}  {'VERDICT':<12} {'DUE':<11} {'AGENCY':<22} TITLE", "-" * 118]
    for row in rows:
        title = (row["title"] or "")[:62]
        agency = (row["agency"] or "")[:22]
        lines.append(
            f"{row['score']:>5}  {row['verdict']:<12} {_fmt_deadline(row['deadline']):<11} "
            f"{agency:<22} {title}"
        )
        lines.append(f"{'':>5}  {row['uid']}  {row['url'] or ''}")
        if show_signals and row["signals"]:
            for signal in json.loads(row["signals"]):
                lines.append(f"{'':>9}{signal['delta']:+4d}  {signal['label']}")
        lines.append("")
    return "\n".join(lines)


def markdown(profile, store, rows, *, title: str, note: str = "",
             show_signals: bool = True) -> str:
    buckets: dict[str, list] = {}
    for row in rows:
        buckets.setdefault(row["verdict"], []).append(row)

    header = f"*Generated {date.today().isoformat()}"
    legal_name = (profile.entity.get("legal_name") or "").strip()
    if legal_name:
        header += f" · {legal_name}"
    primary = str(profile.entity.get("naics_primary") or "").strip()
    if primary:
        header += f" · NAICS {primary}"
    header += "*"

    md = [f"# {title}", "", header, ""]
    if note:
        md.extend([note, ""])

    counts = ", ".join(
        f"**{len(buckets.get(verdict, []))}** {verdict}"
        for verdict in VERDICT_ORDER if buckets.get(verdict)
    )
    md.append(f"Scored {len(rows)} records: {counts or 'none'}.")
    md.append("")
    md.append("Scores come from the local profile. Edit that file and run "
              "`./scan rescore` to change the ranking without spending an API request.")
    md.append("")

    if buckets.get("pursue") or buckets.get("watch") or buckets.get("partner"):
        md.extend([
            "## At a glance",
            "",
            "| Score | Verdict | Due | Agency | Opportunity |",
            "|---:|---|---|---|---|",
        ])
        for verdict in ("pursue", "watch", "partner"):
            for row in buckets.get(verdict, []):
                label = (row["title"] or "")[:70]
                link = f"[{label}]({row['url']})" if row["url"] else label
                md.append(
                    f"| {row['score']} | {row['verdict']} | {_fmt_deadline(row['deadline'])} "
                    f"| {(row['agency'] or '')[:28]} | {link} |"
                )
        md.append("")

    for verdict in VERDICT_ORDER:
        items = buckets.get(verdict)
        if not items:
            continue
        md.extend([f"## {VERDICT_TITLE[verdict]} ({len(items)})", ""])
        for row in items:
            md.extend([f"### {row['title'] or '(untitled)'}", ""])
            meta = [
                f"**Score** {row['score']}",
                f"**Verdict** `{row['verdict']}`",
                f"**Agency** {row['agency'] or '—'}",
                f"**Due** {_fmt_deadline(row['deadline'])}",
                f"**ID** `{row['ext_id'] or row['uid']}`",
            ]
            md.extend([" · ".join(meta), ""])
            if row["url"]:
                md.extend([f"<{row['url']}>", ""])
            payload = json.loads(row["payload"]) if row["payload"] else {}
            description = (payload.get("description") or "").strip()
            if description:
                clipped = description[:600] + ("…" if len(description) > 600 else "")
                md.extend([f"> {clipped}", ""])
            if show_signals and row["signals"]:
                md.extend(["<details><summary>Why it scored this way</summary>", ""])
                for signal in json.loads(row["signals"]):
                    md.append(f"- `{signal['delta']:+d}` {signal['label']}")
                md.extend(["", "</details>", ""])
            decision = store.disposition(row["uid"])
            if decision:
                md.extend([
                    f"**Decision:** `{decision['decision']}` — {decision['rationale'] or ''} "
                    f"*(recorded {decision['decided_at'][:10]})*",
                    "",
                ])
            md.extend([f'`./scan note {row["uid"]} --decision pursue --why "..."`', ""])

    md.extend([
        "---",
        "",
        "Scores reflect the local profile. They are not an eligibility determination.",
        "",
    ])
    return "\n".join(md)
