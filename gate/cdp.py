"""Minimal Chrome DevTools Protocol client (websocket-client, stdlib otherwise)."""
import contextlib
import json
import os
import socket
import subprocess
import threading
import time
import urllib.request

import websocket

CHROME = (os.environ.get("CHROME") or os.environ.get("CHROMIUM_BIN")
          or "/usr/bin/chromium")


def free_port() -> int:
    s = socket.socket()
    s.bind(("", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class CDP:
    """Threaded CDP connection: one reader thread, futures for command replies."""

    def __init__(self, ws_url: str, timeout: float = 30.0, on_event=None):
        self.ws = websocket.create_connection(
            ws_url, timeout=5, suppress_origin=True, max_size=128 * 1024 * 1024
        )
        self.timeout = timeout
        self.on_event = on_event
        self.events = []
        self._pending = {}
        self._id = 0
        self._send_lock = threading.Lock()
        self._dead = False
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()

    def _reader(self):
        while not self._dead:
            try:
                raw = self.ws.recv()
            except websocket.WebSocketTimeoutException:
                continue
            except Exception:
                break
            if not raw:
                break
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            mid = msg.get("id")
            if mid is not None:
                slot = self._pending.pop(mid, None)
                if slot:
                    slot["msg"] = msg
                    slot["ev"].set()
            else:
                self.events.append(msg)
                if self.on_event:
                    with contextlib.suppress(Exception):
                        self.on_event(self, msg)
        self._dead = True
        for slot in list(self._pending.values()):
            slot["ev"].set()
        self._pending.clear()

    def send(self, method, params=None, session_id=None, timeout=None):
        if self._dead:
            raise RuntimeError("cdp connection closed")
        with self._send_lock:
            self._id += 1
            mid = self._id
            payload = {"id": mid, "method": method, "params": params or {}}
            if session_id:
                payload["sessionId"] = session_id
            slot = {"ev": threading.Event(), "msg": None}
            self._pending[mid] = slot
            self.ws.send(json.dumps(payload))
        if not slot["ev"].wait(timeout if timeout is not None else self.timeout):
            self._pending.pop(mid, None)
            raise TimeoutError(f"cdp timeout: {method}")
        msg = slot["msg"] or {}
        if "error" in msg:
            raise RuntimeError(f"{method}: {msg['error']}")
        return msg.get("result", {})

    def send_nowait(self, method, params=None, session_id=None):
        with contextlib.suppress(Exception):
            with self._send_lock:
                self._id += 1
                payload = {"id": self._id, "method": method, "params": params or {}}
                if session_id:
                    payload["sessionId"] = session_id
                self.ws.send(json.dumps(payload))

    def close(self):
        self._dead = True
        with contextlib.suppress(Exception):
            self.ws.close()


class Chromium:
    """Throwaway headless Chromium: fresh profile per run, never reused."""

    def __init__(self, workdir: str, width: int = 1280, height: int = 800):
        self.port = free_port()
        self.profile = os.path.join(workdir, "profile")
        os.makedirs(self.profile, exist_ok=True)
        self.proc = subprocess.Popen(
            [
                CHROME,
                "--headless=new",
                "--no-sandbox",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                "--hide-scrollbars",
                "--mute-audio",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-extensions",
                "--disable-background-timer-throttling",
                "--disable-renderer-backgrounding",
                "--disable-backgrounding-occluded-windows",
                "--force-device-scale-factor=1",
                f"--window-size={width},{height}",
                f"--remote-debugging-port={self.port}",
                f"--user-data-dir={self.profile}",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.ws_url = None
        deadline = time.time() + 25
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.port}/json/version", timeout=1
                ) as r:
                    self.ws_url = json.load(r)["webSocketDebuggerUrl"]
                    break
            except Exception:
                if self.proc.poll() is not None:
                    break
                time.sleep(0.15)
        if not self.ws_url:
            raise RuntimeError("chromium failed to start")

    def stop(self):
        with contextlib.suppress(Exception):
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
