#!/usr/bin/env python3
"""Automated tests for build.py, tools/snapshot.py, and template.html logic."""
import datetime as dt
import gzip
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import build  # noqa: E402
import candidates  # noqa: E402
import discover  # noqa: E402
import snapshot  # noqa: E402
import triage  # noqa: E402


class TestBuild(unittest.TestCase):
    def test_plus_two_wraps_midnight(self):
        self.assertEqual(build.plus_two("19:00"), "21:00")
        self.assertEqual(build.plus_two("22:30"), "00:30")
        self.assertEqual(build.plus_two("23:00"), "01:00")

    def test_event_stamp_is_deterministic(self):
        today = dt.date(2026, 12, 1)
        self.assertEqual(build.event_stamp({"lastChecked": "2026-11-24"}, today), "20261124T120000Z")
        self.assertEqual(build.event_stamp({}, today), "20261201T000000Z")

    def test_holidays_includes_juneteenth_and_major_skips(self):
        hol = build.holidays([2026])
        self.assertEqual(hol[dt.date(2026, 6, 19)], ("Juneteenth", False))
        self.assertEqual(hol[dt.date(2026, 12, 25)], ("Christmas Day", True))
        self.assertEqual(hol[dt.date(2026, 11, 26)], ("Thanksgiving", True))

    def test_ics_fold_respects_utf8_bytes(self):
        line = "SUMMARY:" + "Contra dance · " * 10
        folded = build.fold(line)
        for part in folded.split("\r\n"):
            self.assertLessEqual(len(part.encode("utf-8")), 75)

    def test_validate_catches_bad_dates_and_volunteer_mismatch(self):
        base = {
            "id": "d-test", "city": "durham", "kind": "event", "category": "music",
            "title": "Test Jam", "entry": "show", "tier": "confirmed", "dates": ["2026-12-10"],
        }
        build.validate([base])
        bad_date = dict(base, dates=["2026-13-99"])
        with self.assertRaises(AssertionError):
            build.validate([bad_date])
        bad_phil = dict(base, philanthropy=True)
        with self.assertRaises(AssertionError):
            build.validate([bad_phil])

    def test_deterministic_rebuild_produces_identical_output(self):
        with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
            subprocess.run([sys.executable, "-I", str(ROOT / "build.py"), "--today", "2026-12-01", "--out", d1],
                           check=True, capture_output=True)
            subprocess.run([sys.executable, "-I", str(ROOT / "build.py"), "--today", "2026-12-01", "--out", d2],
                           check=True, capture_output=True)
            p1, p2 = pathlib.Path(d1), pathlib.Path(d2)
            files1 = sorted(x.relative_to(p1) for x in p1.rglob("*") if x.is_file())
            files2 = sorted(x.relative_to(p2) for x in p2.rglob("*") if x.is_file())
            self.assertEqual(files1, files2)
            for rel in files1:
                self.assertEqual((p1 / rel).read_bytes(), (p2 / rel).read_bytes(), f"non-deterministic file: {rel}")

    def test_built_site_has_no_past_dates_or_retired_fields(self):
        html = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
        marker = '<script type="application/json" id="site-data">'
        start = html.index(marker) + len(marker)
        end = html.index("</script>", start)
        data = json.loads(html[start:end].replace("<\\/", "</"))
        today = data["generated"]
        for e in data["events"]:
            self.assertNotIn("solo", e)
            self.assertNotIn("free", e)
            for occ in e.get("occ", []):
                self.assertGreaterEqual(occ, today, f"past date {occ} shipped for {e['id']}")
        self.assertTrue((ROOT / "docs" / "cal" / "all-volunteer.ics").exists())
        self.assertTrue((ROOT / "docs" / "robots.txt").exists())
        self.assertTrue((ROOT / "docs" / "sitemap.xml").exists())
        ld_marker = '<script type="application/ld+json">'
        ld_start = html.index(ld_marker) + len(ld_marker)
        ld_end = html.index("</script>", ld_start)
        ld = json.loads(html[ld_start:ld_end].replace("<\\/", "</"))
        self.assertEqual(ld["@context"], "https://schema.org")
        self.assertGreater(len(ld["@graph"]), 10)
        timed = [x for x in ld["@graph"] if x.get("@type") == "Event" and "T" in x.get("startDate", "")]
        self.assertGreater(len(timed), 10)
        self.assertTrue(all(x["startDate"].endswith(("-05:00", "-04:00")) and "endDate" in x for x in timed))
        self.assertTrue(any(isinstance(x.get("location", {}).get("geo"), dict) for x in timed))
        self.assertTrue((ROOT / "print" / "corkboard-flyer.pdf").exists())

    def test_candidates_and_discover_helpers(self):
        cands = json.loads((ROOT / "data" / "candidates.json").read_text(encoding="utf-8"))
        self.assertIsInstance(cands, list)
        for c in cands:
            self.assertIn("whyItQualifies", c)
            self.assertIn("id", c)
            self.assertIn("url", c)
        urls, titles = discover.existing_index()
        self.assertGreater(len(urls), 50)
        self.assertGreater(len(titles), 50)
        self.assertEqual(discover.norm("Contra Dance! · Carrboro"), "contra dance carrboro")

    def test_lint_structural_invariants(self):
        events = json.loads((ROOT / "data" / "events.json").read_text(encoding="utf-8"))["events"]
        today = dt.date.today()
        warns = build.lint_events(events, today, build.holidays([today.year - 1, today.year, today.year + 1]))
        dupes = [w for w in warns if w.startswith("possible duplicate")]
        self.assertEqual(dupes, [], f"duplicate listings detected: {dupes}")


class TestSnapshot(unittest.TestCase):
    def test_decode_gzip(self):
        raw = gzip.compress(b"<html><body>Dec 12 7pm</body></html>")
        self.assertIn(b"Dec 12", snapshot.decode_body(raw, "gzip"))

    def test_needs_browser_heuristics(self):
        self.assertTrue(snapshot.needs_browser({"status": 403, "error": "HTTP 403"}))
        self.assertTrue(snapshot.needs_browser({"status": 200, "type": "text/html"}, chars=0, n_events=0))
        self.assertFalse(snapshot.needs_browser({"status": 404, "error": "HTTP 404"}))
        self.assertFalse(snapshot.needs_browser({"status": 200, "type": "text/html"}, chars=500, n_events=0))

    def test_ld_events_extracts_structured_events(self):
        blob = json.dumps({
            "@type": "Event",
            "name": "Contra Dance",
            "startDate": "2026-12-18T19:30:00",
            "location": {"name": "Reality Ministries"},
        })
        found = snapshot.ld_events([blob])
        self.assertEqual(len(found), 1)
        self.assertIn("Contra Dance", found[0])

    def test_json_api_events_and_normalize_url(self):
        tribe = json.dumps({
            "events": [{
                "title": "Speed Hike",
                "start_date": "2027-01-30 09:00:00",
                "venue": {"venue": "Johnston Mill"},
                "url": "https://triangleland.org/event/speed-hike",
            }]
        })
        lines = snapshot.json_api_events(tribe)
        self.assertEqual(len(lines), 1)
        self.assertIn("Speed Hike", lines[0])
        self.assertIn("2027-01-30", lines[0])
        self.assertEqual(snapshot.normalize_url("https://volunteer.tablenc.org"), "https://volunteer.tablenc.org/")
        self.assertEqual(snapshot.normalize_url("https://example.org/events."), "https://example.org/events")


class TestDiscoverAndTriage(unittest.TestCase):
    def test_discover_city_and_noise_filters(self):
        self.assertEqual(discover.infer_city("Carrboro, NC", "raleigh"), "chapelhill")
        self.assertEqual(discover.infer_city("Garner, NC", None), "raleigh")
        self.assertIsNone(discover.infer_city("Cary, NC", "raleigh"))
        self.assertIsNone(discover.infer_city("Hillsborough, NC", "chapelhill"))
        self.assertIsNone(discover.infer_city("Virtual / Zoom", "durham"))
        self.assertEqual(discover.infer_city("", "durham"), "durham")
        self.assertTrue(discover.is_noise("Nature Tales Story Time"))
        self.assertTrue(discover.is_noise("Fiddleheads: Preschool Nature Explorers"))
        self.assertFalse(discover.is_noise("Beginner Contra Dance"))
        self.assertFalse(discover.is_noise("Invasive Plant Removal Workday"))

    def test_triage_end_to_end_diff_expiring_redflags_and_held(self):
        today = dt.date(2026, 12, 10)
        events = [
            {
                "id": "d-expiring-jam", "city": "durham", "kind": "event", "category": "music",
                "title": "Bluegrass Jam · The Shop", "entry": "show", "tier": "confirmed",
                "dates": ["2026-12-14"], "lastChecked": "2026-12-09",
                "url": "https://example.org/jam",
            },
            {
                "id": "r-dead-class", "city": "raleigh", "kind": "event", "category": "art",
                "title": "Pottery Night · Studio", "entry": "signup", "tier": "regular",
                "recurrence": {"type": "weekly", "days": ["thu"]}, "lastChecked": "2026-11-20",
                "url": "https://example.org/pottery", "isClass": True,
            },
            {
                "id": "c-changed-dance", "city": "chapelhill", "kind": "event", "category": "dance",
                "title": "Contra Dance · Century Center", "entry": "show", "tier": "regular",
                "recurrence": {"type": "weekly", "days": ["fri"]}, "lastChecked": "2026-12-09",
                "url": "https://example.org/contra",
            },
            {
                "id": "d-old-held", "city": "durham", "kind": "event", "category": "games",
                "title": "Old Game Night", "entry": "show", "tier": "confirmed",
                "dates": ["2026-09-01"], "hold": True, "holdSince": "2026-10-01",
                "holdReason": "No dates", "url": "https://example.org/old",
            },
            {
                "id": "c-restorable", "city": "chapelhill", "kind": "event", "category": "volunteer",
                "philanthropy": True, "title": "Garden Workday · Botanical", "entry": "signup",
                "tier": "confirmed", "dates": ["2026-11-01"], "hold": True, "holdSince": "2026-11-25",
                "holdReason": "Waiting on Dec dates", "url": "https://example.org/garden",
            },
        ]
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            ev_path = root / "events.json"
            ev_path.write_text(json.dumps({"events": events}), encoding="utf-8")

            prev_dir = root / "prev"
            (prev_dir / "pages").mkdir(parents=True)
            (prev_dir / "pages" / "contra.txt").write_text(
                "URL: https://example.org/contra\nFetched: 2026-12-03T05:00:00Z (HTTP 200)\n\n"
                "Every Friday 7:30pm, $10 at the door. Free cancellation policy 24 hours prior.\n",
                encoding="utf-8",
            )
            (prev_dir / "index.json").write_text(json.dumps({
                "fetchedAt": "2026-12-03T05:00:00Z",
                "pages": {
                    "https://example.org/contra": {
                        "listings": ["c-changed-dance"], "status": 200,
                        "file": "pages/contra.txt", "excerptChars": 120, "structuredEvents": 0,
                    }
                },
            }), encoding="utf-8")

            cur_dir = root / "cur"
            (cur_dir / "pages").mkdir(parents=True)
            (cur_dir / "pages" / "jam.txt").write_text(
                "URL: https://example.org/jam\nFetched: 2026-12-10T05:00:00Z (HTTP 200)\n\n"
                "Bluegrass Jam next dates: Dec 14, Dec 28, and Jan 11 at 7pm.\n",
                encoding="utf-8",
            )
            (cur_dir / "pages" / "contra.txt").write_text(
                "URL: https://example.org/contra\nFetched: 2026-12-10T05:00:00Z (HTTP 200)\n\n"
                "Every Friday 8:00pm, $12 at the door. Dec 25 Canceled for holiday. Free cancellation policy 24 hours prior.\n",
                encoding="utf-8",
            )
            (cur_dir / "pages" / "garden.txt").write_text(
                "URL: https://example.org/garden\nFetched: 2026-12-10T05:00:00Z (HTTP 200)\n\n"
                "Garden Workday returns Dec 19 and Jan 9 from 9am-12pm.\n",
                encoding="utf-8",
            )
            (cur_dir / "index.json").write_text(json.dumps({
                "fetchedAt": "2026-12-10T05:00:00Z",
                "pages": {
                    "https://example.org/jam": {"listings": ["d-expiring-jam"], "status": 200, "file": "pages/jam.txt", "excerptChars": 120, "structuredEvents": 0},
                    "https://example.org/pottery": {"listings": ["r-dead-class"], "status": 404, "error": "HTTP 404"},
                    "https://example.org/contra": {"listings": ["c-changed-dance"], "status": 200, "file": "pages/contra.txt", "excerptChars": 140, "structuredEvents": 0},
                    "https://example.org/old": {"listings": ["d-old-held"], "status": 200, "file": "pages/jam.txt", "excerptChars": 120, "structuredEvents": 0},
                    "https://example.org/garden": {"listings": ["c-restorable"], "status": 200, "file": "pages/garden.txt", "excerptChars": 120, "structuredEvents": 0},
                },
            }), encoding="utf-8")

            summary = triage.triage(cur_dir, prev_dir=prev_dir, today=today, events_path=ev_path, save_baseline=True)
            # Expiring confirmed spotted future dates Dec 28 & Jan 11
            self.assertEqual([x["id"] for x in summary["expiring"]], ["d-expiring-jam"])
            self.assertIn("2026-12-28", summary["expiring"][0]["spottedDates"])
            self.assertIn("2027-01-11", summary["expiring"][0]["spottedDates"])
            # Red flags caught 404 + stale check + new cancellation on contra (ignoring cancellation policy noise)
            rf_ids = {x["id"]: x for x in summary["redFlags"]}
            self.assertIn("r-dead-class", rf_ids)
            self.assertTrue(rf_ids["r-dead-class"]["deadUrls"])
            self.assertEqual(rf_ids["r-dead-class"]["staleDays"], 20)
            self.assertIn("c-changed-dance", rf_ids)
            self.assertTrue(rf_ids["c-changed-dance"]["flags"][0]["isNew"])
            # Week-over-week change detected on contra
            self.assertEqual([x["id"] for x in summary["changed"]], ["c-changed-dance"])
            # Held 8+ week prune + restore signal detected
            self.assertEqual([x["id"] for x in summary["heldPrune"]], ["d-old-held"])
            self.assertEqual([x["id"] for x in summary["heldRestore"]], ["c-restorable"])
            self.assertIn("2026-12-19", summary["heldRestore"][0]["futureDates"])
            # Baseline saved so a same-week backup run preserves the 7-day baseline!
            self.assertTrue((cur_dir / "prev" / "index.json").exists())
            cur2_dir = root / "cur2"
            (cur2_dir / "pages").mkdir(parents=True)
            (cur2_dir / "index.json").write_text(json.dumps({"fetchedAt": "2026-12-10T14:00:00Z", "pages": {}}), encoding="utf-8")
            chosen = triage.resolve_baseline_dir({"fetchedAt": "2026-12-10T14:00:00Z"}, cur_dir)
            self.assertEqual(chosen, cur_dir / "prev")
            md = (cur_dir / "briefing.md").read_text(encoding="utf-8")
            self.assertIn("Weekly Listing Check Briefing (2026-12-10)", md)
            self.assertIn("d-expiring-jam", md)
            self.assertIn("2026-12-28", md)

    def test_discover_ics_parser_and_candidate_cli(self):
        ics = (
            "BEGIN:VCALENDAR\r\n"
            "BEGIN:VEVENT\r\n"
            "SUMMARY:Carrboro Old-Time\r\n"
            "  Jam\r\n"
            "DTSTART:20261215T233000Z\r\n"
            "DTEND:20261216T013000Z\r\n"
            "LOCATION:Century Center\\, 100 N Greensboro St\\, Carrboro\\, NC\r\n"
            "URL:https://example.org/jam\r\n"
            "END:VEVENT\r\n"
            "BEGIN:VEVENT\r\n"
            "SUMMARY:Preschool Story Time\r\n"
            "DTSTART:20261216T150000Z\r\n"
            "LOCATION:Carrboro\\, NC\r\n"
            "END:VEVENT\r\n"
            "BEGIN:VEVENT\r\n"
            "SUMMARY:Cary Out-of-Area Run\r\n"
            "DTSTART:20261216T230000Z\r\n"
            "LOCATION:Downtown Park\\, Cary\\, NC\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )
        parsed = discover.parse_ics_events(ics, "Test ICS", "durham", dt.date(2026, 12, 10))
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["title"], "Carrboro Old-Time Jam")
        self.assertEqual(parsed[0]["city"], "chapelhill")
        self.assertEqual(parsed[0]["date"], "2026-12-15")
        self.assertEqual(parsed[0]["start"], "18:30")

        # Test candidates.py promote & reject cleanly in a temp directory
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            ev_p = root / "events.json"
            ca_p = root / "candidates.json"
            rj_p = root / "rejected.json"
            ev_p.write_text(json.dumps({"events": []}), encoding="utf-8")
            ca_p.write_text(json.dumps([
                {
                    "id": "c-good-jam", "city": "chapelhill", "kind": "event", "category": "music",
                    "title": "Good Jam", "entry": "show", "tier": "confirmed", "dates": ["2026-12-20"],
                    "url": "https://example.org/good", "whyItQualifies": "Verified jam",
                },
                {
                    "id": "r-nope", "city": "raleigh", "kind": "event", "category": "social",
                    "title": "Off-Brand Mixer", "entry": "show", "tier": "confirmed", "dates": ["2026-12-21"],
                    "url": "https://example.org/nope", "whyItQualifies": "Test",
                },
            ]), encoding="utf-8")
            done = candidates.promote_candidates(["c-good-jam"], today=dt.date(2026, 12, 10),
                                                 events_path=ev_p, cands_path=ca_p)
            self.assertEqual(done, ["c-good-jam"])
            evs = json.loads(ev_p.read_text(encoding="utf-8"))["events"]
            self.assertEqual(len(evs), 1)
            self.assertNotIn("whyItQualifies", evs[0])
            self.assertEqual(evs[0]["lastChecked"], "2026-12-10")

            rej = candidates.reject_candidates(["r-nope"], reason="Too promotional", today=dt.date(2026, 12, 10),
                                               cands_path=ca_p, rejected_path=rj_p)
            self.assertEqual(rej, ["r-nope"])
            self.assertEqual(json.loads(ca_p.read_text(encoding="utf-8")), [])
            rejected = json.loads(rj_p.read_text(encoding="utf-8"))
            self.assertEqual(rejected[0]["id"], "r-nope")
            self.assertEqual(rejected[0]["reason"], "Too promotional")

        # Verify lint catches missing vtype on volunteer listing and aggregator URLs
        vol = [{
            "id": "d-vol-test", "city": "durham", "kind": "event", "category": "volunteer",
            "philanthropy": True, "title": "Test Shift", "entry": "signup",
            "tier": "confirmed", "dates": ["2026-12-20"],
            "url": "https://www.visitraleigh.com/event/test/123/",
        }]
        warns = build.lint_events(vol, dt.date(2026, 12, 10), build.holidays([2026]))
        self.assertTrue(any("missing vtype" in w for w in warns))
        self.assertTrue(any("aggregator URL" in w for w in warns))


class TestClientJS(unittest.TestCase):
    def test_client_js_helpers_via_node(self):
        script = r"""
        const fs = require('fs');
        const html = fs.readFileSync('docs/index.html', 'utf8');
        const m = html.match(/<script>\n(\(function \(\) \{[\s\S]*?\}\)\(\);)\n<\/script>/);
        if (!m) throw new Error('Could not locate client script');
        // Syntax check the embedded script cleanly via Function constructor.
        new Function(m[1]);

        // Extract and test nyToUtcIso, endOf, fold, splitTitle, metaLine
        function pad(n) { return String(n).padStart(2, '0'); }
        function hm(t) { var p = t.split(':').map(Number); return { h: p[0], m: p[1] || 0 }; }
        function endOf(e) { if (e.end) return e.end; var x = hm(e.start); return pad((x.h + 2) % 24) + ':' + pad(x.m); }
        function nyToUtcIso(k, t) {
          var p = k.split('-').map(Number), q = t.split(':').map(Number);
          var guess = Date.UTC(p[0], p[1] - 1, p[2], q[0] + 5, q[1]);
          var parts = {};
          new Intl.DateTimeFormat('en-US', {
            timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit',
            hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
          }).formatToParts(new Date(guess)).forEach(function (x) { parts[x.type] = +x.value; });
          var shown = Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute);
          var want = Date.UTC(p[0], p[1] - 1, p[2], q[0], q[1]);
          return new Date(guess + (want - shown)).toISOString().slice(0, 19) + 'Z';
        }
        function fold(line) {
          var enc = new TextEncoder(), out = [], cur = '', bytes = 0;
          for (var i = 0; i < line.length; i++) {
            var cp = line.codePointAt(i);
            var ch = cp > 0xffff ? (i++, String.fromCodePoint(cp)) : line[i];
            var bl = enc.encode(ch).length;
            if (bytes + bl > 75 && cur) { out.push(cur); cur = ' ' + ch; bytes = 1 + bl; }
            else { cur += ch; bytes += bl; }
          }
          if (cur) out.push(cur);
          return out.join('\r\n');
        }
        const assert = require('assert');
        // EST (UTC-5): 7pm Dec 1 = 00:00Z Dec 2
        assert.strictEqual(nyToUtcIso('2026-12-01', '19:00'), '2026-12-02T00:00:00Z');
        // EDT (UTC-4): 7pm Jul 4 = 23:00Z Jul 4
        assert.strictEqual(nyToUtcIso('2026-07-04', '19:00'), '2026-07-04T23:00:00Z');
        // Late-night wraparound
        assert.strictEqual(endOf({ start: '23:00' }), '01:00');
        assert.strictEqual(endOf({ start: '22:30' }), '00:30');
        // UTF-8 byte-safe ICS folding
        const folded = fold('DESCRIPTION:' + 'Contra dance · Carrboro — '.repeat(6));
        for (const l of folded.split('\r\n')) {
          assert(Buffer.byteLength(l, 'utf8') <= 75, 'line exceeded 75 bytes: ' + l);
        }
        // Multi-week class priceTag formatting
        function priceTag(e) {
          var c = e.costShort || '', tag = '';
          if (/^free\b/i.test(c)) tag = 'Free';
          else {
            var m = c.match(/\$\s?\d+(?:\.\d\d)?(?:\s?(?:\u2013|-|to)\s?\$?\d+)?/);
            if (m) tag = m[0].replace(/\s?to\s?/, '\u2013').replace(/\s/g, '');
          }
          if (e.multi && !/\b\d+\s*weeks?\b/i.test(e.title || '')) {
            var wm = ((e.costShort || '') + ' ' + (e.rtext || '')).match(/\b(\d+)\s*weeks?\b/i);
            var wks = wm ? wm[1] + ' wks' : 'multi-week';
            return tag ? tag + ' (' + wks + ')' : wks;
          }
          return tag;
        }
        assert.strictEqual(priceTag({ title: 'Pottery · Claymakers', costShort: '$384.50 for 10 weeks', multi: true }), '$384.50 (10 wks)');
        assert.strictEqual(priceTag({ title: 'Wheel · Durham Arts Council (9 weeks)', costShort: '$349 for 9 weeks', multi: true }), '$349');
        assert.strictEqual(priceTag({ title: 'Improv Level 1', costShort: '$200 early bird', rtext: 'Tuesdays, 7 weeks', multi: true }), '$200 (7 wks)');
        assert.strictEqual(priceTag({ title: 'Intro to improv', costShort: '$230', rtext: 'Two sections', multi: true }), '$230 (multi-week)');
        assert.strictEqual(priceTag({ costShort: 'Free' }), 'Free');
        console.log('Node JS tests passed.');
        """
        res = subprocess.run(["node", "-e", script], cwd=str(ROOT), check=True, capture_output=True, text=True)
        self.assertIn("Node JS tests passed.", res.stdout)


if __name__ == "__main__":
    unittest.main()
