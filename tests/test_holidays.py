import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

from strader_fno.calendar import TradingCalendar
from strader_fno.holidays import HolidayReminders
from strader_fno.http import ApiError
from strader_fno.models import IST
from strader_fno.runner import next_wakeup
from strader_fno.scanner import Scanner, next_scan


class HolidayReminderTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'holiday-reminders.json'
        self.reminders = HolidayReminders(self.path)
        self.sender = Mock()
        self.calendar = TradingCalendar([{
            'date': '2026-11-24', 'description': 'Guru Nanak Jayanti',
            'closed_exchanges': ['NSE', 'NFO'],
        }])

    def test_advance_notice_at_6am_and_today_notice_at_8am_survive_restart(self):
        before = datetime(2026, 11, 23, 5, 59, tzinfo=IST)
        self.assertEqual(0, self.reminders.send_due(before, self.calendar, self.sender))
        self.assertEqual(1, self.reminders.send_due(before.replace(hour=6, minute=0),
                                                  self.calendar, self.sender))
        message = self.sender.send.call_args.args[0]
        self.assertIn('Tomorrow, 24 November 2026', message)
        self.assertIn('Guru Nanak Jayanti', message)
        self.assertIn('25 November 2026 at 09:20:05 AM IST', message)
        restarted = HolidayReminders(self.path)
        self.assertEqual(0, restarted.send_due(before.replace(hour=12), self.calendar, self.sender))
        today = datetime(2026, 11, 24, 7, 59, tzinfo=IST)
        self.assertEqual(0, restarted.send_due(today, self.calendar, self.sender))
        self.assertEqual(1, restarted.send_due(today.replace(hour=8, minute=0),
                                              self.calendar, self.sender))
        self.assertIn('Today, 24 November 2026', self.sender.send.call_args.args[0])
        self.assertEqual(0, HolidayReminders(self.path).send_due(
            today.replace(hour=12), self.calendar, self.sender))
        self.assertEqual(2, self.sender.send.call_count)

    def test_late_wakeup_sends_current_notice_but_never_old_reminders(self):
        now = datetime(2026, 11, 24, 12, tzinfo=IST).astimezone(timezone.utc)
        self.assertEqual(1, self.reminders.send_due(now, self.calendar, self.sender))
        self.assertIn('Today', self.sender.send.call_args.args[0])
        self.assertEqual(0, self.reminders.send_due(now + timedelta(days=1), self.calendar, self.sender))

    def test_weekends_settlement_holidays_and_special_sessions_do_not_notify(self):
        opening = datetime(2026, 11, 8, 18, tzinfo=IST)
        calendars = [TradingCalendar(), TradingCalendar([{
            'date': '2026-11-08', 'closed_exchanges': ['CDS'],
        }]), TradingCalendar([{
            'date': '2026-11-08', 'closed_exchanges': ['NSE'],
            'open_exchanges': [{'exchange': 'NSE', 'start_time': int(opening.timestamp() * 1000),
                                'end_time': int((opening + timedelta(hours=1)).timestamp() * 1000)}],
        }])]
        for calendar in calendars:
            self.assertEqual(0, self.reminders.send_due(opening, calendar, self.sender))
        self.sender.send.assert_not_called()

    def test_failed_delivery_can_retry_without_marking_sent(self):
        self.sender.send.side_effect = ApiError('Telegram', 503)
        now = datetime(2026, 11, 24, 8, tzinfo=IST)
        with self.assertRaises(ApiError):
            self.reminders.send_due(now, self.calendar, self.sender)
        self.assertFalse(self.path.exists())
        self.sender.send.side_effect = None
        self.assertEqual(1, self.reminders.send_due(now + timedelta(minutes=5),
                                                  self.calendar, self.sender))

    def test_consecutive_holidays_have_two_notices_and_skip_to_next_session(self):
        calendar = TradingCalendar([{
            'date': day, 'closed_exchanges': ['NSE'],
        } for day in ('2026-11-26', '2026-11-27')])
        self.assertEqual(2, self.reminders.send_due(datetime(2026, 11, 26, 8, tzinfo=IST),
                                                  calendar, self.sender))
        for call in self.sender.send.call_args_list:
            self.assertIn('30 November 2026 at 09:20:05 AM IST', call.args[0])

    def test_sleep_on_closed_day_wakes_for_both_reminders(self):
        now = datetime(2026, 11, 24, 0, tzinfo=IST)
        target = next_scan(now, calendar=self.calendar)
        self.assertEqual(now.replace(hour=6), next_wakeup(now, target, self.calendar))
        now = now.replace(hour=6)
        self.assertEqual(now.replace(hour=8), next_wakeup(now, target, self.calendar))

    def test_year_end_fetches_tomorrows_holiday_explicitly(self):
        broker = Mock()
        broker.market_calendar.side_effect = lambda day=None: ([{
            'date': '2027-01-01', 'closed_exchanges': ['NSE'],
        }] if day == date(2027, 1, 1) else [])
        scanner = Scanner(broker, self.sender, Path(self.directory.name))
        self.addCleanup(scanner.close)
        calendar = scanner.calendar_for(date(2026, 12, 31))
        broker.market_calendar.assert_any_call(date(2027, 1, 1))
        self.assertEqual(1, self.reminders.send_due(datetime(2026, 12, 31, 6, tzinfo=IST),
                                                  calendar, self.sender))
        self.assertIn('Tomorrow, 01 January 2027', self.sender.send.call_args.args[0])
