#!/usr/bin/env python3
"""Build a prioritized weekly triage briefing from page snapshots and discovery leads.

Compares this week's page snapshots against data/events.json (and optionally last
week's snapshots) to pinpoint exactly what needs human/AI attention during the
Tuesday check:
  1. Expiring confirmed events (with newly spotted dates from snapshots & discover.json)
  2. Red-flag alerts (404/410s, cancellations, sold out, hiatus, stale lastChecked)
  3. Week-over-week page changes + blocked pages needing web search
  4. Held listings watch (8+ week deletions & potential restore signals)
  5. Build lint warnings + thin city×topic coverage radar
  6. Fresh Triangle discovery leads from discover.json

Writes `briefing.md` and `triage.json` into SNAPSHOT_DIR.

Usage:
  python3 -I tools/triage.py SNAPSHOT_DIR [--prev PREV_DIR] [--today YYYY-MM-DD]
"""
import argparse
import datetime as dt
import difflib
import json
import pathlib
import re
import shutil
import sys
import urllib.parse
from collections import Counter, defaultdict

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import build  # noqa: E402
import snapshot  # noqa: E402

EXPIRING_WINDOW_DAYS = 14
STALE_CHECK_DAYS = 10
HOLD_PRUNE_DAYS = 56  # 8 weeks per UPDATE.md

MONTH_MAP = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6,
    "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
ISO_DATE_RE = re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b")
MON_DATE_RE = re.compile(
    r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|"
    r"aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    r"\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(20\d\d))?\b",
    re.I,
)
SLASH_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(20\d\d|\d{2}))?\b")

RED_FLAG_RE = re.compile(
    r"\b(?:eventcancelled|cancel(?:led|ed|ing)?|postpone[ds]?|reschedul(?:ed|ing)|"
    r"sold\s+out|waitlist(?:ed)?|permanently\s+closed|on\s+hiatus|"
    r"no\s+longer\s+(?:meeting|happening|running|held|offered|open)|"
    r"discontinued|suspended\s+until)\b",
    re.I,
)
POLICY_NOISE_RE = re.compile(
    r"(?:cancellation\s+policy|cancel\s+policy|refund|transfer\s+policy|24\s+hours|48\s+hours|"
    r"72\s+hours|days?\s+(?:prior|notice|before|in\s+advance)|inclement\s+weather|"
    r"in\s+the\s+event\s+of|weather\s+cancel|subject\s+to\s+cancel|may\s+be\s+cancel|"
    r"right\s+to\s+cancel|if\s+you\s+need\s+to\s+cancel|to\s+cancel\s+your|"
    r"what\s+if\s+i\s+need\s+to\s+cancel|how\s+to\s+cancel|you\s+can\s+cancel|"
    r"request\s+that\s+you\s+cancel|how\s+does\s+your\s+waitlist|"
    r"makeup\s+date\(?s?\)?\s+will\s+only|cannot\s+be\s+present|"
    r"(?:road|street|lane|bridge|portion\s+of|trailhead|parking\s+lot)\b.*permanently\s+closed|"
    r"cancel\s+at\s+any\s+time|cancel\s+your\s+registration|waitlist\s+policy|"
    r"join\s+(?:the\s+)?waitlist\s+if|free\s+cancellation|no\s+refunds?)",
    re.I,
)
HARD_RED_FLAG_RE = re.compile(
    r"\b(?:eventcancelled|sold\s+out|permanently\s+closed|on\s+hiatus|"
    r"no\s+longer\s+(?:meeting|happening|running|held|offered)|"
    r"cancelled\s*:|canceled\s*:|postponed\s*:)\b",
    re.I,
)
LEAD_BOOST_RE = re.compile(
    r"\b(?:volunteer|workday|cleanup|clean-up|invasive|planting|jam|open\s+mic|contra|"
    r"dance|improv|sketch|workshop|craft|sewing|pottery|print|knit|crochet|book\s+club|"
    r"birding|hike|walk|run\s+club|ride|game\s+night|d&d|trivia|studio)\b",
    re.I,
)


def domain_of(url):
    host = urllib.parse.urlsplit(url or "").netloc.lower()
    return host[4:] if host.startswith("www.") else host


def strip_snapshot_header(text):
    """Return meaningful body lines from a snapshot .txt file (omitting volatile Fetched timestamp)."""
    out = []
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s == "…":
            continue
        if s.startswith(("URL:", "Fetched:", "For listings:")):
            continue
        out.append(s)
    return out


def extract_future_dates(text, today, after=None, max_days=150):
    """Extract sorted ISO dates in (after or today .. today + max_days] from snapshot text."""
    lo = after if after and after > today else today
    hi = today + dt.timedelta(days=max_days)
    found = set()

    def try_add(y, m, day):
        try:
            cand = dt.date(y, m, day)
        except ValueError:
            return
        if (after is not None and cand > after and cand <= hi) or (after is None and lo <= cand <= hi):
            found.add(cand)

    for m in ISO_DATE_RE.finditer(text or ""):
        try_add(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    for m in MON_DATE_RE.finditer(text or ""):
        mon = MONTH_MAP.get(m.group(1).lower())
        day = int(m.group(2))
        if not mon:
            continue
        if m.group(3):
            try_add(int(m.group(3)), mon, day)
        else:
            # Infer year: if month is earlier than today's month by >2 months, assume next year.
            y = today.year + 1 if mon < today.month - 2 else today.year
            try_add(y, mon, day)

    for m in SLASH_DATE_RE.finditer(text or ""):
        mon, day = int(m.group(1)), int(m.group(2))
        if not (1 <= mon <= 12 and 1 <= day <= 31):
            continue
        if m.group(3):
            yr = int(m.group(3))
            if yr < 100:
                yr += 2000
            try_add(yr, mon, day)
        else:
            y = today.year + 1 if mon < today.month - 2 else today.year
            try_add(y, mon, day)

    return sorted(x.isoformat() for x in found)


def load_snapshot_bundle(snap_dir):
    """Load index.json and map URL -> {entry, text, lines}."""
    if not snap_dir:
        return None, {}
    snap_path = pathlib.Path(snap_dir)
    idx_path = snap_path / "index.json"
    if not idx_path.exists():
        return None, {}
    idx = json.loads(idx_path.read_text(encoding="utf-8"))
    pages = {}
    for url, info in idx.get("pages", {}).items():
        norm_u = snapshot.normalize_url(url)
        text = ""
        if info.get("file"):
            fp = snap_path / info["file"]
            if fp.exists():
                text = fp.read_text(encoding="utf-8", errors="replace")
        pages[norm_u] = {
            "url": url,
            "info": info,
            "text": text,
            "lines": strip_snapshot_header(text),
        }
    return idx, pages


def red_flag_lines(lines):
    counts = Counter()
    order = []
    for line in lines:
        if line.strip().lower() == "cancel":  # bare UI modal button
            continue
        if not RED_FLAG_RE.search(line):
            continue
        segments = re.split(r"(?<=[.!?])\s+", line.strip()) if POLICY_NOISE_RE.search(line) else [line.strip()]
        for seg in segments:
            seg = seg.strip()
            if not seg or seg.lower() == "cancel":
                continue
            if RED_FLAG_RE.search(seg) and not POLICY_NOISE_RE.search(seg):
                if seg not in counts:
                    order.append(seg)
                counts[seg] += 1
    return [f"{k} (×{counts[k]})" if counts[k] > 1 else k for k in order]


def diff_meaningful_lines(prev_lines, cur_lines, words, limit=6):
    """Return compact +/- diff lines prioritizing lines with dates, times, prices, or title words."""
    if prev_lines == cur_lines:
        return []
    raw = list(difflib.unified_diff(prev_lines, cur_lines, lineterm="", n=0))
    changes = [l for l in raw if (l.startswith("+") and not l.startswith("+++"))
               or (l.startswith("-") and not l.startswith("---"))]
    if not changes:
        return []

    def score(line):
        body = line[1:]
        low = body.lower()
        s = 0
        if RED_FLAG_RE.search(body) and not POLICY_NOISE_RE.search(body):
            s += 5
        if snapshot.KEY.search(body):
            s += 3
        if any(re.search(rf"\b{re.escape(w)}", low) for w in words):
            s += 2
        return s

    scored = [l for l in changes if score(l) > 0]
    if not scored:
        return []
    scored.sort(key=lambda l: (-score(l), l[0] == "-"))
    out = []
    seen = set()
    for l in scored:
        trimmed = l[0] + " " + l[1:].strip()[:160]
        if trimmed not in seen:
            seen.add(trimmed)
            out.append(trimmed)
            if len(out) >= limit:
                break
    return out


def parse_iso_utc(s):
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def resolve_baseline_dir(cur_idx, prev_dir):
    """Pick the true week-old baseline so same-week backup runs don't erase week-over-week diffs."""
    if not prev_dir:
        return None
    p = pathlib.Path(prev_dir)
    if not (p / "index.json").exists():
        return None
    nested = p / "prev"
    if (nested / "index.json").exists():
        try:
            prev_idx = json.loads((p / "index.json").read_text(encoding="utf-8"))
            cur_ts = parse_iso_utc(cur_idx.get("fetchedAt"))
            prev_ts = parse_iso_utc(prev_idx.get("fetchedAt"))
            if cur_ts and prev_ts and (cur_ts - prev_ts) < dt.timedelta(days=3, hours=12):
                return nested
        except (ValueError, OSError):
            pass
    return p


def triage(snap_dir, prev_dir=None, today=None, events_path=None, save_baseline=False):
    today = today or dt.date.today()
    snap_path = pathlib.Path(snap_dir)
    events_file = pathlib.Path(events_path) if events_path else (ROOT / "data" / "events.json")
    data = json.loads(events_file.read_text(encoding="utf-8"))
    events = data["events"] if isinstance(data, dict) else data
    hol = build.holidays([today.year - 1, today.year, today.year + 1])

    cur_idx, cur_pages = load_snapshot_bundle(snap_path)
    if cur_idx is None:
        raise FileNotFoundError(f"No index.json found in {snap_path}")
    baseline_dir = resolve_baseline_dir(cur_idx, prev_dir)
    prev_idx, prev_pages = load_snapshot_bundle(baseline_dir) if baseline_dir else (None, {})

    discover_data = {}
    disc_path = snap_path / "discover.json"
    if disc_path.exists():
        discover_data = json.loads(disc_path.read_text(encoding="utf-8"))
    leads_by_domain = defaultdict(list)
    for lead in discover_data.get("leads", []):
        if lead.get("date") and lead.get("url"):
            leads_by_domain[domain_of(lead["url"])].append(lead)

    expiring = []
    red_flags = []
    changed = []
    blocked = []
    unchanged_ok = 0
    held_prune = []
    held_restore = []
    held_watching = 0

    active_events = [e for e in events if not e.get("hold") and e.get("kind") == "event"]
    active_programs = [e for e in events if not e.get("hold") and e.get("kind") == "program"]
    held_listings = [e for e in events if e.get("hold")]

    for e in events:
        eid = e["id"]
        urls = snapshot.listing_urls(e)
        primary_url = urls[0] if urls else ""
        words = snapshot.title_words([e])

        # Gather current & previous snapshot bundles for this listing's URLs.
        cur_recs = [cur_pages[u] for u in urls if u in cur_pages]
        prev_recs = [prev_pages[u] for u in urls if u in prev_pages]
        all_cur_lines = []
        all_prev_lines = []
        for rec in cur_recs:
            all_cur_lines.extend(rec["lines"])
        for rec in prev_recs:
            all_prev_lines.extend(rec["lines"])
        combined_text = "\n".join(all_cur_lines)

        # ---- Held listings watch ----
        if e.get("hold"):
            hs = e.get("holdSince")
            age_days = (today - build.d(hs)).days if hs else None
            if age_days is not None and age_days >= HOLD_PRUNE_DAYS:
                held_prune.append({
                    "id": eid, "city": e["city"], "title": e["title"],
                    "holdSince": hs, "ageDays": age_days, "reason": e.get("holdReason", ""),
                })
            # Check for restore signal: HTTP 200 snapshot with future date (> today) AND title word match
            ok_recs = [r for r in cur_recs if "error" not in r["info"] and r["info"].get("file")]
            if ok_recs and words:
                fut = extract_future_dates(combined_text, today, after=today, max_days=90)
                low_text = combined_text.lower()
                matched_words = [w for w in words if re.search(rf"\b{re.escape(w)}", low_text)]
                if fut and matched_words:
                    held_restore.append({
                        "id": eid, "city": e["city"], "title": e["title"],
                        "holdSince": hs or "", "reason": e.get("holdReason", ""),
                        "futureDates": fut[:6], "file": ok_recs[0]["info"].get("file", ""),
                        "url": primary_url,
                    })
                    continue
            if age_days is None or age_days < HOLD_PRUNE_DAYS:
                held_watching += 1
            continue

        # ---- Active listing checks ----
        # 1. Expiring confirmed events
        if e.get("kind") == "event" and e.get("tier") == "confirmed":
            occ = [x for x in build.occurrences(e, today, hol) if x >= today]
            last_dt = occ[-1] if occ else None
            days_left = (last_dt - today).days if last_dt else -1
            if days_left <= EXPIRING_WINDOW_DAYS:
                new_dates = extract_future_dates(combined_text, today, after=last_dt)
                # Also cross-check matching domain leads in discover.json
                hub_matches = []
                for dom in {domain_of(u) for u in urls if u}:
                    for lead in leads_by_domain.get(dom, []):
                        ld = lead.get("date", "")
                        if ld and (last_dt is None or ld > last_dt.isoformat()):
                            hub_matches.append(f"{ld} {lead.get('title', '')[:45]}")
                prim_rec = cur_pages.get(primary_url)
                snap_ref = (prim_rec["info"].get("file") or prim_rec["info"].get("error") or "missing") if prim_rec else "missing"
                expiring.append({
                    "id": eid, "city": e["city"], "title": e["title"],
                    "daysLeft": days_left, "lastDate": last_dt.isoformat() if last_dt else None,
                    "url": primary_url, "snapshot": snap_ref,
                    "spottedDates": new_dates[:8], "hubMatches": hub_matches[:5],
                })

        # 2. Red-flag alerts (404/410, cancellation/sold-out signals, stale lastChecked)
        dead_urls = [
            f"{r['url']} (HTTP {r['info'].get('status')})"
            for r in cur_recs if r["info"].get("status") in (404, 410)
        ]
        cur_flags = red_flag_lines(all_cur_lines)
        base_flag = lambda s: re.sub(r" \(×\d+\)$", "", s)
        prev_flag_set = {base_flag(x) for x in red_flag_lines(all_prev_lines)}
        new_flags = [l for l in cur_flags if base_flag(l) not in prev_flag_set]
        hard_flags = [l for l in cur_flags if HARD_RED_FLAG_RE.search(l)]
        chosen_flags = new_flags[:4] if new_flags else hard_flags[:3]

        lc = e.get("lastChecked")
        stale_days = (today - build.d(lc)).days if lc else None
        is_stale = stale_days is not None and stale_days > STALE_CHECK_DAYS

        if dead_urls or chosen_flags or is_stale:
            prim_rec = cur_pages.get(primary_url)
            new_set = set(new_flags)
            red_flags.append({
                "id": eid, "city": e["city"], "title": e["title"],
                "deadUrls": dead_urls,
                "flags": [{"line": l[:180], "isNew": (l in new_set) and bool(prev_idx)} for l in chosen_flags],
                "staleDays": stale_days if is_stale else None,
                "url": primary_url,
                "file": prim_rec["info"].get("file", "") if prim_rec else "",
            })

        # 3. Blocked / empty vs Week-over-week changes vs Unchanged OK
        ok_recs = [
            r for r in cur_recs
            if "error" not in r["info"]
            and r["info"].get("file")
            and (r["info"].get("excerptChars", 0) >= 80 or r["info"].get("structuredEvents", 0) > 0)
        ]
        if not ok_recs:
            reasons = sorted({
                r["info"].get("error") or f"empty ({r['info'].get('excerptChars', 0)} chars)"
                for r in cur_recs
            }) or ["not snapshotted"]
            blocked.append({
                "id": eid, "city": e["city"], "title": e["title"],
                "url": primary_url, "reasons": reasons,
            })
        elif prev_idx and all_prev_lines:
            diff_lines = diff_meaningful_lines(all_prev_lines, all_cur_lines, words)
            if diff_lines:
                changed.append({
                    "id": eid, "city": e["city"], "title": e["title"],
                    "url": primary_url, "file": ok_recs[0]["info"].get("file", ""),
                    "diff": diff_lines,
                })
            else:
                unchanged_ok += 1
        else:
            unchanged_ok += 1

    expiring.sort(key=lambda x: (x["daysLeft"], x["id"]))
    red_flags.sort(key=lambda x: (0 if x["deadUrls"] else 1 if x["flags"] else 2, x["id"]))
    held_prune.sort(key=lambda x: (-x["ageDays"], x["id"]))

    # 5. Build lint warnings & city×topic coverage matrix (matching template.html UI chips)
    lint_warnings = build.lint_events(events, today, hol)
    ui_topics = ("music", "dance", "art", "classes", "fitness", "comedy", "trivia", "games", "books", "volunteer")
    coverage = {c: Counter() for c in build.CITIES}
    for e in active_events:
        if build.occurrences(e, today, hol):
            city = e["city"]
            grp = "volunteer" if e.get("philanthropy") else (e["category"] if e["category"] in ui_topics and e["category"] != "classes" else "books")
            coverage[city][grp] += 1
            if e.get("isClass"):
                coverage[city]["classes"] += 1

    # 6. Prioritize discover.json leads by city
    dated_leads = defaultdict(list)
    hub_highlights = []
    for lead in discover_data.get("leads", []):
        if lead.get("excerpt"):
            hub_highlights.append(lead)
        elif lead.get("date") and lead.get("city") in build.CITIES:
            dated_leads[lead["city"]].append(lead)
    for c in dated_leads:
        dated_leads[c].sort(key=lambda x: (0 if LEAD_BOOST_RE.search(x.get("title", "")) else 1, x.get("date", ""), x.get("title", "")))

    # Page health counts
    all_pages = cur_idx.get("pages", {})
    pages_saved = sum(1 for v in all_pages.values() if v.get("file"))
    pages_browser = sum(1 for v in all_pages.values() if v.get("rendered"))
    pages_404 = sum(1 for v in all_pages.values() if v.get("status") in (404, 410))
    pages_err = sum(1 for v in all_pages.values() if "error" in v)

    summary = {
        "today": today.isoformat(),
        "fetchedAt": cur_idx.get("fetchedAt"),
        "prevFetchedAt": prev_idx.get("fetchedAt") if prev_idx else None,
        "counts": {
            "activeEvents": len(active_events),
            "activePrograms": len(active_programs),
            "held": len(held_listings),
            "pagesTotal": len(all_pages),
            "pagesSaved": pages_saved,
            "pagesBrowser": pages_browser,
            "pagesErrors": pages_err,
            "pages404": pages_404,
            "expiring": len(expiring),
            "redFlags": len(red_flags),
            "changed": len(changed),
            "blocked": len(blocked),
            "unchangedOk": unchanged_ok,
            "heldPrune": len(held_prune),
            "heldRestore": len(held_restore),
            "lintWarnings": len(lint_warnings),
            "discoverLeads": len(discover_data.get("leads", [])),
        },
        "expiring": expiring,
        "redFlags": red_flags,
        "changed": changed,
        "blocked": blocked,
        "heldPrune": held_prune,
        "heldRestore": held_restore,
        "heldWatching": held_watching,
        "lintWarnings": lint_warnings,
        "coverage": {c: dict(coverage[c]) for c in build.CITIES},
        "discoverErrors": discover_data.get("errors", {}),
    }

    md = render_markdown(summary, dated_leads, hub_highlights)
    (snap_path / "briefing.md").write_text(md, encoding="utf-8")
    (snap_path / "triage.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if save_baseline and baseline_dir and baseline_dir.resolve() != (snap_path / "prev").resolve():
        dst = snap_path / "prev"
        if dst.exists():
            shutil.rmtree(dst)
        dst.mkdir(parents=True, exist_ok=True)
        shutil.copy2(baseline_dir / "index.json", dst / "index.json")
        if (baseline_dir / "pages").is_dir():
            shutil.copytree(baseline_dir / "pages", dst / "pages")
    return summary


def render_markdown(s, dated_leads, hub_highlights):
    c = s["counts"]
    lines = [
        f"# Weekly Listing Check Briefing ({s['today']})",
        "",
        f"- **Snapshot:** `{s['fetchedAt']}` — **{c['pagesSaved']}/{c['pagesTotal']}** pages saved "
        f"({c['pagesBrowser']} via headless browser, {c['pagesErrors']} errors / {c['pages404']} dead 404s).",
    ]
    if s["prevFetchedAt"]:
        lines.append(f"- **Compared against last week:** `{s['prevFetchedAt']}` — "
                     f"**{c['changed']}** changed, **{c['unchangedOk']}** unchanged OK, **{c['blocked']}** need web search.")
    else:
        lines.append(f"- **Baseline run** (no previous snapshot diff) — **{c['unchangedOk']}** pages OK, **{c['blocked']}** need web search.")
    lines.append(
        f"- **Catalog:** {c['activeEvents']} active events, {c['activePrograms']} programs, {c['held']} held. "
        f"**Action queue:** {c['expiring']} expiring confirmed, {c['redFlags']} red flags, "
        f"{c['heldPrune']} held 8+ wk (delete), {c['heldRestore']} possible restores, {c['lintWarnings']} lint warnings."
    )
    lines.append("")

    # 1. Expiring confirmed
    lines.append(f"## 1. Expiring `confirmed` Events (<= {EXPIRING_WINDOW_DAYS} days left) — {c['expiring']}")
    if not s["expiring"]:
        lines.append("_None expiring in the next 14 days._")
    else:
        for item in s["expiring"]:
            when = "EXPIRED" if item["daysLeft"] < 0 else ("TODAY" if item["daysLeft"] == 0 else f"in {item['daysLeft']}d ({item['lastDate']})")
            lines.append(f"- **`{item['id']}`** ({item['city']}) — {item['title']} | last date: **{when}** | snap: `{item['snapshot']}`")
            if item["spottedDates"]:
                lines.append(f"  - Future dates spotted on page: `{', '.join(item['spottedDates'])}`")
            if item["hubMatches"]:
                lines.append(f"  - Matching hub leads: {'; '.join(item['hubMatches'])}")
            lines.append(f"  - URL: {item['url']}")
    lines.append("")

    # 2. Red-flag alerts
    lines.append(f"## 2. Red-Flag Alerts (404s, Cancellations, Sold Out, Stale Check) — {c['redFlags']}")
    if not s["redFlags"]:
        lines.append("_No red-flag alerts._")
    else:
        for item in s["redFlags"]:
            tags = []
            if item["deadUrls"]:
                tags.append("DEAD LINK")
            if item["flags"]:
                tags.append("STATUS SIGNAL")
            if item["staleDays"] is not None:
                tags.append(f"STALE ({item['staleDays']}d since lastChecked)")
            snap_part = f" | snap: `{item['file']}`" if item["file"] else ""
            lines.append(f"- **`{item['id']}`** ({item['city']}) — {item['title']} [{', '.join(tags)}]{snap_part}")
            for du in item["deadUrls"]:
                lines.append(f"  - Dead URL: `{du}`")
            for f in item["flags"]:
                prefix = "[NEW] " if f["isNew"] else ""
                lines.append(f"  - {prefix}`{f['line']}`")
    lines.append("")

    # 3. Week-over-week changes & blocked pages
    lines.append(f"## 3. Week-over-Week Page Changes ({c['changed']}) & Blocked Pages ({c['blocked']})")
    if s["changed"]:
        lines.append(f"### Changed active pages ({c['changed']} — {c['unchangedOk']} other active pages were unchanged HTTP 200)")
        for item in s["changed"][:40]:
            lines.append(f"- **`{item['id']}`** ({item['city']}) — {item['title']} (`{item['file']}`)")
            for dl in item["diff"]:
                lines.append(f"  - `{dl}`")
        if len(s["changed"]) > 40:
            lines.append(f"- _...and {len(s['changed']) - 40} more changed listings (see `triage.json`)._")
    elif s["prevFetchedAt"]:
        lines.append(f"_Zero meaningful date/time/price changes across {c['unchangedOk']} active OK pages._")
    else:
        lines.append(f"_No prior snapshot to diff against yet ({c['unchangedOk']} active pages fetched cleanly)._")
    lines.append("")

    if s["blocked"]:
        lines.append(f"### Blocked / empty pages needing web search ({c['blocked']})")
        for item in s["blocked"]:
            lines.append(f"- **`{item['id']}`** ({item['city']}) — {item['title']} | {', '.join(item['reasons'])} | {item['url']}")
        lines.append("")

    # 4. Held listings watch
    lines.append(f"## 4. Held Listings Watch ({c['held']} total)")
    if s["heldPrune"]:
        lines.append(f"### Held 8+ weeks — delete per UPDATE.md Step 3 ({c['heldPrune']})")
        for item in s["heldPrune"]:
            lines.append(f"- **`{item['id']}`** ({item['city']}) — {item['title']} | held {item['ageDays']}d since {item['holdSince']} ({item['reason'][:90]})")
    if s["heldRestore"]:
        lines.append(f"### Possible restore signals — future dates & title keywords found ({c['heldRestore']})")
        for item in s["heldRestore"][:25]:
            lines.append(f"- **`{item['id']}`** ({item['city']}) — {item['title']} | future dates: `{', '.join(item['futureDates'])}` | snap: `{item['file']}`")
        if len(s["heldRestore"]) > 25:
            lines.append(f"- _...and {len(s['heldRestore']) - 25} more in `triage.json`._")
    if not s["heldPrune"] and not s["heldRestore"]:
        lines.append(f"_All {c['held']} held listings are under 8 weeks old with no restore signals._")
    else:
        lines.append(f"_({s['heldWatching']} other held listings are under 8 weeks old with no new dates.)_")
    lines.append("")

    # 5. Build lint + coverage matrix
    lines.append(f"## 5. Build Lint ({c['lintWarnings']} warnings) & Thin-Topic Radar")
    if s["lintWarnings"]:
        for w in s["lintWarnings"][:25]:
            lines.append(f"- {w}")
        if len(s["lintWarnings"]) > 25:
            lines.append(f"- _...and {len(s['lintWarnings']) - 25} more (run `python3 -I build.py --lint`)._")
    else:
        lines.append("_0 lint warnings._")
    lines.append("")

    cats = ["music", "dance", "art", "classes", "fitness", "comedy", "trivia", "games", "books", "volunteer"]
    lines.append("| City | " + " | ".join(cats) + " |")
    lines.append("| --- | " + " | ".join("---:" for _ in cats) + " |")
    thin_cells = []
    city_labels = {"durham": "Durham", "raleigh": "Raleigh", "chapelhill": "Chapel Hill"}
    for city in build.CITIES:
        row = []
        for cat in cats:
            n = s["coverage"][city].get(cat, 0)
            if n <= 2:
                row.append(f"**{n}**")
                thin_cells.append(f"{city_labels[city]} {cat} ({n})")
            else:
                row.append(str(n))
        lines.append(f"| {city_labels[city]} | " + " | ".join(row) + " |")
    if thin_cells:
        lines.append(f"\n_Thin cells (<=2 active listings): {', '.join(thin_cells)}_")
    lines.append("")

    # 6. Fresh Triangle discovery leads
    lines.append(f"## 6. Fresh Triangle Discovery Leads (`discover.json` — {c['discoverLeads']} leads)")
    if s["discoverErrors"]:
        lines.append(f"- Hub errors: {', '.join(f'{k}: {v}' for k, v in s['discoverErrors'].items())}")
    for city in build.CITIES:
        city_leads = dated_leads.get(city, [])
        lines.append(f"### {city_labels[city]} ({len(city_leads)} dated leads)")
        if not city_leads:
            lines.append("_No dated leads this week._")
        else:
            for lead in city_leads[:18]:
                tm = f" {lead['start']}" if lead.get("start") else ""
                cost = f" · {lead['cost']}" if lead.get("cost") and lead["cost"] != "Check page" else ""
                venue = f" @ {lead['venue']}" if lead.get("venue") else ""
                lines.append(f"- **{lead['date']}{tm}** · {lead['title']} ({lead['source']}{venue}{cost}) — {lead['url']}")
            if len(city_leads) > 18:
                lines.append(f"- _...and {len(city_leads) - 18} more in `discover.json`._")
    if hub_highlights:
        lines.append("### HTML hub highlights")
        for h in hub_highlights:
            raw_lines = [x.strip() for x in h.get("excerpt", "").splitlines() if x.strip() and x.strip() != "…"]
            key_lines = [x for x in raw_lines if snapshot.KEY.search(x)][:3] or raw_lines[:3]
            snippet = " / ".join(key_lines)[:240]
            lines.append(f"- **{h['source']}** ({h['city']}): {snippet} — {h['url']}")
    lines.append("")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("snap_dir", help="directory containing index.json and pages/")
    ap.add_argument("--prev", help="optional previous snapshot directory for week-over-week diffs")
    ap.add_argument("--today", default=dt.date.today().isoformat(), help="reference YYYY-MM-DD date")
    ap.add_argument("--save-baseline", action="store_true",
                    help="copy the comparison baseline into SNAP_DIR/prev so same-week backup runs keep the weekly diff")
    args = ap.parse_args()
    summary = triage(
        args.snap_dir,
        prev_dir=args.prev,
        today=dt.date.fromisoformat(args.today),
        save_baseline=args.save_baseline,
    )
    c = summary["counts"]
    print(
        f"triaged {c['activeEvents']}+{c['activePrograms']} active, {c['held']} held: "
        f"{c['expiring']} expiring, {c['redFlags']} red-flags, {c['changed']} changed, "
        f"{c['blocked']} blocked, {c['heldPrune']} prune, {c['heldRestore']} restore -> "
        f"{pathlib.Path(args.snap_dir) / 'briefing.md'}"
    )


if __name__ == "__main__":
    main()
