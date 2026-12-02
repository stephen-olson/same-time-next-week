#!/usr/bin/env python3
"""Review, promote, or reject leads in data/candidates.json without hand-editing JSON.

Usage:
  python3 -I tools/candidates.py list
  python3 -I tools/candidates.py promote <id> [<id2> ...] [--build]
  python3 -I tools/candidates.py reject <id> [--reason "why"]
"""
import argparse
import datetime as dt
import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import build  # noqa: E402

EVENTS_PATH = ROOT / "data" / "events.json"
CANDS_PATH = ROOT / "data" / "candidates.json"
REJECTED_PATH = ROOT / "data" / "rejected.json"


def load_json(path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def cmd_list(cands_path=CANDS_PATH):
    cands = load_json(cands_path, [])
    if not cands:
        print("No candidates waiting in data/candidates.json.")
        return 0
    print(f"{len(cands)} candidate(s) waiting for review:\n")
    for idx, c in enumerate(cands, 1):
        when = ", ".join(c.get("dates") or []) or (
            c.get("recurrence", {}).get("type", "") + " " + str(c.get("recurrence", {}).get("days") or c.get("recurrence", {}).get("day") or "")
        ).strip()
        print(f"{idx}. [{c['city']}/{c['category']}] {c['id']} — {c['title']}")
        print(f"   When: {when} {c.get('start', '')} | Cost: {c.get('cost', 'Check page')} | URL: {c.get('url', '')}")
        if c.get("whyItQualifies"):
            print(f"   Why:  {c['whyItQualifies']}")
    return 0


def promote_candidates(ids, today=None, events_path=EVENTS_PATH, cands_path=CANDS_PATH):
    today_iso = (today or dt.date.today()).isoformat()
    data = load_json(events_path, {"events": []})
    events = data["events"]
    cands = load_json(cands_path, [])
    by_id = {c["id"]: c for c in cands}
    existing_ids = {e["id"] for e in events}
    existing_urls = {(e.get("url") or "").rstrip("/").lower() for e in events if e.get("url")}

    promoted = []
    for cid in ids:
        if cid not in by_id:
            raise KeyError(f"Candidate not found: {cid}")
        if cid in existing_ids:
            raise ValueError(f"Listing id already exists in events.json: {cid}")
        entry = {k: v for k, v in by_id[cid].items() if k != "whyItQualifies"}
        entry["lastChecked"] = today_iso
        # Validate candidate schema cleanly against build.validate()
        build.validate(events + [entry])
        events.append(entry)
        existing_ids.add(cid)
        u = (entry.get("url") or "").rstrip("/").lower()
        if u and u in existing_urls:
            print(f"note: promoted {cid} shares URL with an existing listing ({entry.get('url')})")
        promoted.append(cid)

    remaining = [c for c in cands if c["id"] not in set(promoted)]
    save_json(events_path, data)
    save_json(cands_path, remaining)
    return promoted


def reject_candidates(ids, reason="", today=None, cands_path=CANDS_PATH, rejected_path=REJECTED_PATH):
    today_iso = (today or dt.date.today()).isoformat()
    cands = load_json(cands_path, [])
    by_id = {c["id"]: c for c in cands}
    rejected = load_json(rejected_path, [])
    seen_rejected = {r.get("id") for r in rejected}

    removed = []
    for cid in ids:
        if cid not in by_id:
            raise KeyError(f"Candidate not found: {cid}")
        c = by_id[cid]
        if cid not in seen_rejected:
            rejected.append({
                "id": cid,
                "title": c.get("title", ""),
                "url": c.get("url", ""),
                "rejectedAt": today_iso,
                "reason": reason or "Rejected during review",
            })
            seen_rejected.add(cid)
        removed.append(cid)

    remaining = [c for c in cands if c["id"] not in set(removed)]
    save_json(cands_path, remaining)
    save_json(rejected_path, rejected)
    return removed


def main():
    ap = argparse.ArgumentParser(description="Manage data/candidates.json review leads.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="show all candidates waiting for review")
    p_pro = sub.add_parser("promote", help="validate and move candidate(s) into data/events.json")
    p_pro.add_argument("ids", nargs="+")
    p_pro.add_argument("--build", action="store_true", help="also rebuild docs/ with --lint")
    p_rej = sub.add_parser("reject", help="remove candidate(s) and remember them in data/rejected.json")
    p_rej.add_argument("ids", nargs="+")
    p_rej.add_argument("--reason", default="", help="optional reason for rejecting")
    args = ap.parse_args()

    if args.cmd == "list":
        return cmd_list()
    if args.cmd == "promote":
        done = promote_candidates(args.ids)
        print(f"Promoted {len(done)} listing(s) into data/events.json: {', '.join(done)}")
        if args.build:
            subprocess.run([sys.executable, "-I", str(ROOT / "build.py"), "--lint"], check=True)
        return 0
    if args.cmd == "reject":
        done = reject_candidates(args.ids, reason=args.reason)
        print(f"Rejected {len(done)} candidate(s) (recorded in data/rejected.json): {', '.join(done)}")
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
