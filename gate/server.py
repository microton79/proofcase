"""proofcase server: submissions, gate worker, live demo hosting, evidence, UI."""
import contextlib
import hashlib
import html as html_escape
import json
import mimetypes
import os
import queue
import random
import re
import secrets
import shutil
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import seo, store
from .runner import run_claim

ROOT = "/opt/data/proofcase"
UI_DIR = os.path.join(ROOT, "ui")
ART = os.path.join(ROOT, "artifacts")
EVID = os.path.join(ROOT, "evidence")
PORT = int(os.environ.get("PC_PORT", "8330"))
# Policy: nothing is verified automatically. 0 = scheduler off (default);
# set PC_RECHECK=<seconds> to re-check live listings on a timer.
RECHECK_SECONDS = int(os.environ.get("PC_RECHECK", "0"))
MAX_HTML = 4_000_000

_jobs = queue.Queue()
_inflight = set()
_inflight_lock = threading.Lock()
_rate = {}
_rate_lock = threading.Lock()

BEACON = """<script>(function(){try{
var slug=%s,want=%s,sid='';
try{sid=localStorage.getItem('pc_sid');if(!sid){sid=Math.random().toString(36).slice(2,10)+Date.now().toString(36);localStorage.setItem('pc_sid',sid)}}catch(e){sid='anon'+Math.random()}
var send=function(ev){try{navigator.sendBeacon('/api/usage',new Blob([JSON.stringify({slug:slug,sid:sid,event:ev})],{type:'application/json'}))}catch(e){}};
send('load');
var done=0;
var hit=function(ev){if(done)return;var t=ev.target;if(!t||!t.closest)return;
for(var i=0;i<want.length;i++){try{if(t.closest(want[i])){done=1;send('flow');return}}catch(e){}}};
document.addEventListener('click',hit,true);
document.addEventListener('keydown',hit,true);
setTimeout(function(){send('dwell')},20000);
}catch(e){}})();</script>"""


# ---------------------------------------------------------------- verification
def compute_tier(result, engaged):
    if not result.get("ok"):
        return 0
    return 2 if engaged >= 5 else 1


def verify(slug):
    d = store.get(slug)
    if not d:
        return None
    claim = json.loads(d["claim_json"] or "{}")
    run_id = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + str(random.randint(100, 999))
    out = os.path.join(EVID, slug, run_id)
    os.makedirs(out, exist_ok=True)
    if d["kind"] == "link":
        entry = d["entry_url"]
    else:
        entry = f"http://127.0.0.1:{PORT}/demo/{slug}/?gate=1"

    started = time.time()
    print(f"[gate] verifying {slug} -> {entry}", flush=True)
    result = run_claim(entry, claim, out)

    full = store.listing_full(slug) or {}
    engaged = full.get("engaged", 0)
    tier = compute_tier(result, engaged)
    store.add_run(slug, run_id, started, result, tier, None, out)

    patch = {
        "slug": slug,
        "tier": tier,
        "status": "verified" if result.get("ok") else "broken",
        "reason": (result.get("reason") or "")[:400],
        "verified_count": (d["verified_count"] or 0) + (1 if result.get("ok") else 0),
        "failed_count": (d["failed_count"] or 0) + (0 if result.get("ok") else 1),
    }
    patch["last_checked"] = result.get("finished_at") or time.time()
    if result.get("ok"):
        patch["last_verified"] = result.get("finished_at") or time.time()
        patch["broken_since"] = None
    else:
        patch["broken_since"] = d["broken_since"] or (result.get("finished_at") or time.time())
    store.upsert(patch)
    print(f"[gate] {slug}: {'PASS' if result.get('ok') else 'FAIL'} tier={tier} "
          f"{result.get('reason','')[:120]}", flush=True)
    return result


def worker():
    while True:
        slug = _jobs.get()
        try:
            with _inflight_lock:
                _inflight.discard(slug)
            verify(slug)
        except Exception:
            traceback.print_exc()
        finally:
            _jobs.task_done()


def enqueue(slug):
    with _inflight_lock:
        if slug in _inflight:
            return False
        _inflight.add(slug)
    _jobs.put(slug)
    return True


def scheduler():
    """Self-healing: stale listings get re-run, badges decay if they rot."""
    time.sleep(45)
    while True:
        if RECHECK_SECONDS <= 0:
            time.sleep(3600)
            continue
        try:
            now = time.time()
            due = []
            for l in store.all_listings():
                if l["status"] in ("pending", "rejected"):
                    continue
                last = l.get("last_verified") or 0
                if now - last > RECHECK_SECONDS:
                    due.append(l["slug"])
            random.shuffle(due)
            for slug in due[:3]:
                enqueue(slug)
                time.sleep(5)
        except Exception:
            traceback.print_exc()
        time.sleep(300)


# ---------------------------------------------------------------- validation
def validate(p: dict):
    errs = []
    name = (p.get("name") or "").strip()
    if not (3 <= len(name) <= 60):
        errs.append("name: 3-60 characters")
    kind = p.get("kind") or "hosted"
    if kind == "hosted":
        if p.get("copy_from"):
            # self-hosted seed: copy an existing local bundle instead of an upload
            if not os.path.isdir(p["copy_from"]) and not os.path.isfile(p["copy_from"]):
                errs.append("copy_from: no such file or directory")
        else:
            html = p.get("html") or ""
            if len(html) < 200:
                errs.append("artifact: paste a single-file HTML app (at least 200 chars)")
            if len(html) > MAX_HTML:
                errs.append("artifact: 4MB max")
    elif kind == "link":
        url = (p.get("url") or "").strip()
        if not re.match(r"^https?://[^\s]+$", url):
            errs.append("link: a public http(s) URL is required")
    else:
        errs.append("kind: hosted or link")

    claim = p.get("claim")
    if not isinstance(claim, dict) or not isinstance(claim.get("steps"), list):
        errs.append('claim: required — {"steps": [...]} describing how to prove it works')
    else:
        steps = claim["steps"]
        if not 1 <= len(steps) <= 25:
            errs.append("claim: 1-25 steps")
        for i, s in enumerate(steps, 1):
            if not isinstance(s, dict):
                errs.append(f"step {i}: must be an object")
                continue
            do = (s.get("do") or "expect").lower()
            if do in ("click", "fill") and not s.get("selector"):
                errs.append(f"step {i}: {do} needs a selector")
            if do == "fill" and "value" not in s:
                errs.append(f"step {i}: fill needs a value")
            if do == "expect" and not any(
                k in s for k in ("expect",)
            ) and not any(k in s for k in ("visible", "text_contains", "value", "js")):
                errs.append(f"step {i}: expect needs an assertion")
            if do not in ("goto", "click", "fill", "press", "wait", "expect", "scroll"):
                errs.append(f"step {i}: unknown action {do!r}")
    return errs


def rate_ok(ip, kind="submit", limit=None):
    now = time.time()
    if limit is None:
        limit = 12 if kind == "submit" else 120
    key = f"{kind}:{ip}"
    with _rate_lock:
        hits = [t for t in _rate.get(key, []) if now - t < 3600]
        if len(hits) >= limit:
            _rate[key] = hits
            return False
        hits.append(now)
        _rate[key] = hits
        return True


def capacity_ok():
    """Refuse new artefacts when the box is full — a public submit button must not
    be able to eat the disk. Both caps are overridable for tests."""
    if store.count() >= int(os.environ.get("PC_MAX_LISTINGS", 300)):
        return False, "this instance is full (listing limit reached)"
    used = 0
    for root in (ART, EVID):
        for dirpath, _, files in os.walk(root):
            for f in files:
                try:
                    used += os.path.getsize(os.path.join(dirpath, f))
                except OSError:
                    pass
    if used >= int(float(os.environ.get("PC_MAX_DISK_MB", 2048)) * 1024 * 1024):
        return False, "this instance is full (storage limit reached)"
    return True, ""


# ---------------------------------------------------------------- identity
# Moderation switch: off by default (submissions go live immediately). With
# PC_REVIEW=1 nothing is public until someone approves it on /admin.
REVIEW = os.environ.get("PC_REVIEW", "0").strip().lower() in ("1", "true", "yes")
ADMIN_TOKEN = os.environ.get("PC_ADMIN_TOKEN", "").strip()
COOKIE = "pc_sid"


def net_of(ip):
    """Network key for vote caps. Hashed and truncated: never the raw IP."""
    return hashlib.sha256(("proofcase:" + (ip or "")).encode()).hexdigest()[:16]


def cookie_sid(headers):
    for part in (headers.get("Cookie") or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == COOKIE and re.fullmatch(r"[A-Za-z0-9_-]{6,64}", v or ""):
            return v
    return ""


def new_sid():
    return secrets.token_hex(9)


def admin_ok(given):
    return bool(ADMIN_TOKEN) and secrets.compare_digest(str(given or ""), ADMIN_TOKEN)


def admin_page(base):
    """Shell only: the queue itself is fetched with the token, so /admin leaks
    nothing to someone who does not have it."""
    return """<!doctype html><meta charset=utf-8><meta name=robots content=noindex>
<title>proofcase review</title>
<style>body{background:#0b0e13;color:#dbe3ee;font:14px/1.6 ui-monospace,Menlo,monospace;padding:24px}
a{color:#7cc4ff}h2{margin:0 0 2px}td{border-top:1px solid #23293a;padding:10px;vertical-align:top}
table{width:100%;border-collapse:collapse;margin-top:14px}button{background:#1a2130;color:#dbe3ee;
border:1px solid #2d3644;border-radius:6px;padding:6px 10px;cursor:pointer;font:inherit}
button:hover{background:#232c3d}#t{background:#11151d;color:#dbe3ee;border:1px solid #2d3644;
border-radius:6px;padding:6px 8px;width:300px;font:inherit}small{color:#8ea0bb}</style>
<h2>review queue</h2><small>approve publishes the listing and starts its evidence run</small>
<p>admin token <input id=t type=password autocomplete=off placeholder="PC_ADMIN_TOKEN">
<button id=go>load queue</button> <span id=msg></span></p>
<table id=rows></table>
<script>
var T=document.getElementById('t'),M=document.getElementById('msg'),R=document.getElementById('rows');
T.value=sessionStorage.getItem('pc_admin')||'';
async function load(){ var tok=T.value.trim(); sessionStorage.setItem('pc_admin',tok);
 var r=await fetch('/api/pending',{headers:{'Authorization':'Bearer '+tok}});
 if(!r.ok){ M.textContent='\u00d7 '+(r.status===401?'wrong token':r.status); R.innerHTML=''; return; }
 var ls=await r.json(); M.textContent=ls.length?(''+ls.length+' waiting'):'nothing waiting';
 if(!ls.length){ R.innerHTML='<tr><td><em>queue empty</em></td></tr>'; return; }
 R.innerHTML=ls.map(function(l){return '<tr data-slug="'+l.slug+'"><td><b>'+(l.name||l.slug)+
  '</b><br><small>'+l.slug+' \u00b7 '+(l.author||'anon')+'</small></td><td>'+
  ((l.blurb||l.claim||'').slice(0,260))+'</td><td><a href="'+location.origin+'/demo/'+l.slug+'/" '+
  'target=_blank>preview</a><br><button data-act=approve>approve</button> '+
  '<button data-act=reject>reject</button></td></tr>'}).join(''); }
document.getElementById('go').onclick=load; if(T.value) load();
R.onclick=async function(e){ var b=e.target.closest('button[data-act]'); if(!b) return;
 var slug=b.closest('tr').dataset.slug;
 var r=await fetch('/api/moderate/'+slug,{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({action:b.dataset.act,token:T.value.trim()})});
 var j=await r.json().catch(function(){return{}});
 M.textContent = r.ok? ('\u2192 '+slug+': '+j.status) : ('\u00d7 '+(j.error||r.status));
 if(r.ok) load(); };
</script>"""


# ---------------------------------------------------------------- http
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "proofcase/0.1"

    def log_message(self, fmt, *a):
        if "/api/usage" not in (self.path or ""):
            print("[http] " + (fmt % a), flush=True)

    # ---- helpers
    def _send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _text(self, body, ctype="text/plain; charset=utf-8", code=200, extra=None):
        body = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _index_html(self, base):
        """The SPA shell, plus a static crawlable index and real meta tags.
        The app deletes #static-index on boot, so humans see the gallery."""
        with open(os.path.join(UI_DIR, "index.html"), encoding="utf-8") as fh:
            html = fh.read()
        html = html.replace("<!--SEO-->", seo.index_head(base), 1)
        html = html.replace("<!--STATIC_INDEX-->",
                            seo.index_block(base, store.all_listings()), 1)
        return html

    def _sid_headers(self):
        """Hand the browser a server-issued voter id: the id the per-network cap
        counts, so clearing localStorage/cookies is not a way to vote twice."""
        if cookie_sid(self.headers):
            return {}
        return {"Set-Cookie": f"{COOKIE}={new_sid()}; Path=/; Max-Age=31536000; SameSite=Lax"}

    def _json_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 8_000_000:
            raise ValueError("body too large")
        return json.loads(self.rfile.read(n) or b"{}")

    def _file(self, path, ctype=None, extra=None):
        if not os.path.isfile(path):
            return self._send(404, {"error": "not found"})
        ctype = ctype or mimetypes.guess_type(path)[0] or "application/octet-stream"
        size = os.path.getsize(path)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            with open(path, "rb") as f:
                shutil.copyfileobj(f, self.wfile)

    def _demo(self, slug, rest):
        base = os.path.join(ART, slug)
        rel = rest.lstrip("/") or "index.html"
        if rel.endswith("/"):
            rel += "index.html"
        path = os.path.normpath(os.path.join(base, rel))
        if not path.startswith(os.path.normpath(base)):
            return self._send(403, {"error": "forbidden"})
        if not os.path.isfile(path):
            return self._send(404, {"error": "artifact not found"})
        if path.endswith(".html"):
            html = open(path, encoding="utf-8", errors="replace").read()
            if "gate=1" in (self.path or ""):
                return self._send(200, html, "text/html; charset=utf-8",
                                  {"X-Frame-Options": "SAMEORIGIN"})
            rec = store.get(slug) or {}
            want = []
            with contextlib.suppress(Exception):
                for st in (json.loads(rec.get("claim_json") or "{}").get("steps") or []):
                    if st.get("selector"):
                        want.append(st["selector"])
            inject = BEACON % (json.dumps(slug), json.dumps(want))
            # Use the LAST </body>: single-file bundles often carry "</body>"
            # inside JS strings, and injecting at the first one breaks the script.
            cut = html.rfind("</body>")
            html = (html[:cut] + inject + html[cut:]) if cut != -1 else (html + inject)
            return self._send(200, html, "text/html; charset=utf-8",
                              {"X-Frame-Options": "SAMEORIGIN"})
        return self._file(path)

    # ---- routing
    def do_GET(self):
        try:
            return self._route_get()
        except Exception as exc:  # never drop the socket on a handler bug
            import traceback
            traceback.print_exc()
            try:
                return self._send(500, {"error": "internal", "detail": str(exc)[:200]})
            except Exception:
                pass

    def _route_get(self):
        u = urllib.parse.urlparse(self.path)
        p = u.path
        base = seo.base_for(self.headers, f"127.0.0.1:{PORT}")
        # --- things a crawler or an LLM reads ---------------------------------
        if p in ("/robots.txt",):
            return self._text(seo.robots(base), "text/plain; charset=utf-8")
        if p in ("/llms.txt", "/llms-full.txt"):
            return self._text(seo.llms(base, store.all_listings()), "text/plain; charset=utf-8")
        if p == "/sitemap.xml":
            return self._text(seo.sitemap(base, store.all_listings()),
                              "application/xml; charset=utf-8")
        if p.startswith("/l/"):
            slug = p[len("/l/"):].strip("/")
            if slug.endswith(".html"):
                slug = slug[:-5]
            d = store.listing_full(slug)
            if not d or not store.visible(slug):
                return self._text("<!doctype html><h1>404</h1><p>unknown listing</p>",
                                  "text/html; charset=utf-8", 404)
            store.bump_view(slug)
            return self._text(seo.listing_page(d, base), "text/html; charset=utf-8", 200,
                              extra=self._sid_headers())
        if p in ("/", "/index.html", "/submit"):
            return self._text(self._index_html(base), "text/html; charset=utf-8", 200,
                              extra=self._sid_headers())
        if p.rstrip("/") == "/admin":
            if not ADMIN_TOKEN:
                return self._text("admin disabled: set PC_ADMIN_TOKEN", "text/plain; charset=utf-8", 404)
            return self._text(admin_page(base), "text/html; charset=utf-8",
                              extra={"X-Robots-Tag": "noindex"})
        if p == "/api/pending":
            tok = (self.headers.get("Authorization") or "").split()[-1] if self.headers.get("Authorization") else ""
            if not admin_ok(tok):
                return self._send(401, {"error": "bad or missing admin token"})
            q = []
            for l in store.all_listings(include_hidden=True):
                if l.get("status") == "review":
                    d = store.listing_full(l["slug"]) or {}
                    q.append({"slug": l["slug"], "name": l.get("name"), "author": l.get("author"),
                              "blurb": l.get("blurb"), "claim": d.get("claim")})
            return self._send(200, q)
        if p.startswith("/ui/"):
            return self._file(os.path.join(UI_DIR, os.path.basename(p)))
        if p.startswith("/demo/"):
            parts = p[len("/demo/"):].split("/", 1)
            if "gate=1" not in self.path and not store.visible(parts[0]):
                return self._send(404, {"error": "artifact not found"})
            return self._demo(parts[0], parts[1] if len(parts) > 1 else "")
        if p.startswith("/evidence/"):
            parts = p[len("/evidence/"):].split("/", 2)
            if len(parts) < 3:
                return self._send(404, {"error": "not found"})
            path = os.path.normpath(os.path.join(EVID, *parts))
            if not path.startswith(os.path.normpath(EVID)):
                return self._send(403, {"error": "forbidden"})
            return self._file(path)
        if p.startswith("/api/video/"):
            slug = p.split("/")[-1]
            d = store.listing_full(slug)
            run = (d or {}).get("run") or {}
            video = (run.get("result") or {}).get("video")
            if not video or not run.get("dir"):
                return self._send(404, {"error": "no recording"})
            return self._file(os.path.join(run["dir"], video), "video/mp4",
                              extra={"Cache-Control": "max-age=300"})
        if p.startswith("/api/poster/"):
            slug = p.split("/")[-1]
            d = store.listing_full(slug)
            run = (d or {}).get("run") or {}
            poster = (run.get("result") or {}).get("poster")
            if not poster or not run.get("dir"):
                return self._send(404, {"error": "no poster"})
            return self._file(os.path.join(run["dir"], poster),
                              extra={"Cache-Control": "max-age=60"})
        if p == "/api/listings":
            return self._send(200, store.all_listings())
        if p == "/api/stats":
            return self._send(200, store.stats())
        if p.startswith("/api/listing/"):
            slug = p.split("/")[-1]
            d = store.listing_full(slug)
            if not d or not store.visible(slug):
                return self._send(404, {"error": "unknown listing"})
            store.bump_view(slug)
            return self._send(200, d)
        if p == "/health":
            return self._send(200, {"ok": True, "jobs": _jobs.qsize()})
        return self._send(404, {"error": "not found"})

    def do_HEAD(self):
        return self.do_GET()

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        p = u.path
        ip = self.headers.get("X-Forwarded-For", self.client_address[0]).split(",")[0].strip()
        try:
            if p == "/api/usage":
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(min(n, 4096))
                try:
                    d = json.loads(raw or b"{}")
                except Exception:
                    return self._send(204, b"")
                slug = (d.get("slug") or "")[:60]
                if store.get(slug):
                    store.touch_usage(slug, str(d.get("sid") or ""), str(d.get("event") or ""))
                return self._send(204, b"")

            if p == "/api/submit":
                if not rate_ok(ip, "submit"):
                    return self._send(429, {"error": "too many submissions from this address"})
                room, why = capacity_ok()
                if not room:
                    return self._send(503, {"error": why})
                payload = self._json_body()
                errs = validate(payload)
                if errs:
                    return self._send(400, {"error": "claim rejected", "problems": errs})

                name = payload["name"].strip()
                slug = store.slugify(name)
                if store.get(slug):
                    slug = f"{slug}-{int(time.time()) % 10000}"

                kind = payload.get("kind") or "hosted"
                adir = os.path.join(ART, slug)
                os.makedirs(adir, exist_ok=True)
                if kind == "hosted":
                    if payload.get("copy_from"):
                        src = payload["copy_from"].rstrip("/")
                        if os.path.isdir(src):
                            shutil.copytree(src, adir, dirs_exist_ok=True)
                        else:
                            shutil.copy2(src, os.path.join(adir, "index.html"))
                    else:
                        with open(os.path.join(adir, "index.html"), "w", encoding="utf-8") as f:
                            f.write(payload["html"])
                    entry = ""
                    src_hash = store.content_hash(os.path.join(adir, "index.html"))
                else:
                    entry = payload["url"].strip()
                    src_hash = ""

                with open(os.path.join(adir, "showcase.json"), "w", encoding="utf-8") as f:
                    json.dump(
                        {k: payload.get(k) for k in
                         ("name", "author", "blurb", "model", "prompts", "cost_usd", "limits", "claim")},
                        f, indent=1,
                    )

                status = "review" if REVIEW else "pending"
                store.upsert({
                    "slug": slug, "name": name,
                    "author": (payload.get("author") or "").strip()[:60],
                    "blurb": (payload.get("blurb") or "").strip()[:400],
                    "model": (payload.get("model") or "").strip()[:80],
                    "prompts": (payload.get("prompts") or "").strip()[:200],
                    "cost_usd": float(payload.get("cost_usd") or 0),
                    "limits_text": (payload.get("limits") or "").strip()[:400],
                    "kind": kind, "artifact_path": adir, "entry_url": entry,
                    "claim_json": json.dumps(payload["claim"]),
                    "source_hash": src_hash, "status": status,
                    "tier": 0, "reason": "", "created_at": time.time(),
                    "active": 0 if REVIEW else 1,
                })
                if REVIEW:
                    # Moderation mode: stored, not published, no evidence run yet.
                    # /admin shows it with the author's blurb; approving publishes
                    # it and queues the evidence run.
                    return self._send(202, {"slug": slug, "status": "review",
                                            "message": "received - waiting for review, "
                                                       "nothing is public yet"})
                # No gate: the listing is published right away. The evidence run
                # starts in the background so it shows up with real numbers, and
                # visitors vote it down if it doesn't actually work.
                enqueue(slug)
                return self._send(202, {"slug": slug, "status": "live",
                                        "message": "live - evidence run queued, "
                                                   "visitors vote it down if it's broken"})

            if p.startswith("/api/moderate/"):
                slug = p.split("/")[-1]
                d = self._json_body()
                if not admin_ok(d.get("token")):
                    return self._send(401, {"error": "bad or missing admin token"})
                rec = store.get(slug)
                if not rec:
                    return self._send(404, {"error": "unknown listing"})
                action = (d.get("action") or "").strip()
                if action == "approve":
                    store.upsert({"slug": slug, "status": "pending", "active": 1,
                                  "reason": ""})
                    enqueue(slug)
                    return self._send(200, {"slug": slug, "status": "approved, evidence queued"})
                if action == "reject":
                    store.upsert({"slug": slug, "status": "rejected", "active": 0,
                                  "reason": "rejected in review"})
                    for root in (ART, EVID):
                        with contextlib.suppress(Exception):
                            shutil.rmtree(os.path.join(root, slug))
                    return self._send(200, {"slug": slug, "status": "rejected and removed"})
                return self._send(400, {"error": "action must be approve or reject"})

            if p.startswith("/api/vote/"):
                if not rate_ok(ip, "vote"):
                    return self._send(429, {"error": "too many votes from this address"})
                slug = p.split("/")[-1]
                if not store.get(slug):
                    return self._send(404, {"error": "unknown listing"})
                d = self._json_body()
                # Prefer the id this server handed out as a cookie; the body sid is
                # only a fallback for clients that block cookies.
                sid = cookie_sid(self.headers) or str(d.get("sid") or "")[:64].strip()
                if len(sid) < 6:
                    return self._send(400, {"error": "missing session id"})
                value = int(d.get("value") or 0)
                if value not in (-1, 0, 1):
                    return self._send(400, {"error": "value must be 1, -1 or 0"})
                up, dn, mine, triggered, capped = store.add_vote(
                    slug, sid, value, net_of(ip))
                if capped:
                    return self._send(429, {"error": "too many votes from this network "
                                                     "for this listing", "up": up, "down": dn})
                if triggered:
                    enqueue(slug)   # crowd says broken -> get fresh evidence
                return self._send(200, {"slug": slug, "up": up, "down": dn,
                                        "score": up - dn, "mine": mine,
                                        "recheck_queued": bool(triggered)})

            if p.startswith("/api/recheck/"):
                slug = p.split("/")[-1]
                if not store.get(slug):
                    return self._send(404, {"error": "unknown listing"})
                enqueue(slug)
                return self._send(202, {"slug": slug, "queued": True})

            return self._send(404, {"error": "not found"})
        except Exception as exc:
            traceback.print_exc()
            return self._send(500, {"error": f"{type(exc).__name__}: {exc}"})


def main():
    store.init()
    os.makedirs(ART, exist_ok=True)
    os.makedirs(EVID, exist_ok=True)
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=scheduler, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    print(f"[proofcase] http://0.0.0.0:{PORT}  recheck={RECHECK_SECONDS}s", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
