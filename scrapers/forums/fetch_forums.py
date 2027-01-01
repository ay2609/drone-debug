#!/usr/bin/env python3
"""Raw forum fetcher (stdlib only). Resumable. Currently supports: rcgroups.
intofpv is blocked (403 for our UA) so it is registered but refuses to run.
Usage: fetch_forums.py rcgroups [--forums 792,940] [--min-replies 1] [--cutoff 2016-01-01] [--head-pages 3] [--tail-pages 20] [--max-threads N] [--delay 2.1]
"""
import argparse, datetime, gzip, html, json, os, re, subprocess, sys, time, urllib.request, urllib.error
UA = os.environ.get("DD_USER_AGENT", "drone-debug-research")
ROOT = os.environ.get("DD_FORUMS_ROOT", os.path.join(os.environ.get("DD_RAW", "data"), "forums"))
BASE = "https://www.rcgroups.com"
SCRAPER = "fetch_forums.py"
try: GITREV = subprocess.run(["git","-C",os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),"rev-parse","--short","HEAD"],capture_output=True,text=True).stdout.strip() or "unknown"
except Exception: GITREV = "unknown"
def utcnow(): return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
# (forum id, slug, name) in priority order (help-heavy first; 659 last because it is big and general)
RC_FORUMS = [(792,"multirotor-drone-electronics","Multirotor Drone Electronics"),
 (940,"beginner-multirotor-drones","Beginner Multirotor Drones"),
 (800,"mini-multirotor-drones","Mini Multirotor Drones"),
 (984,"micro-multirotor-drones","Micro Multirotor Drones"),
 (846,"multirotor-drone-power-systems","Multirotor Drone Power Systems"),
 (862,"fpv-equipment","FPV Equipment"),
 (791,"scratchbuilt-multirotor-drones","Scratchbuilt Multirotor Drones"),
 (659,"multirotor-drone-talk","Multirotor Drone Talk")]
# dropped: 926 FPV Racing, 469 FPV Talk, 937 Tricopter

MONTHS={m:i+1 for i,m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())}
def parse_lp(s):
    """'Dec 08, 2026 07:37 PM' -> datetime (naive); None if unparseable."""
    m=re.match(r'([A-Z][a-z]{2}) (\d{1,2}), (\d{4})',s or "")
    if not m or m.group(1) not in MONTHS: return None
    return datetime.datetime(int(m.group(3)),MONTHS[m.group(1)],int(m.group(2)))

class Stop(Exception): pass

class Site:
    def __init__(s, name, delay):
        s.name=name; s.dir=f"{ROOT}/{name}"; s.delay=delay; s.last=0.0; s.fails=0
        os.makedirs(s.dir+"/threads",exist_ok=True); os.makedirs(s.dir+"/lists",exist_ok=True)
        s.done=set(); s.state=s.dir+"/state.done"
        if os.path.exists(s.state): s.done=set(l.strip() for l in open(s.state))
        s.sf=open(s.state,"a"); s.log=open(s.dir+"/fetch.log","a"); s.idx=open(s.dir+"/index.jsonl","a")
        s.flog=open(s.dir+"/fetch_log.jsonl","a")
    def L(s,msg):
        s.log.write(time.strftime("%F %T ")+msg+"\n"); s.log.flush()
    def F(s,url,status,nbytes,t0,written=0,error=None):
        e=dict(ts=utcnow(),url=url,status=status,bytes=nbytes,duration_ms=int((time.time()-t0)*1000),records_written=written)
        if error: e["error"]=error
        s.flog.write(json.dumps(e)+"\n"); s.flog.flush()
    def mark(s,k):
        s.done.add(k); s.sf.write(k+"\n"); s.sf.flush()
    def get(s,url,written=0):
        """Returns (body, info) or (None, None). written: int or callable(body)->int for the fetch_log."""
        back=5
        for attempt in range(8):
            w=s.delay-(time.time()-s.last)
            if w>0: time.sleep(w)
            s.last=time.time(); t0=s.last
            try:
                r=urllib.request.Request(url,headers={"User-Agent":UA,"Accept-Encoding":"identity"})
                with urllib.request.urlopen(r,timeout=45) as resp:
                    body=resp.read(); code=resp.status; h=resp.headers; final=resp.url
                s.fails=0; s.L(f"{code} {len(body)} {url}")
                wall = b"cf-chl" in body[:5000] or b"Just a moment" in body[:5000]
                s.F(url,code,len(body),t0,0 if wall else (written(body) if callable(written) else written),"bot wall detected" if wall else None)
                if wall: raise Stop("bot wall detected")
                info=dict(http_status=code,final_url=final,fetched_at=utcnow(),bytes=len(body),
                          response_headers={k:h.get(k) for k in ("Date","Last-Modified","Content-Length")})
                return body,info
            except urllib.error.HTTPError as e:
                s.L(f"{e.code} {url}"); s.F(url,e.code,0,t0,0,f"HTTP {e.code}")
                if e.code in (403,401,406,451): raise Stop(f"HTTP {e.code} (block) at {url}")
                if e.code==404: return None,None
                if e.code==429 or e.code>=500:
                    time.sleep(back); back=min(back*2,600); continue
                # any other 4xx: count toward the consecutive-failure stop so a block never loops for days
                s.fails+=1
                if s.fails>=5: raise Stop(f"5 consecutive HTTP 4xx (last {e.code}) at {url}")
                return None,None
            except Stop: raise
            except Exception as e:
                s.L(f"ERR {e!r} {url}"); s.F(url,None,0,t0,0,repr(e)); time.sleep(back); back=min(back*2,600)
        s.fails+=1
        if s.fails>=5: raise Stop("too many consecutive failures")
        return None,None
    def save(s,path,body,meta=None):
        os.makedirs(os.path.dirname(path),exist_ok=True)
        with gzip.open(path+".tmp","wb") as f: f.write(body)
        os.replace(path+".tmp",path)
        if meta is not None:
            mp=path.replace(".html.gz",".meta.json")
            with open(mp+".tmp","w") as f: json.dump(meta,f,ensure_ascii=False)
            os.replace(mp+".tmp",mp)

def mk_meta(info,url,canonical,forum):
    return dict(source="rcgroups",forum=f"rcgroups/{forum}",canonical_url=canonical,api_url=url,fetched_at=info["fetched_at"],
                http_status=info["http_status"],final_url=info["final_url"],response_headers=info["response_headers"],bytes=info["bytes"],
                scraper=f"{SCRAPER}@{GITREV}")

def parse_list(t):
    rows=[]
    for m in re.finditer(r'id="td_threadtitle_(\d+)"',t):
        tid=m.group(1); seg=t[m.start():m.start()+9000]
        nxt=seg.find('id="td_threadtitle_',10)
        if nxt>0: seg=seg[:nxt]
        ti=re.search(r'id="thread_title_%s"\s*>(.*?)</a>'%tid,seg,re.S)
        rep=re.search(r'whoposted[^>]*>([\d,]+)</a>',seg)
        lp=re.search(r'class="lastpost-time">(.*?)<a ',seg,re.S)
        pg=[int(x) for x in re.findall(r'showthread\.php\?%s/page(\d+)'%tid,seg)]+[int(x) for x in re.findall(r'showthread\.php\?%s-[^"]*?page=(\d+)'%tid,seg)]
        rows.append(dict(thread_id=tid,title=html.unescape(re.sub(r'<[^>]+>','',ti.group(1))).strip() if ti else None,
          replies=int(rep.group(1).replace(",","")) if rep else None,
          last_post=re.sub(r'\s+',' ',html.unescape(re.sub(r'<[^>]+>',' ',lp.group(1)))).strip() if lp else None,
          pages=max(pg) if pg else 1))
    return rows

def wanted_pages(n,head,tail):
    """Pages to fetch for an n-page thread: first `head` and last `tail` pages."""
    return sorted(set(range(1,min(n,head)+1))|set(range(max(1,n-tail+1),n+1)))

def ranges(pgs):
    out=[]
    for p in sorted(pgs):
        if out and p==out[-1][1]+1: out[-1][1]=p
        else: out.append([p,p])
    return out

def list_rows(S,fid,name,a):
    """All thread rows of a forum, fetching newest-last-post-first list pages until past the cutoff."""
    idx={}
    for l in open(S.dir+"/index.jsonl"):
        r=json.loads(l)
        if r["forum_id"]==fid: idx[r["thread_id"]]=r      # last occurrence wins
    # legacy complete oldest-first listing (659): reuse it instead of re-listing
    p1=f"{S.dir}/lists/{fid}/page-1.html.gz"
    if idx and os.path.exists(p1):
        t=gzip.open(p1).read().decode("utf-8","replace")
        m=re.search(r'Showing threads \d+ to \d+ of ([\d,]+)',t)
        if m and f"list:{fid}:{(int(m.group(1).replace(',',''))+24)//25}" in S.done:
            S.L(f"forum {fid}: using complete legacy list ({len(idx)} threads)"); return list(idx.values())
    rows={}; p=1
    while True:
        k=f"ldesc:{fid}:{p}"; lpath=f"{S.dir}/lists/{fid}/lastpost-desc/page-{p}.html.gz"
        if k in S.done and os.path.exists(lpath):
            t=gzip.open(lpath).read().decode("utf-8","replace"); cur=parse_list(t)
        else:
            url=f"{BASE}/forums/forumdisplay.php?f={fid}&daysprune=-1&sort=lastpost&order=desc&page={p}"
            b,info=S.get(url,written=lambda b:len(parse_list(b.decode("utf-8","replace"))))
            if b is None: S.L(f"list {fid} p{p} failed"); break
            t=b.decode("utf-8","replace"); cur=parse_list(t)
            S.save(lpath,b,mk_meta(info,url,url,fid))
            for r in cur:
                r.update(subforum=name,forum_id=fid,url=f"{BASE}/forums/showthread.php?{r['thread_id']}",list_page=p,list_sort="lastpost-desc")
                S.idx.write(json.dumps(r)+"\n")
            S.idx.flush(); S.mark(k)
        for r in cur:
            r.setdefault("subforum",name); r.setdefault("forum_id",fid)
            r.setdefault("url",f"{BASE}/forums/showthread.php?{r['thread_id']}")
            rows[r["thread_id"]]=r
        m=re.search(r'Showing threads \d+ to \d+ of ([\d,]+)',t); total=int(m.group(1).replace(",","")) if m else 25
        dates=[parse_lp(r["last_post"]) for r in cur]; dates=[d for d in dates if d]
        if not cur or p*25>=total or (dates and dates[-1]<a.cutoff_dt) or (a.max_list_pages and p>=a.max_list_pages): break
        p+=1
    return list(rows.values())

def run_rcgroups(a):
    S=Site("rcgroups",a.delay); only=set(int(x) for x in a.forums.split(",")) if a.forums else None
    a.cutoff_dt=datetime.datetime.strptime(a.cutoff,"%Y-%m-%d"); fetched=0
    S.L(f"start scraper={SCRAPER}@{GITREV} cutoff={a.cutoff} head={a.head_pages} tail={a.tail_pages}")
    far=datetime.datetime(1970,1,1)
    for fid,slug,name in RC_FORUMS:
        if only and fid not in only: continue
        allrows=list_rows(S,fid,name,a)
        todo=[r for r in allrows if (r["replies"] or 0)>=a.min_replies and (parse_lp(r["last_post"]) or datetime.datetime.max)>=a.cutoff_dt]
        todo.sort(key=lambda r:parse_lp(r["last_post"]) or far,reverse=True)
        S.L(f"forum {fid}: {len(allrows)} threads listed, {len(todo)} pass filters (last post >= {a.cutoff}, replies >= {a.min_replies})")
        for r in todo:
            tid=r["thread_id"]; n=r["pages"] or 1
            while True:
                want=[p for p in wanted_pages(n,a.head_pages,a.tail_pages) if f"thr:{tid}:{p}" not in S.done]
                if not want: break
                pg=want[0]
                url=f"{BASE}/forums/showthread.php?{tid}"+(f"/page{pg}" if pg>1 else "")
                b,info=S.get(url,written=1)
                if b is None: break
                S.save(f"{S.dir}/threads/{tid}/page-{pg}.html.gz",b,dict(mk_meta(info,url,url,fid),thread_id=tid,page=pg,title=r["title"]))
                S.mark(f"thr:{tid}:{pg}")
                m=re.search(rb'Page \d+ of (\d+)',b)
                if m: n=max(n,int(m.group(1)))   # trust page itself over list estimate
            have=[p for p in range(1,n+1) if f"thr:{tid}:{p}" in S.done]
            pk=f"plan:{tid}:{n}"
            if pk not in S.done:
                skipped=ranges(set(range(1,n+1))-set(have))
                S.idx.write(json.dumps(dict(r,fetch=dict(status="fetched",n_pages=n,fetched_pages=ranges(have),skipped_pages=skipped,
                    policy=f"first {a.head_pages} + last {a.tail_pages} pages",at=utcnow())))+"\n"); S.idx.flush(); S.mark(pk)
            fetched+=1
            if a.max_threads and fetched>=a.max_threads: S.L("max-threads reached"); return
    S.L("ALL DONE")

def main():
    ap=argparse.ArgumentParser(); ap.add_argument("site"); ap.add_argument("--forums"); ap.add_argument("--min-replies",type=int,default=1)
    ap.add_argument("--cutoff",default="2016-01-01",help="skip threads whose last post is before this date")
    ap.add_argument("--head-pages",type=int,default=3); ap.add_argument("--tail-pages",type=int,default=20)
    ap.add_argument("--max-threads",type=int,default=0); ap.add_argument("--max-list-pages",type=int,default=0); ap.add_argument("--delay",type=float,default=2.1)
    a=ap.parse_args()
    if a.site=="intofpv": sys.exit("intofpv.com returns HTTP 403 (Cloudflare) for UA '%s' on every URL; not crawled. See README."%UA)
    if a.site!="rcgroups": sys.exit("unknown site")
    try: run_rcgroups(a)
    except Stop as e: print("STOPPED:",e); sys.exit(2)

if __name__ == "__main__":
    main()
