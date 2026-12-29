# Page copies for the weekly listing check

Every Monday evening (with a backup early Tuesday) a GitHub Action (`.github/workflows/page-snapshots.yml` on `main`)
opens each organizer page linked from `data/events.json`, saves the lines mentioning dates, times, prices or the
listing's name, scans Triangle anchor hubs for fresh events, and builds a week-over-week triage briefing.

- `briefing.md`: prioritized weekly check briefing (expiring dates, red flags, week-over-week diffs, held watch, fresh leads).
- `discover.json`: newly discovered upcoming events from Triangle anchor hubs.
- `index.json`: every fetched page, its HTTP status and its excerpt file.
- `pages/*.txt`: the excerpts.

This branch is replaced every week. Nothing here appears on the site.
