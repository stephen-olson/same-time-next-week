# Same Time Next Week

Things to do with people in Durham, Raleigh, and Chapel Hill & Carrboro, NC: jams, dances, classes, run clubs, game nights and volunteer shifts, mostly ones that repeat, so you keep seeing the same faces.

## What's here

| Path | What it is |
| --- | --- |
| `data/events.json` | Every listing. This is the only file you edit by hand. |
| `config.json` | The site address, the links to the suggestion, problem-report and volunteer forms, and `goatcounter`: the site code from goatcounter.com for anonymous, cookie-free visit counts (leave it empty to turn counting off). |
| `template.html` | The page design and app code. |
| `build.py` | Builds the site into `docs/`. |
| `docs/` | The published website (GitHub Pages serves this folder). |
| `docs/cal/*.ics` | Calendar feeds for Apple, Google and Outlook. |
| `UPDATE.md` | The weekly listing check: rules and steps. |
| `tools/snapshot.py` | Saves the date and time lines from each organizer page for the weekly check (with a Playwright Chromium fallback for JS-rendered calendars). |
| `tools/discover.py` | Scans 25 Triangle anchor hubs (WordPress Tribe & Squarespace JSON APIs, Chapel Hill Public Library, iCal `.ics`, and HTML hubs) for newly posted hikes, jams, dances, classes, and volunteer shifts and writes `discover.json` on the `snapshots` branch. |
| `tools/triage.py` | Diffs this week's snapshots against last week's and writes `briefing.md` on the `snapshots` branch (expiring confirmed events, dead links/cancellations, changed pages, held watch, thin-topic radar, and fresh leads). |
| `tools/candidates.py` | CLI helper (`list`, `promote`, `reject`) to review `data/candidates.json` without hand-editing JSON and remember rejected leads in `data/rejected.json`. |
| `.github/workflows/daily-rebuild.yml` | Rebuilds the site every morning so dates roll forward on their own, even if the weekly check doesn't run. No Claude usage. |
| `.github/workflows/page-snapshots.yml` | Runs `snapshot.py`, `discover.py`, and `triage.py` on Monday evening (with a backup run early Tuesday) and saves the results on the `snapshots` branch. |
| `.github/workflows/verify.yml` | Builds and runs `tests/test_site.py` on pushes and PRs. |
| `print/corkboard-flyer.pdf` | Ready-to-print US Letter corkboard flyer with a verified QR code for coffee shops, libraries, and community boards. |

## Build

```bash
python3 -I build.py --lint
```

The site address and form links come from `config.json`. Pass `--lint` to check for stale copy, missing map pins, expired listings, or duplicates.

## How it stays up to date

Every day at about 5am Eastern, a GitHub Action rebuilds the site from `data/events.json`, so the six-week window rolls forward and past dates drop off even if the weekly check can't run (for example, when Claude usage runs out).

Every week:

1. Monday evening (20:17 UTC, with a backup at 05:17 UTC Tuesday), a GitHub Action saves page copies from each organizer, scans 25 Triangle anchor hubs, and builds a week-over-week triage briefing (`briefing.md`) on the `snapshots` branch.
2. Tuesday at about 15:00 UTC (10am Eastern), right after the owner's weekly Claude usage resets, a scheduled Claude Code cloud session follows `UPDATE.md`. Starting from `briefing.md`, it prioritizes expiring events, dead links, cancellations, and changed pages, scouts fresh Triangle leads (from `discover.json`, TikTok, Reddit, and local volunteer hubs) into `data/candidates.json`, runs tests, rebuilds the site and publishes it.

## How listings work

- Calendar events are things you can show up to on a date. Ones that need a quick sign-up or ticket are marked **Sign up first**.
- Things that need joining first (memberships, applications, leagues) stay in the data but aren't shown. Multi-week classes appear on their first session date.
- Weekly and monthly events are shown about six weeks ahead of the last build. If the weekly check stops running, listings run out rather than going stale.

See `UPDATE.md` for the full quality rules.
