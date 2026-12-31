"""Claim runner: executes a showcase claim in a sandbox browser and records evidence.

A claim is the author's machine-readable promise about what their artifact does.
We don't trust the promise - we run it.
"""
import base64
import contextlib
import json
import os
import shutil
import subprocess
import threading
import time

from .cdp import CDP, Chromium

W, H = 1280, 800

BOX_JS = """(()=>{const e=document.querySelector(%s);if(!e)return null;
e.scrollIntoView({block:'center',inline:'center'});
const r=e.getBoundingClientRect();
if(!r.width&&!r.height)return null;
return {x:r.left+r.width/2,y:r.top+r.height/2,w:r.width,h:r.height};})()"""

PRETTY_JS = """(()=>{const e=document.querySelector(%s);if(!e)return null;
const r=e.getBoundingClientRect();return {x:r.left+r.width/2,y:r.top+r.height/2};})()"""

KEYCODES = {
    "Enter": (13, "Enter"),
    "Tab": (9, "Tab"),
    "Escape": (27, "Escape"),
    "Backspace": (8, "Backspace"),
    "ArrowUp": (38, "ArrowUp"),
    "ArrowDown": (40, "ArrowDown"),
    "ArrowLeft": (37, "ArrowLeft"),
    "ArrowRight": (39, "ArrowRight"),
    "Space": (32, "Space"),
}


class Recorder:
    """Collects CDP events and writes screencast frames to disk."""

    def __init__(self, out_dir):
        self.dir = out_dir
        os.makedirs(out_dir, exist_ok=True)
        self.lock = threading.Lock()
        self.frames = 0
        self.console = []
        self.errors = []
        self.failed_requests = []
        self.load_fired = False
        self.session_id = None
        self.first_frame_at = None

    def on_event(self, cdp, msg):
        m = msg.get("method")
        p = msg.get("params", {})
        if m == "Page.screencastFrame":
            data = base64.b64decode(p.get("data", ""))
            with self.lock:
                idx = self.frames
                self.frames += 1
                if self.first_frame_at is None:
                    self.first_frame_at = time.time()
            with open(os.path.join(self.dir, "f%05d.jpg" % idx), "wb") as f:
                f.write(data)
            cdp.send_nowait(
                "Page.screencastFrameAck", {"sessionId": p.get("sessionId")}, msg.get("sessionId")
            )
        elif m == "Page.loadEventFired":
            self.load_fired = True
        elif m == "Runtime.exceptionThrown":
            d = p.get("exceptionDetails", {})
            desc = (d.get("exception") or {}).get("description") or d.get("text") or "exception"
            with self.lock:
                self.errors.append({"kind": "uncaught", "text": desc[:900], "url": d.get("url", "")})
        elif m == "Runtime.consoleAPICalled":
            if p.get("type") in ("error", "assert"):
                args = p.get("args", [])
                text = " ".join(
                    str(a.get("value", a.get("description", a.get("type", "")))) for a in args
                )
                with self.lock:
                    self.console.append({"kind": p.get("type"), "text": text[:900]})
        elif m == "Log.entryAdded":
            e = p.get("entry", {})
            if e.get("level") == "error" and "favicon" not in (e.get("url") or ""):
                with self.lock:
                    self.console.append({"kind": "log", "text": (e.get("text") or "")[:900]})
        elif m == "Network.loadingFailed":
            err = p.get("errorText", "")
            if "ERR_ABORTED" not in err:
                with self.lock:
                    self.failed_requests.append({"kind": "net", "text": err[:200]})


class Session:
    def __init__(self, sid, cdp, rec):
        self.sid = sid
        self.cdp = cdp
        self.rec = rec

    def js(self, expr, timeout=20):
        r = self.cdp.send(
            "Runtime.evaluate",
            {"expression": expr, "returnByValue": True, "awaitPromise": True},
            self.sid,
            timeout=timeout,
        )
        if r.get("exceptionDetails"):
            raise RuntimeError(
                (r["exceptionDetails"].get("exception") or {}).get("description", "js error")
            )
        return r.get("result", {}).get("value")

    def shot(self, path):
        r = self.cdp.send(
            "Page.captureScreenshot", {"format": "jpeg", "quality": 80}, self.sid
        )
        with open(path, "wb") as f:
            f.write(base64.b64decode(r["data"]))

    def wait_ready(self, selector=None, timeout=8.0):
        end = time.time() + timeout
        while time.time() < end:
            try:
                if selector:
                    if self.js(f"!!document.querySelector({json.dumps(selector)})", 5):
                        return True
                else:
                    state = self.js("document.readyState", 5)
                    if state in ("interactive", "complete"):
                        return True
            except Exception:
                pass
            time.sleep(0.1)
        return False

    def center(self, selector):
        v = self.js(BOX_JS % json.dumps(selector), 10)
        return v

    def click(self, selector):
        c = self.center(selector)
        if not c:
            raise RuntimeError(f"not clickable / not found: {selector}")
        for t in ("mouseMoved", "mousePressed", "mouseReleased"):
            self.cdp.send(
                "Input.dispatchMouseEvent",
                {
                    "type": t,
                    "x": c["x"],
                    "y": c["y"],
                    "button": "left" if t != "mouseMoved" else "none",
                    "clickCount": 1 if t != "mouseMoved" else 0,
                    "buttons": 1 if t == "mousePressed" else 0,
                    "pointerType": "mouse",
                },
                self.sid,
            )
            time.sleep(0.02)
        return f"clicked {selector} at ({int(c['x'])},{int(c['y'])})"

    def type_text(self, selector, text):
        if selector:
            self.click(selector)
            time.sleep(0.05)
        self.cdp.send("Input.insertText", {"text": text}, self.sid)
        return f"typed {text!r}" + (f" into {selector}" if selector else "")

    def press(self, key):
        code, name = KEYCODES.get(key, (None, key))
        for t in ("keyDown", "keyUp"):
            self.cdp.send(
                "Input.dispatchKeyEvent",
                {
                    "type": t,
                    "key": name,
                    "code": name,
                    "windowsVirtualKeyCode": code or 0,
                    "nativeVirtualKeyCode": code or 0,
                    "text": key if len(key) == 1 else ("\r" if key == "Enter" else ""),
                },
                self.sid,
            )
            time.sleep(0.02)
        return f"pressed {key}"

    def evaluate(self, expect):
        """Evaluate one expectation dict -> (ok, human readable detail)."""
        e = expect
        if "visible" in e:
            sel = json.dumps(e["visible"])
            v = self.js(
                f"""(()=>{{const el=document.querySelector({sel});if(!el)return {{ok:false,why:'missing'}};
const r=el.getBoundingClientRect();const st=getComputedStyle(el);
const ok=r.width>0&&r.height>0&&st.visibility!=='hidden'&&st.display!=='none'&&Number(st.opacity)>0.05;
return {{ok,why:ok?'visible':('rect '+Math.round(r.width)+'x'+Math.round(r.height)+' display '+st.display+' opacity '+st.opacity)}};}})()"""
            )
            return v["ok"], f"visible({e['visible']}): {v['why']}"
        if "not_visible" in e:
            sel = json.dumps(e["not_visible"])
            v = self.js(
                f"""(()=>{{const el=document.querySelector({sel});if(!el)return {{ok:true,why:'absent'}};
const r=el.getBoundingClientRect();const st=getComputedStyle(el);
const shown=r.width>0&&r.height>0&&st.visibility!=='hidden'&&st.display!=='none';
return {{ok:!shown,why:shown?'still shown':'hidden'}};}})()"""
            )
            return v["ok"], f"not_visible({e['not_visible']}): {v['why']}"
        if "text_contains" in e:
            sel = e.get("selector") or "body"
            needle = json.dumps(e["text_contains"])
            v = self.js(
                f"""(()=>{{const el=document.querySelector({json.dumps(sel)});if(!el)return {{ok:false,why:'missing',t:''}};
const t=(el.innerText||el.textContent||'');const ok=t.toLowerCase().includes({needle}.toLowerCase());
return {{ok,why:ok?'found':'not found',t:t.slice(0,300)}};}})()"""
            )
            return v["ok"], f"text_contains({needle}) in {sel}: {v['why']}"
        if "value" in e:
            sel = json.dumps(e.get("selector", "input"))
            v = self.js(
                f"""(()=>{{const el=document.querySelector({sel});if(!el)return {{ok:false,why:'missing',v:null}};
return {{ok:String(el.value)==={json.dumps(e['value'])},why:'value',v:el.value}};}})()"""
            )
            return v["ok"], f"value({sel}) = {v.get('v')!r} (want {e['value']!r})"
        if "url_contains" in e:
            want = json.dumps(e["url_contains"])
            v = self.js(f"(()=>({{ok:location.href.includes({want}),why:location.href}}))()")
            return v["ok"], f"url_contains({e['url_contains']}): {v['why']}"
        if "count" in e:
            sel = json.dumps(e.get("selector", "*"))
            n = int(e["count"])
            op = e.get("op", "==")
            cmp = {"==": "===", ">=": ">=", "<=": "<=", ">": ">", "<": "<"}.get(op, "===")
            v = self.js(
                f"(()=>{{const n=document.querySelectorAll({sel}).length;return {{ok:n{cmp}{n},why:String(n)}};}})()"
            )
            return v["ok"], f"count({sel}) {op} {n}: got {v['why']}"
        if "js" in e:
            v = self.js(f"(()=>{{const r=({e['js']});return {{ok:!!r,why:String(r)}};}})()")
            return v["ok"], f"js({e['js'][:60]}): {v['why']}"
        return True, "no assertion"


def run_claim(entry_url, claim, out_dir, timeout_s=120):
    """Launch a sandbox browser, run the claim, return verdict + evidence paths."""
    os.makedirs(out_dir, exist_ok=True)
    started = time.time()
    rec = Recorder(os.path.join(out_dir, "frames"))
    result = {
        "ok": False,
        "entry_url": entry_url,
        "started_at": started,
        "steps": [],
        "console": [],
        "errors": [],
        "failed_requests": [],
        "nav": {},
        "video": None,
        "poster": None,
        "shots": [],
        "duration_ms": 0,
        "reason": "",
    }
    browser = None
    cdp = None
    stop_cap = None
    cap_thread = None
    try:
        browser = Chromium(out_dir)
        cdp = CDP(browser.ws_url, timeout=30, on_event=rec.on_event)
        target = cdp.send("Target.createTarget", {"url": "about:blank"})
        sid = cdp.send(
            "Target.attachToTarget", {"targetId": target["targetId"], "flatten": True}
        )["sessionId"]
        for dom in ("Page.enable", "Runtime.enable", "Log.enable", "Network.enable"):
            cdp.send(dom, {}, sid)
        cdp.send(
            "Emulation.setDeviceMetricsOverride",
            {"width": W, "height": H, "deviceScaleFactor": 1, "mobile": False},
            sid,
        )
        s = Session(sid, cdp, rec)

        nav_start = time.time()
        nav = cdp.send("Page.navigate", {"url": entry_url}, sid)
        if nav.get("errorText"):
            result["reason"] = f"navigation failed: {nav['errorText']}"
            raise RuntimeError(result["reason"])

        # load event, bounded
        end = time.time() + 15
        while time.time() < end and not rec.load_fired:
            time.sleep(0.05)
        load_ms = int((time.time() - nav_start) * 1000)

        # start recording only once the page has something to show
        s.wait_ready(timeout=10)
        cdp.send(
            "Page.startScreencast",
            {"format": "jpeg", "quality": 70, "maxWidth": W, "maxHeight": H, "everyNthFrame": 1},
            sid,
        )
        time.sleep(0.35)

        # parallel uniform-rate capture: guarantees a timeline even if the page repaints rarely
        cap_dir = os.path.join(out_dir, "cap")
        os.makedirs(cap_dir, exist_ok=True)
        stop_cap = threading.Event()
        cap_n = [0]

        def capture_loop():
            while not stop_cap.is_set():
                try:
                    r = cdp.send(
                        "Page.captureScreenshot", {"format": "jpeg", "quality": 70}, sid, timeout=10
                    )
                    b = base64.b64decode(r["data"])
                    final_p = os.path.join(cap_dir, "c%05d.jpg" % cap_n[0])
                    with open(final_p + ".part", "wb") as fh:
                        fh.write(b)
                    os.replace(final_p + ".part", final_p)
                    cap_n[0] += 1
                except Exception:
                    pass
                stop_cap.wait(0.3)

        cap_thread = threading.Thread(target=capture_loop, daemon=True)
        cap_thread.start()

        info = s.js(
            """({url:location.href,title:document.title,
            h:document.body?document.body.scrollHeight:0,
            text:(document.body?document.body.innerText:'').slice(0,120)})"""
        )
        result["nav"] = {"load_ms": load_ms, **info}

        # blank-page check: no meaningful paint = nothing ran
        if not (info.get("text") or "").strip() and info.get("h", 0) < 20:
            result["reason"] = "page rendered empty (no text, no layout height)"

        steps = claim.get("steps") or []
        t_shot = os.path.join(out_dir, "step00.jpg")
        s.shot(t_shot)
        result["shots"].append(os.path.basename(t_shot))

        all_ok = True
        for i, step in enumerate(steps, start=1):
            t0 = time.time()
            do = (step.get("do") or "expect").lower()
            detail = ""
            ok = True
            try:
                if do == "goto":
                    s.cdp.send("Page.navigate", {"url": step["url"]}, sid)
                    s.wait_ready(step.get("selector"), step.get("timeout_ms", 8000) / 1000)
                    detail = f"navigated to {step['url']}"
                elif do == "click":
                    detail = s.click(step["selector"])
                elif do == "fill":
                    detail = s.type_text(step.get("selector"), step.get("value", ""))
                elif do == "press":
                    detail = s.press(step.get("key", "Enter"))
                elif do == "wait":
                    if step.get("selector"):
                        ok = s.wait_ready(step["selector"], step.get("timeout_ms", 8000) / 1000)
                        detail = f"waited for {step['selector']}"
                    else:
                        time.sleep(min(step.get("ms", 500), 10000) / 1000)
                        detail = f"waited {step.get('ms', 500)}ms"
                elif do == "scroll":
                    s.js(f"window.scrollBy(0,{int(step.get('by', 400))})")
                    detail = f"scrolled {step.get('by', 400)}px"
                elif do == "expect":
                    pass
                else:
                    ok, detail = False, f"unknown action {do!r}"

                time.sleep(min(step.get("settle_ms", 350), 3000) / 1000)

                expect = step.get("expect")
                if expect and ok:
                    to = (step.get("expect_timeout_ms", 4000)) / 1000
                    end = time.time() + to
                    while True:
                        eok, edet = s.evaluate(expect)
                        detail += " | " + edet
                        if eok:
                            break
                        if time.time() > end:
                            ok = False
                            break
                        time.sleep(0.12)
            except Exception as exc:
                ok = False
                detail = f"{type(exc).__name__}: {exc}"

            all_ok = all_ok and ok
            shot_name = "step%02d.jpg" % i
            try:
                s.shot(os.path.join(out_dir, shot_name))
                result["shots"].append(shot_name)
            except Exception:
                pass
            result["steps"].append(
                {
                    "n": i,
                    "do": do,
                    "selector": step.get("selector", ""),
                    "ok": ok,
                    "detail": detail[:500],
                    "ms": int((time.time() - t0) * 1000),
                }
            )
            if not ok and not claim.get("continue_on_fail"):
                break

        final_shot = os.path.join(out_dir, "final.jpg")
        s.shot(final_shot)
        result["shots"].append("final.jpg")
        time.sleep(0.4)
        stop_cap.set()
        cdp.send_nowait("Page.stopScreencast", {}, sid)

        result["ok"] = (
            all_ok
            and not rec.errors
            and not result["reason"]
            and result["nav"].get("load_ms", 99999) < 15000
        )
        if not result["ok"] and not result["reason"]:
            if rec.errors:
                first = (rec.errors[0] or {}).get("text") or "console error"
                result["reason"] = "console error: " + first.splitlines()[0][:220]
            elif not all_ok:
                bad = next((s for s in result["steps"] if not s.get("ok")), {})
                result["reason"] = f"step {bad.get('n')} failed: {bad.get('detail') or bad.get('do')}"
            else:
                result["reason"] = "page took too long to load" 
        result["console"] = rec.console[:40]
        result["errors"] = rec.errors[:20]
        result["failed_requests"] = rec.failed_requests[:20]
        result["poster"] = "poster.jpg"
    except Exception as exc:
        result["ok"] = False
        result["reason"] = result["reason"] or f"{type(exc).__name__}: {exc}"
    finally:
        if stop_cap:
            stop_cap.set()
        if cap_thread:
            with contextlib.suppress(Exception):
                cap_thread.join(timeout=5)
        if cdp:
            cdp.close()
        if browser:
            browser.stop()

    # choose the richest frame source: screencast (smooth, animates) or uniform capture
    frames_dir = os.path.join(out_dir, "frames")
    cap_dir = os.path.join(out_dir, "cap")
    sc_frames = sorted(os.listdir(frames_dir)) if os.path.isdir(frames_dir) else []
    ca_frames = sorted(os.listdir(cap_dir)) if os.path.isdir(cap_dir) else []
    result["frame_count"] = len(sc_frames)
    result["cap_count"] = len(ca_frames)

    if len(sc_frames) >= 25:
        src_dir, prefix = frames_dir, "f"
    elif len(ca_frames) >= 5:
        src_dir, prefix = cap_dir, "c"
    elif sc_frames:
        src_dir, prefix = frames_dir, "f"
    else:
        src_dir, prefix = None, None

    # play back at the rate the frames were actually captured, so the video
    # runs in real time instead of being stretched by a guessed constant
    n_src = len(sc_frames) if prefix == "f" else len(ca_frames)
    dur_s = max(0.4, time.time() - started)
    fps = min(50, max(2, int(round(n_src / dur_s)))) if src_dir else 0
    result["video_fps"] = fps

    def _usable(path):
        with contextlib.suppress(Exception):
            return os.path.getsize(path) > 2000
        return False

    poster_src = None
    # newest frame first: the last capture can be mid-teardown, so walk back
    for name in reversed(ca_frames[-6:]):
        cand = os.path.join(cap_dir, name)
        if _usable(cand):
            poster_src = cand
            break
    if not poster_src:
        for name in reversed(sc_frames[-6:]):
            cand = os.path.join(frames_dir, name)
            if _usable(cand):
                poster_src = cand
                break
    if not poster_src and _usable(os.path.join(out_dir, "final.jpg")):
        poster_src = os.path.join(out_dir, "final.jpg")
    poster_out = os.path.join(out_dir, "poster.jpg")
    if poster_src:
        with contextlib.suppress(Exception):
            shutil.copyfile(poster_src, poster_out)
    if not _usable(poster_out):
        result["poster"] = None

    if src_dir:
        mp4 = os.path.join(out_dir, "run.mp4")
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-framerate", str(fps), "-i", os.path.join(src_dir, prefix + "%05d.jpg"),
            "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "25",
            "-movflags", "+faststart", mp4,
        ]
        with contextlib.suppress(Exception):
            subprocess.run(cmd, timeout=300, check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if os.path.exists(mp4) and os.path.getsize(mp4) > 1000:
                result["video"] = "run.mp4"
        if result["video"]:
            for d in (frames_dir, cap_dir):
                with contextlib.suppress(Exception):
                    shutil.rmtree(d)

    if not os.environ.get("PC_KEEP_PROFILE"):
        with contextlib.suppress(Exception):
            shutil.rmtree(os.path.join(out_dir, "profile"))

    result["duration_ms"] = int((time.time() - started) * 1000)
    result["finished_at"] = time.time()
    with open(os.path.join(out_dir, "result.json"), "w") as f:
        json.dump(result, f, indent=1)
    return result
