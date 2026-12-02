# Weekly listing check

This is the playbook for the automated weekly check. It keeps the site honest: only list things that are really happening.

Run it once a week (Tuesday morning). It takes one pass over `data/events.json`, then rebuilds the site and publishes it.

## The rules every listing must meet

A listing stays on the site only if all of these are true:

1. **Established host.** A venue, nonprofit, shop, city program, or a group with a long track record. Meetup groups count only with 6+ months of regular events and steady turnout (10+ people at recent events).
2. **It repeats**, weekly or monthly. One-off events are allowed only when they're built for meeting people (holiday volunteer drives, cleanups, one-day workshops).
3. **Proof it's happening.** The organizer's own page, calendar or social account shows either the specific date, or a stated weekly/monthly schedule with activity in the last 30 days. Listings that only appear on aggregators (Eventbrite search pages, tourism calendars, magazine roundups) don't count on their own.
4. **Built for newcomers.** A lesson, rotating partners, a host who seats new people, or a shared task. Weekly trivia with a live host at an established bar or brewery also counts. Say in `firstTime` that it's easiest with a friend or two and that you can ask the host whether a team has room.
5. **Volunteering means working alongside other volunteers.** List group shifts anyone can sign up for: sorting, packing, cleanups, trail work, helping run a public event. Leave out one-on-one support or coaching roles (for example, coaching people with disabilities), roles that need special skills or training, roles that take only one or two volunteers in total, short set-up jobs for an organization's private party, and events meant for families with kids.
   Ongoing roles on the Volunteer tab (programs, such as animal shelter volunteering) may need an application or orientation first; keep those when the work is hands-on alongside staff or other volunteers. Leave out one-on-one support roles and transport- or admin-only roles.

**Where.** Each listing belongs to one area, set in `city`:
- `"durham"`: Durham.
- `"raleigh"`: Raleigh, plus Garner at the city edge.
- `"chapelhill"`: Chapel Hill & Carrboro, plus the Paws4ever (Mebane) and Goathouse Refuge (Pittsboro) animal shelters.

Leave out other towns (for example Hillsborough, Cary, Apex, Morrisville and Wake Forest).

Calendar listings must be things you can **show up to on a date**:
- `"entry": "show"`: just show up, no paperwork.
- `"entry": "signup"`: a quick sign-up or ticket for that date (most volunteer shifts, one-day workshops).

Anything that needs joining first (memberships like Toastmasters, applications, orientations, leagues) is a **program** (`"kind": "program"`). Programs stay in the data but are not shown on the site.

**Classes and workshops** (pottery, drawing, painting, printmaking, sewing, improv) are listed as `"entry": "signup"` events:
- Price cap: about $50 per session on average with materials included, or up to about $100 for a one-day workshop.
- One-day workshops show on their dates. Multi-week classes show only on their **first session date**, with `"multi": true` and the full schedule in `"schedule"` (days, times, number of weeks, end date, when registration opens).
- Remove a class once it's sold out with no waitlist, or once its first session has passed.
- Beginner-friendly only. Leave out advanced-only sessions.

## Fields that matter

- `tier: "confirmed"`: shows only the dates in `dates` (dates the organizer has posted).
- `tier: "regular"`: shows the `recurrence` pattern about six weeks ahead of the build date, skipping major holidays, plus anything in `dates`. Use only when the organizer states the schedule and was active in the last 30 days.
- `except`: dates that are cancelled or skipped.
- `hold: true` (+ `holdReason`, `holdSince`): hides a listing without deleting it.
- `lastChecked`: the date you last verified it.
- `geo`: the map pin `[latitude, longitude]` for the address, used for calendar travel-time alerts. If you change an `address`, delete its `geo` (a wrong pin is worse than none).
- Never change an `id`. People's saved plans and shared links depend on it.

## Steps

0. **Check how you'll read organizer pages.** Fetch two listing URLs from `data/events.json`. If both fail with a network error (for example `403`, `host_not_allowed`, `ENOTFOUND` or a timeout), this run can't open websites directly. Use the page copies instead:
   - Every Monday evening (with a backup run early Tuesday) a GitHub Action (`.github/workflows/page-snapshots.yml`) opens each organizer page, scans 25 Triangle anchor hubs, and builds a week-over-week triage briefing on the `snapshots` branch. Run `git fetch -q origin snapshots`, then read **`git show origin/snapshots:briefing.md`** first. Use `git show origin/snapshots:index.json` and `git show origin/snapshots:pages/<file>` whenever you need the full excerpt for a listing.
   - Use the copies only if `fetchedAt` is from the last 2 days. Combine them with web search, which works from the cloud.
   - If there are no recent copies, that's a setup problem, not a listing problem. Don't put anything on hold and don't change any `lastChecked`. Skip to step 7, rebuild and publish, and put "Couldn't open web pages this week" at the top of your summary.
   - A page that returned `403` or a network error, or a copy with no dates, tells you nothing about the listing: check it with web search before counting a miss. A `404` or `410` means the page is gone, so look for the organizer's new page.
1. Read `data/events.json` and `origin/snapshots:briefing.md`.
2. Work through the triage priorities in `briefing.md` so urgent updates and real changes get full attention:
   - **Expiring `confirmed` events (<= 14 days left):** Check each listing's snapshot and any newly spotted dates or hub leads. Add confirmed future dates to `dates`, or hold/remove one-off events once past or sold out with no waitlist.
   - **Red-flag alerts (`404`/`410`, cancellations, sold out, stale `lastChecked`):** Fix moved URLs, add cancelled dates to `except`, remove sold-out classes without waitlists, and resolve any listing whose `lastChecked` is > 10 days old.
   - **Week-over-week changed pages & blocked pages:** Inspect every changed listing's snapshot excerpt for day, time, venue, cost, or schedule changes, and verify the short list of blocked/empty pages via web search.
   - **Unchanged HTTP 200 listings:** For `regular` listings whose organizer pages loaded cleanly with no changes since last week, double-check any upcoming holiday skips and update `lastChecked` to today.
   - **Held listings watch:** Delete any listing held 8+ weeks with no sign of life, and check any held listing flagged with a restore signal (new upcoming dates on its organizer page).
3. If a listing **can't be verified** (a miss). Its `lastChecked` date tells you whether last week was a miss too:
   - First miss (`lastChecked` is 10 days old or less): leave it, but if its next date is within 7 days and there's real doubt, set `hold: true` with a reason.
   - Two weekly misses in a row (`lastChecked` is more than 10 days old), or the organizer says it ended: set `hold: true`, `holdReason`, `holdSince`.
   - Held for 8+ weeks with no sign of life: delete the listing.
   - A held listing that shows new activity: remove `hold` and set `lastChecked`.
4. **Read visitor reports.** List open GitHub issues with the REST API: `gh api "repos/stephen-olson/same-time-next-week/issues?state=open&per_page=100"` (skip items that have a `pull_request` field; `gh issue` commands don't work in cloud runs). For each issue labeled `problem`, check the organizer's page and fix the listing if the report is right. For each issue labeled `suggestion`, check it against the rules above. Don't comment on, label or close issues: the owner does that.
   For each issue labeled `volunteer-submission` (posted by organizations), verify before suggesting it: the organization has a public website; the opportunity appears on that website or its own sign-up page; nonprofits show up in the IRS Tax Exempt Organization Search (apps.irs.gov/app/eos); the location is public or the organization's facility; nothing asks volunteers to pay beyond a stated background-check fee. If any check fails, don't suggest it. Never contact anyone yourself.
5. **Weekly discovery radar (don't add new listings automatically).** Spend a few web searches hunting for fresh Triangle leads—especially new regular clubs, classes, jams, and hands-on group volunteer shifts—then verify each lead against the organizer's *own* page and every rule above before adding it to `data/candidates.json` (same fields, plus a `whyItQualifies` note) for the owner to review:
   - **Triangle anchor hubs:** Review Section 6 of `briefing.md` and `git show origin/snapshots:discover.json` (generated automatically from 25 Triangle hubs including Triangle Land Conservancy, PineCone, NC Botanical Garden, Durham Central Park, NC Museum of Art, Nasher Museum, Inter-Faith Food Shuttle, Keep Durham Beautiful, SEEDS, Freeman's Creative, Raleigh City Farm, Triangle Country Dancers, Mettlesome Theater, Peel Gallery, Dingo Dog Brewing, Durham Art Guild, Transfer Co., Claymakers, The Bike Library, Dix Park, Oaks & Spokes, Triangle Blues Society, Black Sheep Comedy, Speakeasy Carrboro, and Chapel Hill Public Library)—skip anything already listed in `data/rejected.json`, and scan Activate Good, Raleigh Parks, The Scrap Exchange, and Durham/Wake/Orange public libraries for new group workdays or recurring series.
   - **TikTok & Reddit radar:** Search recent posts on `site:tiktok.com` and `site:reddit.com` (`r/bullcity`, `r/raleigh`, `r/chapelhill`) for phrases like `"run club"`, `"craft night"`, `"book club"`, `"trivia"`, `"open mic"`, `"game night"`, `"dance"`, or `"volunteer"` in Durham, Raleigh, Chapel Hill or Carrboro. Treat TikTok/Reddit strictly as a lead source: extract the venue or group name, then verify it directly on the organizer's own website or calendar before adding to `data/candidates.json`.
   - **Fill thin topics first:** Check the Thin-Topic Radar table in `briefing.md` (Section 5) and prioritize city × topic cells with <= 2 active listings alongside hands-on group volunteer shifts.
6. Keep text written for visitors: plain, short, no mention of how the information was found.
7. Rebuild, lint, and test: `python3 -I build.py --lint && python3 -m unittest discover -s tests` (the site address and form links come from `config.json`). Fix any lint warnings you can (stale past-month copy, expired listings, missing `geo` pins, or duplicates) and make sure all tests pass. Always rebuild weekly, even if nothing changed, because the six-week window moves with the build date.
8. Publish: first set the commit identity so the owner's email stays private: `git config user.name "Stephen Olson"` and `git config user.email "stephen-olson@users.noreply.github.com"`. Then commit `data/` and `docs/` on `main` with the message `Weekly listing check YYYY-MM-DD` and push to `main`.
9. Write a short summary: listings updated, put on hold, removed, new dates added, and candidates suggested.
