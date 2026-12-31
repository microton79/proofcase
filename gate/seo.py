"""Server-rendered surfaces: robots.txt, llms.txt, sitemap.xml, one real page per
listing, and a static index the SPA replaces on load.

Why this exists: the UI is a client-rendered SPA with #-routes, so a crawler (and
anything an LLM quotes) saw an empty shell. Every listing now has a plain HTML
page at a clean URL with its claim, its evidence numbers and its votes.
"""
import html
import json
import os
import time

PUBLIC_BASE = os.environ.get("PC_PUBLIC_BASE", "").rstrip("/")

AI_BOTS = ["GPTBot", "OAI-SearchBot", "ChatGPT-User", "ClaudeBot", "Claude-Web",
           "PerplexityBot", "Perplexity-User", "Google-Extended", "Applebot-Extended",
           "CCBot", "Meta-ExternalAgent", "cohere-ai", "Bytespider", "PetalBot"]


def base_for(headers, host_fallback="localhost"):
    """Canonical origin. PC_PUBLIC_BASE wins; otherwise trust the forwarded host."""
    if PUBLIC_BASE:
        return PUBLIC_BASE
    host = (headers.get("X-Forwarded-Host") or headers.get("Host") or host_fallback)
    proto = (headers.get("X-Forwarded-Proto") or "http").split(",")[0].strip()
    return f"{proto}://{host.split(',')[0].strip()}"


def esc(s):
    return html.escape(str(s if s is not None else ""), quote=True)


def ago(ts):
    if not ts:
        return "never"
    d = max(0, int(time.time() - float(ts)))
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if d >= n:
            return f"{d // n}{unit} ago"
    return "just now"


def robots(base):
    lines = ["# proofcase — evidence for AI-built artefacts",
             "# Everything here is public and meant to be read, quoted and indexed.",
             "User-agent: *", "Allow: /", "Allow: /l/", "Disallow: /api/", ""]
    for bot in AI_BOTS:
        lines += [f"User-agent: {bot}", "Allow: /", "Allow: /l/", "Disallow: /api/", ""]
    lines.append(f"Sitemap: {base}/sitemap.xml")
    return "\n".join(lines) + "\n"


def llms(base, listings):
    rows = ["# proofcase", "",
            "> A public showcase where AI-built artefacts are published live and judged by",
            "> evidence instead of claims: each listing carries a sandbox-browser recording and",
            "> a step-by-step pass/fail transcript, and visitors vote down what no longer works.",
            "",
            "No gate, no curation: submitting publishes immediately. The recording is produced",
            "by replaying the author's claim in headless Chromium; a listing that stops working",
            "shows up as broken instead of silently disappearing.",
            "",
            "## Pages", "",
            f"- [{base}/]({base}/): the gallery, sorted by visitor vote score",
            f"- [{base}/submit]({base}/submit): submit an artefact (HTML upload or hosted URL)",
            f"- [{base}/llms.txt]({base}/llms.txt): this file",
            f"- [{base}/sitemap.xml]({base}/sitemap.xml): every listing URL",
            "", "## Listings", ""]
    for l in listings:
        ev = f"{l.get('steps_ok', 0)}/{l.get('steps_total', 0)} steps"
        votes = f"▲{l.get('votes_up', 0)} ▼{l.get('votes_down', 0)}"
        state = l.get("status") or "pending"
        rows.append(f"- [{l['name']}]({base}/l/{l['slug']}): {ev}, {state}, {votes} — "
                    f"{(l.get('blurb') or '').strip().splitlines()[0][:160]}")
    rows += ["", "## Source", "",
             "- Code, issues and self-hosting instructions: https://github.com/microton79/proofcase",
             "- One Python process (stdlib HTTP + sqlite + raw CDP), one single-file front end,",
             "  no build step and no framework.",
             "", "## Notes for machines", "",
             "- JSON: `GET /api/listings`, `GET /api/listing/<slug>`, `GET /api/stats`",
             "- Each listing page embeds schema.org JSON-LD with the same facts as the HTML.",
             "- Voting is one vote per browser: `POST /api/vote/<slug>` `{sid, value: 1|-1|0}`.",
             ""]
    return "\n".join(rows)


def sitemap(base, listings):
    def stamp(ts):
        return time.strftime("%Y-%m-%d", time.gmtime(ts)) if ts else time.strftime("%Y-%m-%d", time.gmtime())
    urls = [(f"{base}/", time.time(), "hourly", "1.0"),
            (f"{base}/submit", time.time(), "monthly", "0.5")]
    for l in listings:
        urls.append((f"{base}/l/{l['slug']}", l.get("last_verified") or l.get("created_at"),
                     "daily", "0.8"))
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for u, ts, freq, prio in urls:
        out.append(f"  <url><loc>{esc(u)}</loc><lastmod>{stamp(ts)}</lastmod>"
                   f"<changefreq>{freq}</changefreq><priority>{prio}</priority></url>")
    out.append("</urlset>")
    return "\n".join(out) + "\n"


CSS = """
:root{--bg:#08090c;--panel:#0d0f13;--line:#1d222b;--fg:#e6edf3;--dim:#8b95a5;
--dim2:#5d6675;--acc:#7ee787;--acc2:#58a6ff;--bad:#ff7b72;
--mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace}
*{box-sizing:border-box}html,body{margin:0;background:var(--bg);color:var(--fg);
font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Inter,Roboto,sans-serif;
-webkit-font-smoothing:antialiased;line-height:1.55}
a{color:var(--acc2);text-decoration:none}a:hover{text-decoration:underline}
.wrap{max-width:860px;margin:0 auto;padding:0 20px 80px}
header{border-bottom:1px solid var(--line);padding:20px 0}
.logo{font-family:var(--mono);font-size:19px;font-weight:600}
.logo b{color:var(--acc)}
.nav{float:right;font-family:var(--mono);font-size:12.5px;color:var(--dim)}
h1{font-size:27px;letter-spacing:-.5px;margin:26px 0 6px}
.blurb{color:var(--dim);margin:0 0 20px}
.badge{display:inline-block;font-family:var(--mono);font-size:11px;letter-spacing:.08em;
text-transform:uppercase;padding:3px 8px;border-radius:5px;border:1px solid var(--line);
color:var(--dim);margin-bottom:14px}
.badge.ok{color:var(--acc);border-color:#1d3a24}.badge.bad{color:var(--bad);border-color:#3d1e20}
video,img.poster{width:100%;border-radius:10px;border:1px solid var(--line);background:#000;display:block}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:15px;margin-top:16px}
.panel h2{font-size:11.5px;font-family:var(--mono);letter-spacing:.09em;text-transform:uppercase;
color:var(--dim);margin:0 0 10px;font-weight:600}
table{width:100%;border-collapse:collapse;font-size:13px}
td{padding:7px 6px;border-top:1px solid #14181f;vertical-align:top}
tr:first-child td{border-top:0}
.n{font-family:var(--mono);color:var(--dim2);width:28px}
.mono{font-family:var(--mono);font-size:11.5px;color:var(--dim);word-break:break-word}
.pass{color:var(--acc)}.fail{color:var(--bad)}
.kv{display:grid;grid-template-columns:118px 1fr;gap:7px 12px;font-size:13px}
.kv span:nth-child(odd){color:var(--dim2);font-family:var(--mono);font-size:11px;padding-top:2px}
.btn{display:inline-block;background:var(--acc);color:#06110a;border:0;border-radius:7px;
padding:8px 13px;font-weight:650;font-size:13px;cursor:pointer;font-family:inherit}
.btn.ghost{background:transparent;color:var(--fg);border:1px solid var(--line)}
.actions{display:flex;gap:10px;flex-wrap:wrap;margin-top:18px}
.tag{display:inline-block;font-family:var(--mono);font-size:11.5px;color:var(--dim2);
border:1px solid var(--line);border-radius:5px;padding:2px 7px;margin:0 6px 6px 0}
footer{border-top:1px solid var(--line);margin-top:40px;padding-top:16px;
font-family:var(--mono);font-size:11.5px;color:var(--dim2)}
"""


def _head(title, desc, canonical, base, poster=None):
    if poster:
        url = poster if poster.startswith("http") else base + poster
        og_img = f'\n<meta property="og:image" content="{esc(url)}">'
    else:
        og_img = ""
    return f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title>
<meta name="description" content="{esc(desc)}">
<link rel="canonical" href="{esc(canonical)}">
<meta property="og:type" content="article">
<meta property="og:site_name" content="proofcase">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:url" content="{esc(canonical)}">{og_img}
<meta name="twitter:card" content="summary_large_image">
<style>{CSS}</style></head><body>
<div class="wrap"><header><span class="logo"><b>proof</b>case</span>
<span class="nav"><a href="{esc(base)}/">gallery</a> · <a href="{esc(base)}/submit">submit</a></span>
</header>"""


def listing_page(d, base):
    slug = d["slug"]
    run = d.get("run") or {}
    res = run.get("result") or {}
    steps = res.get("steps") or []
    up, dn = d.get("votes_up", 0), d.get("votes_down", 0)
    ok = run.get("ok")
    n_ok = sum(1 for s in steps if s.get("ok"))
    title = f"{d['name']} — proofcase"
    desc = (f"{(d.get('blurb') or '').strip().splitlines()[0][:150]} "
            f"Evidence: {n_ok}/{len(steps)} claim steps pass, {d.get('status')}, "
            f"{up} works / {dn} broken votes.")
    canonical = f"{base}/l/{slug}"
    poster_url = f"{base}/api/poster/{slug}"
    poster = res.get("poster") or "poster.jpg"
    video = res.get("video") or "run.mp4"
    rundir = run.get("dir") or ""
    parts = [_head(title, desc, canonical, base, poster_url)]
    state = "verified" if d.get("status") == "verified" else (d.get("status") or "pending")
    cls = "ok" if state == "verified" else ("bad" if state in ("broken", "rejected") else "")
    parts.append(f'<span class="badge {cls}">{esc(state)}'
                 f'{f" · tier {d.get('tier')}" if d.get("tier") else ""}</span>')
    parts.append(f"<h1>{esc(d['name'])}</h1>")
    parts.append(f'<p class="blurb">{esc(d.get('blurb') or '')}</p>')

    if rundir:
        parts.append(f'<video controls preload="metadata" poster="{esc(poster_url)}">'
                     f'<source src="{esc(base)}/api/video/{esc(slug)}" type="video/mp4">'
                     f"</video>")
    else:
        parts.append(f'<img class="poster" alt="{esc(d["name"])} evidence poster" '
                     f'src="{esc(poster_url)}">')

    parts.append('<div class="panel"><h2>Evidence · replayed in a sandbox browser</h2><div class="kv">')
    parts.append(f'<span>result</span><span class="{"pass" if ok else "fail"}">'
                 f'{n_ok}/{len(steps)} steps pass</span>')
    parts.append(f'<span>checked</span><span>{esc(ago(run.get("finished") or d.get("last_verified")))}'
                 f'{f" · run {run.get("duration_ms", 0) / 1000:.1f}s" if run.get("duration_ms") else ""}</span>')
    parts.append(f'<span>history</span><span>{d.get("verified_count", 0)} passed · '
                 f'{d.get("failed_count", 0)} failed</span>')
    parts.append(f'<span>votes</span><span>▲ {up} works · ▼ {dn} broken</span>')
    if d.get("author"):
        parts.append(f'<span>made by</span><span>{esc(d["author"])}'
                     f'{f" with {esc(d["model"])}" if d.get("model") else ""}</span>')
    parts.append("</div></div>")

    claim_steps = (d.get("claim") or {}).get("steps") or []
    if claim_steps or steps:
        parts.append('<div class="panel"><h2>The claim, step by step</h2><table>')
        if steps:
            for i, s in enumerate(steps, 1):
                what = s.get("selector") or s.get("do") or "step"
                mark = "pass" if s.get("ok") else "fail"
                note = s.get("error") or s.get("detail") or ""
                parts.append(f'<tr><td class="n">{i}</td><td class="mono">{esc(what)}'
                             f'{" " + esc(str(note))[:160] if note else ""}</td>'
                             f'<td class="{mark}">{"PASS" if s.get("ok") else "FAIL"}</td></tr>')
        else:
            for i, s in enumerate(claim_steps, 1):
                what = s.get("selector") or s.get("do") or "step"
                parts.append(f'<tr><td class="n">{i}</td><td class="mono">{esc(what)}</td>'
                             f'<td class="mono">queued</td></tr>')
        parts.append("</table></div>")

    parts.append('<div class="panel"><h2>Does it work? · visitors vote</h2>'
                 f'<p class="mono">▲ {up} works · ▼ {dn} broken. Nothing is held back — '
                 "everything submitted is published immediately. Open the demo, try it, "
                 "then vote. 3 down-votes trigger a fresh evidence run.</p>"
                 '<div class="actions">'
                 '<button class="btn" data-vote="1">▲ It works</button>'
                 '<button class="btn ghost" data-vote="-1">▼ Doesn\'t work</button>'
                 f'<a class="btn ghost" href="{esc(base)}/demo/{esc(slug)}/">Open demo ↗</a>'
                 "</div><p class=\"mono\" id=\"vmsg\"></p></div>")

    ld = {"@context": "https://schema.org", "@type": "CreativeWork",
          "name": d["name"], "description": d.get("blurb") or "",
          "url": canonical, "author": {"@type": "Person", "name": d.get("author") or "anonymous"},
          "dateModified": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                        time.gmtime(d.get("last_verified") or time.time())),
          "creativeWorkStatus": d.get("status"),
          "aggregateRating": {"@type": "AggregateRating", "ratingCount": up + dn,
                              "ratingValue": up} if (up + dn) else None,
          "additionalProperty": [
              {"@type": "PropertyValue", "name": "claim steps passed",
               "value": n_ok}, {"@type": "PropertyValue", "name": "claim steps total",
                                "value": len(steps)}]}
    parts.append(f'<script type="application/ld+json">{json.dumps(ld)}</script>')
    parts.append(f"""<footer>proofcase · evidence over claims ·
<a href="{esc(base)}/">all listings</a> ·
<a href="{esc(base)}/llms.txt">llms.txt</a> ·
<a href="https://github.com/microton79/proofcase" rel="noopener">source</a></footer>
</div>
<script>
(function(){{
  // strip "/l/<slug>" off the current path so this works at / and under /proofcase/
  var B = location.pathname.replace(/l\\/[^\\/]+\\/?$/, '');
  var msg = document.getElementById('vmsg');
  function sid(){{ try{{ var s=localStorage.getItem('pc_sid');
      if(!s){{ s=Math.random().toString(36).slice(2,10)+Date.now().toString(36);
               localStorage.setItem('pc_sid',s); }} return s; }}
    catch(e){{ return 'anon'+Math.random().toString(36).slice(2,10); }} }}
  document.querySelectorAll('[data-vote]').forEach(function(b){{
    b.onclick = function(){{
      var v = parseInt(b.getAttribute('data-vote'), 10);
      msg.textContent = 'saving…';
      fetch(B + 'api/vote/{esc(slug)}', {{method:'POST',
        headers:{{'content-type':'application/json'}},
        body: JSON.stringify({{sid: sid(), value: v}})}})
        .then(function(r){{ return r.json().then(function(j){{ return {{s:r.status, j:j}}; }}); }})
        .then(function(o){{
          msg.textContent = o.s === 200 ? ('recorded — ▲' + o.j.up + ' ▼' + o.j.down +
            (o.j.recheck_queued ? ' · fresh evidence run queued' : '')) : ('error: ' + (o.j.error||o.s));
        }})
        .catch(function(e){{ msg.textContent = 'failed: ' + e.message; }});
    }};
  }});
}})();
</script></body></html>""")
    return "".join(p for p in parts if p)


def index_block(base, listings):
    """Static, crawlable listing text injected into the SPA shell; the app removes it."""
    items = "".join(
        f'<li><a href="{esc(base)}/l/{esc(l["slug"])}">{esc(l["name"])}</a> — '
        f'{l.get("steps_ok", 0)}/{l.get("steps_total", 0)} steps, {esc(l.get("status") or "pending")}, '
        f'▲{l.get("votes_up", 0)} ▼{l.get("votes_down", 0)}. {esc((l.get("blurb") or "")[:180])}</li>'
        for l in listings)
    return (f'<div id="static-index" class="wrap" style="padding:24px 20px 40px">'
            f"<h1>proofcase</h1><p>AI-built artefacts, published the moment they are submitted "
            f"and judged by a sandbox-browser replay of their own claim — not by promises. "
            f"Visitors vote down what no longer works.</p><ul>{items}</ul>"
            f'<p><a href="{esc(base)}/llms.txt">llms.txt</a> · '
            f'<a href="{esc(base)}/sitemap.xml">sitemap</a></p></div>')


def index_head(base):
    title = "proofcase — AI-built artefacts, verified by replay"
    desc = ("A public showcase where AI-built artefacts are published the moment they are "
            "submitted and judged by evidence: a sandbox-browser replay of the author's own "
            "claim, step by step, plus visitor votes on what still works.")
    canonical = f"{base}/"
    return (f'<meta name="description" content="{esc(desc)}">\n'
            f'<link rel="canonical" href="{esc(canonical)}">\n'
            f'<meta property="og:site_name" content="proofcase">\n'
            f'<meta property="og:type" content="website">\n'
            f'<meta property="og:title" content="{esc(title)}">\n'
            f'<meta property="og:description" content="{esc(desc)}">\n'
            f'<meta property="og:url" content="{esc(canonical)}">\n'
            f'<meta name="twitter:card" content="summary_large_image">\n'
            f'<meta name="robots" content="index,follow">\n'
            f'<script type="application/ld+json">{json.dumps({"@context": "https://schema.org", "@type": "WebSite", "name": "proofcase", "url": canonical, "description": desc})}</script>')
