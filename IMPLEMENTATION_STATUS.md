# Existing SFNO status

Original Midpoint Range scanner and Telegram bot remain here. Intraday momentum
moved to /Users/I565711/sfno-intraday-momentum at the user's request. Its execution
hooks, commands, helper methods and tests were removed from existing SFNO.

The Upstox 429 fix remains; see docs/UPSTOX_RATE_LIMIT_RECOVERY.md.
All 84 existing SFNO/rate-limit tests pass after separation. Existing credentials,
production journals, levels and bot were preserved. No intraday execution remains.
