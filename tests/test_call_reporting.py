import json
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from strader_fno.call_reporting import IST, CallJournal

DAY = date(2026, 12, 2)
OPEN = datetime(2026, 12, 2, 9, 15, tzinfo=IST)
CLOSE = datetime(2026, 12, 2, 15, 30, tzinfo=IST)
CALL = datetime(2026, 12, 2, 10, 0, tzinfo=IST)


def candles(high=100.5, low=99.5, close=99.8):
    rows = []
    current = OPEN
    while current < CLOSE:
        end_close = close if current + timedelta(minutes=1) == CLOSE else 100
        rows.append(
            {
                "timestamp": current,
                "open": 100,
                "high": max(high, end_close),
                "low": min(low, end_close),
                "close": end_close,
            }
        )
        current += timedelta(minutes=1)
    return rows


class CallReportingTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.journal = CallJournal(self.db)

    def tearDown(self):
        self.db.close()

    def register(self, direction="BULLISH", timestamp=CALL, call_id="one"):
        self.journal.register(call_id, "TEST", "KEY", direction, 100, timestamp, "test")

    def evaluate(self):
        return self.journal.evaluate(self.journal.calls(DAY)[0], OPEN, CLOSE)

    def test_pre_call_high_and_after_hours_high_do_not_count_as_one_percent(self):
        self.register()
        rows = candles()
        rows[0]["high"] = 110
        rows.append({"timestamp": CLOSE, "open": 100, "high": 200, "low": 100, "close": 100})
        self.journal.ingest("KEY", rows, CLOSE + timedelta(minutes=5))
        result = self.evaluate()
        self.assertEqual(110, result["day_high"])
        self.assertEqual(0.5, result["max_favorable_pct"])
        self.assertFalse(result["crossed_1pct"])
        self.assertTrue(result["data_complete"])

    def test_hit_one_percent_does_not_hide_a_closing_loss(self):
        self.register()
        self.journal.ingest("KEY", candles(high=101, close=99.25), CLOSE)
        result = self.evaluate()
        self.assertTrue(result["crossed_1pct"])
        self.assertEqual(1, result["max_favorable_pct"])
        self.assertEqual(-0.75, result["eod_directional_pct"])
        self.assertEqual(-0.75, result["eod_pnl_per_share"])
        report = self.journal.report("SFNO", DAY, OPEN, CLOSE)
        text = self.journal.messages(report)[0]
        self.assertIn("LOSS -0.75%", text)
        self.assertIn("Target +1.00%: YES", text)

    def test_bearish_one_percent_uses_low_and_directional_profit(self):
        self.register("BEARISH")
        self.journal.ingest("KEY", candles(low=98.5, close=99.25), CLOSE)
        result = self.evaluate()
        self.assertTrue(result["crossed_1pct"])
        self.assertEqual(1.5, result["max_favorable_pct"])
        self.assertEqual(0.75, result["eod_directional_pct"])

    def test_first_partial_minute_is_excluded_and_gaps_are_not_reported_as_no_hit(self):
        self.register(timestamp=CALL + timedelta(seconds=30))
        rows = candles()
        rows[45]["high"] = 115
        self.journal.ingest("KEY", rows, CLOSE)
        result = self.evaluate()
        self.assertEqual(0.5, result["max_favorable_pct"])
        self.assertIsNone(result["crossed_1pct"])
        self.assertTrue(result["partial_first_minute"])

    def test_missing_final_bar_does_not_invent_closing_profit(self):
        self.register()
        self.journal.ingest("KEY", candles()[:-1], CLOSE)
        result = self.evaluate()
        self.assertIsNone(result["eod_price"])
        self.assertIsNone(result["eod_pnl_per_share"])
        self.assertGreater(result["missing_minutes"], 0)

    def test_quote_hit_and_calls_persist_across_restart_and_deduplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "calls.sqlite"
            db = sqlite3.connect(path)
            journal = CallJournal(db)
            self.assertTrue(journal.register("x", "TEST", "KEY", "BULLISH", 100, CALL, "test"))
            self.assertFalse(journal.register("x", "TEST", "KEY", "BULLISH", 105, CALL, "test"))
            journal.observe("KEY", 101, CALL + timedelta(seconds=5))
            db.close()
            db = sqlite3.connect(path)
            journal = CallJournal(db)
            row = journal.evaluate(journal.calls()[0], OPEN, CLOSE)
            self.assertEqual("100", row["entry"])
            self.assertTrue(row["crossed_1pct"])
            db.close()

    def test_reports_count_unique_stocks_and_retry_only_unsent_parts(self):
        for i in range(30):
            self.journal.register(str(i), "TEST", "KEY", "BULLISH", 100, CALL, "test")
        self.journal.ingest("KEY", candles(high=102), CLOSE)
        report = self.journal.report("SFNO", DAY, OPEN, CLOSE)
        self.assertEqual(["TEST"], report["stocks_crossed_1pct"])
        self.assertEqual(30, report["calls_crossed_1pct"])
        attempts = []

        def fail_second(text):
            attempts.append(text)
            if len(attempts) == 2:
                raise RuntimeError("offline")

        with self.assertRaises(RuntimeError):
            self.journal.deliver_report(report, fail_second, sleeper=lambda _: None)
        sent = []
        changed = {**report, "generated_calls": 999}
        self.journal.deliver_report(changed, sent.append, sleeper=lambda _: None)
        self.assertNotIn(attempts[0], sent)
        self.assertTrue(all("Calls: 30" in text for text in sent))
        self.assertTrue(all(len(text) < 4096 for text in sent))
        self.assertTrue(self.journal.reported(DAY))
        self.assertEqual(
            0, self.journal.deliver_report(report, sent.append, sleeper=lambda _: None)
        )

    def test_csv_and_json_have_the_requested_fields(self):
        self.register()
        self.journal.ingest("KEY", candles(), CLOSE)
        report = self.journal.report("SFNO", DAY, OPEN, CLOSE)
        with tempfile.TemporaryDirectory() as tmp:
            self.journal.export(report, tmp)
            raw = json.loads((Path(tmp) / f"calls-{DAY}.json").read_text())
            self.assertIn("max_favorable_pct", raw["calls"][0])
            self.assertIn("eod_pnl_per_share", (Path(tmp) / f"calls-{DAY}.csv").read_text())


if __name__ == "__main__":
    unittest.main()


class ClosingQuoteFallbackTests(unittest.TestCase):
    def test_broker_day_high_does_not_count_before_call_and_closing_quote_is_labelled(
        self,
    ):
        db = sqlite3.connect(":memory:")
        journal = CallJournal(db)
        journal.register("x", "TEST", "KEY", "BULLISH", 100, CALL, "test")
        journal.observe("KEY", 100, CALL - timedelta(seconds=1), day_high=110, day_low=98)
        journal.observe("KEY", 100.5, CALL + timedelta(minutes=5), day_high=110, day_low=98)
        journal.observe("KEY", 99.5, CLOSE - timedelta(seconds=10), day_high=110, day_low=98)
        result = journal.evaluate(journal.calls()[0], OPEN, CLOSE)
        self.assertEqual(110, result["day_high"])
        self.assertEqual(0.5, result["max_favorable_pct"])
        self.assertIsNone(result["crossed_1pct"])
        self.assertEqual(99.5, result["eod_price"])
        self.assertEqual("last_quote", result["eod_price_source"])
        self.assertEqual(-0.5, result["eod_directional_pct"])
        db.close()

    def test_old_quote_is_not_used_as_a_closing_price(self):
        db = sqlite3.connect(":memory:")
        journal = CallJournal(db)
        journal.register("x", "TEST", "KEY", "BULLISH", 100, CALL, "test")
        journal.observe("KEY", 101, CLOSE - timedelta(minutes=5))
        result = journal.evaluate(journal.calls()[0], OPEN, CLOSE)
        self.assertIsNone(result["eod_price"])
        db.close()


class IndexReportingTests(unittest.TestCase):
    def test_index_changes_are_points_and_not_stock_share_profit(self):
        db = sqlite3.connect(":memory:")
        journal = CallJournal(db)
        journal.register("nifty", "NIFTY", "NSE_INDEX|Nifty 50", "BULLISH", 100, CALL, "test")
        journal.ingest("NSE_INDEX|Nifty 50", candles(high=102, close=101), CLOSE)
        report = journal.report("SFNO", DAY, OPEN, CLOSE)
        self.assertEqual(0, report["stocks"])
        self.assertEqual(1, report["indices"])
        self.assertEqual(["NIFTY"], report["indices_crossed_1pct"])
        self.assertEqual(1, report["calls"][0]["eod_pnl_points"])
        text = journal.messages(report)[0]
        self.assertIn("+1.00 points", text)
        self.assertNotIn("INR +1.00/share", text)
        db.close()


class SignedDirectionTests(unittest.TestCase):
    def test_bearish_uses_negative_target_and_signed_fall_but_positive_profit(self):
        db = sqlite3.connect(":memory:")
        journal = CallJournal(db)
        journal.register("bear", "TEST", "KEY", "BEARISH", 100, CALL, "test")
        journal.ingest("KEY", candles(low=98.5, close=99.25), CLOSE)
        report = journal.report("SLO", DAY, OPEN, CLOSE)
        row = report["calls"][0]
        self.assertEqual(-1, row["target_move_pct"])
        self.assertEqual(99, row["target_price"])
        self.assertEqual(-1.5, row["best_move_pct"])
        self.assertEqual(-0.75, row["eod_price_change_pct"])
        self.assertEqual(0.75, row["eod_directional_pct"])
        self.assertTrue(row["crossed_1pct"])
        text = journal.messages(report)[0]
        self.assertIn("Target -1.00%: YES", text)
        self.assertIn("Best move after call: -1.50%", text)
        self.assertIn("Full-day low:", text)
        self.assertIn("Price change -0.75%", text)
        self.assertIn("PROFIT +0.75%", text)
        db.close()

    def test_bullish_uses_positive_target_and_rise(self):
        db = sqlite3.connect(":memory:")
        journal = CallJournal(db)
        journal.register("bull", "TEST", "KEY", "BULLISH", 100, CALL, "test")
        journal.ingest("KEY", candles(high=101.5, close=100.75), CLOSE)
        row = journal.report("SFNO", DAY, OPEN, CLOSE)["calls"][0]
        self.assertEqual(1, row["target_move_pct"])
        self.assertEqual(101, row["target_price"])
        self.assertEqual(1.5, row["best_move_pct"])
        self.assertEqual(0.75, row["eod_price_change_pct"])
        db.close()

    def test_bearish_pre_call_low_does_not_trigger_negative_one_percent(self):
        db = sqlite3.connect(":memory:")
        journal = CallJournal(db)
        journal.register("bear", "TEST", "KEY", "BEARISH", 100, CALL, "test")
        rows = candles()
        rows[0]["low"] = 70
        journal.ingest("KEY", rows, CLOSE)
        row = journal.report("SFNO", DAY, OPEN, CLOSE)["calls"][0]
        self.assertEqual(-0.5, row["best_move_pct"])
        self.assertEqual(-30, row["day_low_pct_from_call"])
        self.assertFalse(row["crossed_1pct"])
        db.close()

    def test_corrected_resend_archives_original_and_retries_only_missing_parts(self):
        db = sqlite3.connect(":memory:")
        journal = CallJournal(db)
        for i in range(25):
            journal.register(str(i), "TEST", "KEY", "BEARISH", 100, CALL, "test")
        journal.ingest("KEY", candles(low=98.5), CLOSE)
        report = journal.report("SFNO", DAY, OPEN, CLOSE)
        original = []
        journal.deliver_report(report, original.append, sleeper=lambda _: None)
        attempts = []

        def fail_second(text):
            attempts.append(text)
            if len(attempts) == 2:
                raise RuntimeError("offline")

        with self.assertRaises(RuntimeError):
            journal.deliver_revision(report, fail_second, sleeper=lambda _: None)
        delivered = []
        journal.deliver_revision(report, delivered.append, sleeper=lambda _: None)
        self.assertNotIn(attempts[0], delivered)
        self.assertTrue(all(t.startswith("CORRECTED REPORT") for t in delivered))
        self.assertIsNotNone(
            db.execute("SELECT 1 FROM call_report_revisions WHERE revision='original'").fetchone()
        )
        self.assertTrue(journal.reported(DAY))
        self.assertEqual(
            0, journal.deliver_revision(report, delivered.append, sleeper=lambda _: None)
        )
        db.close()
