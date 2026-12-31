"""Seed the showcase: three real submissions, each carrying its own claim."""
import json
import os
import sys
import time
import urllib.request

BASE = os.environ.get("PC_BASE", "http://127.0.0.1:8330")
SEED = os.path.join(os.path.dirname(os.path.abspath(__file__)))


def post(path, payload):
    req = urllib.request.Request(
        BASE + path, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.status, json.loads(r.read() or b"{}")


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=30) as r:
        return json.loads(r.read())


LISTINGS = [
    {
        "name": "neon breakout",
        "author": "@you",
        "blurb": "canvas breakout with neon bricks — press start and the ball answers.",
        "model": "claude-sonnet-4.5",
        "prompts": "1 prompt: 'breakout but synthwave'",
        "cost_usd": 0.09,
        "limits": "no sound on iOS until you tap once",
        "kind": "hosted",
        "file": "neon-breakout.html",
        "claim": {"steps": [
            {"do": "click", "selector": "#start",
             "expect": {"visible": "#hud"}, "settle_ms": 700},
            {"do": "expect", "expect": {"text_contains": "live", "selector": "#state"}},
            {"do": "click", "selector": "#right",
             "expect": {"js": "window.PADDLE.x > 480"}, "settle_ms": 500},
            {"do": "wait", "ms": 2600, "settle_ms": 100},
            {"do": "expect", "expect": {"js": "window.SCOREV() > 0"}},
        ]},
    },
    {
        "name": "sidenotes",
        "author": "@you",
        "blurb": "a notes list that keeps nothing — add, tick off, close the tab.",
        "model": "gpt-5.1",
        "prompts": "2 prompts: empty state, then 'tighter'",
        "cost_usd": 0.04,
        "limits": "no persistence by design",
        "kind": "hosted",
        "file": "sidenotes.html",
        "claim": {"steps": [
            {"do": "fill", "selector": "#note", "value": "call the framer guy"},
            {"do": "press", "key": "Enter",
             "expect": {"count": 1, "selector": ".note"}, "settle_ms": 500},
            {"do": "expect", "expect": {"text_contains": "call the framer guy", "selector": "#list"}},
            {"do": "click", "selector": ".note",
             "expect": {"count": 1, "selector": ".note.done"}, "settle_ms": 500},
            {"do": "expect", "expect": {"text_contains": "1 done", "selector": "#count"}},
        ]},
    },
    {
        "name": "tipcalc",
        "author": "@you",
        "blurb": "splits a bill three ways. the author says it works. it does not.",
        "model": "claude-haiku-4.5",
        "prompts": "1 prompt, never tested",
        "cost_usd": 0.01,
        "limits": "history strip is a stub",
        "kind": "hosted",
        "file": "tipcalc.html",
        "claim": {"steps": [
            {"do": "fill", "selector": "#bill", "value": "120"},
            {"do": "fill", "selector": "#people", "value": "4"},
            {"do": "click", "selector": "#eq",
             "expect": {"text_contains": "$36.00", "selector": "#out"}, "settle_ms": 600},
        ]},
    },
]


def main():
    queued = []
    for spec in LISTINGS:
        with open(f"{SEED}/{spec['file']}", encoding="utf-8") as f:
            html = f.read()
        payload = {k: v for k, v in spec.items() if k != "file"}
        payload["html"] = html
        code, body = post("/api/submit", payload)
        print(f"submit {spec['name']!r} -> {code} {body.get('slug')}", flush=True)
        queued.append(body.get("slug"))

    deadline = time.time() + 300
    pending = set(s for s in queued if s)
    while pending and time.time() < deadline:
        time.sleep(2)
        for slug in list(pending):
            d = get("/api/listing/" + slug)
            if d["status"] != "pending":
                res = (d.get("run") or {}).get("result") or {}
                print(f"\n{slug}: status={d['status']} tier={d['tier']} "
                      f"{res.get('duration_ms')}ms frames={res.get('frame_count')}"
                      f"/cap={res.get('cap_count')} video={res.get('video')}", flush=True)
                for s in res.get("steps") or []:
                    print(f"   {'ok ' if s['ok'] else 'FAIL'} {s['n']}. {s['detail'][:150]}",
                          flush=True)
                for e in (res.get("errors") or [])[:2]:
                    print(f"   !! {e['text'].splitlines()[0][:160]}", flush=True)
                if res.get("reason"):
                    print(f"   reason: {res['reason'][:200]}", flush=True)
                pending.discard(slug)
    print("\nstats:", json.dumps(get("/api/stats")))
    return 0 if not pending else 1


if __name__ == "__main__":
    sys.exit(main())
