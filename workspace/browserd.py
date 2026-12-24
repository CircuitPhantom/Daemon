"""The browser of Daemon's workspace: a headless Chromium (Playwright) behind a tiny HTTP API, inside the container.

Daemon (workspace.py, the `browser` tool) sends   POST /<action>   {"url": ..., "ref": 3, "text": ...}
with the header  Authorization: Bearer $DAEMON_WS_TOKEN  and gets JSON back. One browser, one tab in use at a time
(a link that opens a new tab switches to it). The browser starts on the first request and closes after IDLE seconds
without one, so it uses no memory while nobody browses. Its cookies and site storage (logins) are kept in
/work/.browser/state.json.

Actions: open(url) state() text() click(ref | x,y) type(ref, text, submit) select(ref, text) press(keys)
         scroll(text=down|up) back() screenshot() tabs() tab(ref) close()
Every action except text/close/tabs answers with the page state: url, title, the start of the visible text, and the
elements you can use, numbered: "[3] button Sign in". Those numbers are the `ref` of the next action.
"""
import base64
import json
import os
import re
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

from playwright.sync_api import Error as PWError, sync_playwright

TOKEN = os.environ.get("DAEMON_WS_TOKEN", "")
PORT = int(os.environ.get("DAEMON_WS_PORT", "8765"))
PROFILE = os.environ.get("DAEMON_WS_PROFILE", "/work/.browser")
DOWNLOADS = os.environ.get("DAEMON_WS_DOWNLOADS", "/work/downloads")
IDLE = int(os.environ.get("DAEMON_WS_BROWSER_IDLE", "600"))
VIEW = {"width": 1280, "height": 800}
MAX_ELEMENTS, TEXT_START, TEXT_ALL = 120, 2500, 30000

ELEMENTS_JS = r"""(max) => {
  document.querySelectorAll('[data-daemon]').forEach(e => e.removeAttribute('data-daemon'));
  const sel = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=link],[role=tab],' +
              '[role=menuitem],[role=checkbox],[role=radio],[role=option],[role=switch],[contenteditable=""],[contenteditable=true]';
  const out = []; let n = 0;
  for (const e of document.querySelectorAll(sel)) {
    const r = e.getBoundingClientRect();
    if (r.width < 2 || r.height < 2 || r.bottom < -50 || r.top > innerHeight * 2.5) continue;
    const st = getComputedStyle(e);
    if (st.visibility === 'hidden' || st.display === 'none' || st.opacity === '0') continue;
    n++; e.setAttribute('data-daemon', String(n));
    const tag = e.tagName.toLowerCase(), type = e.getAttribute('type') || '';
    let label = (e.getAttribute('aria-label') || (tag === 'select' ? (e.getAttribute('name') || e.id) : e.innerText) || e.value || e.getAttribute('placeholder') ||
                 e.getAttribute('title') || e.getAttribute('alt') || e.getAttribute('name') || '').trim().replace(/\s+/g, ' ');
    if (!label && e.querySelector('img[alt]')) label = e.querySelector('img[alt]').getAttribute('alt');
    let extra = '';
    if (tag === 'a') extra = ' -> ' + (e.getAttribute('href') || '').slice(0, 80);
    if (tag === 'input' && ['checkbox', 'radio'].includes(type)) extra = e.checked ? ' (checked)' : ' (not checked)';
    if ((tag === 'input' || tag === 'textarea') && !['checkbox', 'radio', 'submit', 'button'].includes(type) && e.value)
      extra = ' value="' + String(e.value).slice(0, 40) + '"';
    if (tag === 'select') extra = ' selected="' + (e.options[e.selectedIndex] || {}).text + '"';
    out.push('[' + n + '] ' + tag + (type ? ':' + type : '') + ' ' + label.slice(0, 80) + extra);
    if (n >= max) break;
  }
  return out;
}"""

pw = {"play": None, "browser": None, "ctx": None, "page": None, "last": time.time(), "downloads": []}
STATE = os.path.join(PROFILE, "state.json")            # cookies and site storage, so logins stay


def _browser():
    if pw["ctx"] is None:
        os.makedirs(PROFILE, exist_ok=True)
        os.makedirs(DOWNLOADS, exist_ok=True)
        pw["play"] = sync_playwright().start()
        pw["browser"] = pw["play"].chromium.launch(
            headless=True, executable_path=os.environ.get("DAEMON_WS_CHROME") or None,     # (DAEMON_WS_CHROME: tests only)
            args=["--disable-dev-shm-usage", "--no-first-run", "--disable-gpu"])
        ctx = pw["browser"].new_context(viewport=VIEW, accept_downloads=True, locale="en-US",
                                        storage_state=STATE if os.path.exists(STATE) else None)
        ctx.on("page", _new_page)
        pw["ctx"] = ctx
        pw["page"] = ctx.new_page()
    return pw["page"]


def _watch(page):
    page.on("download", _download)


def _new_page(page):
    _watch(page)
    pw["page"] = page                      # a link that opened a new tab: go on there


def _current():
    """The tab in use; when it was closed (a download or a popup that closed itself), the newest one still open."""
    p = pw["page"]
    if p is not None and not p.is_closed():
        return p
    open_pages = [x for x in (pw["ctx"].pages if pw["ctx"] else []) if not x.is_closed()]
    pw["page"] = open_pages[-1] if open_pages else (pw["ctx"].new_page() if pw["ctx"] else None)
    return pw["page"]


def _download(d):
    name = re.sub(r"[^\w.\- ]", "_", d.suggested_filename or "download")[:120]
    path = os.path.join(DOWNLOADS, name)
    try:
        d.save_as(path)
        pw["downloads"].append(f"downloads/{name}")
    except PWError as e:
        pw["downloads"].append(f"(download failed: {e})")


def _save():
    try:
        if pw["ctx"] is not None:
            pw["ctx"].storage_state(path=STATE)
            os.chmod(STATE, 0o600)
    except Exception:
        pass


def _close():
    _save()
    ctx, browser, play = pw["ctx"], pw["browser"], pw["play"]
    pw.update(play=None, browser=None, ctx=None, page=None)
    for step in (lambda: ctx and ctx.close(), lambda: browser and browser.close(), lambda: play and play.stop()):
        try:
            step()
        except Exception:
            pass


def _pause(ms):
    """Wait while letting the browser's events in (new tabs, downloads, closed popups): time.sleep would hold them."""
    try:
        _current().wait_for_timeout(ms)
    except PWError:
        time.sleep(ms / 1000)


def _settle(page, ms=4000):
    try:
        page.wait_for_load_state("domcontentloaded", timeout=ms)
        page.wait_for_load_state("networkidle", timeout=ms)
    except PWError:
        pass


def _state(page, shot=False):
    if page is None or page.is_closed():
        page = _current()
    _settle(page, 2500)
    try:
        text = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
    except PWError:
        text = ""
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    try:
        elements = page.evaluate(ELEMENTS_JS, MAX_ELEMENTS)
    except PWError:
        elements = []
    out = {"url": page.url, "title": page.title(), "text": text[:TEXT_START], "more_text": max(0, len(text) - TEXT_START),
           "elements": elements, "tabs": len(pw["ctx"].pages) if pw["ctx"] else 1}
    if pw["downloads"]:
        out["downloads"], pw["downloads"] = list(pw["downloads"]), []
    if shot:
        out["screenshot"] = base64.b64encode(page.screenshot(type="jpeg", quality=70)).decode()
    return out


def _target(page, a):
    ref = a.get("ref")
    if ref in (None, "", 0, "0"):
        raise ValueError("give ref, the number of an element from the last page state")
    loc = page.locator(f'[data-daemon="{int(ref)}"]')
    if loc.count() == 0:
        raise ValueError(f"no element [{ref}] on the page any more: look at the page again (action=state)")
    return loc.first


def act(action, a):
    if action == "close":
        _close()
        return {"ok": True}
    _browser()
    page = _current()
    if action == "open":
        url = str(a.get("url") or "").strip()
        if not url:
            raise ValueError("give a url")
        if not re.match(r"^[a-z][a-z0-9+.-]*:", url, re.I):
            url = "https://" + url
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        return _state(page)
    if action == "state":
        return _state(page)
    if action == "screenshot":
        return _state(page, shot=True)
    if action == "text":
        _settle(page, 2500)
        text = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
        return {"url": page.url, "title": page.title(), "text": text[:TEXT_ALL], "more_text": max(0, len(text) - TEXT_ALL)}
    if action == "click":
        if a.get("ref") in (None, "", 0, "0") and (a.get("x") or a.get("y")):
            page.mouse.click(float(a.get("x") or 0), float(a.get("y") or 0))
            _pause(500)
            return _state(_current())
        else:
            _target(page, a).click(timeout=8000)
        _pause(500)
        return _state(_current())
    if action == "type":
        el = _target(page, a)
        text = str(a.get("text") or "")
        try:
            el.fill(text, timeout=8000)
        except PWError:
            el.click(timeout=8000)
            page.keyboard.type(text, delay=20)
        if a.get("submit"):
            el.press("Enter")
            _pause(600)
        return _state(_current())
    if action == "select":
        _target(page, a).select_option(label=str(a.get("text") or ""), timeout=8000)
        return _state(page)
    if action == "press":
        page.keyboard.press(str(a.get("text") or a.get("keys") or "Enter"))
        _pause(400)
        return _state(_current())
    if action == "scroll":
        down = str(a.get("text") or "down").lower() != "up"
        page.mouse.wheel(0, 700 if down else -700)
        _pause(300)
        return _state(page)
    if action == "back":
        page.go_back(wait_until="domcontentloaded", timeout=15000)
        return _state(page)
    if action == "tabs":
        return {"tabs": [f"[{i + 1}] {p.title()[:60]} - {p.url[:100]}" + (" (in use)" if p == page else "")
                         for i, p in enumerate(pw["ctx"].pages)]}
    if action == "tab":
        pages = pw["ctx"].pages
        i = int(a.get("ref") or 0) - 1
        if not 0 <= i < len(pages):
            raise ValueError(f"there are {len(pages)} tabs")
        pw["page"] = pages[i]
        pages[i].bring_to_front()
        return _state(pages[i])
    raise ValueError(f"unknown action {action!r}")


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"ok": True, "browser": pw["ctx"] is not None})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not TOKEN or self.headers.get("Authorization", "") != "Bearer " + TOKEN:
            return self._send(401, {"error": "bad token"})
        try:
            n = min(int(self.headers.get("Content-Length") or 0), 1_000_000)
            a = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, {"error": "bad JSON"})
        pw["last"] = time.time()
        try:
            out = act(self.path.strip("/"), a if isinstance(a, dict) else {})
        except (ValueError, PWError) as e:
            msg = str(e).split("\n")[0][:400]
            return self._send(200, {"error": msg, **({"url": pw["page"].url} if pw["page"] else {})})
        except Exception as e:                       # a crashed browser: start a fresh one next time
            _close()
            return self._send(200, {"error": f"the browser failed ({type(e).__name__}: {str(e)[:300]}); it restarts on the next action"})
        pw["last"] = time.time()
        _save()
        self._send(200, out)

    def log_message(self, fmt, *args):
        pass


class Server(HTTPServer):
    timeout = 30

    def handle_timeout(self):
        if pw["ctx"] is not None and time.time() - pw["last"] > IDLE:
            _close()                                  # nobody browsed for a while: give the memory back


if __name__ == "__main__":
    if not TOKEN:
        print("DAEMON_WS_TOKEN is not set: every request is refused")
    srv = Server(("0.0.0.0", PORT), Handler)
    print(f"browserd on :{PORT}")
    while True:                                       # one request at a time (Playwright's sync API is single-threaded)
        srv.handle_request()
