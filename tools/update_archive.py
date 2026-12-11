#!/usr/bin/env python3
"""Builds archive.json + playlists.json for the SONORYS app with the official YouTube Data API v3 (no scraping).

Run on YOUR machine or in a scheduled job. The API key stays here, never in the app.
  YT_API_KEY=xxxx python3 tools/update_archive.py --out archive.json [--prev archive.json]

Quota (default 10,000 units/day): playlistItems.list = 1 unit per 50 videos, videos.list = 1 unit per 50,
playlists.list = 1 unit. A full run for 455 videos + ~10 playlists costs about 30 units.

Shorts: the API has no official flag, so we use a MULTI-SIGNAL score (a short full song must not be
flagged just for being under 3 minutes, and a 40-second teaser must not stay a "song"):
  hashtag/marker in title/description/tags .......... +2
  duration <= 45 s .................................. +2.5   (teaser zone)
  duration 46-60 s .................................. +1.5
  duration 61-90 s .................................. +0.5
  short-style keyword (teaser/promo/shorts...) ...... +1
  full-version keyword (full/كاملة/officiel...) ..... -2
  duration > 180 s .................................. -10    (a 4-minute video is never a Short)
  score >= 2.5 -> shorts, <= 0.5 -> song, between -> doubtful (marker decides, else song; counted in the report)
Manual fixes live in docs/classification_overrides.json ({"overrides": {"<videoId>": "shorts"|"song"}}).
Overrides always win and the file is never overwritten by this script, so fixes survive every automatic update.
Python 3.8+, standard library only.
"""
import argparse, json, os, re, sys, tempfile, time, urllib.parse, urllib.request, urllib.error
from datetime import datetime, timezone

CHANNEL_ID = "UCSiAb8pB688h7gmTKG0MORw"
UPLOADS = "UU" + CHANNEL_ID[2:]
DUR = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")

# marker terms (#shorts / shorts tag) are scored separately; SHORT_KW holds the OTHER short-style signals
SHORT_KW = ["شورتس", "شورت", "teaser", "promo", "extrait",
            "إعلان", "اعلان", "توفر", "قريبا", "قريباً", "مقتطف", "برومو"]
FULL_KW = ["كاملة", "كامل", "النسخة الكاملة", "نسخة كاملة", "full", "officiel", "official",
           "فيديو كليب", "كليب", "clip officiel", "طويلة", "version longue"]


def classify(dur, title, desc, tags, marker, overrides=None):
    """Returns (cls, score, doubtful): cls in {"shorts", "song"}, doubtful=True when the score sat between thresholds."""
    t = (title or "").lower()
    text = t + " " + (desc or "")[:300] + " " + " ".join(tags or []).lower()
    score = 0.0
    if marker:
        score += 2
    if dur and dur <= 45:
        score += 2.5
    elif dur and dur <= 60:
        score += 1.5
    elif dur and dur <= 90:
        score += 0.5
    if any(k in text for k in SHORT_KW):
        score += 1
    # full-version keywords count only in the TITLE: shorts descriptions routinely say
    # "الأغنية كاملة على القناة" (the full song is on the channel), which is a promo, not a claim about this clip
    if any(k in t for k in FULL_KW):
        score -= 2
    if dur and dur > 180:
        score -= 10
    if score >= 2.5:
        return "shorts", score, False
    if score <= 0.5:
        return "song", score, False
    return ("shorts" if marker else "song"), score, True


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
        raise RuntimeError("API %s: %s" % (e.code, body[:300]))


def parse_dur(iso):
    m = DUR.match(iso or "")
    if not m:
        return 0
    h, mn, s = (int(x) if x else 0 for x in m.groups())
    return h * 3600 + mn * 60 + s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="archive.json")
    ap.add_argument("--prev", default=None, help="previous archive.json: stop paging the uploads list once known videos appear")
    ap.add_argument("--playlists-out", default=None, help="write public playlists JSON here (default: <out dir>/playlists.json)")
    ap.add_argument("--report-out", default=None, help="write classification report here (default: <out dir>/classification_report.json)")
    ap.add_argument("--overrides", default=None, help="classification overrides JSON (default: <out dir>/classification_overrides.json)")
    ap.add_argument("--no-playlists", action="store_true")
    args = ap.parse_args()

    key = os.environ.get("YT_API_KEY", "").strip()
    if not key:
        sys.exit("Set YT_API_KEY.")
    base = "https://www.googleapis.com/youtube/v3"
    outdir = os.path.dirname(os.path.abspath(args.out))
    pl_out = args.playlists_out or os.path.join(outdir, "playlists.json")
    rep_out = args.report_out or os.path.join(outdir, "classification_report.json")
    ov_path = args.overrides or os.path.join(outdir, "classification_overrides.json")

    overrides = {}
    if os.path.exists(ov_path):
        try:
            overrides = json.load(open(ov_path, encoding="utf-8")).get("overrides", {})
        except Exception as e:
            print("WARN: bad overrides file %s: %s" % (ov_path, e))

    known = set()
    if args.prev and os.path.exists(args.prev):
        known = {v["id"] for v in json.load(open(args.prev, encoding="utf-8"))["videos"]}

    # 1. uploads playlist -> ordered video ids (stop early when --prev is fresh)
    ids, token = [], None
    while True:
        p = {"part": "contentDetails", "playlistId": UPLOADS, "maxResults": 50}
        if token:
            p["pageToken"] = token
        d = call(base, key, "/playlistItems", p)
        page = [it["contentDetails"]["videoId"] for it in d.get("items", [])]
        ids += page
        if known and page and all(i in known for i in page):
            break
        token = d.get("nextPageToken")
        if not token:
            break
        time.sleep(0.2)
    if known:
        # keep order: new ids first, then every previous id not re-listed
        prev_ids = [v["id"] for v in json.load(open(args.prev, encoding="utf-8"))["videos"]]
        ids = list(dict.fromkeys(ids + prev_ids))

    # 2. details in chunks of 50
    videos = []
    report_rows = []
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        d = call(base, key, "/videos", {"part": "snippet,contentDetails,statistics,status", "id": ",".join(chunk), "maxResults": 50})
        for it in d.get("items", []):
            sn = it["snippet"]
            dur = parse_dur(it["contentDetails"].get("duration"))
            text = (sn.get("title", "") + " " + sn.get("description", "")).lower()
            tags = [t.lower() for t in sn.get("tags", [])]
            marker = ("#shorts" in text) or ("#short" in text) or any(t in ("shorts", "short") for t in tags)
            cls, score, doubtful = classify(dur, sn.get("title", ""), sn.get("description", ""), tags, marker)
            if it["id"] in overrides:
                cls = overrides[it["id"]]
                doubtful = False
                score = "override"
            ts = 0
            try:
                ts = int(datetime.strptime(sn["publishedAt"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp() * 1000)
            except Exception:
                pass
            entry = {"id": it["id"], "t": sn.get("title", ""), "p": ts,
                     "v": int(it.get("statistics", {}).get("viewCount", 0)), "d": dur,
                     "s": 1 if cls == "shorts" else 0}
            # Preserve the exact API boolean. Missing/invalid status stays unknown, never false by default.
            made_for_kids = it.get("status", {}).get("madeForKids")
            if isinstance(made_for_kids, bool):
                entry["madeForKids"] = made_for_kids
            videos.append(entry)
            report_rows.append({"id": it["id"], "title": sn.get("title", ""), "dur": dur, "class": cls,
                                "score": score, "doubtful": doubtful})
        time.sleep(0.2)

    payload = {"version": 2, "channel": CHANNEL_ID,
               "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "videos": videos}
    tmp = tempfile.NamedTemporaryFile("w", delete=False, dir=outdir, encoding="utf-8")
    json.dump(payload, tmp, ensure_ascii=False, separators=(",", ":"))
    tmp.close()
    os.replace(tmp.name, args.out)

    # 3. classification report
    rep = {"generated": payload["generated"],
           "total": len(report_rows),
           "shorts": sum(1 for r in report_rows if r["class"] == "shorts"),
           "songs": sum(1 for r in report_rows if r["class"] == "song"),
           "doubtful": [r for r in report_rows if r["doubtful"]],
           "overrides_applied": sorted(k for k in overrides if any(r["id"] == k for r in report_rows)),
           "videos": sorted(report_rows, key=lambda r: -(r["score"] if isinstance(r["score"], (int, float)) else 99))}
    json.dump(rep, open(rep_out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("classification: %d shorts / %d songs / %d doubtful" % (rep["shorts"], rep["songs"], len(rep["doubtful"])))

    # 4. public playlists (original order preserved)
    if not args.no_playlists:
        pls, token = [], None
        while True:
            p = {"part": "snippet,contentDetails", "channelId": CHANNEL_ID, "maxResults": 50}
            if token:
                p["pageToken"] = token
            d = call(base, key, "/playlists", p)
            for it in d.get("items", []):
                pls.append({"id": it["id"], "t": it["snippet"].get("title", ""),
                            "d": (it["snippet"].get("description", "") or "")[:400],
                            "n": it["contentDetails"].get("itemCount", 0), "ids": [], "dur": 0})
            token = d.get("nextPageToken")
            if not token:
                break
            time.sleep(0.2)
        by_id = {v["id"]: v for v in videos}
        for pl in pls:
            token = None
            while True:
                p = {"part": "contentDetails", "playlistId": pl["id"], "maxResults": 50}
                if token:
                    p["pageToken"] = token
                d = call(base, key, "/playlistItems", p)
                pl["ids"] += [it["contentDetails"]["videoId"] for it in d.get("items", [])]
                token = d.get("nextPageToken")
                if not token:
                    break
                time.sleep(0.2)
            pl["dur"] = sum(by_id[i]["d"] for i in pl["ids"] if i in by_id)
        json.dump({"version": 1, "generated": payload["generated"], "playlists": pls},
                  open(pl_out, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
        print("playlists: %d written to %s" % (len(pls), pl_out))

    print("OK %d videos -> %s" % (len(videos), args.out))


if __name__ == "__main__":
    main()
