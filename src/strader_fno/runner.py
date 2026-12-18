from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from datetime import time as day_time
from pathlib import Path

from .brokers import Upstox
from .holidays import HolidayReminders, next_reminder_check
from .http import ApiError
from .models import IST
from .scanner import Scanner, market_window, next_scan, scanner_lease, write_json
from .settings import load_settings
from .telegram import Telegram

LOG = logging.getLogger("strader-fno")


def due_reports(store, calendar, now):
    """Reports stay due after their exact timer slot has passed."""
    if calendar is None:
        return False
    for session in set(store.calls.sessions()) | {str(now.astimezone(IST).date())}:
        day = datetime.fromisoformat(session).date()
        window = calendar.window(day)
        if (
            window
            and now >= window[1] + timedelta(minutes=5)
            and not store.calls.reported(day)
        ):
            return True
    return False


def process_end_of_day(scanner, now, *, clock=lambda: datetime.now(IST)):
    scanner.capture_closing_quotes(now)
    # A quote request or system sleep can cross the 15:35 report deadline.
    return scanner.end_of_day(clock())


def monitoring_needed(store, calendar, now):
    if calendar is None:
        return False
    window = calendar.window(now.astimezone(IST).date())
    return bool(
        window
        and window[0] - timedelta(minutes=25) <= now <= window[1] + timedelta(minutes=5)
    ) or due_reports(store, calendar, now)


def wait_until(
    wakeup,
    scanner,
    *,
    clock=lambda: datetime.now(IST),
    sleeper=time.sleep,
    report_retry_at=None,
):
    """Recheck due reports and clock jumps on wake, without adding quote polls."""
    while clock() < wakeup:
        now = clock()
        if (report_retry_at is None or now >= report_retry_at) and due_reports(
            scanner.store, scanner.calendar, now
        ):
            return "report_due"
        delay = min(60, max(0.1, (wakeup - now).total_seconds()))
        sleeper(delay)
        if (clock() - now).total_seconds() > delay + 5:
            return "late_wake"
    return "scheduled"


class MarketAwakeGuard:
    """Process-scoped idle-sleep assertion only while monitoring/reporting."""

    def __init__(self, *, platform=sys.platform, factory=subprocess.Popen):
        self.platform, self.factory = platform, factory
        self.process = None

    def update(self, active):
        if self.platform != "darwin":
            return
        if active and (self.process is None or self.process.poll() is not None):
            try:
                self.process = self.factory(
                    ["caffeinate", "-i", "-w", str(os.getpid())],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError:
                LOG.warning("Market-hours idle-sleep protection unavailable")
        elif not active:
            self.close()

    def close(self):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=2)
        self.process = None


def next_wakeup(now, target, calendar):
    """Wake before opening to prepare history, and at midnight to refresh calendar."""
    midnight = datetime.combine(now.date() + timedelta(days=1), day_time(0), IST)
    result = min(target, midnight, next_reminder_check(now))
    if calendar:
        today_window = calendar.window(now.date())
        if today_window and now < today_window[1] + timedelta(seconds=5):
            result = min(result, today_window[1] + timedelta(seconds=5))
        if today_window and now < today_window[1] + timedelta(minutes=5):
            result = min(result, today_window[1] + timedelta(minutes=5))
        window = calendar.window(target.date())
        if window:
            preparation = window[0] - timedelta(minutes=25)
            if now < preparation:
                result = min(result, preparation)
    return result


class ConsoleSender:
    def send(self, message: str) -> None:
        LOG.info("DRY RUN — %s", message)


def run_scanner(args, *, prepare_only=False):
    directory = Path(args.state_dir)
    try:
        return _run_scanner(args, prepare_only=prepare_only)
    except (ApiError, ValueError, OSError) as exc:
        # Preserve the incumbent scanner's status if this is a duplicate launch.
        if str(exc) != "A scanner is already running for this state directory":
            write_json(
                directory / "status.json",
                {
                    "status": "error",
                    "error": str(exc),
                    "updated_at": datetime.now(IST).isoformat(),
                },
            )
        raise


def _run_scanner(args, *, prepare_only=False):
    settings = load_settings()
    broker = Upstox(settings.get("UPSTOX_ACCESS_TOKEN", ""))
    broker.verify()
    sender = (
        ConsoleSender()
        if args.dry_run or prepare_only
        else Telegram(
            settings.get("TELEGRAM_BOT_TOKEN", ""), settings.get("TELEGRAM_CHAT_ID", "")
        )
    )
    if not args.dry_run and not prepare_only:
        sender.verify()
    directory = Path(args.state_dir)
    with scanner_lease(directory):
        scanner = Scanner(
            broker,
            sender,
            directory,
            count=args.count,
            window=args.ranking_window,
            mode=args.mode,
            dry_run=args.dry_run or prepare_only,
            include_indices=not getattr(args, "stocks_only", False),
        )
        awake = MarketAwakeGuard()
        try:
            today = datetime.now(IST).date()
            if (directory / f"levels-{today}.json").exists():
                scanner.prepare(today)
            if prepare_only:
                result = scanner.prepare(datetime.now(IST).date())
                print(
                    json.dumps(
                        {
                            key: value
                            for key, value in result.items()
                            if key != "instruments"
                        },
                        indent=2,
                    )
                )
                return
            if args.once:
                scanner.end_of_day(datetime.now(IST))
                print(json.dumps(scanner.scan_once(), indent=2))
                return
            reminders = HolidayReminders(
                directory
                / (
                    "dry-run-holiday-reminders.json"
                    if args.dry_run
                    else "holiday-reminders.json"
                )
            )
            LOG.info(
                "Scanner active: top %d F&O stocks, %s, every five minutes",
                args.count,
                args.mode,
            )
            while True:
                now = datetime.now(IST)
                succeeded = True
                reminder_failed = False
                report_failed = False
                try:
                    calendar = scanner.calendar_for(now.date())
                    awake.update(monitoring_needed(scanner.store, calendar, now))
                    try:
                        delivered = reminders.send_due(now, calendar, sender)
                        if delivered:
                            LOG.info(
                                "Delivered %d market holiday reminder(s)", delivered
                            )
                    except (ApiError, OSError) as exc:
                        reminder_failed = True
                        LOG.warning(
                            "Holiday reminder failed: %s; retry in five minutes", exc
                        )
                    try:
                        process_end_of_day(scanner, datetime.now(IST))
                    except (ApiError, OSError, ValueError) as exc:
                        report_failed = True
                        LOG.warning(
                            "EOD report pending: %s; retry in five minutes", exc
                        )
                    now = datetime.now(IST)
                    calendar = scanner.calendar_for(now.date())
                    window = calendar.window(now.date())
                    closing_bar = args.mode == "candle_close"
                    first_scan = (
                        window[0] + timedelta(minutes=5, seconds=5) if window else None
                    )
                    if (
                        first_scan
                        and now >= first_scan
                        and market_window(now, calendar, closing_bar=closing_bar)
                    ):
                        scanner.scan_once(now)
                    elif (
                        window
                        and window[0] - timedelta(minutes=25) <= now < first_scan
                        and (
                            not scanner.snapshot
                            or scanner.snapshot["session"] != str(now.date())
                        )
                    ):
                        scanner.prepare(now.date())
                except ApiError as exc:
                    succeeded = False
                    write_json(
                        directory / "status.json",
                        {
                            "status": "error",
                            "error": str(exc),
                            "updated_at": datetime.now(IST).isoformat(),
                        },
                    )
                    if exc.status in (400, 401, 403, 404):
                        raise
                    LOG.warning("%s; retry at the next scheduled scan", exc)
                target = next_scan(
                    datetime.now(IST),
                    calendar=scanner.calendar,
                    closing_bar=args.mode == "candle_close",
                )
                if succeeded and not market_window(
                    datetime.now(IST),
                    scanner.calendar,
                    closing_bar=args.mode == "candle_close",
                ):
                    write_json(
                        directory / "status.json",
                        {
                            "status": "waiting_for_market",
                            "next_scan": target.isoformat(),
                            "updated_at": datetime.now(IST).isoformat(),
                            "selected_count": scanner.snapshot.get("selected_count")
                            if scanner.snapshot
                            else None,
                        },
                    )
                wakeup = next_wakeup(datetime.now(IST), target, scanner.calendar)
                report_retry_at = None
                if not succeeded or reminder_failed or report_failed:
                    wakeup = min(wakeup, datetime.now(IST) + timedelta(minutes=5))
                if report_failed:
                    report_retry_at = datetime.now(IST) + timedelta(minutes=5)
                awake.update(
                    monitoring_needed(
                        scanner.store, scanner.calendar, datetime.now(IST)
                    )
                )
                reason = wait_until(wakeup, scanner, report_retry_at=report_retry_at)
                if reason != "scheduled":
                    LOG.info("Rechecking scanner after %s", reason)
        finally:
            awake.close()
            scanner.close()
