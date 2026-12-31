# proofcase

**A showcase for AI-built artefacts where evidence, not claims, decides visibility.**

Live: **https://proofcase.mryoung79.de/**

You submit an AI-made thing — a game, a tool, a single-file HTML app — together with the
claim you are making about it. It goes public **immediately**. Then the claim is replayed in
a sandbox browser, and the result of every step is published next to it: a video recording,
a PASS/FAIL transcript, timings. Visitors open the thing and vote on whether it still works.
Three "broken" votes trigger a fresh evidence run.

No gate, no waiting list, no curation. Reachable is live. Broken ones don't get hidden —
they get recorded.

---

## Why

Every "I built X with an LLM" post ships with a claim and no proof, and the demo silently rots.
A screenshot is a claim. A recording of the claim being executed is evidence, and so is the
transcript that shows *which step* stopped working six months later.

So the design rules are deliberately blunt:

- **The visitor is the judge, not a gatekeeper.** Nothing is held back for review.
- **Evidence is produced by execution**, in a browser that has no credentials, no network
  access to the author's origin, and no ability to fake a pass.
- **Rot is visible.** A listing that stops working degrades to `broken` with the failing step,
  instead of disappearing or staying green forever.

## How it works

```
submit (HTML upload, hosted URL, or copy_from) ──► published instantly, status=pending
        │
        ▼
claim = ordered steps:  {do: click|press|wait|expect, selector?, key?, ms?, expect:{js}}
        │
        ▼
headless Chromium, raw CDP, one fresh profile
        │  per step: screenshot-free assertion via JS, PASS/FAIL + ms
        ▼
mp4 recording + poster + JSON transcript ──► status=verified (or broken, with the failing step)
        │
        ▼
visitors open /demo/<slug>/, try it, vote ▲/▼ ──► 3× ▼ on a negative score = re-run the claim
```

What the evidence proves: **that the steps you claimed can be performed and asserted in a real
browser, and the app was alive at that moment.** What it does not prove: usefulness, taste,
security, or that it will still work tomorrow. The `history` line (`n passed · m failed`) is
the honest answer to "did this work in March?".

## Surfaces

| Path | What it gives you |
|---|---|
| `/` | gallery, sorted by vote score |
| `/l/<slug>` | server-rendered page per listing: claim steps, per-step PASS/FAIL, duration, votes, og/JSON-LD |
| `/llms.txt` | markdown index written for LLM agents and search crawlers |
| `/sitemap.xml`, `/robots.txt` | crawlable; AI crawlers explicitly allowed |
| `/submit` | submission form (live, no account) |
| `/demo/<slug>/` | the hosted artefact itself |
| `POST /api/submit` | `{name, blurb, claim:{steps}, html|url|copy_from}` → `{slug, status:"live"}` |
| `POST /api/vote/<slug>` | `{sid, value: 1|-1|0}` — one vote per browser, `0` clears |
| `POST /api/recheck/<slug>` | queue a fresh evidence run |
| `GET /api/listings`, `/api/listing/<slug>`, `/api/stats` | JSON |

Every listing page carries schema.org JSON-LD with the same facts as the HTML, so an agent can
read it without rendering anything.

## Run it yourself

Requirements: Python 3.11+, `websocket-client`, a Chromium binary (`CHROME` / `CHROMIUM_BIN`,
default `/usr/bin/chromium`), `ffmpeg` for the mp4.

```bash
pip install websocket-client
python -m gate.server            # http://127.0.0.1:8330
```

Config via environment: `PC_PORT` (8330), `PC_PUBLIC_BASE` (canonical origin used in
robots/llms/sitemap/canonical tags), `PC_MAX_LISTINGS` (300), `PC_MAX_DISK_MB` (2048),
`PC_VOTES_BROKEN` (3), `PC_VOTES_PER_NET` (3), `PC_REVIEW` (0), `PC_ADMIN_TOKEN` (unset).
SQLite database at `data/proofcase.db`; artefacts in `artifacts/`,
recordings in `evidence/`. `bin/gate.sh` is a health-checked supervisor
(`start|stop|restart|ensure|watchdog|status`) and `bin/backup.sh` writes one daily DB snapshot.

## Votes and the review switch

There is no gate: submitting publishes immediately and visitors decide. Two knobs keep
that from being a free-for-all, and both are off unless you turn them on.

**Vote integrity.** The first page load sets a `pc_sid` cookie carrying a server-issued id; that id — not `localStorage` — is the vote identity, so wiping storage
does not mint a new voter. Votes are additionally capped per *network*: one network may
add at most `PC_VOTES_PER_NET` distinct voters to one listing (the network is a truncated
SHA-256 of the client IP, never the IP itself). Voting again with the same id replaces
your vote, and setting it back to 0 does not consume headroom. Over the cap returns 429.

**Review mode** (`PC_REVIEW=1`, needs `PC_ADMIN_TOKEN`) holds every submission with
`status=review` and `active=0`: it is invisible to the gallery, `/l/<slug>`, `/llms.txt`,
`/sitemap.xml`, `/demo/` and the JSON API, and no evidence run is spent on it. `/admin`
is a shell that fetches `/api/pending` with the token in an `Authorization: Bearer`
header, so the queue leaks nothing to a visitor. Approving publishes the listing and
queues its evidence run; rejecting deletes the row and its artefacts. With `PC_REVIEW`
unset the site behaves exactly as before — submit, live, vote.

## Code map

```
gate/server.py   HTTP: submit, vote, demo hosting, evidence worker queue, SSR routes
gate/runner.py   the claim executor: CDP navigation, step assertions, mp4/poster capture
gate/cdp.py      minimal Chrome DevTools Protocol client (no playwright, no selenium)
gate/store.py    SQLite: listings, runs, votes, usage, view counts
gate/seo.py      robots.txt, llms.txt, sitemap.xml, server-rendered listing pages
ui/index.html    gallery + submit form (single file, no build step)
bin/             supervisor + backup
```

## Honest limitations

- **Votes are one-per-browser**, keyed on a client-generated `sid` — a determined person can
  stuff a counter. Fine for a demo, not an election.
- **No moderation.** Anything submitted is public on the operator's domain until removed;
  self-hosters should add a review queue or an allow-list of authors.
- **The claim is the author's**, so a trivially weak claim ("the page loads") produces a
  green result that means little. The transcript is published precisely so you can see that.
- **One Chromium at a time**, no sandboxing between runs beyond a fresh profile.

## License

MIT — see `LICENSE`.
