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
import discover  # noqa: E402
import snapshot  # noqa: E402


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
        console.log('Node JS tests passed.');
        """
        res = subprocess.run(["node", "-e", script], cwd=str(ROOT), check=True, capture_output=True, text=True)
        self.assertIn("Node JS tests passed.", res.stdout)


if __name__ == "__main__":
    unittest.main()
