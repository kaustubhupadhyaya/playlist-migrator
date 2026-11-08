"""Second pass for tracks the YouTube Music search could not match.

Searches full YouTube (not only the music catalog), prefers the artist's own
channel or a Topic upload, and appends the chosen videos to the same YouTube
playlists the first pass created.

Usage:
  python recover_unmatched.py --input unmatched-titled.json --dry-run
  python recover_unmatched.py --input unmatched-titled.json

Each input item needs ``source`` (with ``title`` and ``artists``) and ``yt`` (the
YouTube playlist id to add the match to).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.parse
from pathlib import Path

os.environ.setdefault("SESSION_CLEANUP_GRACE", "86400")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from browser_session import session  # noqa: E402
from config import load_config  # noqa: E402
from matching import artist_link, base_similarity  # noqa: E402
from youtube_client import YouTubeClient  # noqa: E402

BAD = re.compile(r"\b(karaoke|karaokê|reaction|tutorial|how to|8d audio|3d audio)\b", re.I)
TOPIC = re.compile(r"\btopic\b", re.I)


def video_id(href: str) -> str | None:
    match = re.search(r"[?&]v=([A-Za-z0-9_-]{11})", href or "")
    return match.group(1) if match else None


def search(page, query: str) -> list[dict]:
    url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote(query)
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(4200)
    rows = page.evaluate("""() => Array.from(document.querySelectorAll('ytd-video-renderer')).slice(0,12).map(r=>({
        title:(r.querySelector('#video-title')?.innerText||'').trim(),
        channel:(r.querySelector('#channel-name')?.innerText||'').replace(/\\n+/g,' ').trim(),
        href:r.querySelector('a#video-title')?.href||''
    }))""")
    out = []
    for row in rows:
        row["videoId"] = video_id(row.get("href"))
        if row["videoId"]:
            out.append(row)
    return out


def pick(source: dict, results: list[dict]):
    best = None
    best_key = None
    for r in results:
        if BAD.search(r.get("title", "")):
            continue
        sim = base_similarity(source["title"], r.get("title", ""))
        if sim < 0.85:
            continue
        evidence = artist_link(source.get("artists", []), [], r.get("title", ""), r.get("channel", ""))
        topic = bool(TOPIC.search(r.get("channel", "")))
        if not evidence and sim < 0.97:
            continue
        key = (1 if evidence else 0, 1 if topic else 0, sim)
        if best is None or key > best_key:
            best, best_key = r, key
    return best, best_key


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    items = json.loads(Path(args.input).read_text(encoding="utf-8"))
    if args.limit:
        items = items[:args.limit]
    plan = []
    profile = load_config()["youtube_profile"]
    with session(profile) as page:
        for index, item in enumerate(items, 1):
            source = item["source"]
            query = f"{source['title']} {' '.join(source.get('artists', [])[:2])}".strip()
            results = search(page, query)
            best, key = pick(source, results)
            plan.append({**item, "query": query, "results": results[:5], "pick": best, "key": key})
            print(f"{index}/{len(items)} {'PICK' if best else '----'} {source['title']} -> {best['title'] if best else None} | {best['channel'] if best else ''}", flush=True)
            time.sleep(0.4)
    out = Path(args.input).with_name("recovery_plan.json")
    out.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"plan: {out}", flush=True)

    if args.dry_run:
        return

    with YouTubeClient() as yt:
        groups = {}
        for entry in plan:
            if not entry.get("pick"):
                continue
            groups.setdefault(entry["yt"], []).append(entry)
        for yt_id, entries in groups.items():
            existing = {t["videoId"] for t in yt.get_tracks(yt_id)}
            videos = []
            for entry in entries:
                vid = entry["pick"]["videoId"]
                if vid not in existing:
                    existing.add(vid)
                    videos.append(vid)
            if not videos:
                continue
            result = yt.add_items(yt_id, videos)
            print(json.dumps({"yt": yt_id, "requested": len(videos), "added": len(result["added"]),
                              "failed": len(result["failed"])}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
