"""
browser_tools.py — JARVIS v3 Browser Control (CDP)
Connects to Brave/Chrome via Chrome DevTools Protocol.
No Playwright required. Works with any Chromium browser.

Launch browser with: brave.exe --remote-debugging-port=9222
"""
from __future__ import annotations
import json, logging
from typing import Any
import requests

logger = logging.getLogger(__name__)


def _media_js(action_code: str) -> str:
    find = ("const els=[...document.querySelectorAll('video,audio')]"
            ".filter(e=>e.duration>0||e.readyState>0);"
            "const el=els.reduce((a,b)=>(a.duration||0)>(b.duration||0)?a:b,els[0]);"
            "if(!el)return 'no media found';")
    return f"(function(){{{find}{action_code}return 'ok';}})()"


_YT_KEY = lambda k: (
    f"(function(){{document.dispatchEvent(new KeyboardEvent('keydown',"
    f"{{key:'{k}',bubbles:true}}));return 'ok';}})()"
)


class CDPBrowser:
    def __init__(self, host: str = "localhost", port: int = 9222) -> None:
        self.host = host
        self.port = port
        self._base = f"http://{host}:{port}"
        self._active_tab: dict | None = None

    def is_connected(self) -> bool:
        try:
            return requests.get(f"{self._base}/json/version", timeout=2).status_code == 200
        except Exception:
            return False

    def connect(self) -> bool:
        try:
            for tab in self._get_tabs():
                if tab.get("type") == "page":
                    self._active_tab = tab
                    return True
        except Exception as e:
            logger.debug("CDP connect: %s", e)
        return False

    def _get_tabs(self) -> list[dict]:
        return requests.get(f"{self._base}/json", timeout=3).json()

    def _refresh_tab(self) -> None:
        """Re-fetch active tab metadata (URL/title may have changed)."""
        try:
            tabs = [t for t in self._get_tabs() if t.get("type") == "page"]
            if tabs:
                # Try to find the currently focused one, fallback to first
                for t in tabs:
                    if self._active_tab and t.get("id") == self._active_tab.get("id"):
                        self._active_tab = t
                        return
                self._active_tab = tabs[0]
        except Exception:
            pass

    def _eval(self, js: str) -> str:
        """Execute JS via WebSocket CDP."""
        if not self._active_tab:
            self.connect()
        ws_url = (self._active_tab or {}).get("webSocketDebuggerUrl")
        if not ws_url:
            return "no ws url"
        try:
            import websockets, asyncio
            async def _run():
                async with websockets.connect(ws_url, max_size=10_000_000,
                                               open_timeout=5) as ws:
                    cmd = json.dumps({"id": 1, "method": "Runtime.evaluate",
                                      "params": {"expression": js, "returnByValue": True}})
                    await ws.send(cmd)
                    import asyncio as _a
                    raw = await _a.wait_for(ws.recv(), timeout=10)
                    data = json.loads(raw)
                    return str(data.get("result", {})
                               .get("result", {}).get("value", ""))
            return asyncio.run(_run())
        except ImportError:
            # websockets not installed — fall back to simple REST nav trick
            return "websockets not installed"
        except Exception as e:
            return f"eval error: {e}"

    def _is_youtube(self) -> bool:
        return "youtube.com" in (self._active_tab or {}).get("url", "")

    # ── Tabs ──────────────────────────────────────────────────────────────────
    def list_tabs(self) -> str:
        try:
            tabs = [t for t in self._get_tabs() if t.get("type") == "page"]
            if not tabs:
                return "No open tabs."
            lines = [f"[{i}] {t.get('title','')[:60]}  —  {t.get('url','')[:80]}"
                     for i, t in enumerate(tabs)]
            return "\n".join(lines)
        except Exception as e:
            return f"Error: {e}"

    def switch_tab(self, index: int = 0, title: str = "") -> str:
        try:
            tabs = [t for t in self._get_tabs() if t.get("type") == "page"]
            target = None
            if title:
                for t in tabs:
                    if title.lower() in t.get("title", "").lower():
                        target = t; break
            elif 0 <= index < len(tabs):
                target = tabs[index]
            if not target:
                return "Tab not found."
            self._active_tab = target
            requests.get(f"{self._base}/json/activate/{target['id']}", timeout=2)
            return f"Switched to: {target.get('title','tab')}"
        except Exception as e:
            return f"Error: {e}"

    # ── Media ─────────────────────────────────────────────────────────────────
    def media_play(self) -> str:
        r = self._eval(_media_js("el.play();"))
        return "▶ Playing" if "ok" in r else r

    def media_pause(self) -> str:
        r = self._eval(_media_js("el.pause();"))
        return "⏸ Paused" if "ok" in r else r

    def media_toggle(self) -> str:
        r = self._eval(_media_js("if(el.paused)el.play();else el.pause();"))
        return "⏯ Toggled" if "ok" in r else r

    def media_volume(self, delta: float = 0.1) -> str:
        r = self._eval(_media_js(f"el.volume=Math.min(1,Math.max(0,el.volume+({delta})));"))
        return f"🔊 Volume {'↑' if delta > 0 else '↓'}" if "ok" in r else r

    def media_mute(self) -> str:
        r = self._eval(_media_js("el.muted=!el.muted;"))
        return "🔇 Mute toggled" if "ok" in r else r

    def media_fullscreen(self) -> str:
        if self._is_youtube():
            r = self._eval(_YT_KEY("f"))
        else:
            r = self._eval(_media_js(
                "if(!document.fullscreenElement)el.requestFullscreen();"
                "else document.exitFullscreen();"))
        return "⛶ Fullscreen toggled" if "ok" in r else r

    def media_skip(self, seconds: float = 10.0) -> str:
        if self._is_youtube() and abs(seconds) in (10, 30):
            r = self._eval(_YT_KEY("l" if seconds > 0 else "j"))
        else:
            r = self._eval(_media_js(f"el.currentTime+=({seconds});"))
        return f"⏩ +{abs(seconds)}s" if "ok" in r else r

    def media_restart(self) -> str:
        r = self._eval(_media_js("el.currentTime=0;el.play();"))
        return "⏮ Restarted" if "ok" in r else r

    def media_status(self) -> str:
        js = ("(function(){" +
              "const els=[...document.querySelectorAll('video,audio')].filter(e=>e.duration>0);" +
              "const el=els[0];if(!el)return 'no media';" +
              "return JSON.stringify({paused:el.paused,volume:el.volume,muted:el.muted,"
              "current:el.currentTime,duration:el.duration});})()")
        r = self._eval(js)
        try:
            d = json.loads(r)
            def fmt(s): return f"{int(s//60)}:{int(s%60):02d}"
            state = "⏸" if d.get("paused") else "▶"
            muted = " 🔇" if d.get("muted") else ""
            vol = int(d.get("volume", 1) * 100)
            return (f"{state}{muted}  {fmt(d.get('current',0))} / "
                    f"{fmt(d.get('duration',0))}  Vol: {vol}%")
        except Exception:
            return r or "No media found"

    # ── Navigation ────────────────────────────────────────────────────────────
    def goto(self, url: str) -> str:
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        try:
            r = requests.get(f"{self._base}/json/new?{url}", timeout=5)
            if r.ok:
                self._active_tab = r.json()
                return f"Navigated to {url}"
        except Exception as e:
            return f"Navigation error: {e}"
        return f"Navigated to {url}"

    def search(self, query: str) -> str:
        import urllib.parse
        return self.goto(f"https://www.google.com/search?q={urllib.parse.quote_plus(query)}")

    def extract_page_text(self) -> str:
        r = self._eval("document.body && document.body.innerText.slice(0,6000)")
        return r if r and len(r) > 10 else "Could not extract page text."

    def get_page_info(self) -> str:
        self._refresh_tab()
        t = self._active_tab or {}
        return f"Title: {t.get('title','?')}\nURL: {t.get('url','?')}"

    # ── Dispatch ──────────────────────────────────────────────────────────────
    def execute(self, action: str, args: dict) -> str:
        if not self.is_connected():
            return (f"Browser not connected on port {self.port}.\n"
                    f"Start Brave with:  brave.exe --remote-debugging-port={self.port}")
        if not self._active_tab:
            self.connect()
        dispatch = {
            "list_tabs":         lambda: self.list_tabs(),
            "switch_tab":        lambda: self.switch_tab(**args),
            "media_play":        lambda: self.media_play(),
            "media_pause":       lambda: self.media_pause(),
            "media_toggle":      lambda: self.media_toggle(),
            "media_volume":      lambda: self.media_volume(float(args.get("delta", 0.1))),
            "media_mute":        lambda: self.media_mute(),
            "media_fullscreen":  lambda: self.media_fullscreen(),
            "media_skip":        lambda: self.media_skip(float(args.get("seconds", 10))),
            "media_restart":     lambda: self.media_restart(),
            "media_status":      lambda: self.media_status(),
            "goto":              lambda: self.goto(args.get("url", "")),
            "search":            lambda: self.search(args.get("query", "")),
            "extract_page_text": lambda: self.extract_page_text(),
            "get_page_info":     lambda: self.get_page_info(),
        }
        fn = dispatch.get(action)
        if fn:
            try:
                return fn()
            except Exception as e:
                return f"Browser '{action}' error: {e}"
        return f"Unknown browser action: {action}"


_browser: CDPBrowser | None = None

def get_browser(config=None) -> CDPBrowser:
    global _browser
    if _browser is None:
        port, host = 9222, "localhost"
        if config:
            port = int(config.get("browser.cdp_port", 9222))
            host = config.get("browser.cdp_host", "localhost")
        _browser = CDPBrowser(host=host, port=port)
        _browser.connect()
    return _browser
