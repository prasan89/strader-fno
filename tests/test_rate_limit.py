import tempfile
import unittest
from pathlib import Path

from strader_fno.brokers import Upstox
from strader_fno.http import ApiError
from strader_fno.rate_limit import Cooldown, RateLimiter


class RateLimitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "quota.sqlite3"
        self.now = 10000
        self.first = RateLimiter(
            "secret-example-token", self.path, clock=lambda: self.now
        )
        self.second = RateLimiter(
            "secret-example-token", self.path, clock=lambda: self.now
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_shared_cooldown_prevents_other_client_requests(self):
        calls = []

        def transport(*args, **kwargs):
            calls.append(1)
            raise ApiError("Upstox", 429, 120)

        a = Upstox("secret-example-token", transport, limiter=self.first)
        b = Upstox("secret-example-token", transport, limiter=self.second)
        for client in (a, b):
            with self.assertRaises(ApiError) as cm:
                client.quotes(["NSE_EQ|1"])
            self.assertEqual(cm.exception.status, 429)
            self.assertEqual(cm.exception.retry_after, 120)
        self.assertEqual(len(calls), 1)
        self.assertNotIn(b"secret-example-token", self.path.read_bytes())

    def test_window_limits_and_api_token_isolation(self):
        self.first.limits = self.second.limits = ((1, 2), (60, 3), (1800, 4))
        self.first.acquire("/v2/market-quote/quotes?a=1")
        self.second.acquire("/v2/market-quote/quotes?a=2")
        with self.assertRaises(Cooldown):
            self.first.acquire("/v2/market-quote/quotes?a=3")
        self.second.acquire("/v3/historical-candle/intraday/KEY/minutes/5")
        RateLimiter("other-token", self.path, clock=lambda: self.now).acquire(
            "/v2/market-quote/quotes"
        )
        self.now += 2
        self.first.acquire("/v2/market-quote/quotes")
        with self.assertRaises(Cooldown) as cm:
            self.second.acquire("/v2/market-quote/quotes")
        self.assertGreater(cm.exception.retry_after, 1)
        self.now += 60
        self.first.acquire("/v2/market-quote/quotes")
        with self.assertRaises(Cooldown):
            self.second.acquire("/v2/market-quote/quotes")
        self.now += 1800
        self.first.acquire("/v2/market-quote/quotes")

    def test_backoff_increases_and_success_resets_it(self):
        path = "/v2/market-quote/quotes"
        self.assertEqual(self.first.limited(path), 60)
        self.now += 60
        self.assertEqual(self.second.limited(path), 120)
        self.now += 120
        self.first.acquire(path)
        self.first.succeeded(path)
        self.assertEqual(self.second.limited(path), 60)

    def test_non_429_error_is_not_retried_or_cooldown(self):
        def transport(*args, **kwargs):
            raise ApiError("Upstox", 401)

        broker = Upstox("test", transport, limiter=self.first)
        with self.assertRaises(ApiError) as cm:
            broker.verify()
        self.assertEqual(cm.exception.status, 401)
        self.second.acquire("/v2/market/status/NSE")
