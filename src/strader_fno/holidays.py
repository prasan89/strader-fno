from __future__ import annotations

import json
from datetime import datetime, time, timedelta
from pathlib import Path

from .models import IST
from .scanner import write_json


def next_reminder_check(now: datetime) -> datetime:
    now = now.astimezone(IST)
    for hour in (6, 8):
        target = datetime.combine(now.date(), time(hour), IST)
        if target > now:
            return target
    return datetime.combine(now.date() + timedelta(days=1), time(6), IST)


class HolidayReminders:
    """Persist successful deliveries; only send reminders relevant to today."""

    def __init__(self, path: Path):
        self.path = path
        self.sent = json.loads(path.read_text()) if path.exists() else {}

    def send_due(self, now, calendar, sender) -> int:
        now = now.astimezone(IST)
        delivered = 0
        for offset, hour, label in ((0, 8, "Today"), (1, 6, "Tomorrow")):
            day = now.date() + timedelta(days=offset)
            row = calendar.entries.get(day, {})
            # Settlement-only holidays and published special trading sessions
            # must not be described as a closed NSE market.
            if (now.hour < hour or "NSE" not in row.get("closed_exchanges", [])
                    or calendar.window(day) is not None):
                continue
            key = f"{day}:{label.lower()}"
            if key in self.sent:
                continue
            reason = row.get("description") or "NSE trading holiday"
            resume = day + timedelta(days=1)
            while calendar.window(resume) is None:
                resume += timedelta(days=1)
            opening = calendar.window(resume)[0]
            first_scan = opening + timedelta(minutes=5, seconds=5)
            sender.send(
                f"MARKET HOLIDAY REMINDER\n"
                f"{label}, {day:%d %B %Y}, is an NSE market holiday: {reason}.\n"
                f"No breakout scans or alerts {label.lower()}.\n"
                f"Next scan: {first_scan:%d %B %Y at %I:%M:%S %p} IST."
            )
            sent = {**self.sent, key: now.isoformat()}
            write_json(self.path, sent)
            self.sent = sent
            delivered += 1
        return delivered
