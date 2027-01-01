#!/usr/bin/env python3
"""Resumable Arctic Shift fetcher: raw posts/comments per subreddit. See README.md.
usage: fetch_reddit.py [sub ...]   (default: all, in priority order)"""
import datetime, json, os, subprocess, sys, time, urllib.request, urllib.error, urllib.parse
BASE = "https://arctic-shift.photon-reddit.com/api"
UA = os.environ.get("DD_USER_AGENT", "drone-debug-research")
OUT = os.environ.get("DD_REDDIT_ROOT", os.path.join(os.environ.get("DD_RAW", "data"), "reddit"))
SUBS = ["fpv", "Multicopter", "diydrones", "ardupilot", "px4", "betaflight", "ExpressLRS",
        "TinyWhoop", "fpvracing", "Quadcopter", "fpvdrones"]   # dropped: Drone, dji, Fpv_Freestyle (low debugging value)
SCRAPER = "fetch_reddit.py"
try: GITREV = subprocess.run(["git", "-C", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip() or "unknown"
except Exception: GITREV = "unknown"
def utcnow(): return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
_flog = None
def flog(url, status, nbytes, t0, written=0, error=None):
    global _flog
    if _flog is None: _flog = open(os.path.join(OUT, "fetch_log.jsonl"), "a")
    e = dict(ts=utcnow(), url=url, status=status, bytes=nbytes, duration_ms=int((time.time() - t0) * 1000), records_written=written)
    if error: e["error"] = error
    _flog.write(json.dumps(e) + "\n"); _flog.flush()

def iso(t): return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))

def log(*a): print(time.strftime("%F %T"), *a, flush=True)

def get(path, params):
    """Returns (data, headers, req) ; req = dict(url,status,bytes,t0,fetched_at). Caller calls flog_req(req, written)."""
    url = f"{BASE}/{path}?{urllib.parse.urlencode(params)}"
    delay = 5; tries = 0
    while True:
        t0 = time.time()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=120) as r:
                raw = r.read(); status = r.status; h = r.headers
            return json.loads(raw)["data"], h, dict(url=url, status=status, bytes=len(raw), t0=t0, fetched_at=utcnow())
        except urllib.error.HTTPError as e:
            body = e.read()[:200]
            wait = e.headers.get("X-RateLimit-Reset")
            flog(url, e.code, len(body), t0, 0, f"HTTP {e.code}")
            if e.code == 400: raise SystemExit("bad request: " + url)
            if e.code == 429:
                w = int(wait or 30) + 2
            else:
                w = delay; delay = min(delay * 1.5, 60)
            tries += 1
            if e.code == 422 and tries >= 2 and params.get("limit") not in ("20",):
                params["limit"] = "20" if params.get("limit") in ("100", "50") else "100" if params.get("limit") == "auto" else params["limit"]
                url = f"{BASE}/{path}?{urllib.parse.urlencode(params)}"
            log("HTTP", e.code, body, "wait", w); time.sleep(w)
        except Exception as e:
            flog(url, None, 0, t0, 0, repr(e))
            log("ERR", repr(e), "wait", delay); time.sleep(delay); delay = min(delay * 1.5, 60)

def flog_req(rq, written):
    flog(rq["url"], rq["status"], rq["bytes"], rq["t0"], written)

def canonical(o, kind):
    p = o.get("permalink")
    if p: return "https://www.reddit.com" + p
    if kind == "posts": return f"https://www.reddit.com/comments/{o['id']}/"
    return f"https://www.reddit.com/comments/{str(o.get('link_id', '')).split('_')[-1]}/_/{o['id']}/"

def trim_to_state(fn, k):
    """Drop any lines written after the last saved state (crash between write and save) so a resume never duplicates."""
    if not os.path.exists(fn): return
    size = os.path.getsize(fn)
    if "bytes" in k:
        if size > k["bytes"]:
            log("trimming", fn, "from", size, "to", k["bytes"]); os.truncate(fn, k["bytes"])
        return
    off = 0; n = 0
    with open(fn, "rb") as f:
        for line in f:
            if n >= k["count"]: break
            off += len(line); n += 1
    if off < size:
        log("trimming", fn, "from", size, "to", off, "(count-based)"); os.truncate(fn, off)

def run(sub, kind, st, d):
    k = st.setdefault(kind, {"last_utc": 946684801, "ids_at_last": [], "count": 0, "done": False})
    if k["done"]: return
    fn = os.path.join(d, kind + ".jsonl")
    trim_to_state(fn, k)
    with open(fn, "a") as f:
        while True:
            data, h, rq = get(f"{kind}/search", {"subreddit": sub, "limit": "auto", "sort": "asc",
                                                 "after": iso(k["last_utc"])})
            seen = set(k["ids_at_last"])
            new = [o for o in data if o["id"] not in seen or o["created_utc"] != k["last_utc"]]
            if not data or not new:
                flog_req(rq, 0)
                k["done"] = True; save(st, d); log(sub, kind, "DONE", k["count"]); return
            for o in new:
                o["_meta"] = dict(source="reddit-arctic-shift", subreddit=f"r/{sub}", canonical_url=canonical(o, kind), api_url=rq["url"],
                                  fetched_at=rq["fetched_at"], http_status=rq["status"], scraper=f"{SCRAPER}@{GITREV}")
                f.write(json.dumps(o, separators=(",", ":")) + "\n")
            f.flush(); os.fsync(f.fileno()); flog_req(rq, len(new))
            k["bytes"] = f.tell()
            last = data[-1]["created_utc"]
            ids = [o["id"] for o in data if o["created_utc"] == last]
            if last == k["last_utc"]: ids += k["ids_at_last"]
            k["last_utc"], k["ids_at_last"] = last, sorted(set(ids))
            k["count"] += len(new); save(st, d)
            log(sub, kind, k["count"], time.strftime("%F", time.gmtime(last)), "rl-reset", h.get("X-RateLimit-Reset"))
            time.sleep(0.3)

def save(st, d):
    tmp = os.path.join(d, "state.json.tmp")
    json.dump(st, open(tmp, "w"), indent=1); os.replace(tmp, os.path.join(d, "state.json"))

def main():
    for sub in (sys.argv[1:] or SUBS):
        d = os.path.join(OUT, sub); os.makedirs(d, exist_ok=True)
        sp = os.path.join(d, "state.json")
        st = json.load(open(sp)) if os.path.exists(sp) else {}
        if "exists" not in st:
            data, _, rq = get("posts/search", {"subreddit": sub, "limit": 1, "sort": "asc", "after": iso(946684801)}); flog_req(rq, 0)
            st["exists"] = bool(data); save(st, d)
        if not st["exists"]:
            log(sub, "not in archive, skipping"); continue
        for kind in ("posts", "comments"): run(sub, kind, st, d)

if __name__ == "__main__": main()
