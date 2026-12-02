#!/usr/bin/env python3
"""Discover newly posted upcoming events from 18 reliable Triangle anchor hubs.

Uses structured JSON APIs wherever available (WordPress Tribe Events APIs and
Squarespace `?format=json` calendars) plus clean HTML hub excerpts, filtering out
out-of-area towns, virtual events, and kids-only programming, and deduplicating
against `data/events.json` and `data/candidates.json`.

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
    r"\b(?:preschool|story\s*time|school['’]?s\s+out|summer\s+camp|kids?\s+camp|youth\s+camp|"
    r"toddler|children'?s|little\s+sprouts|family\s+workshop|family[- ]friendly|family\s+movie|"
    r"ages?\s+\d\s*[-–]\s*\d|k-12|teens?\b|virtual|online\s+only|webinar|zoom\s+only|"
    r"public\s+tour|gallery\s+guide\s+tour|study\s+hall|member\s+preview|"
    r"audio\s+description\s+tour|private\s+event|closed\s+for)\b|^closed$|^open\s+mondays!?$",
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
]

HTML_HUBS = [
    ("Dix Park Conservancy", "https://dixpark.org/events", "raleigh",
     {"volunteer", "workday", "yoga", "hike", "walk", "run", "art", "music", "dance", "workshop", "tour"}),
    ("Oaks & Spokes", "https://oaksandspokes.org/events/", "raleigh",
     {"ride", "coffee", "critical", "kickstand", "workshop", "bike", "social"}),
    ("Triangle Blues Society", "https://www.triangleblues.com/", "durham",
     {"jam", "blues", "open", "sunday", "tuesday", "thursday"}),
    ("Black Sheep Comedy", "https://www.blacksheepcomedy.com/classes", "chapelhill",
     {"level 1", "intro", "beginner", "improv", "sketch", "weeks"}),
    ("Speakeasy Carrboro", "https://www.speakeasycarrboro.com/events/", "chapelhill",
     {"open mic", "karaoke", "music", "weekly", "monthly"}),
    ("Chapel Hill Public Library", "https://chapelhillpubliclibrary.org/events/", "chapelhill",
     {"book club", "craft", "volunteer", "workday", "game", "chess", "knit", "adult", "writing"}),
]


def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", html.unescape(s or "").lower()).strip()


def clean_text(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def existing_index():
    """Return known URLs and normalized titles across events.json and candidates.json."""
    urls, titles = set(), set()
    ev_path = ROOT / "data" / "events.json"
    if ev_path.exists():
        for e in json.loads(ev_path.read_text(encoding="utf-8")).get("events", []):
            if e.get("url"):
                urls.add(e["url"].rstrip("/").lower())
            if e.get("title"):
                titles.add(norm(e["title"].split(" · ")[0]))
    cand_path = ROOT / "data" / "candidates.json"
    if cand_path.exists():
        for e in json.loads(cand_path.read_text(encoding="utf-8")):
            if e.get("url"):
                urls.add(e["url"].rstrip("/").lower())
            if e.get("title"):
                titles.add(norm(e["title"].split(" · ")[0]))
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
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        for name, api, city in TRIBE_HUBS:
            jobs.append((name, pool.submit(scan_tribe, name, api, city, today)))
        for name, url, city in SQUARESPACE_HUBS:
            jobs.append((name, pool.submit(scan_squarespace, name, url, city, today)))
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
        "hubCount": len(TRIBE_HUBS) + len(SQUARESPACE_HUBS) + len(HTML_HUBS),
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
