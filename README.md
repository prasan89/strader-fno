# strader-fno

Scan the 200 most liquid NSE cash stocks with active equity futures, plus NIFTY
and BANKNIFTY, every five minutes. Send Telegram alerts above the upper outer
level or below the lower outer level. Upstox supplies instruments, daily candles
and quotes.

The indices use their own previous completed session's high/low and the same
Midpoint Range coefficients. They are added after stock ranking, so a 200-stock
configuration scans 202 instruments. Zero index volume does not exclude them.
Cached stock snapshots are upgraded without refetching stock history. A separate
`state/index-levels-YYYY-MM-DD.xlsx` workbook contains index levels while existing
stock comparison workbooks and edits are preserved. Use `--stocks-only` on
`scan` or `prepare` to exclude the indices. Index EOD results use points and
percentages; stock results remain per-share changes.

## End-of-day call report

Every generated breakout/breakdown is saved at its signal price and time, whether or not Telegram delivery succeeds immediately. At the published market close plus five minutes (normally **15:35 IST**), the existing SFNO bot sends the daily performance report. The automatic scanner wakes specifically for this report; the supplied-level watcher also supports it.

For each call, the report shows the symbol, direction, call time/price, maximum favorable move after the call, highest observed rise, whether a favorable 1% move was reached, the full-day high and its percentage against the call price, closing price, closing gain/loss percentage, and gross P&L per share. BUY calls measure upward movement; SELL calls measure downward movement. A 1% peak may still finish as a closing loss. These are underlying reference-price results assuming a hold to close before costs; SFNO does not execute stock orders.

One-minute Upstox OHLC history fills in moves between quote polls. Pre-call bars and after-hours prices are excluded from the 1% result. Partial first minutes, history gaps and unavailable closing candles are flagged rather than converted to false failures or fabricated P&L.

Targets and moves are signed: **bullish +1.00%**, **bearish −1.00%**. Bearish rows display lows and negative price changes; a fall can produce a positive directional profit. Bullish rows display highs and positive target moves. Corrected resends archive the original report and retain per-part delivery progress.

The scanner also samples called stocks just after the close. If a final candle is unavailable, only a broker quote timestamped within the last regular-session minute can supply a closing reference; the report labels that source and time. Broker day-high values are separate from the post-call 1% measurement.

Calls and report deliveries survive restarts. Failed report parts retry; completed parts are skipped. JSON/CSV reports are saved in `state/reports/calls-YYYY-MM-DD.*`. Read a report with `PYTHONPATH=src python3 -m strader_fno call-report --session YYYY-MM-DD`. The standalone calculation module is vendored identically in SLO and SFNO, which keep separate bots and state.

## Strategy and selection

The user adopted Midpoint Range after reviewing reference levels. The exact
proprietary JFT formula remains unconfirmed; see docs/formula-investigation.md.

For the previous completed NSE session's high H and low L, let P = (H + L) / 2
and R = H - L:

| Zone | Upper | Lower |
| --- | --- | --- |
| Outer, triggers alerts | P + 0.98R | P - 0.98R |
| Inner | P + 0.76R | P - 0.76R |
| Reference | P + 0.29R | P - 0.29R |

Levels use Decimal arithmetic, are rounded to two decimals and frozen for the
trading day. Today's unfinished daily candle is never an input. Published NSE
holidays and special sessions, including weekend trading, come from Upstox's
calendar. History must include the actual previous trading session.

Select NSE cash EQ underlyings with unexpired equity futures, excluding indices
and duplicate expiries. Rank by mean(closing price * volume) across the last 20
traded sessions and select 200. This is a liquidity proxy, not exact turnover or
market-cap ranking. Stocks with inadequate or stale history are excluded and
any selection shortfall is reported. History, catalogue and levels cache daily.

## Setup

Requires Python 3.11+ with no third-party runtime dependencies. From the repo:

    PYTHONPATH=src python3 -B -m strader_fno setup

Open http://127.0.0.1:8765. Enter an Upstox access token or the API key and secret
of an app with the exact registered redirect http://127.0.0.1:8765/callback.
Enter the Telegram bot token and chat ID; start the bot in Telegram first.
The save button verifies Upstox and sends a labelled Telegram setup test before
.env is saved with permissions
600. Credentials and state are ignored by Git. Setup binds only to localhost
and closes after successful saving. Renew the Upstox token here when it expires.

### Avoid daily token copying

Upstox's [Analytics Token](https://upstox.com/developer/api-documentation/analytics-token/)
is valid for one year and supports the scanner's market quotes, historical data
and market information APIs from a laptop without a whitelisted static IP.
Generate it in Upstox Developer Apps → Analytics → Generate Token and enter it
as the access token in local setup. Connection verification uses a market
information endpoint, which works with both standard and Analytics tokens.
The scanner does not require a User API profile lookup.

A saved client ID and client secret cannot silently renew a standard OAuth
access token. Upstox's [Access Token Request](https://upstox.com/developer/api-documentation/access-token-request/)
can initiate daily requests, but each request still needs the account holder's
approval and a public notifier webhook. This app does not currently schedule
that flow. The one-year Analytics token avoids that daily renewal requirement.

## Prepare and scan

    PYTHONPATH=src python3 -B -m strader_fno prepare
    PYTHONPATH=src python3 -B -m strader_fno scan

Default mode observes latest traded prices at 09:20:05, 09:25:05, etc. IST, in
batches of 100. BREAKOUT means previous observed price <= upper outer and new
price > upper outer. BREAKDOWN means previous observed price >= lower outer
and new price < lower outer. Equality alone is not a signal. Previous close
seeds each new session, capturing opening gaps and first observed crossings.
Brief moves between observations may be missed.

Optional completed five-minute candle-close mode:

    PYTHONPATH=src python3 -B -m strader_fno scan --mode candle_close

This mode fetches each instrument's intraday bars, rejects unfinished bars,
and includes the final 15:30 close with a one-minute grace period. Latest-price
quotes older than 60 seconds and candle closes older than 120 seconds are
rejected. Status reports fresh quotes, missing instruments and request failures.

Send once per direction per stock per session. SQLite persists observations
and pending delivery across restarts. Scanner events expire after ten minutes;
old-session events are never sent the next day. Telegram delivery is at-least-once:
an ambiguous timeout can cause a retry duplicate. Auth failures stop scanning;
transient failures retry. A state directory permits only one active scanner.

## Today's historical analysis

    PYTHONPATH=src python3 -B -m strader_fno replay-today
    PYTHONPATH=src python3 -B -m strader_fno replay-today --send

Analyse today's completed five-minute candle closes and report the first
crossing of each outer boundary per stock. --send delivers chronological pages
to Telegram labelled HISTORICAL CHECK. These results cannot reconstruct every
latest-price observation or intrabar crossing. Replay does not change live
alert state. Reports record coverage, API failures and sent page counts in
state/replay-YYYY-MM-DD.json. Repeating --send sends the report again. The
intraday replay endpoint supplies the current day's data only.

## Automatic operation on this Mac

    PYTHONPATH=src python3 -B -m strader_fno install-service
    PYTHONPATH=src python3 -B -m strader_fno status
    PYTHONPATH=src python3 -B -m strader_fno stop-service

Installation verifies both connections, then starts the macOS LaunchAgent at
~/Library/LaunchAgents/com.strader-fno.scanner.plist. It starts on login, waits
outside trading hours and prepares data 25 minutes before opening. The first
quote scan is five minutes after opening, plus five seconds for data delivery. The Mac must
remain awake and online with a valid Upstox token. Authentication must be renewed
locally when it expires. Credentials are not stored in the plist. Pass
--mode candle_close to install the alternative observation mode.

Logs: state/scanner.log and state/scanner-error.log. Status: state/status.json.
The automatic scanner sends Telegram holiday reminders at 08:00 IST on an NSE
trading holiday and at 06:00 IST the day before. Each includes the holiday name
and next scan time. An awake, connected Mac is required; waking late catches up
on reminders still relevant that day. Successful deliveries are saved in
state/holiday-reminders.json to prevent repeats after restarting. Failed sends
retry after five minutes; an ambiguous Telegram timeout can cause a duplicate.
Regular weekends and settlement-only holidays do not trigger holiday reminders.
Snapshots: state/levels-YYYY-MM-DD.json, including selected symbols, instrument
keys, prior-session OHLC, liquidity scores and six levels.

## Excel cross-check at 09:20

Daily preparation automatically writes state/levels-YYYY-MM-DD.xlsx alongside
the cache before the first scan. The workbook contains all selected stocks with
exact cached levels, prior-session high/low/close, midpoint, range and ranking.
The Compare JFT sheet has yellow cells for entering your chart's six actual JFT
values, difference formulas and a MATCH/DIFF result. Formula and sources records
the candidate coefficients and the unconfirmed proprietary JFT reconstruction.

    PYTHONPATH=src python3 -B -m strader_fno export-levels --session 2026-11-12

This command exports a saved cache without calling Upstox. Automatic exports
preserve any existing dated workbook and comparison edits. Explicit --overwrite
replaces an existing workbook. Excel recalculates comparison formulas on opening.
The scheduled export still requires fresh daily data, a valid Upstox token and
an awake, connected Mac.

## Research and manual levels

    PYTHONPATH=src python3 -B -m strader_fno research
    PYTHONPATH=src python3 -B -m strader_fno history --instrument 'NSE_EQ|INE123W01016' --session 2026-11-12

Saved reference comparisons: docs/cross-check-2026-11-12.json. Original watch
command supports supplied, dated upper boundaries and polls every five seconds;
it is separate from the automatic scan command.

## Tests

    PYTHONPATH=src python3 -B -m unittest discover -s tests -v

Deterministic tests cover eligibility, ranking, cache recovery, holidays, special
sessions, stale data, strict crossings, both directions, duplicates, expiry,
replay, OAuth state, verified setup and private credential storage. Unit tests
make no authenticated external calls.
