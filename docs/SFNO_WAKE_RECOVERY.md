# SFNO wake and EOD recovery — 2026-12-08

Confirmed failures:

- Mac idle-sleep records coincide with missing daytime scan intervals, including
  the 14:16–14:51 interval and repeated late-session sleeps.
- At 20:53, 81 generated calls existed, but today's EOD report file, frozen
  report and report-delivery records were absent. The runner had entered its
  next-session wait after the 15:35 deadline passed.
- A deterministic regression test reproduces a stale time value crossing that
  deadline during a blocking operation; the old scheduler could skip the report
  and continue waiting until midnight.

Changes in runner.py:

- Refresh the clock before EOD processing and before market-window decisions.
- Pending reports remain due after the exact scheduled timer slot.
- Waiting rechecks pending reports and detects late/resumed wakes.
- Failed report delivery keeps a five-minute retry delay instead of busy retrying.
- Process-scoped caffeinate prevents idle system sleep from premarket preparation
  through close/report delivery; it releases after work completes. No permanent
  system power settings were changed. Explicit lid/power sleep still pauses local
  execution; wake recovery cannot recreate missed live price observations.
- Existing price-crossing rules, alert baselines, deduplication, credentials,
  intraday-project separation and quota protections were preserved.

Validation: all 92 SFNO tests pass, including eight recovery tests. Today's
report was rebuilt from actual one-minute broker data: 81 calls, nine Telegram
parts, all nine acknowledged by Telegram. Original live calls were not reissued.
Current state is waiting for the next NSE session.
