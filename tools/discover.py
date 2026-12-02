#!/usr/bin/env python3
"""Discover newly posted upcoming events from reliable Triangle anchor hubs.

Runs alongside tools/snapshot.py in GitHub Actions and writes discover.json onto the
`snapshots` branch so the weekly Claude check (which can't open most websites directly)
sees brand-new public workdays, jams, rides, hikes, and beginner classes right away.

Nothing here is published automatically; leads are only surfaced for human/weekly review.

Usage:
  python3 -I tools/discover.py OUT_FILE [--today YYYY-MM-DD]
"""
import argparse
import datetime as dt
import json
import pathlib
import re
import sys
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import snapshot  # noqa: E402

TRIANGLE_CITIES = {
    "durham": "durham",
    "raleigh": "raleigh",
    "garner": "raleigh",
    "chapel hill": "chapelhill",
    "carrboro": "chapelhill",
}


def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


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


def scan_tlc(today):
    """Triangle Land Conservancy public WordPress Tribe Events API."""
    url = f"https://triangleland.org/wp-json/tribe/events/v1/events?per_page=30&start_date={today.isoformat()}"
    r = snapshot.fetch(url)
    if "error" in r:
        return [], r["error"]
    out = []
    try:
        items = json.loads(r["body"]).get("events", [])
    except ValueError as err:
        return [], f"JSON error: {err}"
    for ev in items:
        venue = ev.get("venue") or {}
        city_raw = (venue.get("city") or "").strip().lower()
        city = TRIANGLE_CITIES.get(city_raw)
        if not city:
            continue
        title = re.sub(r"&#\d+;|&amp;", lambda m: "&" if m.group(0) == "&amp;" else "'", ev.get("title") or "").strip()
        out.append({
            "source": "Triangle Land Conservancy",
            "city": city,
            "title": title,
            "date": (ev.get("start_date") or "")[:10],
            "start": (ev.get("start_date") or "")[11:16],
            "venue": venue.get("venue") or "",
            "address": ", ".join(x for x in [venue.get("address"), venue.get("city"), "NC", venue.get("zip")] if x),
            "cost": ev.get("cost") or "Check page",
            "url": ev.get("url") or "",
        })
    return out, None


def scan_html_hub(name, url, city, keywords):
    """Fetch a public hub page and extract dated/named excerpt lines for weekly review."""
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

    tlc_items, err = scan_tlc(today)
    if err:
        errors["Triangle Land Conservancy"] = err
    else:
        for item in tlc_items:
            u = (item.get("url") or "").rstrip("/").lower()
            t = norm(item.get("title"))
            if u not in known_urls and t not in known_titles:
                leads.append(item)

    hubs = [
        ("Keep Durham Beautiful", "https://www.keepdurhambeautiful.org/events", "durham",
         {"cleanup", "invasive", "tree", "planting", "workday", "volunteer", "park"}),
        ("SEEDS Durham", "https://www.seedsnc.org/events", "durham",
         {"volunteer", "workday", "garden", "saturday", "wednesday"}),
        ("Oaks & Spokes", "https://oaksandspokes.org/events/", "raleigh",
         {"ride", "coffee", "critical", "kickstand", "workshop", "bike"}),
        ("Triangle Blues Society", "https://www.triangleblues.com/", "durham",
         {"jam", "blues", "open", "sunday", "tuesday", "thursday"}),
        ("Black Sheep Comedy", "https://www.blacksheepcomedy.com/classes", "chapelhill",
         {"level 1", "intro", "beginner", "improv", "sketch", "weeks"}),
        ("Speakeasy Carrboro", "https://www.speakeasycarrboro.com/events/", "chapelhill",
         {"open mic", "karaoke", "music", "weekly", "monthly"}),
    ]
    for name, url, city, kw in hubs:
        items, err = scan_html_hub(name, url, city, kw)
        if err:
            errors[name] = err
        else:
            for item in items:
                u = (item.get("url") or "").rstrip("/").lower()
                t = norm(item.get("title"))
                if item.get("excerpt") or (u not in known_urls and t not in known_titles):
                    leads.append(item)

    return {
        "generatedAt": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "today": today.isoformat(),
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
    print(f"discovered {len(result['leads'])} hub leads ({len(result['errors'])} errors) -> {out_path}")


if __name__ == "__main__":
    main()
