# intern-scan

Scans company job boards and GitHub intern trackers every 10 minutes for new 2027 intern / co-op postings.

- `scan.py` scanner (stdlib only); `companies.json` registry built by `build_registry.py` from `tiers.py` and `manual_boards.json`.
- `latest.json`: output of the most recent run. `recent.json`: every reportable new posting from the last 72 hours, newest first.
- `postings.csv` (and `postings.xlsx`): every posting found so far, one row each, never trimmed. Sorted by group, newest first within each group. Built by `make_sheet.py`. Jobright posting dates are not used (they are unreliable), so Jobright-only rows have no posting date, only first seen.
- Links page (GitHub Pages, built by `make_page.py`): https://abhirajtiwari12.github.io/intern-scan/
- `.github/workflows/scan.yml`: the schedule (cron every 10 minutes, and each run also queues the next one, because GitHub cron often runs late). Disable the workflow in the Actions tab to stop it. Dedupe state is kept in the Actions cache; a daily copy is committed.
