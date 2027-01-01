#!/usr/bin/env python3
"""Resumable GitHub issues + discussions fetcher (raw GraphQL nodes). stdlib only; uses `gh api graphql`."""
import json, os, subprocess, sys, time, datetime

OUT = os.environ.get("DD_GITHUB_ROOT", os.path.join(os.environ.get("DD_RAW", "data"), "github"))
SCRAPER = "fetch_github.py"
try: GITREV = subprocess.run(["git", "-C", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip() or "unknown"
except Exception: GITREV = "unknown"
API = "https://api.github.com/graphql"
_flog = None
def utcnow(): return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
def flog(name, vars, status, nbytes, t0, written=0, error=None):
    global _flog
    if _flog is None: _flog = open(os.path.join(OUT, "fetch_log.jsonl"), "a")
    e = dict(ts=utcnow(), url=API, graphql=name, variables=vars, status=status, bytes=nbytes, duration_ms=int((time.time() - t0) * 1000), records_written=written)
    if error: e["error"] = error
    _flog.write(json.dumps(e) + "\n"); _flog.flush()
REPOS = ["emuflight/EmuFlight", "betaflight/betaflight-configurator", "ExpressLRS/ExpressLRS",
         "EdgeTX/edgetx", "iNavFlight/inav-configurator", "ArduPilot/MissionPlanner",
         "iNavFlight/inav", "betaflight/betaflight", "PX4/PX4-Autopilot", "ArduPilot/ardupilot"]
if len(sys.argv) > 1:
    REPOS = sys.argv[1:]

def log(*a):
    print(datetime.datetime.now().strftime("%H:%M:%S"), *a, flush=True)

LAST = {}   # last successful request (name, variables, t0, bytes) so callers can log records_written / build _meta

def gql(query, _name="query", _log=True, **vars):
    args = ["gh", "api", "graphql", "-f", "query=" + query]
    for k, v in vars.items():
        if v is None: continue
        args += ["-F" if isinstance(v, int) else "-f", f"{k}={v}"]
    delay = 5
    for attempt in range(8):
        t0 = time.time()
        p = subprocess.run(args, capture_output=True, text=True)
        out = p.stdout
        try:
            d = json.loads(out) if out.strip() else {}
        except Exception:
            d = {}
        if p.returncode == 0 and "data" in d and not d.get("errors"):
            LAST.clear(); LAST.update(name=_name, variables={k: v for k, v in vars.items()}, t0=t0, bytes=len(out), fetched_at=utcnow())
            if _log: flog(_name, LAST["variables"], 200, len(out), t0)
            rl = d["data"].get("rateLimit")
            if rl and rl["remaining"] < 100:
                reset = datetime.datetime.fromisoformat(rl["resetAt"].replace("Z", "+00:00"))
                wait = max(5, (reset - datetime.datetime.now(datetime.timezone.utc)).total_seconds() + 5)
                log(f"rate limit low ({rl['remaining']}), sleeping {int(wait)}s")
                time.sleep(wait)
            return d["data"]
        msg = (p.stderr + out)[:300].replace("\n", " ")
        flog(_name, {k: v for k, v in vars.items()}, None, len(out), t0, 0, msg)
        if "rate limit" in msg.lower() or "abuse" in msg.lower() or "secondary" in msg.lower():
            log("rate limited, sleeping 120s:", msg); time.sleep(120); continue
        log(f"gql error attempt {attempt}: {msg}")
        time.sleep(delay); delay = min(delay * 2, 120)
    raise RuntimeError("gql failed repeatedly")

REACT = "reactions { totalCount }"
COMMENT = f"id databaseId body createdAt updatedAt author {{ login }} authorAssociation {REACT} url"
ISSUE_Q = """query($o:String!,$n:String!,$first:Int!,$after:String){
 rateLimit{remaining resetAt}
 repository(owner:$o,name:$n){ issues(first:$first,after:$after,orderBy:{field:CREATED_AT,direction:ASC}){
  pageInfo{hasNextPage endCursor} totalCount
  nodes{ id number title body state stateReason createdAt closedAt updatedAt url author{login} authorAssociation
   labels(first:30){nodes{name}} """ + REACT + """ milestone{title}
   comments(first:100){pageInfo{hasNextPage endCursor} totalCount nodes{""" + COMMENT + """}}
  }}}}"""
MORE_COMMENTS_Q = """query($id:ID!,$after:String){ rateLimit{remaining resetAt}
 node(id:$id){ ... on Issue{ comments(first:100,after:$after){pageInfo{hasNextPage endCursor} nodes{""" + COMMENT + """}}}
 ... on Discussion{ comments(first:50,after:$after){pageInfo{hasNextPage endCursor} nodes{""" + COMMENT + """ isAnswer
   replies(first:50){pageInfo{hasNextPage endCursor} totalCount nodes{""" + COMMENT + """ isAnswer}}}}}}}"""
MORE_REPLIES_Q = """query($id:ID!,$after:String){ rateLimit{remaining resetAt}
 node(id:$id){ ... on DiscussionComment{ replies(first:100,after:$after){pageInfo{hasNextPage endCursor} nodes{""" + COMMENT + """ isAnswer}}}}}"""
DISC_Q = """query($o:String!,$n:String!,$first:Int!,$after:String){
 rateLimit{remaining resetAt}
 repository(owner:$o,name:$n){ hasDiscussionsEnabled discussions(first:$first,after:$after,orderBy:{field:CREATED_AT,direction:ASC}){
  pageInfo{hasNextPage endCursor} totalCount
  nodes{ id number title body createdAt updatedAt closed closedAt url author{login} authorAssociation
   category{name} labels(first:30){nodes{name}} """ + REACT + """ upvoteCount
   answerChosenAt answer{id}
   comments(first:50){pageInfo{hasNextPage endCursor} totalCount nodes{""" + COMMENT + """ isAnswer
     replies(first:50){pageInfo{hasNextPage endCursor} totalCount nodes{""" + COMMENT + """ isAnswer}}}}
  }}}}"""

def load_state(path):
    if os.path.exists(path):
        with open(path) as stream: return json.load(stream)
    return {}

def save_state(path, st):
    tmp = path + ".tmp"
    with open(tmp, "w") as stream: json.dump(st, stream, indent=1)
    os.replace(tmp, path)

def fill_comments(node, kind, extra):
    c = node["comments"]
    while c["pageInfo"]["hasNextPage"]:
        d = gql(MORE_COMMENTS_Q, "more_comments", id=node["id"], after=c["pageInfo"]["endCursor"])["node"]["comments"]
        extra.append(dict(graphql="more_comments", variables=dict(LAST["variables"])))
        c["nodes"] += d["nodes"]; c["pageInfo"] = d["pageInfo"]
    if kind == "disc":
        for cm in c["nodes"]:
            r = cm["replies"]
            while r["pageInfo"]["hasNextPage"]:
                d = gql(MORE_REPLIES_Q, "more_replies", id=cm["id"], after=r["pageInfo"]["endCursor"])["node"]["replies"]
                extra.append(dict(graphql="more_replies", variables=dict(LAST["variables"])))
                r["nodes"] += d["nodes"]; r["pageInfo"] = d["pageInfo"]

def run(kind, owner, name, d, st, sp):
    key = kind  # "issues" | "discussions"
    s = st.setdefault(key, {"cursor": None, "count": 0, "done": False})
    if s["done"]:
        return
    path = os.path.join(d, key + ".jsonl")
    # truncate any partial trailing lines beyond recorded count
    if os.path.exists(path):
        lines = open(path).read().split("\n")
        good = [l for l in lines if l.strip()][:s["count"]]
        open(path, "w").write("".join(l + "\n" for l in good))
    q = ISSUE_Q if kind == "issues" else DISC_Q
    size = 50
    while True:
        try:
            data = gql(q, key, _log=False, o=owner, n=name, first=size, after=s["cursor"])
            page_req = dict(LAST)
        except RuntimeError:
            if size > 10:
                size //= 2; log("reducing page size to", size); continue
            raise
        repo = data["repository"]
        if kind == "discussions" and not repo["hasDiscussionsEnabled"]:
            log(owner, name, "discussions not enabled"); s["done"] = True; s["enabled"] = False; save_state(sp, st); return
        conn = repo[key]
        s["total"] = conn["totalCount"]
        written = 0
        with open(path, "a") as f:
            for n in conn["nodes"]:
                if n is None: continue
                extra = []
                fill_comments(n, "issue" if kind == "issues" else "disc", extra)
                n["_meta"] = dict(source="github", repo=f"{owner}/{name}", canonical_url=n.get("url"),
                                  api_url=dict(endpoint=API, graphql=key, variables=page_req["variables"], extra_requests=extra),
                                  fetched_at=page_req["fetched_at"], http_status=200, scraper=f"{SCRAPER}@{GITREV}")
                f.write(json.dumps(n, ensure_ascii=False) + "\n")
                s["count"] += 1; written += 1
            f.flush(); os.fsync(f.fileno())
        flog(key, page_req["variables"], 200, page_req["bytes"], page_req["t0"], written)
        s["cursor"] = conn["pageInfo"]["endCursor"]
        s["updated"] = datetime.datetime.now().isoformat(timespec="seconds")
        if not conn["pageInfo"]["hasNextPage"]:
            s["done"] = True
        save_state(sp, st)
        log(f"{owner}/{name} {key}: {s['count']}/{s['total']}")
        if s["done"]:
            return
        size = min(50, size * 2)

def main():
    for r in REPOS:
        owner, name = r.split("/")
        d = os.path.join(OUT, f"{owner}__{name}")
        os.makedirs(d, exist_ok=True)
        sp = os.path.join(d, "state.json")
        st = load_state(sp)
        for kind in ("issues", "discussions"):
            run(kind, owner, name, d, st, sp)
        log("DONE", r)

if __name__ == "__main__":
    main()
