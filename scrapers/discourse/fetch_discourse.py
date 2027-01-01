#!/usr/bin/env python3
"""Resumable raw mirror of a Discourse forum via its public JSON API (stdlib only).
Usage: fetch_discourse.py HOST [--limit N] [--mode list|ids] [--out DIR]
"""
import argparse, datetime, json, os, subprocess, sys, time, urllib.request, urllib.error, urllib.parse

UA = os.environ.get("DD_USER_AGENT", "drone-debug-research")
MIN_INTERVAL = 1.05  # seconds between requests per site
_last = 0.0
nreq = 0
SCRAPER = "fetch_discourse.py"
try: GITREV = subprocess.run(["git", "-C", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip() or "unknown"
except Exception: GITREV = "unknown"
_flog = None
FLOG_DIR = None   # set in main(): <raw source dir>
def utcnow(): return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
def flog(url, status, nbytes, t0, written=0, error=None):
    global _flog
    if _flog is None: _flog = open(os.path.join(FLOG_DIR, "fetch_log.jsonl"), "a")
    e = dict(ts=utcnow(), url=url, status=status, bytes=nbytes, duration_ms=int((time.time() - t0) * 1000), records_written=written)
    if error: e["error"] = error
    _flog.write(json.dumps(e) + "\n"); _flog.flush()

def log(*a):
    print(time.strftime("%F %T"), *a, flush=True)

def get(host, path, retries=8, written=0):
    """GET JSON. Returns (status, obj|None). 404/403/410 -> (code, None). `written` = records this request yields (for fetch_log);
    callable(obj)->int allowed. LAST_REQ holds the url/status of the last successful request."""
    global _last, nreq, LAST_REQ
    url = f"https://{host}{path}"
    delay = 5
    for attempt in range(retries):
        wait = MIN_INTERVAL - (time.time() - _last)
        if wait > 0: time.sleep(wait)
        _last = time.time(); nreq += 1; t0 = _last
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read(); st = r.status
            obj = json.loads(raw.decode("utf-8"))
            flog(url, st, len(raw), t0, written(obj) if callable(written) else written)
            LAST_REQ = dict(url=url, status=st)
            return st, obj
        except urllib.error.HTTPError as e:
            flog(url, e.code, 0, t0, 0, f"HTTP {e.code}")
            if e.code in (404, 403, 410): return e.code, None
            ra = e.headers.get("Retry-After")
            d = max(delay, int(ra)) if ra and ra.isdigit() else delay
            log(f"HTTP {e.code} {path} retry in {d}s")
            time.sleep(d); delay = min(delay * 2, 600)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
            flog(url, None, 0, t0, 0, repr(e))
            log(f"ERR {e!r} {path} retry in {delay}s")
            time.sleep(delay); delay = min(delay * 2, 600)
    raise RuntimeError(f"giving up on {path}")

def atomic_write(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f: json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)

def read_lines(path):
    return open(path).read().split("\n") if os.path.exists(path) else []

def discover(host, out):
    """Walk /latest.json?order=created&page=N, appending topic ids to topic_ids.txt (resumable)."""
    ids_path = os.path.join(out, "topic_ids.txt")
    page_path = os.path.join(out, "list_page.txt")
    if os.path.exists(os.path.join(out, "list_done")): return
    page = int(read_lines(page_path)[0]) if os.path.exists(page_path) else 0
    seen = set(x for x in read_lines(ids_path) if x)
    while True:
        st, d = get(host, f"/latest.json?order=created&ascending=false&page={page}",
                    written=lambda o: len([t for t in o.get("topic_list", {}).get("topics", []) if str(t["id"]) not in seen]))
        topics = (d or {}).get("topic_list", {}).get("topics", [])
        if not topics: break
        with open(ids_path, "a") as f:
            for t in topics:
                if str(t["id"]) not in seen:
                    seen.add(str(t["id"])); f.write(f"{t['id']}\n")
        page += 1
        open(page_path, "w").write(str(page))
        if page % 20 == 0: log(f"discover page {page} ids={len(seen)}")
    open(os.path.join(out, "list_done"), "w").write(str(len(seen)))
    log(f"discovery finished: {len(seen)} ids over {page} pages")

def fetch_topic(host, tid):
    st, d = get(host, f"/t/{tid}.json", written=1)
    if d is None: return st, None
    api_urls = [LAST_REQ["url"]]
    ps = d.get("post_stream", {})
    stream = ps.get("stream", [])
    have = {p["id"] for p in ps.get("posts", [])}
    missing = [i for i in stream if i not in have]
    for i in range(0, len(missing), 20):
        chunk = missing[i:i+20]
        q = "&".join(f"post_ids[]={x}" for x in chunk)
        st2, d2 = get(host, f"/t/{tid}/posts.json?{q}")
        api_urls.append(f"https://{host}/t/{tid}/posts.json?{q}")
        if d2: ps["posts"].extend(d2.get("post_stream", {}).get("posts", []))
    order = {pid: n for n, pid in enumerate(stream)}
    ps["posts"].sort(key=lambda p: order.get(p["id"], 1 << 30))
    d["_fetched_at"] = time.strftime("%FT%TZ", time.gmtime())
    d["_meta"] = dict(source="discourse", site=host, canonical_url=f"https://{host}/t/{d.get('slug') or 'topic'}/{tid}",
                      api_url=api_urls, fetched_at=d["_fetched_at"], http_status=200, scraper=f"{SCRAPER}@{GITREV}")
    d["_posts_expected"] = len(stream)
    return 200, d

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("host"); ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--mode", choices=["list", "ids"], default="list")
    ap.add_argument("--out", default=os.path.join(os.environ.get("DD_RAW", "data"), "discourse"))
    a = ap.parse_args()
    out = os.path.join(a.out, a.host); tdir = os.path.join(out, "topics")
    os.makedirs(tdir, exist_ok=True)
    global FLOG_DIR; FLOG_DIR = out
    state = os.path.join(out, "state.tsv")  # "<id>\t<status>" ; 200 = saved, else skipped
    done = set()
    for l in read_lines(state):
        if l: done.add(int(l.split("\t")[0]))
    if a.mode == "list":
        # for test runs (--limit) only read first page(s)
        if a.limit and not os.path.exists(os.path.join(out, "topic_ids.txt")):
            st, d = get(a.host, "/latest.json?order=created&page=0")
            ids = [t["id"] for t in d["topic_list"]["topics"]][:a.limit]
        else:
            discover(a.host, out)
            ids = [int(x) for x in read_lines(os.path.join(out, "topic_ids.txt")) if x]
    else:
        st, d = get(a.host, "/latest.json?order=created")
        mx = max(t["id"] for t in d["topic_list"]["topics"])
        ids = list(range(mx, 0, -1))
    todo = [i for i in ids if i not in done]
    if a.limit: todo = todo[:a.limit]
    log(f"{a.host}: {len(ids)} ids, {len(done)} done, {len(todo)} to do")
    t0 = time.time(); n = 0
    with open(state, "a") as sf:
        for tid in todo:
            st, d = fetch_topic(a.host, tid)
            if d is not None: atomic_write(os.path.join(tdir, f"{tid}.json"), d)
            sf.write(f"{tid}\t{st}\n"); sf.flush(); n += 1
            if n % 50 == 0:
                el = time.time() - t0
                log(f"{n}/{len(todo)} topics, {nreq/el:.2f} req/s, eta {(len(todo)-n)*el/n/3600:.1f}h")
    log("finished", n, "topics this run")

if __name__ == "__main__":
    main()
