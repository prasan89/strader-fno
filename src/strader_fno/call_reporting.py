"""Standalone call-performance journal, vendored identically in SLO and SFNO.

Only standard-library imports: both projects can run independently. Changes to
this file must also be copied to strader_fno/call_reporting.py.
"""

import csv
import json
import time
from contextlib import nullcontext
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import RLock
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def local(timestamp):
    if isinstance(timestamp, str):
        timestamp = datetime.fromisoformat(timestamp)
    if timestamp.tzinfo is None:
        raise ValueError("Call timestamps must have a timezone")
    return timestamp.astimezone(IST)


def number(value):
    result = Decimal(str(value))
    if not result.is_finite() or result <= 0:
        raise ValueError("Prices must be finite and positive")
    return result


def percentage(change, entry):
    return float(change / entry * 100)


class CallJournal:
    def __init__(self, connection, lock=None):
        self.db = connection
        self.lock = lock or RLock()
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS generated_calls(id TEXT PRIMARY KEY,session TEXT,instrument TEXT,data TEXT);
          CREATE TABLE IF NOT EXISTS call_observations(instrument TEXT,timestamp TEXT,price TEXT,
            PRIMARY KEY(instrument,timestamp));
          CREATE TABLE IF NOT EXISTS call_bars(instrument TEXT,timestamp TEXT,data TEXT,
            PRIMARY KEY(instrument,timestamp));
          CREATE TABLE IF NOT EXISTS call_reports(session TEXT PRIMARY KEY,data TEXT);
          CREATE TABLE IF NOT EXISTS call_report_deliveries(session TEXT,part INTEGER,
            PRIMARY KEY(session,part));
          CREATE TABLE IF NOT EXISTS call_alert_deliveries(id TEXT PRIMARY KEY);
          CREATE TABLE IF NOT EXISTS call_day_ranges(instrument TEXT,session TEXT,high TEXT,low TEXT,
            PRIMARY KEY(instrument,session));
          CREATE TABLE IF NOT EXISTS call_report_revisions(session TEXT,revision TEXT,data TEXT,
            PRIMARY KEY(session,revision));
          CREATE TABLE IF NOT EXISTS call_report_revision_deliveries(session TEXT,revision TEXT,part INTEGER,
            PRIMARY KEY(session,revision,part));
        """)
        self.db.commit()

    def register(
        self,
        call_id,
        symbol,
        instrument,
        direction,
        entry,
        timestamp,
        strategy,
        *,
        notify=False,
        metadata=None,
        commit=True,
    ):
        ts = local(timestamp)
        if direction not in {"BULLISH", "BEARISH"} or not call_id or not symbol or not instrument:
            raise ValueError("Invalid call identity or direction")
        item = {
            "id": call_id,
            "symbol": symbol,
            "instrument": instrument,
            "direction": direction,
            "entry": str(number(entry)),
            "timestamp": ts.isoformat(),
            "strategy": strategy,
            "notify": notify,
            "metadata": metadata or {},
        }
        with self.lock, self.db if commit else nullcontext():
            inserted = self.db.execute(
                "INSERT OR IGNORE INTO generated_calls VALUES(?,?,?,?)",
                (call_id, str(ts.date()), instrument, json.dumps(item, allow_nan=False)),
            ).rowcount
        return bool(inserted)

    def calls(self, session=None):
        with self.lock:
            if session is None:
                rows = self.db.execute("SELECT data FROM generated_calls ORDER BY rowid")
            else:
                rows = self.db.execute(
                    "SELECT data FROM generated_calls WHERE session=? ORDER BY rowid",
                    (str(session),),
                )
            return [json.loads(row[0]) for row in rows]

    def observe(self, instrument, price, timestamp, *, commit=True, day_high=None, day_low=None):
        ts = local(timestamp)
        with self.lock, self.db if commit else nullcontext():
            self.db.execute(
                "INSERT OR IGNORE INTO call_observations VALUES(?,?,?)",
                (instrument, ts.isoformat(), str(number(price))),
            )
            if day_high is not None and day_low is not None:
                high, low = number(day_high), number(day_low)
                if high < low:
                    raise ValueError("Invalid broker day range")
                prior = self.db.execute(
                    "SELECT high,low FROM call_day_ranges WHERE instrument=? AND session=?",
                    (instrument, str(ts.date())),
                ).fetchone()
                if prior:
                    high = max(high, number(prior[0]))
                    low = min(low, number(prior[1]))
                self.db.execute(
                    "INSERT INTO call_day_ranges VALUES(?,?,?,?) ON CONFLICT(instrument,session) DO UPDATE SET high=excluded.high,low=excluded.low",
                    (instrument, str(ts.date()), str(high), str(low)),
                )

    def ingest(self, instrument, bars, as_of, minutes=1):
        """Bars are dictionaries with aware interval-start timestamps and OHLC."""
        now = local(as_of)
        with self.lock, self.db:
            for bar in bars:
                start = local(bar["timestamp"])
                if start + timedelta(minutes=minutes) > now:
                    continue
                values = {key: str(number(bar[key])) for key in ("open", "high", "low", "close")}
                if (
                    not number(values["low"])
                    <= min(number(values["open"]), number(values["close"]))
                    <= max(number(values["open"]), number(values["close"]))
                    <= number(values["high"])
                ):
                    raise ValueError("Inconsistent tracking candle")
                values["minutes"] = minutes
                self.db.execute(
                    "INSERT INTO call_bars VALUES(?,?,?) ON CONFLICT(instrument,timestamp) DO UPDATE SET data=excluded.data",
                    (instrument, start.isoformat(), json.dumps(values)),
                )

    def sessions(self):
        return [
            row[0]
            for row in self.db.execute(
                "SELECT DISTINCT session FROM generated_calls ORDER BY session"
            )
        ]

    def reported(self, session):
        row = self.db.execute(
            "SELECT data FROM call_reports WHERE session=?", (str(session),)
        ).fetchone()
        if not row:
            return False
        parts = len(json.loads(row[0])["messages"])
        delivered = self.db.execute(
            "SELECT COUNT(*) FROM call_report_deliveries WHERE session=? AND part>=0 AND part<?",
            (str(session), parts),
        ).fetchone()[0]
        return delivered == parts

    def has_frozen_report(self, session):
        return (
            self.db.execute(
                "SELECT 1 FROM call_reports WHERE session=?", (str(session),)
            ).fetchone()
            is not None
        )

    def evaluate(self, call, opening, closing):
        opening, closing = local(opening), local(closing)
        issued = local(call["timestamp"])
        entry = number(call["entry"])
        day_bars = []
        for ts, raw in self.db.execute(
            "SELECT timestamp,data FROM call_bars WHERE instrument=? AND timestamp>=? AND timestamp<? ORDER BY timestamp",
            (call["instrument"], opening.isoformat(), closing.isoformat()),
        ):
            start = local(ts)
            bar = json.loads(raw)
            end = start + timedelta(minutes=bar["minutes"])
            if opening <= start and end <= closing:
                day_bars.append((start, end, bar))
        after = [item for item in day_bars if item[0] >= issued]
        quotes = [
            (local(ts), number(value))
            for ts, value in self.db.execute(
                "SELECT timestamp,price FROM call_observations WHERE instrument=? AND timestamp>=? AND timestamp<=? ORDER BY timestamp",
                (call["instrument"], issued.isoformat(), closing.isoformat()),
            )
            if issued <= local(ts) <= closing
        ]
        high = max([entry] + [number(b[2]["high"]) for b in after] + [p for _, p in quotes])
        low = min([entry] + [number(b[2]["low"]) for b in after] + [p for _, p in quotes])
        positive = call["direction"] == "BULLISH"
        target_move = Decimal("1") if positive else Decimal("-1")
        target_price = entry * (Decimal("1") + target_move / 100)
        favorable = high - entry if positive else entry - low
        adverse = entry - low if positive else high - entry
        hits = [
            end
            for start, end, b in after
            if (number(b["high"]) >= target_price if positive else number(b["low"]) <= target_price)
        ]
        hits.extend(
            ts for ts, p in quotes if (p >= target_price if positive else p <= target_price)
        )
        terminal = [b for b in day_bars if b[1] == closing and b[0] >= issued]
        close = number(terminal[-1][2]["close"]) if terminal else None
        closing_source = "candle" if terminal else "unavailable"
        closing_timestamp = closing if terminal else None
        if close is None:
            nearby = [
                (ts, p) for ts, p in quotes if closing - timedelta(minutes=1) <= ts <= closing
            ]
            if nearby:
                closing_timestamp, close = nearby[-1]
                closing_source = "last_quote"
        expected = set()
        cursor = issued.replace(second=0, microsecond=0)
        partial_first = cursor != issued
        if partial_first:
            cursor += timedelta(minutes=1)
        while cursor < closing:
            expected.add(cursor)
            cursor += timedelta(minutes=1)
        covered = set()
        for start, end, _bar in after:
            cursor = start
            while cursor < end:
                covered.add(cursor)
                cursor += timedelta(minutes=1)
        missing = len(expected - covered)
        complete = not missing and not partial_first and bool(terminal)
        pnl = (close - entry) * (1 if positive else -1) if close is not None else None
        day_high = max((number(b[2]["high"]) for b in day_bars), default=None)
        day_low = min((number(b[2]["low"]) for b in day_bars), default=None)
        broker_range = self.db.execute(
            "SELECT high,low FROM call_day_ranges WHERE instrument=? AND session=?",
            (call["instrument"], str(issued.date())),
        ).fetchone()
        if broker_range:
            day_high = (
                max(day_high, number(broker_range[0]))
                if day_high is not None
                else number(broker_range[0])
            )
            day_low = (
                min(day_low, number(broker_range[1]))
                if day_low is not None
                else number(broker_range[1])
            )
        return {
            **call,
            "high_after_call": float(high),
            "low_after_call": float(low),
            "highest_rise_pct": percentage(high - entry, entry),
            "max_favorable_pct": percentage(favorable, entry),
            "best_move_pct": percentage((high - entry) if positive else (low - entry), entry),
            "target_move_pct": float(target_move),
            "target_price": float(target_price),
            "max_adverse_pct": percentage(adverse, entry),
            "crossed_1pct": True if hits else False if complete else None,
            "first_crossed_by": min(hits).isoformat() if hits else None,
            "day_high": float(day_high) if day_high is not None else None,
            "day_high_pct_from_call": percentage(day_high - entry, entry)
            if day_high is not None
            else None,
            "day_low": float(day_low) if day_low is not None else None,
            "day_low_pct_from_call": percentage(day_low - entry, entry)
            if day_low is not None
            else None,
            "eod_price": float(close) if close is not None else None,
            "eod_price_source": closing_source,
            "eod_price_timestamp": closing_timestamp.isoformat() if closing_timestamp else None,
            "eod_directional_pct": percentage(pnl, entry) if pnl is not None else None,
            "eod_price_change_pct": percentage(close - entry, entry) if close is not None else None,
            "eod_pnl_per_share": float(pnl) if pnl is not None else None,
            "eod_pnl_points": float(pnl)
            if pnl is not None and call["instrument"].startswith("NSE_INDEX|")
            else None,
            "pnl_unit": "points" if call["instrument"].startswith("NSE_INDEX|") else "per_share",
            "data_complete": complete,
            "missing_minutes": missing,
            "partial_first_minute": partial_first,
        }

    def report(self, project, session, opening, closing, option_trades=()):
        rows = [self.evaluate(c, opening, closing) for c in self.calls(session)]
        for row in rows:
            related = [t for t in option_trades if t.setup_id == row["id"]]
            row["paper_option_pnl"] = (
                sum(
                    t.realized_pnl or 0
                    for t in related
                    if t.exit_time and local(t.exit_time) <= local(closing)
                )
                if related
                else None
            )
            row["open_option_trades"] = sum(
                t.exit_time is None or local(t.exit_time) > local(closing) for t in related
            )
        crossed = sorted({row["symbol"] for row in rows if row["crossed_1pct"] is True})
        stock_rows = [row for row in rows if row["pnl_unit"] == "per_share"]
        index_rows = [row for row in rows if row["pnl_unit"] == "points"]
        return {
            "calculation_version": "signed-direction-v2",
            "project": project,
            "session": str(session),
            "generated_calls": len(rows),
            "stocks": len({row["symbol"] for row in stock_rows}),
            "indices": len({row["symbol"] for row in index_rows}),
            "instruments": len({row["symbol"] for row in rows}),
            "stocks_crossed_1pct": sorted(
                {row["symbol"] for row in stock_rows if row["crossed_1pct"] is True}
            ),
            "indices_crossed_1pct": sorted(
                {row["symbol"] for row in index_rows if row["crossed_1pct"] is True}
            ),
            "instruments_crossed_1pct": crossed,
            "calls_crossed_1pct": sum(row["crossed_1pct"] is True for row in rows),
            "calls": rows,
        }

    @staticmethod
    def messages(report, limit=3700):
        header = (
            f"{report['project']} END OF DAY | {report['session']}\n"
            f"Calls: {report['generated_calls']} | Stocks: {report['stocks']} | Indices: {report.get('indices', 0)}\n"
            f"Instruments reaching 1% in call direction: {len(report.get('instruments_crossed_1pct', report['stocks_crossed_1pct']))}\n"
            "Targets: BULLISH +1.00% | BEARISH -1.00%\n"
        )
        names = report.get("instruments_crossed_1pct", report["stocks_crossed_1pct"])
        if names:
            header += "Reached 1%: " + ", ".join(names[:30])
            if len(names) > 30:
                header += f" (+{len(names) - 30} more listed below)"
            header += "\n"
        blocks = []
        for row in report["calls"]:
            hit = (
                "YES"
                if row["crossed_1pct"] is True
                else "NO"
                if row["crossed_1pct"] is False
                else "NOT OBSERVED / PARTIAL DATA"
            )
            pnl = row["eod_directional_pct"]
            positive = row["direction"] == "BULLISH"
            signed_move = row.get(
                "best_move_pct", row["max_favorable_pct"] * (1 if positive else -1)
            )
            threshold = row.get("target_move_pct", 1 if positive else -1)
            is_index = row.get("pnl_unit") == "points"
            entry_text = (
                f"{float(row['entry']):.2f} points"
                if is_index
                else f"INR {float(row['entry']):.2f}"
            )
            pnl_text = (
                f"{row['eod_pnl_per_share']:+.2f} points"
                if is_index and pnl is not None
                else f"INR {row['eod_pnl_per_share']:+.2f}/share"
                if pnl is not None
                else ""
            )
            outcome = (
                "EOD price unavailable"
                if pnl is None
                else f"{'PROFIT' if pnl > 0 else 'LOSS' if pnl < 0 else 'FLAT'} {pnl:+.2f}% | {pnl_text}"
            )
            block = (
                f"{row['symbol']} {row['direction']} | {row['strategy']}\n"
                f"Call {local(row['timestamp']):%H:%M:%S} @ {entry_text}\n"
                f"Best move after call: {signed_move:+.2f}% | Target {threshold:+.2f}%: {hit}\n"
            )
            extreme = row.get("day_high") if positive else row.get("day_low")
            extreme_pct = (
                row.get("day_high_pct_from_call") if positive else row.get("day_low_pct_from_call")
            )
            if extreme is not None:
                high_text = f"{extreme:.2f} points" if is_index else f"INR {extreme:.2f}"
                block += f"Full-day {'high' if positive else 'low'}: {high_text} ({extreme_pct:+.2f}% vs call)\n"
            if row["eod_price"] is not None:
                close_text = (
                    f"{row['eod_price']:.2f} points" if is_index else f"INR {row['eod_price']:.2f}"
                )
                block += f"EOD {close_text} | "
                raw_change = row.get(
                    "eod_price_change_pct",
                    pnl * (1 if positive else -1) if pnl is not None else None,
                )
                if raw_change is not None:
                    block += f"Price change {raw_change:+.2f}%\n"
            block += outcome
            if row.get("eod_price_source") == "last_quote":
                block += f"\nClosing reference: last quote {local(row['eod_price_timestamp']):%H:%M:%S}; final candle unavailable"
            if row["paper_option_pnl"] is not None:
                block += f"\nPaper option realized P&L: INR {row['paper_option_pnl']:+.2f}"
                if row["open_option_trades"]:
                    block += f" | {row['open_option_trades']} open at close"
            if not row["data_complete"]:
                block += (
                    f"\nCoverage: {row['missing_minutes']} missing minutes; first partial minute excluded"
                    if row["partial_first_minute"]
                    else f"\nCoverage: {row['missing_minutes']} missing minutes"
                )
            blocks.append(block)
        footer = "\nUnderlying results assume holding to close: stocks per share before costs; indices in points. A 1% peak is not realized profit."
        chunks = []
        current = header
        for block in blocks:
            if len(current) + len(block) + len(footer) + 4 > limit:
                chunks.append(current + footer)
                current = header + "(continued)\n"
            current += "\n" + block + "\n"
        chunks.append(current + footer)
        return chunks

    def freeze(self, report):
        session = report["session"]
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO call_reports VALUES(?,?)",
                (
                    session,
                    json.dumps(
                        {"report": report, "messages": self.messages(report)}, allow_nan=False
                    ),
                ),
            )
        frozen = json.loads(
            self.db.execute("SELECT data FROM call_reports WHERE session=?", (session,)).fetchone()[
                0
            ]
        )
        return frozen["report"]

    def deliver_report(self, report, send, sleeper=time.sleep):
        report = self.freeze(report)
        session = report["session"]
        frozen = json.loads(
            self.db.execute("SELECT data FROM call_reports WHERE session=?", (session,)).fetchone()[
                0
            ]
        )
        sent = 0
        for index, message in enumerate(frozen["messages"]):
            if self.db.execute(
                "SELECT 1 FROM call_report_deliveries WHERE session=? AND part=?", (session, index)
            ).fetchone():
                continue
            send(message)
            with self.lock, self.db:
                self.db.execute("INSERT INTO call_report_deliveries VALUES(?,?)", (session, index))
            sent += 1
            if index < len(frozen["messages"]) - 1:
                sleeper(1)
        return sent

    def deliver_revision(self, report, send, revision="signed-direction-v2", sleeper=time.sleep):
        """Explicit resend with archived originals and per-part retry protection."""
        session = report["session"]
        with self.lock, self.db:
            previous = self.db.execute(
                "SELECT data FROM call_reports WHERE session=?", (session,)
            ).fetchone()
            if previous:
                self.db.execute(
                    "INSERT OR IGNORE INTO call_report_revisions VALUES(?,?,?)",
                    (session, "original", previous[0]),
                )
            payload = {
                "report": report,
                "messages": [
                    "CORRECTED REPORT — signed call direction\n" + message
                    for message in self.messages(report, limit=3600)
                ],
            }
            self.db.execute(
                "INSERT OR IGNORE INTO call_report_revisions VALUES(?,?,?)",
                (session, revision, json.dumps(payload, allow_nan=False)),
            )
        frozen = json.loads(
            self.db.execute(
                "SELECT data FROM call_report_revisions WHERE session=? AND revision=?",
                (session, revision),
            ).fetchone()[0]
        )
        sent = 0
        for index, message in enumerate(frozen["messages"]):
            if self.db.execute(
                "SELECT 1 FROM call_report_revision_deliveries WHERE session=? AND revision=? AND part=?",
                (session, revision, index),
            ).fetchone():
                continue
            send(message)
            with self.lock, self.db:
                self.db.execute(
                    "INSERT INTO call_report_revision_deliveries VALUES(?,?,?)",
                    (session, revision, index),
                )
            sent += 1
            if index < len(frozen["messages"]) - 1:
                sleeper(1)
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO call_reports VALUES(?,?) ON CONFLICT(session) DO UPDATE SET data=excluded.data",
                (session, json.dumps(frozen, allow_nan=False)),
            )
            for index in range(len(frozen["messages"])):
                self.db.execute(
                    "INSERT OR IGNORE INTO call_report_deliveries VALUES(?,?)", (session, index)
                )
        return sent

    def deliver_calls(self, session, send, now, closing):
        sent = 0
        for call in self.calls(session):
            if (
                not call["notify"]
                or self.db.execute(
                    "SELECT 1 FROM call_alert_deliveries WHERE id=?", (call["id"],)
                ).fetchone()
            ):
                continue
            if local(now) < local(closing):
                send(
                    f"SLO CALL | {call['symbol']} | {call['direction']}\nStrategy: {call['strategy']}\nUnderlying: INR {float(call['entry']):.2f}\nTime: {local(call['timestamp']):%H:%M:%S} IST\nTracking 1% movement and EOD performance."
                )
                sent += 1
            with self.lock, self.db:
                self.db.execute("INSERT INTO call_alert_deliveries VALUES(?)", (call["id"],))
        return sent

    def export(self, report, directory):
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        base = path / f"calls-{report['session']}"
        base.with_suffix(".json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
        if report["calls"]:
            with base.with_suffix(".csv").open("w", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=report["calls"][0].keys())
                writer.writeheader()
                writer.writerows(report["calls"])
