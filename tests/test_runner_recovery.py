import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace

from strader_fno.calendar import TradingCalendar
from strader_fno.models import IST
from strader_fno.runner import (
    MarketAwakeGuard,
    due_reports,
    monitoring_needed,
    process_end_of_day,
    wait_until,
)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 8, 15, 30, 5, tzinfo=IST)
        self.reported = False
        calls = SimpleNamespace(
            sessions=lambda: ["2026-12-08"], reported=lambda day: self.reported
        )
        self.scanner = SimpleNamespace(
            store=SimpleNamespace(calls=calls), calendar=TradingCalendar()
        )

    def test_blocking_close_capture_crossing_deadline_uses_fresh_clock(self):
        delivered = []

        def capture(now):
            self.now = now.replace(minute=35, second=19)

        self.scanner.capture_closing_quotes = capture
        self.scanner.end_of_day = lambda now: delivered.append(now)
        process_end_of_day(self.scanner, self.now, clock=lambda: self.now)
        self.assertEqual(delivered[0].minute, 35)
        self.assertTrue(
            due_reports(self.scanner.store, self.scanner.calendar, delivered[0])
        )

    def test_report_due_after_missed_slot_does_not_wait_until_midnight(self):
        self.now = self.now.replace(minute=35, second=19)
        sleeps = []
        result = wait_until(
            self.now.replace(hour=23),
            self.scanner,
            clock=lambda: self.now,
            sleeper=sleeps.append,
        )
        self.assertEqual(result, "report_due")
        self.assertEqual(sleeps, [])

    def test_pending_report_retry_is_not_a_busy_loop(self):
        self.now = self.now.replace(minute=35, second=19)
        retry = self.now + timedelta(minutes=5)
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            self.now += timedelta(seconds=seconds)

        result = wait_until(
            self.now.replace(hour=23),
            self.scanner,
            clock=lambda: self.now,
            sleeper=sleep,
            report_retry_at=retry,
        )
        self.assertEqual(result, "report_due")
        self.assertEqual(len(sleeps), 5)

    def test_sleep_resume_rechecks_instead_of_waiting_to_next_day(self):
        self.reported = True
        self.now = self.now.replace(hour=14, minute=0)

        def sleep(seconds):
            self.now += timedelta(minutes=17)

        result = wait_until(
            self.now.replace(hour=23),
            self.scanner,
            clock=lambda: self.now,
            sleeper=sleep,
        )
        self.assertEqual(result, "late_wake")

    def test_regular_wait_preserves_scan_schedule(self):
        self.reported = True
        self.now = self.now.replace(hour=10, minute=0)

        def sleep(seconds):
            self.now += timedelta(seconds=seconds)

        result = wait_until(
            self.now + timedelta(minutes=5),
            self.scanner,
            clock=lambda: self.now,
            sleeper=sleep,
        )
        self.assertEqual(result, "scheduled")
        self.assertEqual(self.now.minute, 5)

    def test_unavailable_calendar_does_not_crash_recovery(self):
        self.assertFalse(due_reports(self.scanner.store, None, self.now))

    def test_idle_protection_covers_preparation_and_report_wait(self):
        self.assertTrue(
            monitoring_needed(
                self.scanner.store,
                self.scanner.calendar,
                self.now.replace(hour=8, minute=50),
            )
        )
        self.assertTrue(
            monitoring_needed(
                self.scanner.store, self.scanner.calendar, self.now.replace(minute=34)
            )
        )
        self.assertTrue(
            monitoring_needed(
                self.scanner.store, self.scanner.calendar, self.now.replace(hour=20)
            )
        )
        self.reported = True
        self.assertFalse(
            monitoring_needed(
                self.scanner.store, self.scanner.calendar, self.now.replace(hour=20)
            )
        )

    def test_idle_guard_is_scoped_to_current_runner_and_released(self):
        commands = []

        class Process:
            alive = True

            def poll(self):
                return None if self.alive else 0

            def terminate(self):
                self.alive = False

            def wait(self, timeout):
                return 0

        process = Process()

        def factory(args, **kwargs):
            commands.append(args)
            return process

        guard = MarketAwakeGuard(platform="darwin", factory=factory)
        guard.update(True)
        guard.update(True)
        self.assertEqual(len(commands), 1)
        self.assertEqual(commands[0][:3], ["caffeinate", "-i", "-w"])
        guard.update(False)
        self.assertFalse(process.alive)
