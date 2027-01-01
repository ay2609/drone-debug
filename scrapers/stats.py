#!/usr/bin/env python3
"""Stats over the raw drone-debug scrape. Stdlib only, streams every file (safe for GBs).
Writes <RAW>/STATS.md and <RAW>/STATS.json.   Refresh:  python3 scrapers/stats.py
Session checks are opt-in."""
import datetime, glob, gzip, json, os, re, subprocess, sys, time

RAW = os.environ.get("DD_RAW", "data")
CUTOFF = datetime.datetime(2016, 1, 1)
MONTHS = {m: i + 1 for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())}

def dir_bytes(p):
    n = 0
    for r, _, fs in os.walk(p):
        for f in fs:
            try: n += os.path.getsize(os.path.join(r, f))
            except OSError: pass
    return n

def human(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB": return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024

def tmux_sessions():
    if os.environ.get("DD_CHECK_SESSIONS") != "1": return None
    try:
        out = subprocess.run(["tmux", "list-sessions", "-F", "#{session_name}"], capture_output=True, text=True, timeout=10)
        return set(out.stdout.split()) if out.returncode in (0, 1) and (out.stdout or "no server" in out.stderr or "no sessions" in out.stderr) else None
    except Exception:
        return None

class Rng:
    def __init__(s): s.lo = None; s.hi = None
    def add(s, t):
        if t is None: return
        if s.lo is None or t < s.lo: s.lo = t
        if s.hi is None or t > s.hi: s.hi = t
    def out(s): return [s.lo, s.hi]

def iso_of(ts): return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d") if ts is not None else None

def fetch_log_stats(path):
    r = dict(first=None, last=None, requests=0, errors=0, bytes=0, records_written=0)
    if not os.path.exists(path): return r
    with open(path, errors="replace") as f:
        for l in f:
            try: e = json.loads(l)
            except Exception: continue
            r["requests"] += 1; ts = e.get("ts")
            if ts:
                r["first"] = r["first"] or ts; r["last"] = ts
            if e.get("error"): r["errors"] += 1
            r["bytes"] += e.get("bytes") or 0; r["records_written"] += e.get("records_written") or 0
    return r

def running(sessions, name):
    return "unknown" if sessions is None else (name in sessions)

# ---------------- GitHub ----------------
def stats_github(sessions):
    base = f"{RAW}/github"; subs = {}
    for d in sorted(glob.glob(base + "/*/")):
        name = os.path.basename(d.rstrip("/")).replace("__", "/", 1)
        st = json.load(open(d + "state.json")) if os.path.exists(d + "state.json") else {}
        s = dict(issues=0, discussions=0, with_meta=0, closed_completed=0, answered_discussions=0, dates=Rng(),
                 expected=sum((st.get(k) or {}).get("total") or 0 for k in ("issues", "discussions")), bytes=dir_bytes(d))
        for kind in ("issues", "discussions"):
            p = d + kind + ".jsonl"
            if not os.path.exists(p): continue
            with open(p, errors="replace") as f:
                for l in f:
                    if not l.strip(): continue
                    try: o = json.loads(l)
                    except Exception: continue
                    s[kind] += 1
                    if "_meta" in o: s["with_meta"] += 1
                    ca = o.get("createdAt")
                    if ca: s["dates"].add(ca[:10])
                    if kind == "issues" and o.get("state") == "CLOSED" and o.get("stateReason") == "COMPLETED": s["closed_completed"] += 1
                    if kind == "discussions" and (o.get("answer") or o.get("answerChosenAt")): s["answered_discussions"] += 1
        recs = s["issues"] + s["discussions"]
        subs[name] = dict(records=recs, issues=s["issues"], discussions=s["discussions"], with_meta=s["with_meta"], date_range=s["dates"].out(),
                          bytes=s["bytes"], closed_as_completed=s["closed_completed"], discussions_with_accepted_answer=s["answered_discussions"],
                          expected_total=s["expected"], pct_done=round(100 * recs / s["expected"], 1) if s["expected"] else None,
                          states={k: dict(done=v.get("done"), count=v.get("count"), total=v.get("total")) for k, v in st.items() if isinstance(v, dict)})
    return dict(fetch_log=fetch_log_stats(base + "/fetch_log.jsonl"), tmux_session="dd-github", tmux_running=running(sessions, "dd-github"), subs=subs)

# ---------------- Discourse ----------------
def stats_discourse(sessions):
    subs = {}; agg = dict(first=None, last=None, requests=0, errors=0)
    for d in sorted(glob.glob(f"{RAW}/discourse/*/")):
        host = os.path.basename(d.rstrip("/"))
        s = dict(records=0, with_meta=0, accepted=0, dates=Rng(), skipped=0)
        for p in glob.glob(d + "topics/*.json"):
            try: o = json.load(open(p))
            except Exception: continue
            s["records"] += 1
            if "_meta" in o: s["with_meta"] += 1
            if o.get("has_accepted_answer") or o.get("accepted_answer"): s["accepted"] += 1
            if o.get("created_at"): s["dates"].add(o["created_at"][:10])
        expected = None
        try: expected = json.load(open(d + "about.json"))["about"]["stats"]["topics_count"]
        except Exception: pass
        ids = 0
        if os.path.exists(d + "topic_ids.txt"): ids = sum(1 for _ in open(d + "topic_ids.txt"))
        fl = fetch_log_stats(d + "fetch_log.jsonl")
        sess = "dd-discourse-" + host.split(".")[1]
        subs[host] = dict(records=s["records"], with_meta=s["with_meta"], date_range=s["dates"].out(), bytes=dir_bytes(d),
                          topics_with_accepted_answer=s["accepted"], expected_total=expected, topic_ids_discovered=ids,
                          pct_done=round(100 * s["records"] / expected, 1) if expected else None, fetch_log=fl,
                          tmux_session=sess, tmux_running=running(sessions, sess))
    return dict(subs=subs)

# ---------------- Reddit ----------------
RE_CREATED = re.compile(r'"created_utc":\s*"?(\d+)')
RE_NUMC = re.compile(r'"num_comments":\s*(\d+)')
def stats_reddit(sessions):
    base = f"{RAW}/reddit"; subs = {}
    for d in sorted(glob.glob(base + "/*/")):
        name = os.path.basename(d.rstrip("/"))
        st = json.load(open(d + "state.json")) if os.path.exists(d + "state.json") else {}
        s = dict(posts=0, comments=0, with_meta=0, with_comments=0, dates=Rng())
        for kind in ("posts", "comments"):
            p = d + kind + ".jsonl"
            if not os.path.exists(p): continue
            with open(p, errors="replace") as f:
                for l in f:
                    if not l.strip(): continue
                    s[kind] += 1
                    if '"_meta":{"source"' in l: s["with_meta"] += 1
                    m = RE_CREATED.search(l)
                    if m: s["dates"].add(int(m.group(1)))
                    if kind == "posts":
                        m = RE_NUMC.search(l)
                        if m and int(m.group(1)) >= 1: s["with_comments"] += 1
        dr = s["dates"].out()
        subs["r/" + name] = dict(records=s["posts"] + s["comments"], posts=s["posts"], comments=s["comments"], with_meta=s["with_meta"],
                                 date_range=[iso_of(dr[0]), iso_of(dr[1])], bytes=dir_bytes(d), posts_with_ge1_comment=s["with_comments"],
                                 state={k: dict(done=v.get("done"), count=v.get("count")) for k, v in st.items() if isinstance(v, dict)},
                                 expected_total=None, pct_done=None)
    return dict(fetch_log=fetch_log_stats(base + "/fetch_log.jsonl"), tmux_session="dd-reddit", tmux_running=running(sessions, "dd-reddit"), subs=subs)

# ---------------- RCGroups ----------------
def parse_lp(s):
    m = re.match(r'([A-Z][a-z]{2}) (\d{1,2}), (\d{4})', s or "")
    if not m or m.group(1) not in MONTHS: return None
    return datetime.datetime(int(m.group(3)), MONTHS[m.group(1)], int(m.group(2)))

def stats_rcgroups(sessions):
    d = f"{RAW}/forums/rcgroups"
    if not os.path.isdir(d): return dict(subs={})
    rows = {}
    for l in open(d + "/index.jsonl"):
        try: r = json.loads(l)
        except Exception: continue
        rows[(r["forum_id"], r["thread_id"])] = r        # last occurrence wins
    done_threads = {}; done_pages = {}
    for l in open(d + "/state.done"):
        l = l.strip()
        if l.startswith("thr:"):
            _, tid, _ = l.split(":"); done_pages[tid] = done_pages.get(tid, 0) + 1
    subs = {}
    for (fid, tid), r in rows.items():
        s = subs.setdefault(f"rcgroups/{fid} {r.get('subforum')}", dict(threads_indexed=0, passes_filter=0, fetched=0, skipped_filter_old=0,
                                      skipped_filter_no_replies=0, pages=0, dates=Rng(), mega_threads_with_skipped_pages=0, pages_skipped_by_cap=0))
        s["threads_indexed"] += 1
        lp = parse_lp(r.get("last_post"))
        if lp:
            s["dates"].add(lp.strftime("%Y-%m-%d"))
        old = lp is not None and lp < CUTOFF; none = (r.get("replies") or 0) < 1
        if old: s["skipped_filter_old"] += 1
        elif none: s["skipped_filter_no_replies"] += 1
        else: s["passes_filter"] += 1
        if tid in done_pages: s["fetched"] += 1; s["pages"] += done_pages[tid]
        f = r.get("fetch")
        if f and f.get("skipped_pages"):
            s["mega_threads_with_skipped_pages"] += 1
            s["pages_skipped_by_cap"] += sum(b - a + 1 for a, b in f["skipped_pages"])
    out = {}
    for k, s in sorted(subs.items()):
        out[k] = dict(records=s["fetched"], threads_fetched=s["fetched"], pages=s["pages"], with_meta=None, threads_indexed=s["threads_indexed"],
                      threads_passing_filter=s["passes_filter"], threads_skipped_old=s["skipped_filter_old"], threads_skipped_no_replies=s["skipped_filter_no_replies"],
                      date_range=s["dates"].out(), date_range_is="last-post dates of indexed threads",
                      mega_threads_with_skipped_pages=s["mega_threads_with_skipped_pages"], pages_skipped_by_cap=s["pages_skipped_by_cap"],
                      expected_total=s["passes_filter"], pct_done=round(100 * s["fetched"] / s["passes_filter"], 1) if s["passes_filter"] else None)
    # pages with sidecar meta / total pages, and bytes
    pages_total = pages_meta = 0
    for p in glob.glob(d + "/threads/*/page-*.html.gz"):
        pages_total += 1
        if os.path.exists(p.replace(".html.gz", ".meta.json")): pages_meta += 1
    for k in out: out[k]["bytes"] = None
    return dict(fetch_log=fetch_log_stats(d + "/fetch_log.jsonl"), tmux_session="dd-forums-rcgroups", tmux_running=running(sessions, "dd-forums-rcgroups"),
                pages_total=pages_total, pages_with_meta=pages_meta, bytes=dir_bytes(d), subs=out)

# ---------------- output ----------------
def md_table(rows, cols):
    o = ["| " + " | ".join(h for h, _ in cols) + " |", "|" + "---|" * len(cols)]
    for r in rows: o.append("| " + " | ".join(str(f(r)) if f(r) is not None else "-" for _, f in cols) + " |")
    return o

def dr(r):
    a, b = r.get("date_range") or [None, None]
    return f"{a} .. {b}" if a else "-"

def main():
    t0 = time.time(); sessions = tmux_sessions()
    S = dict(generated_at=datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), raw_dir=RAW,
             github=stats_github(sessions), discourse=stats_discourse(sessions), reddit=stats_reddit(sessions), rcgroups=stats_rcgroups(sessions))
    json.dump(S, open(RAW + "/STATS.json", "w"), indent=1, ensure_ascii=False)
    L = [f"# drone-debug raw data stats", f"Generated {S['generated_at']} (took {time.time()-t0:.0f}s). Refresh: `python3 scrapers/stats.py`", ""]
    def fl(x): return f"{x['requests']} req / {x['errors']} err, {(x['first'] or '-')} .. {(x['last'] or '-')}"
    # overview
    tot_rec = tot_meta = 0; tot_bytes = 0
    for src in ("github", "discourse", "reddit", "rcgroups"):
        for r in S[src]["subs"].values():
            tot_rec += r.get("records") or 0; tot_meta += r.get("with_meta") or 0; tot_bytes += r.get("bytes") or 0
    L += [f"Total records (all sources): {tot_rec:,}; with `_meta` (JSON sources): {tot_meta:,}; bytes on disk (sum of subsources): {human(tot_bytes)}", ""]
    L += ["## GitHub", f"tmux dd-github running: {S['github']['tmux_running']}; fetch_log: {fl(S['github']['fetch_log'])}", ""]
    L += md_table(sorted(S["github"]["subs"].items()), [("repo", lambda x: x[0]), ("records", lambda x: f"{x[1]['records']:,}"), ("issues/disc", lambda x: f"{x[1]['issues']:,}/{x[1]['discussions']:,}"),
        ("with _meta", lambda x: f"{x[1]['with_meta']:,}"), ("created range", lambda x: dr(x[1])), ("bytes", lambda x: human(x[1]["bytes"])),
        ("closed completed", lambda x: f"{x[1]['closed_as_completed']:,}"), ("disc w/ answer", lambda x: x[1]["discussions_with_accepted_answer"]),
        ("% done", lambda x: x[1]["pct_done"])])
    L += ["", "## Discourse", ""]
    L += md_table(sorted(S["discourse"]["subs"].items()), [("site", lambda x: x[0]), ("topics", lambda x: f"{x[1]['records']:,}"), ("with _meta", lambda x: f"{x[1]['with_meta']:,}"),
        ("created range", lambda x: dr(x[1])), ("bytes", lambda x: human(x[1]["bytes"])), ("accepted answer", lambda x: x[1]["topics_with_accepted_answer"]),
        ("expected", lambda x: x[1]["expected_total"]), ("% done", lambda x: x[1]["pct_done"]), ("running", lambda x: x[1]["tmux_running"]), ("fetch_log", lambda x: fl(x[1]["fetch_log"]))])
    L += ["", "## Reddit (Arctic Shift)", f"tmux dd-reddit running: {S['reddit']['tmux_running']}; fetch_log: {fl(S['reddit']['fetch_log'])}", ""]
    L += md_table(sorted(S["reddit"]["subs"].items()), [("sub", lambda x: x[0]), ("posts", lambda x: f"{x[1]['posts']:,}"), ("comments", lambda x: f"{x[1]['comments']:,}"),
        ("with _meta", lambda x: f"{x[1]['with_meta']:,}"), ("created range", lambda x: dr(x[1])), ("bytes", lambda x: human(x[1]["bytes"])),
        ("posts >=1 comment", lambda x: f"{x[1]['posts_with_ge1_comment']:,}"),
        ("state", lambda x: ", ".join(f"{k}:{'done' if v['done'] else 'running'}" for k, v in x[1]["state"].items() if k in ("posts", "comments")))])
    rc = S["rcgroups"]
    L += ["", "## RCGroups", f"tmux dd-forums-rcgroups running: {rc.get('tmux_running')}; fetch_log: {fl(rc['fetch_log']) if 'fetch_log' in rc else '-'}; "
          f"pages on disk {rc.get('pages_total')}, with sidecar meta {rc.get('pages_with_meta')}; bytes {human(rc.get('bytes') or 0)}. Date range = last-post dates of indexed threads.", ""]
    L += md_table(sorted(rc["subs"].items()), [("forum", lambda x: x[0]), ("indexed", lambda x: f"{x[1]['threads_indexed']:,}"), ("pass filter", lambda x: f"{x[1]['threads_passing_filter']:,}"),
        ("fetched", lambda x: f"{x[1]['threads_fetched']:,}"), ("pages", lambda x: f"{x[1]['pages']:,}"), ("skipped old", lambda x: f"{x[1]['threads_skipped_old']:,}"),
        ("skipped 0-reply", lambda x: f"{x[1]['threads_skipped_no_replies']:,}"), ("last-post range", lambda x: dr(x[1])), ("mega w/ cap", lambda x: x[1]["mega_threads_with_skipped_pages"]),
        ("pages capped", lambda x: f"{x[1]['pages_skipped_by_cap']:,}"), ("% done", lambda x: x[1]["pct_done"])])
    L += ["", "Notes: 'fetched' threads fetched before filtering include some now outside the filters; '% done' = fetched / passes-filter and may exceed 100 for forums with pre-filter data. "
          "Records without `_meta` predate the provenance change (see each source's PROVENANCE.md)."]
    open(RAW + "/STATS.md", "w").write("\n".join(L) + "\n")
    print("\n".join(L[:12]))

if __name__ == "__main__": main()
