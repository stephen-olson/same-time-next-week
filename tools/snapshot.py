#!/usr/bin/env python3
"""Save the date and time lines from every organizer page the weekly check looks at.

The weekly listing check runs in a cloud session that can't open most websites.
A GitHub Action (.github/workflows/page-snapshots.yml) runs this script on Monday evening
(backup early Tuesday) and saves the results on the `snapshots` branch, where the check reads them.

Only short excerpts are kept: lines that mention a date, time, price or the listing's
name, plus any events the page lists in its structured data.

Usage:
  python3 -I tools/snapshot.py OUT_DIR
  python3 tools/snapshot.py --browser OUT_DIR   # also render JS/403 pages with Playwright Chromium
"""
import argparse
import concurrent.futures
import datetime
import gzip
import hashlib
import html.parser
import http.cookiejar
import json
import pathlib
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
import zlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_7) AppleWebKit/605.1.15 "
      "(KHTML, like Gecko) Version/18.0 Safari/605.1.15")
CHROME_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
MAX_BYTES = 4_000_000       # stop reading a page after this much
MAX_EXCERPT = 8_000         # characters of excerpt kept per page
MAX_LINE = 300              # characters kept per line
MAX_URLS_PER_LISTING = 4
BROWSER_MIN_CHARS = 120     # retry in headless Chromium if static HTML yielded less than this

MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
KEY = re.compile(
    rf"\b{MONTH}\.?\s+\d{{1,2}}\b"                       # Nov 19
    r"|\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b"                 # 11/19
    r"|\b20\d\d-\d\d-\d\d\b"                             # 2026-11-19
    r"|\b(?:mon|tues|wednes|thurs|fri|satur|sun)days?\b" # Thursdays
    rf"|\b(?:mon|tue|wed|thu|fri|sat|sun)[.,]?\s+(?:\d|{MONTH}\b)"  # Thu, Nov 19
    r"|\b\d{1,2}(?::\d\d)?\s*(?:am|pm|a\.m\.|p\.m\.)"     # 7:30pm
    r"|\$\s?\d"                                          # $15
    r"|\b(?:free|cancel\w*|postpone\w*|resched\w*|closed|hiatus|sold\s+out|waitlist|no longer|weekly|monthly|every)\b",
    re.I)
URL_RE = re.compile(r"https?://[^\s)\]'\"<>,;]+", re.I)
BARE_RE = re.compile(
    r"(?<![\w@/.:-])((?:[a-z0-9-]+\.)+(?:com|org|net|gov|edu|us|ag|io|co|info|church)(?:/[^\s)\]'\"<>,;:]*)?)",
    re.I)
STOP = {
    "with", "night", "nights", "the", "and", "for", "from", "all", "you", "our", "new", "fun",
    "day", "days", "age", "ages", "its", "your", "social", "class", "classes",
    "weekly", "monthly", "open", "free", "durham", "raleigh", "carrboro", "chapel", "hill",
    "cary", "event", "events", "meetup", "group", "club", "downtown", "center", "centre",
    "north", "south", "east", "west", "street", "park", "beginner", "beginners", "intro",
}

README = """# Page copies for the weekly listing check

Every Monday evening (with a backup early Tuesday) a GitHub Action (`.github/workflows/page-snapshots.yml` on `main`)
opens each organizer page linked from `data/events.json`, saves the lines mentioning dates, times, prices or the
listing's name, scans Triangle anchor hubs for fresh events, and builds a week-over-week triage briefing.

- `briefing.md`: prioritized weekly check briefing (expiring dates, red flags, week-over-week diffs, held watch, fresh leads).
- `discover.json`: newly discovered upcoming events from Triangle anchor hubs.
- `index.json`: every fetched page, its HTTP status and its excerpt file.
- `pages/*.txt`: the excerpts.

This branch is replaced every week. Nothing here appears on the site.
"""


class Page(html.parser.HTMLParser):
    """Pull visible text, the title, descriptions and JSON-LD blocks out of a page."""

    SKIP = {"script", "style", "noscript", "svg", "template"}
    BREAK = {"br", "p", "div", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6",
             "section", "article", "header", "footer", "ul", "ol", "dl", "dt", "dd", "time",
             "table", "main", "aside", "nav", "figure", "figcaption", "blockquote", "hr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.ld, self.meta = [], [], {}
        self.title, self.skip, self.in_title, self.in_ld = "", 0, False, False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script" and (a.get("type") or "").lower().strip() == "application/ld+json":
            self.in_ld = True
            self.ld.append("")
            return
        if tag == "meta":
            name = (a.get("property") or a.get("name") or "").lower()
            if name in ("description", "og:description", "og:title") and a.get("content"):
                self.meta.setdefault(name, a["content"])
            return
        if tag == "title":
            self.in_title = True
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BREAK:
            self.parts.append("\n")

    def handle_startendtag(self, tag, attrs):
        if tag == "meta":
            self.handle_starttag(tag, attrs)
        elif tag in ("br", "hr"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == "script" and self.in_ld:
            self.in_ld = False
            return
        if tag == "title":
            self.in_title = False
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in self.BREAK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self.in_ld:
            self.ld[-1] += data
        elif self.in_title:
            self.title += data
        elif not self.skip:
            self.parts.append(data)


def ld_events(blobs):
    """One line per event found in the page's JSON-LD structured data."""
    found = []

    def walk(x):
        if isinstance(x, list):
            for item in x:
                walk(item)
        elif isinstance(x, dict):
            types = x.get("@type")
            types = types if isinstance(types, list) else [types]
            if any(isinstance(t, str) and t.endswith("Event") for t in types):
                loc = x.get("location")
                if isinstance(loc, list):
                    loc = loc[0] if loc else None
                place = loc.get("name") if isinstance(loc, dict) else loc if isinstance(loc, str) else ""
                status = str(x.get("eventStatus") or "").rsplit("/", 1)[-1]
                bits = [x.get("name"), x.get("startDate"), x.get("endDate"), place, status]
                found.append(" | ".join(str(b).strip() for b in bits if b))
            for v in x.values():
                if isinstance(v, (list, dict)):
                    walk(v)

    for blob in blobs:
        try:
            walk(json.loads(blob))
        except (ValueError, RecursionError):
            pass
    return list(dict.fromkeys(found))[:60]


def json_api_events(body):
    """Extract event summaries when an organizer URL returns application/json (e.g., Tribe/Squarespace APIs)."""
    try:
        data = json.loads(body)
    except ValueError:
        return []
    items = []
    if isinstance(data, dict):
        for key in ("events", "upcoming", "items"):
            if isinstance(data.get(key), list):
                items = data[key]
                break
    elif isinstance(data, list):
        items = data
    out = []
    for ev in items[:60]:
        if not isinstance(ev, dict):
            continue
        title = ev.get("title") or ev.get("name") or ""
        start = ev.get("start_date") or ev.get("startDate") or ""
        if isinstance(start, (int, float)) and start > 1_000_000_000_000:
            start = datetime.datetime.fromtimestamp(start / 1000, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        venue = ev.get("venue") or ev.get("location") or {}
        place = venue.get("venue") or venue.get("addressTitle") or venue.get("name") or "" if isinstance(venue, dict) else str(venue)
        bits = [title, start, place, ev.get("url") or ev.get("fullUrl") or ""]
        line = " | ".join(str(b).strip() for b in bits if b)
        if line:
            out.append(line)
    return out


def title_words(listings):
    words = set()
    for e in listings:
        text = f"{e.get('title', '')} {e.get('venue', '')}".lower()
        words.update(w for w in re.findall(r"[a-z][a-z'-]{2,}", text) if w not in STOP)
    return words


def excerpt(text, words):
    """Lines naming the listing (with the lines around them) first, then other date/time lines."""
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.split("\n")]
    lines = [line for line in lines if line]
    lows = [line.lower() for line in lines]
    counts = {w: sum(1 for low in lows if re.search(rf"\b{re.escape(w)}", low)) for w in words}
    rare = {w for w, c in counts.items() if 0 < c <= 10} or {w for w, c in counts.items() if c}
    named, dated = [], []
    for i, line in enumerate(lines):
        if any(re.search(rf"\b{re.escape(w)}", lows[i]) for w in rare):
            named.extend(range(i - 1, i + 4))
        elif KEY.search(line):
            dated.extend((i - 1, i))
    keep, total = set(), 0
    for i in named + dated:
        if 0 <= i < len(lines) and i not in keep:
            size = min(len(lines[i]), MAX_LINE) + 1
            if total + size > MAX_EXCERPT:
                break
            keep.add(i)
            total += size
    out, last = [], None
    for i in sorted(keep):
        if last is not None and i != last + 1:
            out.append("…")
        line = lines[i]
        out.append(line if len(line) <= MAX_LINE else line[:MAX_LINE] + "…")
        last = i
    return "\n".join(out)


def normalize_url(u):
    u = u.rstrip(".,:;)'\"")
    p = urllib.parse.urlsplit(u)
    if p.scheme in ("http", "https") and p.netloc and p.path == "":
        u = urllib.parse.urlunsplit((p.scheme, p.netloc, "/", p.query, p.fragment))
    return u


def listing_urls(e):
    found = [e["url"]] if e.get("url") else []
    for field in ("evidence", "verifyNote"):
        s = e.get(field) or ""
        found += [m.group(0) for m in URL_RE.finditer(s)]
        found += ["https://" + m.group(1) for m in BARE_RE.finditer(s)]
    clean = []
    for u in found:
        u = normalize_url(u)
        if u not in clean:
            clean.append(u)
    return clean[:MAX_URLS_PER_LISTING]


CTX = ssl.create_default_context()


def decode_body(raw, encoding):
    enc = (encoding or "").lower().strip()
    if enc == "gzip":
        try:
            return gzip.decompress(raw)
        except OSError:
            return raw
    if enc == "deflate":
        try:
            return zlib.decompress(raw)
        except zlib.error:
            try:
                return zlib.decompress(raw, -zlib.MAX_WBITS)
            except zlib.error:
                return raw
    return raw


def fetch(url, tries=2):
    # Per-request CookieJar handles sites like VolunteerHub that set a session cookie before 302 redirecting.
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=CTX),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
    )
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
    })
    try:
        with opener.open(req, timeout=40) as r:
            raw = decode_body(r.read(MAX_BYTES), r.headers.get("Content-Encoding"))
            charset = r.headers.get_content_charset() or "utf-8"
            return {"status": r.status, "finalUrl": r.geturl(),
                    "type": r.headers.get_content_type(),
                    "body": raw.decode(charset, "replace")}
    except urllib.error.HTTPError as err:
        return {"status": err.code, "error": f"HTTP {err.code}"}
    except Exception as err:  # network errors, timeouts, bad TLS: try once more
        if tries > 1:
            return fetch(url, tries - 1)
        return {"status": None, "error": f"{type(err).__name__}: {str(err)[:150]}"}


def fetch_with_browser(urls):
    """Fallback for JS-rendered calendars and WAF-blocked pages using Playwright Chromium."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("browser fallback skipped (playwright not installed)")
        return {}
    out = {}
    with sync_playwright() as p:
        # Use a Chrome UA matching Chromium's TLS fingerprint to avoid Safari-on-Chrome WAF 403s.
        browser = p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled"])
        ctx = browser.new_context(
            user_agent=CHROME_UA,
            locale="en-US",
            timezone_id="America/New_York",
            viewport={"width": 1280, "height": 900},
        )
        page = ctx.new_page()
        page.set_default_timeout(25_000)
        for url in urls:
            try:
                resp = page.goto(url, wait_until="domcontentloaded", timeout=25_000)
                try:
                    page.wait_for_load_state("networkidle", timeout=7_000)
                except Exception:
                    page.wait_for_timeout(2000)
                status = resp.status if resp else 200
                if status >= 400:
                    out[url] = {"status": status, "error": f"HTTP {status}"}
                else:
                    out[url] = {
                        "status": status,
                        "finalUrl": page.url,
                        "type": "text/html",
                        "body": page.content()[:MAX_BYTES],
                        "rendered": True,
                    }
            except Exception as err:
                out[url] = {"status": None, "error": f"Browser: {type(err).__name__}: {str(err)[:120]}"}
        browser.close()
    return out


def render(url, res, listings, fetched_at):
    via = ", rendered via headless browser" if res.get("rendered") else ""
    head = [
        f"URL: {url}",
        f"Fetched: {fetched_at} (HTTP {res['status']}{via}"
        + (f", ended at {res['finalUrl']}" if res["finalUrl"] != url else "") + ")",
        f"For listings: {', '.join(e['id'] for e in listings)}",
    ]
    if res.get("type") == "application/json":
        events = json_api_events(res["body"])
        body = "\n".join(f"- {line}" for line in events)
        parts = ["\n".join(head), "Events from JSON API (title | start | place | url):\n" + (body or "(none found)")]
        return "\n\n".join(parts) + "\n", len(body), len(events)

    page = Page()
    try:
        page.feed(res["body"])
        page.close()
    except Exception:  # malformed HTML: keep whatever was parsed
        pass
    events = ld_events(page.ld)
    body = excerpt("".join(page.parts), title_words(listings))
    title = re.sub(r"\s+", " ", page.title).strip() or page.meta.get("og:title", "")
    if title:
        head.append(f"Page title: {title[:200]}")
    desc = page.meta.get("og:description") or page.meta.get("description")
    if desc:
        head.append(f"Description: {re.sub(r'\s+', ' ', desc).strip()[:400]}")
    parts = ["\n".join(head)]
    if events:
        parts.append("Events in the page's structured data (name | start | end | place | status):\n"
                     + "\n".join(f"- {line}" for line in events))
    parts.append("Lines with dates, times, prices or the listing's name:\n"
                 + (body or "(none found; the page may load its calendar with JavaScript)"))
    return "\n\n".join(parts) + "\n", len(body), len(events)


def needs_browser(res, chars=0, n_events=0):
    if "error" in res:
        return res.get("status") in (403, 429, None)
    if res.get("type") in ("text/html", "application/xhtml+xml"):
        return chars < BROWSER_MIN_CHARS and n_events == 0
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out", help="output directory for snapshots")
    ap.add_argument("--browser", action="store_true", help="retry JS-rendered and 403 pages in headless Chromium")
    args = ap.parse_args()

    out = pathlib.Path(args.out)
    (out / "pages").mkdir(parents=True, exist_ok=True)
    data = json.loads((ROOT / "data" / "events.json").read_text(encoding="utf-8"))
    events = data["events"] if isinstance(data, dict) else data
    by_url = {}
    for e in events:
        for u in listing_urls(e):
            by_url.setdefault(u, []).append(e)
    fetched_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with concurrent.futures.ThreadPoolExecutor(10) as pool:
        results = dict(zip(by_url, pool.map(fetch, by_url)))

    ok_types = ("text/html", "application/xhtml+xml", "text/plain", "application/json")
    rendered_cache = {}
    retry_urls = []
    for url, res in results.items():
        if "error" not in res and res["type"] in ok_types:
            rendered_cache[url] = render(url, res, by_url[url], fetched_at)
            _, chars, n_events = rendered_cache[url]
            if args.browser and needs_browser(res, chars, n_events):
                retry_urls.append(url)
        elif args.browser and needs_browser(res):
            retry_urls.append(url)

    if retry_urls:
        browser_res = fetch_with_browser(retry_urls)
        for url, bres in browser_res.items():
            if "error" not in bres:
                text, chars, n_events = render(url, bres, by_url[url], fetched_at)
                prev_chars = rendered_cache[url][1] if url in rendered_cache else -1
                prev_events = rendered_cache[url][2] if url in rendered_cache else -1
                if (chars + n_events * 50) > (prev_chars + prev_events * 50) or "error" in results[url]:
                    results[url] = bres
                    rendered_cache[url] = (text, chars, n_events)

    index = {"fetchedAt": fetched_at, "pages": {}}
    for url, res in results.items():
        listings = by_url[url]
        entry = {"listings": [e["id"] for e in listings], "status": res["status"]}
        if "error" in res:
            entry["error"] = res["error"]
        elif res["type"] not in ok_types:
            entry["error"] = f"not a web page ({res['type']})"
        else:
            name = "pages/" + hashlib.sha1(url.encode()).hexdigest()[:12] + ".txt"
            text, chars, n_events = rendered_cache[url]
            (out / name).write_text(text, encoding="utf-8")
            entry.update(file=name, excerptChars=chars, structuredEvents=n_events)
            if res.get("rendered"):
                entry["rendered"] = True
            if res["finalUrl"] != url:
                entry["finalUrl"] = res["finalUrl"]
        index["pages"][url] = entry
    (out / "index.json").write_text(json.dumps(index, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    (out / "README.md").write_text(README, encoding="utf-8")
    saved = sum(1 for v in index["pages"].values() if "file" in v)
    browser_saved = sum(1 for v in index["pages"].values() if v.get("rendered"))
    print(f"saved {saved} of {len(index['pages'])} pages ({browser_saved} via browser, {fetched_at})")


if __name__ == "__main__":
    main()
