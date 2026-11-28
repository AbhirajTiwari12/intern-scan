# intern-scan

Scans company job boards and GitHub intern trackers every 10 minutes for new 2027 intern / co-op postings.

- `scan.py` scanner (stdlib only); `companies.json` registry built by `build_registry.py` from `tiers.py` and `manual_boards.json`.
- `latest.json`: output of the most recent run. `recent.json`: every reportable new posting from the last 72 hours, newest first.
- `.github/workflows/scan.yml`: the schedule (cron every 10 minutes, and each run also queues the next one, because GitHub cron often runs late). Disable the workflow in the Actions tab to stop it. Dedupe state is kept in the Actions cache; a daily copy is committed.
