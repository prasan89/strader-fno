"""Token/API-wide Upstox quota coordination shared with the SLO data client.

Only token hashes are stored. The module is stdlib-only and may be loaded through
SLO's existing shared-repository path, without importing SFNO's credentials.
"""

import hashlib
import math
import sqlite3
import time
from pathlib import Path


def category(path):
    path = path.split("?", 1)[0]
    if "/historical-candle/intraday/" in path:
        return "historical-intraday"
    if "/historical-candle/" in path:
        return "historical"
    if "/market-quote/" in path:
        return path.split("/market-quote/", 1)[1]
    return path


class Cooldown(RuntimeError):
    def __init__(self, retry_after):
        self.retry_after = max(1, math.ceil(retry_after))
        super().__init__(f"Upstox rate limit cooldown ({self.retry_after}s)")


class RateLimiter:
    # Headroom below documented 50/s, 500/min, 2000/30min standard API quotas.
    limits = ((1, 40), (60, 400), (1800, 1800))

    def __init__(self, token, path=None, *, clock=time.time):
        self.key = hashlib.sha256(token.encode()).hexdigest()
        self.path = (
            Path(path)
            if path
            else Path(__file__).resolve().parents[2] / "state/upstox-quota.sqlite3"
        )
        self.clock = clock

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS requests (token TEXT, api TEXT, instant REAL);
            CREATE INDEX IF NOT EXISTS quota_requests ON requests(token,api,instant);
            CREATE TABLE IF NOT EXISTS cooldowns (
                token TEXT, api TEXT, until REAL, failures INTEGER,
                PRIMARY KEY(token,api)
            );
        """)
        return db

    def acquire(self, path):
        api = category(path)
        now = self.clock()
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM requests WHERE instant<=?", (now - 1800,))
            row = db.execute(
                "SELECT until FROM cooldowns WHERE token=? AND api=?", (self.key, api)
            ).fetchone()
            wait = max(0, row[0] - now) if row else 0
            for seconds, limit in self.limits:
                rows = db.execute(
                    "SELECT instant FROM requests WHERE token=? AND api=? AND instant>? ORDER BY instant",
                    (self.key, api, now - seconds),
                ).fetchall()
                if len(rows) >= limit:
                    wait = max(wait, rows[len(rows) - limit][0] + seconds - now)
            if wait > 0:
                db.commit()
                raise Cooldown(wait)
            db.execute("INSERT INTO requests VALUES (?,?,?)", (self.key, api, now))
            db.commit()
        finally:
            db.close()

    def limited(self, path, retry_after=None):
        api = category(path)
        now = self.clock()
        db = self._connect()
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT until,failures FROM cooldowns WHERE token=? AND api=?",
                    (self.key, api),
                ).fetchone()
                failures = (row[1] if row else 0) + 1
                try:
                    delay = float(retry_after)
                    if not math.isfinite(delay) or delay <= 0:
                        raise ValueError
                except (TypeError, ValueError):
                    delay = min(1800, 60 * 2 ** min(failures - 1, 5))
                until = max(row[0] if row else 0, now + delay)
                db.execute(
                    "INSERT OR REPLACE INTO cooldowns VALUES (?,?,?,?)",
                    (self.key, api, until, failures),
                )
                return until - now
        finally:
            db.close()

    def succeeded(self, path):
        db = self._connect()
        try:
            with db:
                db.execute(
                    "UPDATE cooldowns SET failures=0 WHERE token=? AND api=? AND until<=?",
                    (self.key, category(path), self.clock()),
                )
        finally:
            db.close()
