"""SQLite persistence: HTTP cache, daily request budget, scored records,
and local decisions.

The database file is data/sam.db. It is gitignored.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import REPO_ROOT

DB_PATH = REPO_ROOT / "data" / "sam.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS http_cache (
    key        TEXT PRIMARY KEY,
    source     TEXT NOT NULL,
    url        TEXT NOT NULL,
    status     INTEGER,
    body       TEXT,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS budget (
    day    TEXT NOT NULL,
    source TEXT NOT NULL,
    count  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, source)
);

CREATE TABLE IF NOT EXISTS records (
    uid        TEXT PRIMARY KEY,
    source     TEXT NOT NULL,
    kind       TEXT NOT NULL,
    ext_id     TEXT,
    title      TEXT,
    agency     TEXT,
    naics      TEXT,
    psc        TEXT,
    setaside   TEXT,
    posted     TEXT,
    deadline   TEXT,
    url        TEXT,
    score      INTEGER,
    verdict    TEXT,
    signals    TEXT,
    payload    TEXT,
    enriched   INTEGER NOT NULL DEFAULT 0,
    first_seen TEXT NOT NULL,
    last_seen  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_records_score ON records(score DESC);
CREATE INDEX IF NOT EXISTS idx_records_kind  ON records(kind);

CREATE TABLE IF NOT EXISTS dispositions (
    uid        TEXT PRIMARY KEY,
    decision   TEXT NOT NULL,
    rationale  TEXT,
    owner      TEXT,
    decided_at TEXT NOT NULL
);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class BudgetExceeded(RuntimeError):
    pass


class Store:
    def __init__(self, path: Path | str = DB_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()

    def close(self):
        self.db.close()

    @staticmethod
    def cache_key(url: str, payload: dict | None) -> str:
        canon = json.dumps(payload or {}, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(f"{url}|{canon}".encode()).hexdigest()

    def cache_get(self, key: str, ttl_hours: float) -> sqlite3.Row | None:
        row = self.db.execute("SELECT * FROM http_cache WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        fetched = datetime.fromisoformat(row["fetched_at"])
        if datetime.now(timezone.utc) - fetched > timedelta(hours=ttl_hours):
            return None
        return row

    def cache_put(self, key: str, source: str, url: str, status: int, body: str):
        self.db.execute(
            "INSERT OR REPLACE INTO http_cache (key, source, url, status, body, fetched_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (key, source, url, status, body, utcnow()),
        )
        self.db.commit()

    def cache_stats(self) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT source, COUNT(*) AS n, MAX(fetched_at) AS newest"
            " FROM http_cache GROUP BY source ORDER BY source"
        ).fetchall()

    def spent_today(self, source: str) -> int:
        row = self.db.execute(
            "SELECT count FROM budget WHERE day = ? AND source = ?", (today(), source)
        ).fetchone()
        return row["count"] if row else 0

    def spend(self, source: str, limit: int, n: int = 1):
        used = self.spent_today(source)
        if used + n > limit:
            raise BudgetExceeded(
                f"{source}: daily budget exhausted ({used}/{limit} used today). "
                f"Cached data still works. Re-run reports freely, or raise "
                f"[budget] in config/profile.toml when the account allows it."
            )
        self.db.execute(
            "INSERT INTO budget (day, source, count) VALUES (?, ?, ?)"
            " ON CONFLICT(day, source) DO UPDATE SET count = count + ?",
            (today(), source, n, n),
        )
        self.db.commit()

    def upsert_record(self, rec: dict) -> bool:
        """Insert or update a scored record. Returns True if newly seen."""
        now = utcnow()
        existing = self.db.execute(
            "SELECT uid FROM records WHERE uid = ?", (rec["uid"],)
        ).fetchone()
        cols = ("uid source kind ext_id title agency naics psc setaside posted "
                "deadline url score verdict signals payload enriched").split()
        values = [rec.get(c) for c in cols]
        if existing:
            assignments = ", ".join(f"{c} = ?" for c in cols[1:])
            self.db.execute(
                f"UPDATE records SET {assignments}, last_seen = ? WHERE uid = ?",
                values[1:] + [now, rec["uid"]],
            )
        else:
            self.db.execute(
                f"INSERT INTO records ({', '.join(cols)}, first_seen, last_seen)"
                f" VALUES ({', '.join('?' * len(cols))}, ?, ?)",
                values + [now, now],
            )
        self.db.commit()
        return existing is None

    def get_record(self, uid: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM records WHERE uid = ?", (uid,)).fetchone()

    def find_records(self, fragment: str) -> list[sqlite3.Row]:
        like = f"%{fragment}%"
        return self.db.execute(
            "SELECT * FROM records WHERE uid LIKE ? OR ext_id LIKE ? OR title LIKE ?"
            " ORDER BY score DESC LIMIT 25",
            (like, like, like),
        ).fetchall()

    def query_records(self, *, kind: str | None = None, min_score: int = 0,
                      include_disqualified: bool = False, new_since: str | None = None,
                      limit: int = 200) -> list[sqlite3.Row]:
        # A disqualified record can score near zero. When the caller asks to
        # see those rows, the score floor must not hide them again.
        if include_disqualified:
            sql = ["SELECT * FROM records WHERE (score >= ? OR verdict = 'disqualified')"]
        else:
            sql = ["SELECT * FROM records WHERE score >= ? AND verdict != 'disqualified'"]
        args: list = [min_score]
        if kind:
            sql.append("AND kind = ?")
            args.append(kind)
        if new_since:
            sql.append("AND first_seen >= ?")
            args.append(new_since)
        sql.append("ORDER BY score DESC, deadline IS NULL, deadline ASC LIMIT ?")
        args.append(limit)
        return self.db.execute(" ".join(sql), args).fetchall()

    def unenriched(self, min_score: int, limit: int, kind: str | None = None) -> list[sqlite3.Row]:
        sql = ["SELECT * FROM records WHERE enriched = 0 AND score >= ?",
               "AND verdict != 'disqualified'"]
        args: list = [min_score]
        if kind:
            sql.append("AND kind = ?")
            args.append(kind)
        sql.append("ORDER BY score DESC LIMIT ?")
        args.append(limit)
        return self.db.execute(" ".join(sql), args).fetchall()

    def counts(self) -> dict:
        rows = self.db.execute(
            "SELECT kind, verdict, COUNT(*) AS n FROM records GROUP BY kind, verdict"
        ).fetchall()
        out: dict = {}
        for r in rows:
            out.setdefault(r["kind"], {})[r["verdict"]] = r["n"]
        return out

    def set_disposition(self, uid: str, decision: str, rationale: str | None, owner: str | None):
        self.db.execute(
            "INSERT OR REPLACE INTO dispositions (uid, decision, rationale, owner, decided_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (uid, decision, rationale, owner, utcnow()),
        )
        self.db.commit()

    def disposition(self, uid: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM dispositions WHERE uid = ?", (uid,)).fetchone()

    def register(self) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT d.*, r.title, r.agency, r.deadline, r.url, r.score, r.kind"
            " FROM dispositions d LEFT JOIN records r ON r.uid = d.uid"
            " ORDER BY d.decided_at DESC"
        ).fetchall()
