from __future__ import annotations

from datetime import date, datetime, timedelta
from urllib.parse import quote, urlencode

from .http import ApiError, request_json
from .models import IST, Candle, Quote, price
from .rate_limit import Cooldown, RateLimiter


def parse_timestamp(value: object) -> datetime:
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        number = float(value)
        if number > 1e11:
            number /= 1000
        return datetime.fromtimestamp(number, IST)
    result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Broker timestamp has no timezone")
    return result.astimezone(IST)


class Upstox:
    def __init__(self, access_token: str, transport=request_json, *, limiter=None):
        if not access_token:
            raise ValueError("Set UPSTOX_ACCESS_TOKEN in your untracked .env file")
        self._headers = {"Authorization": f"Bearer {access_token}"}
        self._transport = transport
        self.limiter = limiter or (RateLimiter(access_token) if transport is request_json else None)

    def _request(self, path, service="Upstox"):
        if self.limiter:
            try:
                self.limiter.acquire(path)
            except Cooldown as exc:
                raise ApiError(service,429,exc.retry_after) from None
        try:
            result=self._transport("https://api.upstox.com"+path,service=service,headers=self._headers)
        except ApiError as exc:
            if self.limiter and exc.status==429:
                delay=self.limiter.limited(path,exc.retry_after)
                raise ApiError(service,429,delay) from None
            raise
        if self.limiter:
            self.limiter.succeeded(path)
        return result

    def _get(self, path: str) -> dict:
        result = self._request(path)
        if result.get("status") != "success" or not isinstance(
            result.get("data"), dict
        ):
            raise ApiError("Upstox")
        return result["data"]

    def quotes(self, instruments: list[str]) -> list[Quote]:
        if not instruments or len(instruments) > 500:
            raise ValueError("Quote batches must contain between 1 and 500 instruments")
        data = self._get(
            "/v2/market-quote/quotes?"
            + urlencode({"instrument_key": ",".join(instruments)})
        )
        requested = set(instruments)
        result = []
        for item in data.values():
            if not isinstance(item, dict):
                raise ApiError("Upstox")
            instrument = item.get("instrument_token")
            if instrument not in requested:
                raise ApiError("Upstox")
            # Full quotes expose last_trade_time; using receipt time could make stale quotes look live.
            if not item.get("last_trade_time"):
                continue
            result.append(
                Quote(
                    instrument,
                    price(item["last_price"]),
                    parse_timestamp(item["last_trade_time"]),
                    price(item["ohlc"]["high"])
                    if (item.get("ohlc") or {}).get("high")
                    else None,
                    price(item["ohlc"]["low"])
                    if (item.get("ohlc") or {}).get("low")
                    else None,
                )
            )
        return result

    def daily_candles(self, instrument: str, start: date, end: date) -> list[Candle]:
        data = self._get(
            f"/v3/historical-candle/{quote(instrument, safe='')}/days/1/{end}/{start}"
        )
        candles = []
        for row in data.get("candles", []):
            if not isinstance(row, list) or len(row) < 5:
                raise ApiError("Upstox")
            candles.append(
                Candle(
                    parse_timestamp(row[0]).date(),
                    *(price(v) for v in row[1:5]),
                    volume=int(row[5]) if len(row) > 5 else 0,
                )
            )
        return sorted(candles, key=lambda candle: candle.session)

    def completed_five_minute_close(
        self, instrument: str, now: datetime
    ) -> Quote | None:
        quotes = self.intraday_five_minute_closes(instrument, now)
        return quotes[-1] if quotes else None

    def intraday_five_minute_closes(
        self, instrument: str, now: datetime
    ) -> list[Quote]:
        data = self._get(
            f"/v3/historical-candle/intraday/{quote(instrument, safe='')}/minutes/5"
        )
        quotes = []
        for row in data.get("candles", []):
            if not isinstance(row, list) or len(row) < 5:
                raise ApiError("Upstox")
            start = parse_timestamp(row[0])
            end = start + timedelta(minutes=5)
            if start.date() == now.astimezone(IST).date() and end <= now:
                quotes.append(Quote(instrument, price(row[4]), end))
        return sorted(quotes, key=lambda item: item.timestamp)

    def verify(self) -> None:
        # Analytics tokens allow market information from a laptop, while User
        # APIs require a whitelisted static IP. Verify the capability we use.
        self._get("/v2/market/status/NSE")

    def session_candles(self, instrument, session, as_of, minutes=1):
        encoded = quote(instrument, safe="")
        path = (
            f"/v3/historical-candle/intraday/{encoded}/minutes/{minutes}"
            if session == as_of.astimezone(IST).date()
            else f"/v3/historical-candle/{encoded}/minutes/{minutes}/{session + timedelta(days=1)}/{session - timedelta(days=1)}"
        )
        data = self._get(path)
        result = []
        for row in data.get("candles", []):
            if not isinstance(row, list) or len(row) < 5:
                raise ApiError("Upstox")
            start = parse_timestamp(row[0])
            if start.date() == session and start + timedelta(minutes=minutes) <= as_of:
                result.append(
                    {
                        "timestamp": start,
                        **{
                            key: str(price(value))
                            for key, value in zip(
                                ("open", "high", "low", "close"), row[1:5], strict=True
                            )
                        },
                    }
                )
        return sorted(result, key=lambda r: r["timestamp"])

    def market_calendar(self, day: date | None = None) -> list[dict]:
        path = "/v2/market/holidays" + ("/" + str(day) if day else "")
        result = self._request(path,service="Upstox calendar")
        if result.get("status") != "success" or not isinstance(
            result.get("data"), list
        ):
            raise ApiError("Upstox calendar")
        return result["data"]
