"""Storage: listings, verification runs, usage telemetry."""
import json
import os
import re
import sqlite3
import threading
import time
import hashlib

ROOT = "/opt/data/proofcase"
DB = os.path.join(ROOT, "data", "proofcase.db")
_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS listings(
  slug TEXT PRIMARY KEY,
  name TEXT, author TEXT, blurb TEXT, model TEXT, prompts TEXT,
  cost_usd REAL, limits_text TEXT,
  kind TEXT,                    -- hosted | link
  artifact_path TEXT, entry_url TEXT,
  claim_json TEXT, source_hash TEXT,
  status TEXT,                  -- pending | verified | broken | rejected
  tier INTEGER DEFAULT 0,       -- 0 boots, 1 claims pass, 2 used by strangers
  reason TEXT,
  created_at REAL, last_verified REAL, last_checked REAL, broken_since REAL, verified_count INTEGER DEFAULT 0,
  failed_count INTEGER DEFAULT 0, views INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  slug TEXT, run_id TEXT, started REAL, finished REAL, ok INTEGER, tier INTEGER,
  reason TEXT, duration_ms INTEGER, video TEXT, poster TEXT, result_json TEXT, dir TEXT
);
CREATE TABLE IF NOT EXISTS checks(
  slug TEXT NOT NULL, sid TEXT NOT NULL, ts REAL, hits INTEGER DEFAULT 1,
  PRIMARY KEY(slug, sid)
);
CREATE TABLE IF NOT EXISTS usage(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL, slug TEXT, sid TEXT, event TEXT
);
CREATE INDEX IF NOT EXISTS u_slug ON usage(slug, sid);
CREATE TABLE IF NOT EXISTS votes(
  slug TEXT NOT NULL, sid TEXT NOT NULL, ts REAL, value INTEGER NOT NULL,  -- +1 works, -1 broken
  net TEXT,                                                               -- hashed network, for caps only
  PRIMARY KEY(slug, sid)
);
CREATE INDEX IF NOT EXISTS v_slug ON votes(slug);
"""


def connect():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c


MIGRATIONS = {
    "listings": {"last_checked": "REAL", "active": "INTEGER DEFAULT 0"},
    "votes": {"net": "TEXT"},
}


def init():
    with connect() as c:
        c.executescript(SCHEMA)
        for table, cols in MIGRATIONS.items():
            have = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
            for col, typ in cols.items():
                if col not in have:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
                    if col == "active":
                        # rows that already carry a verdict stay live
                        c.execute("UPDATE listings SET active=1 "
                                  "WHERE status IN ('verified','broken')")


def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return s[:48] or "untitled"


def upsert(d: dict):
    """Insert or update a listing by slug."""
    with _lock, connect() as c:
        row = c.execute("SELECT slug FROM listings WHERE slug=?", (d["slug"],)).fetchone()
        if row:
            cols = [k for k in d if k != "slug"]
            c.execute(
                "UPDATE listings SET " + ",".join(f"{k}=?" for k in cols) + " WHERE slug=?",
                [d[k] for k in cols] + [d["slug"]],
            )
        else:
            d = dict(d)
            d.setdefault("created_at", time.time())
            d.setdefault("status", "pending")
            d.setdefault("tier", 0)
            cols = list(d.keys())
            c.execute(
                f"INSERT INTO listings({','.join(cols)}) VALUES({','.join('?' for _ in cols)})",
                [d[k] for k in cols],
            )
        return d["slug"]


def get(slug: str):
    with connect() as c:
        r = c.execute("SELECT * FROM listings WHERE slug=?", (slug,)).fetchone()
        return dict(r) if r else None


def listing_full(slug: str):
    d = get(slug)
    if not d:
        return None
    d["claim"] = json.loads(d["claim_json"] or "{}")
    with connect() as c:
        run = c.execute(
            "SELECT * FROM runs WHERE slug=? ORDER BY id DESC LIMIT 1", (slug,)
        ).fetchone()
        runs = c.execute(
            "SELECT id,run_id,started,ok,tier,reason,duration_ms FROM runs "
            "WHERE slug=? ORDER BY id DESC LIMIT 12",
            (slug,),
        ).fetchall()
        u = c.execute(
            "SELECT COUNT(DISTINCT sid) sessions, "
            "COUNT(DISTINCT CASE WHEN event='flow' THEN sid END) engaged "
            "FROM usage WHERE slug=?",
            (slug,),
        ).fetchone()
        ck = c.execute("SELECT COUNT(*) n FROM checks WHERE slug=?", (slug,)).fetchone()
    d["run"] = dict(run) if run else None
    if d["run"]:
        d["run"]["result"] = json.loads(d["run"].pop("result_json") or "{}")
    d["history"] = [dict(r) for r in runs]
    d["sessions"] = u["sessions"] or 0
    d["engaged"] = u["engaged"] or 0
    d["checks"] = ck["n"] or 0
    d["checks_needed"] = 0          # no activation gate any more
    up, dn = votes(slug)
    d["votes_up"], d["votes_down"] = up, dn
    d["score"] = up - dn
    d["active"] = 1
    return d


def count():
    with connect() as c:
        return c.execute("SELECT COUNT(*) n FROM listings").fetchone()["n"]


def all_listings(include_hidden=False):
    where = "" if include_hidden else \
        "WHERE l.status NOT IN ('review','rejected') AND l.active=1 "
    with connect() as c:
        rows = c.execute(
            "SELECT l.*, "
            "(SELECT ok FROM runs r WHERE r.slug=l.slug ORDER BY r.id DESC LIMIT 1) last_ok, "
            "(SELECT result_json FROM runs r WHERE r.slug=l.slug ORDER BY r.id DESC LIMIT 1) last_result, "
            "(SELECT COUNT(DISTINCT sid) FROM usage u WHERE u.slug=l.slug) sessions, "
            "(SELECT COUNT(DISTINCT CASE WHEN event='flow' THEN sid END) FROM usage u WHERE u.slug=l.slug) engaged, "
            "(SELECT COUNT(*) FROM checks k WHERE k.slug=l.slug) checks, "
            "(SELECT SUM(value=1) FROM votes v WHERE v.slug=l.slug) votes_up, "
            "(SELECT SUM(value=-1) FROM votes v WHERE v.slug=l.slug) votes_down "
            f"FROM listings l {where}ORDER BY COALESCE((SELECT SUM(value) FROM votes v WHERE v.slug=l.slug),0) DESC, "
            "CASE l.status WHEN 'verified' THEN 0 WHEN 'pending' THEN 1 "
            "WHEN 'broken' THEN 2 ELSE 3 END, "
            "l.tier DESC, l.last_verified DESC"
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        lr = d.pop("last_result", None)
        d.pop("claim_json", None)
        res = json.loads(lr) if lr else {}
        d["steps_total"] = len(res.get("steps") or [])
        d["steps_ok"] = len([s for s in (res.get("steps") or []) if s.get("ok")])
        d["duration_ms"] = res.get("duration_ms")
        d["console_count"] = len(res.get("console") or [])
        d["error_count"] = len(res.get("errors") or [])
        d["video"] = bool(res.get("video"))
        d["votes_up"] = int(d.get("votes_up") or 0)
        d["votes_down"] = int(d.get("votes_down") or 0)
        d["score"] = d["votes_up"] - d["votes_down"]
        out.append(d)
    return out


def add_run(slug, run_id, started, result, tier, tier_video, dirpath):
    with _lock, connect() as c:
        c.execute(
            "INSERT INTO runs(slug,run_id,started,finished,ok,tier,reason,duration_ms,"
            "video,poster,result_json,dir) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                slug, run_id, started, result.get("finished_at", time.time()),
                1 if result.get("ok") else 0, tier, (result.get("reason") or "")[:500],
                result.get("duration_ms") or 0, result.get("video"), result.get("poster"),
                json.dumps(result), dirpath,
            ),
        )


def touch_usage(slug, sid, event):
    with _lock, connect() as c:
        c.execute(
            "INSERT INTO usage(ts,slug,sid,event) VALUES(?,?,?,?)",
            (time.time(), slug, sid[:64], event[:24]),
        )


CHECKS_TO_ACTIVATE = int(os.environ.get("PC_CHECKS", "3"))
# No activation gate any more: everything submitted is published at once and
# visitors vote entries down when they don't work.
VOTES_BROKEN = int(os.environ.get("PC_VOTES_BROKEN", "3"))
# Anti-stuffing: a single network (household, campus, VPN) can put at most this many
# distinct votes on one listing. Clearing cookies does not mint new voters.
VOTES_PER_NET = int(os.environ.get("PC_VOTES_PER_NET", "3"))

HIDDEN_STATUSES = ("review", "rejected")


def visible(slug):
    """False while a listing waits for review or was rejected."""
    d = get(slug)
    if not d:
        return False
    return (d.get("status") not in HIDDEN_STATUSES) and int(d.get("active") or 0) == 1


def add_check(slug, sid):
    """Legacy: kept so old rows/API clients don't explode. Checks no longer
    gate anything; they are just a positive signal next to the votes."""
    with _lock, connect() as c:
        cur = c.execute("INSERT OR IGNORE INTO checks(slug,sid,ts) VALUES(?,?,?)",
                        (slug, sid[:64], time.time()))
        already = cur.rowcount == 0
        n = c.execute("SELECT COUNT(*) n FROM checks WHERE slug=?", (slug,)).fetchone()["n"]
    return n, already, 1, 0


def add_vote(slug, sid, value, net=""):
    """One vote per browser per listing; voting again replaces it (0 removes).
    A network may only add VOTES_PER_NET distinct voters to one listing, so
    clearing localStorage/cookies does not buy extra weight.
    Returns (up, down, mine, triggered, capped)."""
    value = 1 if value > 0 else (-1 if value < 0 else 0)
    sid = sid[:64]
    with _lock, connect() as c:
        capped = False
        if value != 0 and net:
            already = c.execute("SELECT value FROM votes WHERE slug=? AND sid=?",
                                (slug, sid)).fetchone()
            if not already or int(already["value"]) == 0:
                n = c.execute("SELECT COUNT(DISTINCT sid) n FROM votes "
                              "WHERE slug=? AND net=? AND value<>0", (slug, net)).fetchone()["n"]
                if (n or 0) >= VOTES_PER_NET:
                    capped = True
                    value = 0
        if value == 0:
            c.execute("DELETE FROM votes WHERE slug=? AND sid=?", (slug, sid))
        else:
            c.execute("INSERT INTO votes(slug,sid,ts,value,net) VALUES(?,?,?,?,?) "
                      "ON CONFLICT(slug,sid) DO UPDATE SET value=excluded.value, "
                      "ts=excluded.ts, net=COALESCE(excluded.net, votes.net)",
                      (slug, sid, time.time(), value, net or None))
        r = c.execute(
            "SELECT SUM(value=1) up, SUM(value=-1) dn FROM votes WHERE slug=?", (slug,)
        ).fetchone()
        cur = c.execute("SELECT value FROM votes WHERE slug=? AND sid=?", (slug, sid)).fetchone()
        up, dn = int(r["up"] or 0), int(r["dn"] or 0)
        mine = int(cur["value"]) if cur else 0
        triggered = dn >= VOTES_BROKEN and dn > up
    return up, dn, mine, triggered, capped


def votes(slug):
    with connect() as c:
        r = c.execute("SELECT SUM(value=1) up, SUM(value=-1) dn FROM votes WHERE slug=?",
                      (slug,)).fetchone()
    return int(r["up"] or 0), int(r["dn"] or 0)


def check_count(slug):
    with connect() as c:
        return c.execute("SELECT COUNT(*) n FROM checks WHERE slug=?", (slug,)).fetchone()["n"]


def has_flow(slug, sid):
    with connect() as c:
        r = c.execute("SELECT COUNT(*) n FROM usage WHERE slug=? AND sid=? AND event='flow'",
                      (slug, sid[:64])).fetchone()
        return (r["n"] or 0) > 0


def bump_view(slug):
    with _lock, connect() as c:
        c.execute("UPDATE listings SET views=views+1 WHERE slug=?", (slug,))


def stats():
    with connect() as c:
        r = c.execute(
            "SELECT COUNT(*) n, "
            "SUM(status='verified') v, SUM(status='broken') b, "
            "SUM(status='rejected') rej, SUM(tier=2) t2, SUM(views) views, "
            "SUM((SELECT COUNT(*) FROM votes v WHERE v.slug=listings.slug AND v.value=-1) >= 3 "
            "    AND (SELECT COALESCE(SUM(v.value),0) FROM votes v WHERE v.slug=listings.slug) < 0) "
            "    downvoted, "
            "(SELECT AVG(duration_ms) FROM runs) avgms "
            "FROM listings WHERE status NOT IN ('review','rejected')"
        ).fetchone()
        runs = c.execute("SELECT COUNT(*) n FROM runs").fetchone()["n"]
        fails = c.execute("SELECT COUNT(*) n FROM runs WHERE ok=0").fetchone()["n"]
        votes_total = c.execute(
            "SELECT COUNT(*) n FROM votes v JOIN listings l ON l.slug=v.slug "
            "WHERE l.status NOT IN ('review','rejected')").fetchone()["n"]
    return {
        "listings": r["n"] or 0,
        "verified": r["v"] or 0,
        "broken": r["b"] or 0,
        "rejected": r["rej"] or 0,
        "tier2": r["t2"] or 0,
        "views": r["views"] or 0,
        "live": r["n"] or 0,
        "downvoted": r["downvoted"] or 0,
        "votes": votes_total,
        "avg_ms": int(r["avgms"] or 0),
        "runs": runs,
        "run_failures": fails,
    }


def content_hash(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:16]
