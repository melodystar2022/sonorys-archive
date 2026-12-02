#!/usr/bin/env python3
"""Builds archive.json for the SONORYS app with the official YouTube Data API v3 (no scraping).

Run on YOUR machine or in a scheduled job. The API key stays here, never in the app.
  YT_API_KEY=xxxx python3 tools/update_archive.py --out archive.json [--prev archive.json]

Quota (default 10,000 units/day): playlistItems.list = 1 unit per 50 videos, videos.list = 1 unit per 50.
A full run for N videos costs about 2*ceil(N/50) units (200 videos = 8 units). With --prev the playlist is
read only until a page of known videos, and statistics are refreshed for all videos in 1 unit per 50.
Shorts: the API has no official flag. Heuristic = duration <= 180 s AND (#shorts in title/description/tags OR vertical embed).
Python 3.8+, standard library only.
"""
import argparse, json, os, re, sys, tempfile, time, urllib.parse, urllib.request, urllib.error
from datetime import datetime, timezone

CHANNEL_ID = "UCSiAb8pB688h7gmTKG0MORw"
UPLOADS = "UU" + CHANNEL_ID[2:]
DUR = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")


def call(base, key, path, params):
    q = dict(params); q["key"] = key
    url = base.rstrip("/") + path + "?" + urllib.parse.urlencode(q)
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        if e.code == 403 and "quota" in body.lower():
            sys.exit("Quota exceeded. Try again after midnight Pacific time.")
        sys.exit("API error %s: %s" % (e.code, body[:300]))


def duration(iso):
    m = DUR.match(iso or "")
    if not m: return 0
    h, mi, s = (int(x) if x else 0 for x in m.groups())
    return h * 3600 + mi * 60 + s


def is_short(dur, title, desc, tags, w, h):
    if dur <= 0: return -1
    if dur > 180: return 0
    allt = (title + " " + desc + " " + " ".join(tags)).lower()
    if "#shorts" in allt or "#short" in allt: return 1
    return 1 if (w and h and h > w) else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="archive.json")
    ap.add_argument("--prev", help="previous archive.json (incremental playlist reading)")
    ap.add_argument("--base", default="https://www.googleapis.com/youtube/v3", help="API base URL (tests only)")
    a = ap.parse_args()
    key = os.environ.get("YT_API_KEY", "").strip()
    if not key: sys.exit("Set the YT_API_KEY environment variable.")
    known = set()
    if a.prev and os.path.exists(a.prev):
        known = {v["id"] for v in json.load(open(a.prev, encoding="utf-8"))["videos"]}
    ids, token, units = [], None, 0
    while True:
        p = {"part": "contentDetails", "maxResults": 50, "playlistId": UPLOADS, "fields": "nextPageToken,items(contentDetails(videoId))"}
        if token: p["pageToken"] = token
        o = call(a.base, key, "/playlistItems", p); units += 1
        page = [i["contentDetails"]["videoId"] for i in o.get("items", [])]
        ids += page
        token = o.get("nextPageToken")
        if not token or (known and page and all(x in known for x in page)): break
    # statistics are refreshed for every video (known + new)
    allids = list(dict.fromkeys(ids + sorted(known)))
    videos = []
    for i in range(0, len(allids), 50):
        chunk = allids[i:i + 50]
        o = call(a.base, key, "/videos", {"part": "snippet,contentDetails,statistics,player", "maxResults": 50, "id": ",".join(chunk),
                 "fields": "items(id,snippet(title,description,publishedAt,tags),contentDetails(duration),statistics(viewCount),player(embedWidth,embedHeight))"}); units += 1
        for it in o.get("items", []):
            sn = it["snippet"]; pl = it.get("player", {})
            d = duration(it.get("contentDetails", {}).get("duration"))
            try: w, h = int(pl.get("embedWidth", 0)), int(pl.get("embedHeight", 0))
            except ValueError: w = h = 0
            t = datetime.strptime(sn["publishedAt"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
            videos.append({"id": it["id"], "t": sn.get("title", ""), "p": int(t.timestamp() * 1000),
                           "v": int(it.get("statistics", {}).get("viewCount", 0)), "d": d,
                           "s": is_short(d, sn.get("title", ""), sn.get("description", ""), sn.get("tags", []), w, h)})
    if not videos: sys.exit("No videos returned: file not written.")
    videos.sort(key=lambda v: -v["p"])
    doc = {"version": 1, "channel": CHANNEL_ID, "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "videos": videos}
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(a.out)))
    with os.fdopen(fd, "w", encoding="utf-8") as f: json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, a.out)
    print("Wrote %s: %d videos, about %d quota units used." % (a.out, len(videos), units))


if __name__ == "__main__":
    main()
