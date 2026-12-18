# Shared Upstox rate-limit recovery

SLO and SFNO use one access token. The published standard API quotas are 50
requests/second, 500/minute and 2,000/30 minutes, per API/user. Each bulk quote
request counts once, regardless of instruments (up to 500). Source:
https://upstox.com/developer/api-documentation/rate-limiting/

Changes:

- SFNO batches its 202 selected instruments in one request instead of three.
- SLO batches generated-call underlying quotes once per minute; it no longer
  sends one request per called stock each minute.
- SLO fetches call-report one-minute history every five minutes, still preserving
  every one-minute OHLC bar and performing the existing final EOD refresh.
  Reporting extrema can appear up to five minutes later; entry/exit rules are unchanged.
- Repeated quote requests within two seconds reuse the original response and
  broker timestamp. Five-minute candle responses never cross a completion boundary.
- One stdlib quota module in SFNO coordinates both processes via SQLite using
  token hashes and normalized API keys. Headroom: 40/second, 400/minute and
  1,800/30 minutes. SLO loads this module through its existing SLO_STRADER_ROOT
  interface without loading another project's credentials. Standalone SLO retains
  local server-429 cooldown handling if that shared source is unavailable.
- On HTTP 429, Retry-After is respected; absent a usable header, shared cooldown
  increases 60/120/240 seconds up to 30 minutes. Requests fail promptly during
  cooldown so the scanner remains responsive instead of repeatedly hammering.
- Successful requests after cooldown reset backoff. Restarting preserves shared
  quotas/cooldowns; restarting does not reset the broker's rolling quota.
- Fake test transports do not consume production quotas. Existing provider
  return types, broker freshness checks, strategy thresholds and paper ledgers remain.

The shared quota state is state/upstox-quota.sqlite3 in SFNO. It contains token
hashes, request times/API groups and cooldowns; it contains no token value.
Do not delete it to evade cooldown. Other apps using the same Upstox account can
still exhaust server quotas; the client will report the pending cooldown safely.

Regression tests cover shared clients, all three windows, independent API/token
budgets, header/backoff handling, non-429 failures, batched timestamps, quote-cache
expiry and complete minute-history retention on five-minute reporting refreshes.
