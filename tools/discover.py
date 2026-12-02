#!/usr/bin/env python3
"""Discover newly posted upcoming events from 25 reliable Triangle anchor hubs.

Uses structured JSON APIs wherever available (WordPress Tribe Events APIs and
Squarespace `?format=json` calendars), standard iCal (`.ics`) feeds, structured
library parsing, and clean HTML hub excerpts. Filters out out-of-area towns,
virtual events, and kids-only programming, and deduplicates against
`data/events.json`, `data/candidates.json`, and `data/rejected.json`.

Runs alongside tools/snapshot.py in GitHub Actions and writes `discover.json` onto
the `snapshots` branch so the weekly check gets fresh Triangle leads every week.

Usage:
  python3 -I tools/discover.py OUT_FILE [--today YYYY-MM-DD]
"""
import argparse
import concurrent.futures
import datetime as dt
import html
import json
import pathlib
import re
import sys
from zoneinfo import ZoneInfo

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import snapshot  # noqa: E402

NY = ZoneInfo("America/New_York")
MAX_HORIZON_DAYS = 75
TRIANGLE_CITIES = {
    "durham": "durham",
    "raleigh": "raleigh",
    "garner": "raleigh",
    "chapel hill": "chapelhill",
    "carrboro": "chapelhill",
}
EXCLUDED_TOWNS = (
    "cary", "apex", "morrisville", "wake forest", "hillsborough", "fuquay",
    "holly springs", "knightdale", "wendell", "zebulon", "clayton", "sanford",
    "pittsboro", "mebane", "burlington", "roxboro", "henderson", "louisburg",
    "virtual", "online", "zoom",
)
NOISE_RE = re.compile(
    r"\b(?:preschool|story\s*time(?!\s+for\s+adults)|school['’]?s\s+out|summer\s+camp|"
    r"kids?\s+camp|youth\s+camp|toddler|children'?s|little\s+sprouts|family\s+workshop|"
    r"family[- ]friendly|family\s+movie|ages?\s+\d\s*[-–]\s*\d|k-12|teens?\b|virtual|"
    r"online\s+only|webinar|zoom\s+only|public\s+tour|gallery\s+guide\s+tour|study\s+hall|"
    r"member\s+preview|audio\s+description\s+tour|private\s+event|closed\s+for|"
    r"sunday\s+service|worship\s+service|class\s+showcase|medicare\s+basics|tech\s+help|"
    r"drop\s+in\s+tech|hora\s+de\s+cuentos)\b|^closed$|^open\s+mondays!?$",
    re.I,
)

TRIBE_HUBS = [
    ("Triangle Land Conservancy", "https://triangleland.org/wp-json/tribe/events/v1/events", None),
    ("PineCone", "https://pinecone.org/wp-json/tribe/events/v1/events", "raleigh"),
    ("NC Botanical Garden", "https://ncbg.unc.edu/wp-json/tribe/events/v1/events", "chapelhill"),
    ("Durham Central Park", "https://durhamcentralpark.org/wp-json/tribe/events/v1/events", "durham"),
    ("NC Museum of Art", "https://ncartmuseum.org/wp-json/tribe/events/v1/events", "raleigh"),
    ("Nasher Museum of Art", "https://nasher.duke.edu/wp-json/tribe/events/v1/events", "durham"),
    ("Inter-Faith Food Shuttle", "https://www.foodshuttle.org/wp-json/tribe/events/v1/events", "raleigh"),
]

SQUARESPACE_HUBS = [
    ("Keep Durham Beautiful", "https://www.keepdurhambeautiful.org/events", "durham"),
    ("SEEDS Durham", "https://www.seedsnc.org/events", "durham"),
    ("Freeman's Creative", "https://www.freemanscreative.com/calendar", "durham"),
    ("Raleigh City Farm", "https://www.raleighcityfarm.org/events", "raleigh"),
    ("Triangle Country Dancers", "https://www.tcdancers.org/new-events", "chapelhill"),
    ("Mettlesome Theater", "https://thisismettlesome.com/live", "durham"),
    ("Peel Gallery", "https://www.peel.gallery/events", "chapelhill"),
    ("Dingo Dog Brewing", "https://www.dingodogbrewing.com/events", "chapelhill"),
    ("Durham Art Guild", "https://www.durhamartguild.org/events", "durham"),
    ("Transfer Co. Food Hall", "https://www.transfercofoodhall.com/upcoming-events", "raleigh"),
    ("Claymakers", "https://www.claymakers.org/events", "durham"),
    ("The Bike Library", "https://thebikelibrary.com/events", "raleigh"),
]

# Optional standard RFC 5545 iCal (.ics) feeds: (source_name, ics_url, default_city)
ICS_HUBS = []

HTML_HUBS = [
    ("Dix Park Conservancy", "https://dixpark.org/events", "raleigh",
     {"volunteer", "workday", "yoga", "hike", "walk", "run", "art", "music", "dance", "workshop", "tour"}),
    ("Oaks & Spokes", "https://oaksandspokes.org/events/", "raleigh",
     {"ride", "coffee", "critical", "kickstand", "workshop", "bike", "social"}),
    ("Triangle Blues Society", "https://www.triangleblues.com/", "durham",
     {"jam", "blues", "open", "sunday", "tuesday", "thursday"}),
    ("Black Sheep Comedy", "https://www.blacksheepcomedy.com/classes", "chapelhill",
     {"level 1", "intro", "beginner", "improv", "sketch", "weeks"}),
    ("Speakeasy Carrboro", "https://www.speakeasycarrboro.com/live-music/", "chapelhill",
     {"open mic", "karaoke", "banjo", "acoustic", "cabaret", "weekly", "monthly"}),
]

MON_MAP = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
}


def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", html.unescape(s or "").lower()).strip()


def clean_text(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def existing_index():
    """Return known URLs and normalized titles across events.json, candidates.json, and rejected.json."""
    urls, titles = set(), set()

    def add_record(e):
        if not isinstance(e, dict):
            return
        if e.get("url"):
            urls.add(e["url"].rstrip("/").lower())
        if e.get("title"):
            titles.add(norm(e["title"].split(" · ")[0]))

    ev_path = ROOT / "data" / "events.json"
    if ev_path.exists():
        for e in json.loads(ev_path.read_text(encoding="utf-8")).get("events", []):
            add_record(e)
    for rel in ("data/candidates.json", "data/rejected.json"):
        p = ROOT / rel
        if p.exists():
            try:
                for e in json.loads(p.read_text(encoding="utf-8")):
                    add_record(e)
            except ValueError:
                pass
    return urls, titles


def infer_city(city_str, fallback):
    c = (city_str or "").strip().lower()
    if not c:
        return fallback
    if c in TRIANGLE_CITIES:
        return TRIANGLE_CITIES[c]
    for token, mapped in TRIANGLE_CITIES.items():
        if re.search(rf"\b{re.escape(token)}\b", c):
            return mapped
    for bad in EXCLUDED_TOWNS:
        if re.search(rf"\b{re.escape(bad)}\b", c):
            return None
    return fallback


def is_noise(title):
    return bool(NOISE_RE.search(title or ""))


def parse_ics_dt(raw_val):
    """Parse an RFC 5545 DTSTART/DTEND value into (date_iso, HH:MM) in America/New_York."""
    val = (raw_val or "").strip()
    m = re.match(r"^(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2})(\d{2})(Z)?)?$", val)
    if not m:
        return "", ""
    y, mo, da = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not m.group(4):
        return f"{y:04d}-{mo:02d}-{da:02d}", ""
    hh, mm, ss = int(m.group(4)), int(m.group(5)), int(m.group(6))
    if m.group(7) == "Z":
        d = dt.datetime(y, mo, da, hh, mm, ss, tzinfo=dt.timezone.utc).astimezone(NY)
    else:
        d = dt.datetime(y, mo, da, hh, mm, ss, tzinfo=NY)
    return d.date().isoformat(), d.strftime("%H:%M")


def parse_ics_events(ics_text, source, default_city, today):
    """Parse unfolded RFC 5545 VEVENT blocks into normalized discovery leads."""
    unfolded = re.sub(r"\r?\n[ \t]", "", ics_text or "")
    horizon = (today + dt.timedelta(days=MAX_HORIZON_DAYS)).isoformat()
    out = []
    cur = None
    for line in unfolded.splitlines():
        if line == "BEGIN:VEVENT":
            cur = {}
            continue
        if line == "END:VEVENT":
            if cur:
                title = clean_text(cur.get("SUMMARY", "").replace("\\,", ",").replace("\\;", ";").replace("\\n", " "))
                day_str, start_hm = parse_ics_dt(cur.get("DTSTART", ""))
                _, end_hm = parse_ics_dt(cur.get("DTEND", ""))
                loc = clean_text(cur.get("LOCATION", "").replace("\\,", ",").replace("\\;", ";"))
                city = infer_city(loc, default_city)
                if title and not is_noise(title) and city and day_str and today.isoformat() <= day_str <= horizon:
                    out.append({
                        "source": source,
                        "city": city,
                        "title": title,
                        "date": day_str,
                        "start": start_hm,
                        "end": end_hm,
                        "venue": loc.split(",")[0].strip() if loc else "",
                        "address": loc,
                        "url": cur.get("URL", ""),
                    })
            cur = None
            continue
        if cur is not None and ":" in line:
            k, v = line.split(":", 1)
            key = k.split(";", 1)[0].upper()
            cur.setdefault(key, v.strip())
    return out


def scan_ics(name, ics_url, default_city, today):
    r = snapshot.fetch(ics_url)
    if "error" in r:
        return [], r["error"]
    return parse_ics_events(r["body"], name, default_city, today), None


def scan_tribe(name, api_url, default_city, today):
    horizon = (today + dt.timedelta(days=MAX_HORIZON_DAYS)).isoformat()
    url = f"{api_url}?per_page=30&start_date={today.isoformat()}"
    r = snapshot.fetch(url)
    if "error" in r:
        return [], r["error"]
    try:
        items = json.loads(r["body"]).get("events", [])
    except ValueError as err:
        return [], f"JSON error: {err}"
    out = []
    for ev in items:
        venue = ev.get("venue") or {}
        if isinstance(venue, list):
            venue = venue[0] if venue else {}
        loc_hint = " ".join(str(x) for x in (venue.get("city"), venue.get("address"), venue.get("venue")) if x)
        city = infer_city(loc_hint, default_city)
        if not city:
            continue
        title = clean_text(ev.get("title"))
        if not title or is_noise(title):
            continue
        start = ev.get("start_date") or ""
        end = ev.get("end_date") or ""
        day_str = start[:10]
        if day_str and (day_str < today.isoformat() or day_str > horizon):
            continue
        addr = ", ".join(x for x in [venue.get("address"), venue.get("city"), "NC", venue.get("zip")] if x)
        out.append({
            "source": name,
            "city": city,
            "title": title,
            "date": day_str,
            "start": start[11:16],
            "end": end[11:16] if len(end) >= 16 else "",
            "venue": clean_text(venue.get("venue")),
            "address": addr,
            "cost": clean_text(ev.get("cost")) or "Check page",
            "url": ev.get("url") or "",
        })
    return out, None


def scan_squarespace(name, page_url, default_city, today):
    horizon = today + dt.timedelta(days=MAX_HORIZON_DAYS)
    base = re.match(r"https?://[^/]+", page_url).group(0)
    r = snapshot.fetch(f"{page_url}?format=json")
    if "error" in r:
        return [], r["error"]
    try:
        j = json.loads(r["body"])
    except ValueError as err:
        return [], f"JSON error: {err}"
    raw_items = j.get("upcoming") if isinstance(j.get("upcoming"), list) else (j.get("items") or [])
    out = []
    for ev in raw_items[:40]:
        if not isinstance(ev, dict):
            continue
        title = clean_text(ev.get("title"))
        if not title or is_noise(title):
            continue
        sd = ev.get("startDate")
        ed = ev.get("endDate")
        day_str = start_hm = end_hm = ""
        if isinstance(sd, (int, float)) and sd > 1_000_000_000_000:
            st = dt.datetime.fromtimestamp(sd / 1000, tz=NY)
            if st.date() < today or st.date() > horizon:
                continue
            day_str = st.date().isoformat()
            start_hm = st.strftime("%H:%M")
        if isinstance(ed, (int, float)) and ed > 1_000_000_000_000:
            en = dt.datetime.fromtimestamp(ed / 1000, tz=NY)
            end_hm = en.strftime("%H:%M")
        loc = ev.get("location") or {}
        addr_line = ", ".join(x for x in [loc.get("addressLine1"), loc.get("addressLine2")] if x)
        city = infer_city(addr_line or loc.get("addressTitle") or "", default_city)
        if not city:
            continue
        full_url = ev.get("fullUrl") or ""
        if full_url.startswith("/"):
            full_url = base + full_url
        out.append({
            "source": name,
            "city": city,
            "title": title,
            "date": day_str,
            "start": start_hm,
            "end": end_hm,
            "venue": clean_text(loc.get("addressTitle")),
            "address": clean_text(addr_line),
            "url": full_url or page_url,
        })
    return out, None


def _to_24h(clock_str):
    m = re.match(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)", (clock_str or "").strip(), re.I)
    if not m:
        return ""
    h, mm, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3).lower()
    if ap == "pm" and h != 12:
        h += 12
    elif ap == "am" and h == 12:
        h = 0
    return f"{h:02d}:{mm:02d}"


def scan_chpl_adults(today):
    """Structured parser for Chapel Hill Public Library adult events."""
    base = "https://chapelhillpubliclibrary.org"
    url = f"{base}/events/?audience=adults"
    r = snapshot.fetch(url)
    if "error" in r:
        return [], r["error"]
    body = r["body"]
    # Extract hrefs keyed by normalized title
    href_by_title = {}
    for m in re.finditer(r'href="(/event/[^"]+)"[^>]*>([^<]{3,120})<', body, re.I):
        href_by_title.setdefault(norm(m.group(2)), base + m.group(1))
    page = snapshot.Page()
    try:
        page.feed(body)
        page.close()
    except Exception:
        pass
    lines = [re.sub(r"\s+", " ", x).strip() for x in "".join(page.parts).split("\n") if x.strip()]
    horizon = (today + dt.timedelta(days=MAX_HORIZON_DAYS)).isoformat()
    date_re = re.compile(
        r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),\s+"
        r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+"
        r"(\d{1,2}),\s+(20\d\d)",
        re.I,
    )
    time_re = re.compile(r"(\d{1,2}:\d{2}\s*[ap]m)\s*[-–]\s*(\d{1,2}:\d{2}\s*[ap]m)", re.I)
    out = []
    for i, line in enumerate(lines):
        dm = date_re.search(line)
        if not dm or i == 0 or " at" not in line.lower():
            continue
        title = lines[i - 1]
        if is_noise(title) or len(title) < 4 or title.lower().startswith("view all events"):
            continue
        d_iso = f"{int(dm.group(3)):04d}-{MON_MAP[dm.group(1).lower()]:02d}-{int(dm.group(2)):02d}"
        if not (today.isoformat() <= d_iso <= horizon):
            continue
        tm_line = lines[i + 1] if i + 1 < len(lines) else ""
        tm = time_re.search(tm_line)
        out.append({
            "source": "Chapel Hill Public Library",
            "city": "chapelhill",
            "title": title,
            "date": d_iso,
            "start": _to_24h(tm.group(1)) if tm else "",
            "end": _to_24h(tm.group(2)) if tm else "",
            "venue": "Chapel Hill Public Library",
            "address": "100 Library Dr, Chapel Hill, NC 27514",
            "cost": "Free",
            "url": href_by_title.get(norm(title), url),
        })
    return out, None


def scan_html_hub(name, url, city, keywords):
    r = snapshot.fetch(url)
    if "error" in r:
        return [], r["error"]
    page = snapshot.Page()
    try:
        page.feed(r["body"])
        page.close()
    except Exception:
        pass
    out = []
    for line in snapshot.ld_events(page.ld):
        parts = [p.strip() for p in line.split("|")]
        out.append({
            "source": name,
            "city": city,
            "title": parts[0] if parts else name,
            "date": parts[1][:10] if len(parts) > 1 else "",
            "venue": parts[3] if len(parts) > 3 else "",
            "url": r.get("finalUrl") or url,
        })
    if not out:
        ex = snapshot.excerpt("".join(page.parts), keywords)
        if ex:
            out.append({
                "source": name,
                "city": city,
                "title": f"{name} upcoming highlights",
                "url": r.get("finalUrl") or url,
                "excerpt": ex[:1600],
            })
    return out, None


def discover(today):
    known_urls, known_titles = existing_index()
    leads, errors = [], {}

    jobs = []
    with concurrent.futures.ThreadPoolExecutor(10) as pool:
        for name, api, city in TRIBE_HUBS:
            jobs.append((name, pool.submit(scan_tribe, name, api, city, today)))
        for name, url, city in SQUARESPACE_HUBS:
            jobs.append((name, pool.submit(scan_squarespace, name, url, city, today)))
        for name, url, city in ICS_HUBS:
            jobs.append((name, pool.submit(scan_ics, name, url, city, today)))
        jobs.append(("Chapel Hill Public Library", pool.submit(scan_chpl_adults, today)))
        for name, url, city, kw in HTML_HUBS:
            jobs.append((name, pool.submit(scan_html_hub, name, url, city, kw)))

        seen_keys = set()
        for name, fut in jobs:
            items, err = fut.result()
            if err:
                errors[name] = err
                continue
            for item in items:
                u = (item.get("url") or "").rstrip("/").lower()
                t = norm(item.get("title"))
                key = (item.get("source"), t, item.get("date") or "")
                if key in seen_keys:
                    continue
                if item.get("excerpt") or (u not in known_urls and t not in known_titles):
                    seen_keys.add(key)
                    leads.append(item)

    leads.sort(key=lambda x: (0 if x.get("date") else 1, x.get("date") or "9999", x.get("city") or "", x.get("title") or ""))
    return {
        "generatedAt": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "today": today.isoformat(),
        "hubCount": len(TRIBE_HUBS) + len(SQUARESPACE_HUBS) + len(ICS_HUBS) + 1 + len(HTML_HUBS),
        "leads": leads,
        "errors": errors,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out", help="path to write discover.json")
    ap.add_argument("--today", default=dt.date.today().isoformat())
    args = ap.parse_args()
    today = dt.date.fromisoformat(args.today)
    result = discover(today)
    out_path = pathlib.Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    structured = sum(1 for x in result["leads"] if x.get("date"))
    print(f"discovered {len(result['leads'])} leads ({structured} dated) across {result['hubCount']} hubs ({len(result['errors'])} errors) -> {out_path}")


if __name__ == "__main__":
    main()
