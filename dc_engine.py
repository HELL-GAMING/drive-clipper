"""
Drive Clipper - engine (no window code here).

Talks to Google Drive: link resolving, the browser sign-in/cookie export, and the local relay
that feeds ffmpeg with parallel, resumable range requests.
"""
import base64
import io
import json
import math
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import wave
import struct
import html as htmllib
import http.client
import http.cookiejar
import http.server
import urllib.error
import urllib.parse
import urllib.request
from collections import deque

FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:                                   # packaged .exe: assets are bundled, data lives in AppData
    APP_DIR = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    EXE_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
    EXE_DIR = APP_DIR


def _pick_data_dir():
    """Where settings, cookies, cache and logs live. Packaged app: %APPDATA%\\Drive Clipper
    (always writable). Running the .py or a folder holding portable.txt: next to the app.
    DC_DATA_DIR overrides both."""
    env = os.environ.get("DC_DATA_DIR")
    if env:
        return env
    if not FROZEN or os.path.isfile(os.path.join(EXE_DIR, "portable.txt")):
        return EXE_DIR
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "Drive Clipper")


DATA_DIR = _pick_data_dir()
try:
    os.makedirs(DATA_DIR, exist_ok=True)
except OSError:
    DATA_DIR = EXE_DIR


def _migrate_old_data():
    """First run in the new place: bring over settings and the sign-in from next to the app."""
    if os.path.normcase(DATA_DIR) == os.path.normcase(EXE_DIR):
        return
    try:
        s_old, s_new = os.path.join(EXE_DIR, "settings.json"), os.path.join(DATA_DIR, "settings.json")
        if os.path.isfile(s_old) and not os.path.exists(s_new):
            shutil.copy2(s_old, s_new)
        c_old, c_new = os.path.join(EXE_DIR, "cookies"), os.path.join(DATA_DIR, "cookies")
        if os.path.isdir(c_old) and not os.path.exists(c_new):
            shutil.copytree(c_old, c_new)
    except OSError:
        pass


_migrate_old_data()
SETTINGS_PATH = os.path.join(DATA_DIR, "settings.json")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

# ------------------------------------------------------------ backend ------
def parse_file_id(text):
    """Pull the Drive file ID out of any common Drive link (or a bare ID)."""
    text = (text or "").strip()
    if not text:
        raise ValueError("Paste a Google Drive link first.")
    if "/folders/" in text:
        raise ValueError("That's a folder link. Open the video and paste its own link.")
    for pat in (r"/file/d/([A-Za-z0-9_-]{10,})",
                r"[?&]id=([A-Za-z0-9_-]{10,})",
                r"/d/([A-Za-z0-9_-]{10,})"):
        m = re.search(pat, text)
        if m:
            return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{20,}", text):
        return text
    raise ValueError("Couldn't find a Drive file ID in that link.")


def parse_time(text):
    """'90', '1:30', '01:02:03', '1:02:03.5' -> seconds (float)."""
    text = (text or "").strip()
    if not text:
        raise ValueError("empty time")
    parts = text.split(":")
    if len(parts) > 3:
        raise ValueError("bad time: " + text)
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        raise ValueError("bad time: " + text)
    if any(n < 0 for n in nums):
        raise ValueError("bad time: " + text)
    secs = 0.0
    for n in nums:
        secs = secs * 60 + n
    return secs


def fmt_time(sec, sep=":"):
    sec = max(0, int(round(sec)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}{sep}{m:02d}{sep}{s:02d}"


def fmt_dur(sec):
    sec = max(0, int(round(sec)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def direct_url(file_id):
    # Exactly the first request a browser makes. Drive redirects it to the download host
    # and adds authuser=0 (which says "use the signed-in account"). Going straight to the
    # download host without it, or adding confirm=t up front, is treated as a script.
    return f"https://drive.google.com/uc?export=download&id={file_id}"


def add_authuser(url):
    """Make sure a download-host URL carries authuser=0, like the browser's does."""
    u = urllib.parse.urlparse(url)
    if u.path.endswith("/download") and "authuser=" not in u.query:
        return urllib.parse.urlunparse(u._replace(query=u.query + ("&" if u.query else "")
                                                  + "authuser=0"))
    return url


def browser_headers(extra=None, referer="https://drive.google.com/"):
    h = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": referer,
    }
    if extra:
        h.update(extra)
    return h


def find_ffmpeg(custom=""):
    if custom and os.path.isfile(custom):
        return custom
    for folder in dict.fromkeys((EXE_DIR, APP_DIR, os.path.join(EXE_DIR, "ffmpeg"))):
        for name in ("ffmpeg.exe", "ffmpeg"):
            local = os.path.join(folder, name)
            if os.path.isfile(local):
                return local
    return shutil.which("ffmpeg")


def make_opener(cookie_path=None):
    """HTTP client that keeps cookies; optionally preloaded from a cookies.txt
    (Netscape format) exported from your own signed-in browser."""
    jar = http.cookiejar.MozillaCookieJar()
    if cookie_path:
        try:
            jar.load(cookie_path, ignore_discard=True, ignore_expires=True)
        except Exception as e:
            raise ValueError(f"Couldn't read the cookies file: {e}")
        if not any("google" in (c.domain or "") for c in jar):
            raise ValueError("That cookies file has no Google cookies. Export it while "
                             "on drive.google.com, signed in.")
    now = int(time.time())
    for c in jar:                       # session cookies (expiry 0) would be skipped as "expired"
        if c.expires is not None and c.expires <= now:
            c.expires = now + 86400
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    op.has_cookies = bool(cookie_path)
    op.jar = jar
    op.cookie_path = cookie_path
    return op


def save_cookies(opener):
    """Write back the cookies Google refreshed during a successful run, so the
    file stays valid (browsers do the same; an exported copy otherwise goes stale)."""
    path = getattr(opener, "cookie_path", None)
    jar = getattr(opener, "jar", None)
    if not path or jar is None:
        return False
    try:
        tmp = path + ".new"
        jar.save(tmp, ignore_discard=True, ignore_expires=True)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def cookie_age_text(path):
    """('12 min old', minutes) for the cookies file, or (None, None)."""
    try:
        mins = (time.time() - os.path.getmtime(path)) / 60
    except OSError:
        return None, None
    if mins < 90:
        return f"{int(mins)} min old", mins
    return f"{mins / 60:.1f} h old", mins


def _page_summary(body):
    """(html, title, first words of visible text) of a Drive HTML page."""
    page = body.decode("utf-8", "replace")
    m = re.search(r"<title>(.*?)</title>", page, re.S | re.I)
    title = htmllib.unescape(m.group(1)).strip() if m else ""
    plain = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", page, flags=re.S | re.I)
    plain = re.sub(r"<[^>]+>", " ", plain)
    plain = re.sub(r"\s+", " ", htmllib.unescape(plain)).strip()
    return page, title, plain[:220]


def parse_confirm_form(page):
    """Drive's 'can't scan for viruses - Download anyway' page is a small form.
    Returns the URL that form submits to (with its hidden fields), or None."""
    m = re.search(r"<form[^>]+action=[\"']([^\"']+)[\"']", page, re.I)
    if not m:
        return None
    action = htmllib.unescape(m.group(1))
    params = {}
    for im in re.finditer(r"<input[^>]+type=[\"']hidden[\"'][^>]*>", page, re.I):
        tag = im.group(0)
        n = re.search(r"name=[\"']([^\"']*)[\"']", tag)
        v = re.search(r"value=[\"']([^\"']*)[\"']", tag)
        if n:
            params[htmllib.unescape(n.group(1))] = htmllib.unescape(v.group(1)) if v else ""
    if "id" not in params:
        return None
    return action + ("&" if "?" in action else "?") + urllib.parse.urlencode(params)


def resolve_download(opener, file_id, timeout=20):
    """Find the real download URL. Returns (url, note); url is None if Drive refused."""
    url = direct_url(file_id)
    referer = "https://drive.google.com/"
    for _ in range(4):
        req = urllib.request.Request(url, headers=browser_headers(referer=referer))
        with opener.open(req, timeout=timeout) as r:
            ctype = (r.headers.get("Content-Type") or "").lower()
            landed = r.geturl() or url
            fixed = add_authuser(landed)
            if "text/html" not in ctype:
                return landed, ""       # already the file itself
            body = r.read(300000)
        if fixed != landed:             # landed on the download host without authuser=0
            referer, url = landed, fixed
            continue
        page, title, snippet = _page_summary(body)
        nxt = parse_confirm_form(page)
        if nxt and nxt != url:
            referer, url = landed, add_authuser(nxt)     # follow "Download anyway" (all its hidden fields)
            continue
        note = f'Drive says: "{title}" - {snippet}'
        if "quota" in (title + snippet).lower() and getattr(opener, "has_cookies", False):
            note += ("  [Your browser can usually still download it, so Drive may not be "
                     "treating these cookies as signed in. Press Refresh or Sign in and try again.]")
        return None, note
    return None, "Drive kept asking for confirmation."


def probe(file_id, timeout=40, opener=None, url_override=None, tries=3):
    """probe_once, retried a few times when the network hiccups (timeouts, resets)."""
    info = None
    for n in range(tries):
        info = probe_once(file_id, timeout, opener, url_override)
        if info["ok"] or not info["note"].startswith("Couldn't reach Drive"):
            break
        time.sleep(2 * (n + 1))
    return info


def probe_once(file_id, timeout=40, opener=None, url_override=None):
    """Find the download URL, then ask for 1 byte to learn: reachable? size?
    supports partial download?"""
    opener = opener or make_opener()
    info = {"ok": False, "ranges": False, "size": None, "note": "", "url": None}
    try:
        if url_override:
            url, note = url_override, ""
        else:
            url, note = resolve_download(opener, file_id, timeout)
        if not url:
            info["note"] = note
            return info
        info["url"] = url
        req = urllib.request.Request(
            url, headers=browser_headers({"Range": "bytes=0-0"}, referer=direct_url(file_id)))
        with opener.open(req, timeout=timeout) as r:
            ctype = (r.headers.get("Content-Type") or "").lower()
            if "text/html" in ctype:
                _, title, snippet = _page_summary(r.read(300000))
                info["note"] = f'Drive says: "{title}" - {snippet}'
                return info
            info["ok"] = True
            cr = r.headers.get("Content-Range") or ""
            m = re.search(r"/(\d+)$", cr)
            if r.status == 206 and m:
                info["ranges"] = True
                info["size"] = int(m.group(1))
            else:
                cl = r.headers.get("Content-Length")
                info["size"] = int(cl) if cl and cl.isdigit() else None
                info["note"] = "Server ignored partial requests."
    except urllib.error.HTTPError as e:
        info["note"] = f"Drive answered HTTP {e.code}."
        if e.code in (401, 403):
            info["note"] += " Link may not be public, or downloads are disabled."
        if e.code == 404:
            info["note"] += " File not found."
    except Exception as e:  # network down, DNS, timeout...
        info["note"] = f"Couldn't reach Drive: {e}"
    return info


class _Refused(Exception):
    pass


class Meter:
    """Speed math: a sliding window (so it reacts in seconds, not instantly or never),
    plus the average and the peak since it started."""

    def __init__(self, window=4.0):
        self.window = window
        self.reset()

    def reset(self):
        self.samples = deque()          # (time, cumulative value)
        self.t0 = None
        self.peak = 0.0
        self.total = 0.0

    def add(self, total, now=None):
        now = now or time.time()
        self.total = total
        if self.t0 is None:
            self.t0 = now
        self.samples.append((now, total))
        while len(self.samples) > 2 and now - self.samples[0][0] > self.window:
            self.samples.popleft()
        r = self.rate()
        if r > self.peak:
            self.peak = r

    def rate(self):
        if len(self.samples) < 2:
            return 0.0
        (t1, v1), (t2, v2) = self.samples[0], self.samples[-1]
        return max(0.0, (v2 - v1) / (t2 - t1)) if t2 > t1 else 0.0

    def average(self):
        if self.t0 is None or not self.samples:
            return 0.0
        dt = self.samples[-1][0] - self.t0
        return self.total / dt if dt > 0.5 else 0.0


CACHE_DIR = os.path.join(DATA_DIR, "cache")


def cache_size():
    """Total bytes of the resume cache."""
    total = 0
    for root, _, files in os.walk(CACHE_DIR):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def clear_cache(file_id=None):
    """Delete the resume cache (all of it, or just one video's). Returns the bytes freed."""
    freed = 0
    target = os.path.join(CACHE_DIR, file_id) if file_id else CACHE_DIR
    if not os.path.isdir(target):
        return 0
    for root, _, files in os.walk(target):
        for f in files:
            try:
                freed += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    shutil.rmtree(target, ignore_errors=True)
    if not file_id:
        try:
            os.makedirs(CACHE_DIR, exist_ok=True)
        except OSError:
            pass
    return freed


def prune_cache(days=14):
    """Remove cache folders nobody touched for a while, and half-written leftovers."""
    if not os.path.isdir(CACHE_DIR):
        return
    cutoff = time.time() - days * 86400
    for name in os.listdir(CACHE_DIR):
        d = os.path.join(CACHE_DIR, name)
        if not os.path.isdir(d):
            continue
        try:
            if os.path.getmtime(d) < cutoff:
                shutil.rmtree(d, ignore_errors=True)
                continue
            for f in os.listdir(d):
                if f.endswith(".tmp"):
                    os.remove(os.path.join(d, f))
        except OSError:
            pass


class DriveProxy:
    """
    Tiny local server on 127.0.0.1. ffmpeg reads from it; it fetches the data from Drive with
    several connections at once (like a download manager), in small bounded pieces, and hands
    the pieces to ffmpeg in order.

      * pieces are small and bounded: Drive never sees "everything to the end of the file"
      * N connections in parallel, with a read-ahead window that grows only while ffmpeg keeps
        reading (so the short look-ups ffmpeg does at the start waste almost nothing)
      * a piece that breaks half-way resumes from where it stopped
      * pause() freezes everything, resume() carries on
    """
    PIECE = 1024 * 1024

    def __init__(self, file_id, size, log, opener=None, upstream=None, refresher=None,
                 conns=8, cache=True):
        self.refresher = refresher
        self.bytes_cached = 0           # served from the resume cache instead of Drive
        self.cache_dir = None
        if cache and size and re.fullmatch(r"[A-Za-z0-9_-]{6,80}", file_id or ""):
            self.cache_dir = os.path.join(CACHE_DIR, file_id)
            self._cache_prepare(size)
        self._refreshed = False
        self._rlock = threading.Lock()
        self.file_id = file_id
        self.upstream = upstream or direct_url(file_id)
        self.size = size
        self.log = log
        self.conns = max(1, min(16, int(conns)))
        self.bytes_fetched = 0          # everything received from Drive
        self.error = None
        self._lock = threading.Lock()
        self._logged = set()
        self._go = threading.Event()
        self._go.set()
        self._closed = False
        self.slots = [None] * self.conns          # per connection: [got, total] of its piece
        self.opener = opener or make_opener()
        proxy = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def do_HEAD(self):
                proxy.serve(self, head=True)

            def do_GET(self):
                proxy.serve(self, head=False)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/video"

    @property
    def paused(self):
        return not self._go.is_set()

    def pause(self):
        self._go.clear()

    def resume(self):
        self._go.set()

    def stop(self):
        self._closed = True
        self._go.set()
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass

    def _note(self, key, msg):
        with self._lock:
            self.error = msg
            if key in self._logged:
                return
            self._logged.add(key)
        self.log(msg)

    def _parse_range(self, rng):
        m = re.match(r"bytes=(\d*)-(\d*)", rng or "")
        last = (self.size or 0) - 1
        if not m or not (m.group(1) or m.group(2)):
            return 0, last
        if not m.group(1):                                   # suffix range: last N bytes
            return max(0, last - int(m.group(2)) + 1), last
        start = int(m.group(1))
        end = min(int(m.group(2)), last) if m.group(2) else last
        return start, end

    def _open(self, start, end):
        """Open one bounded piece. Retries network hiccups; if Drive answers with a web page,
        asks the browser once for a fresh link."""
        last_err = None
        for attempt in range(5):
            if self._closed:
                raise OSError("closed")
            up_used = self.upstream
            headers = browser_headers({"Range": f"bytes={start}-{end}"},
                                      referer=direct_url(self.file_id))
            req = urllib.request.Request(up_used, headers=headers)
            try:
                r = self.opener.open(req, timeout=45)
            except urllib.error.HTTPError:
                raise
            except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
                last_err = e                                     # timeouts, resets, handshake
                time.sleep(min(8, 1.5 * (attempt + 1)))
                continue
            ctype = (r.headers.get("Content-Type") or "").lower()
            if "text/html" in ctype:
                _, title, snippet = _page_summary(r.read(300000))
                r.close()
                msg = (f'Drive sent a web page instead of video (bytes {start}-{end}): '
                       f'"{title}" - {snippet}')
                with self._rlock:
                    if self.upstream != up_used:
                        continue                 # another connection already got a fresh link
                    if self.refresher and not self._refreshed:
                        self._refreshed = True
                        self.log("Drive rejected the link mid-cut. Asking your browser for a fresh one...")
                        try:
                            new = self.refresher()
                        except Exception as e:
                            new = None
                            self.log(f"Browser refresh failed: {e}")
                        if new:
                            self.upstream = new
                            continue
                self._note("html", msg)
                raise _Refused(msg)
            return r
        raise last_err or OSError("network error")

    # ---- resume cache: every 1 MB cell of the video that arrives is kept on disk
    def _cache_prepare(self, size):
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
            meta = os.path.join(self.cache_dir, "size.txt")
            old = None
            if os.path.isfile(meta):
                with open(meta) as f:
                    old = f.read().strip()
            if old != str(size):                       # a different/changed file: start clean
                for n in os.listdir(self.cache_dir):
                    try:
                        os.remove(os.path.join(self.cache_dir, n))
                    except OSError:
                        pass
                with open(meta, "w") as f:
                    f.write(str(size))
            os.utime(self.cache_dir, None)
        except OSError:
            self.cache_dir = None

    def _cell_path(self, a):
        return os.path.join(self.cache_dir, f"{a // self.PIECE}.p")

    def _cache_get(self, a, b):
        if not self.cache_dir:
            return None
        try:
            with open(self._cell_path(a), "rb") as f:
                data = f.read()
        except OSError:
            return None
        if len(data) != b - a + 1:
            return None
        self.bytes_cached += len(data)
        return data

    def _cache_put(self, a, data):
        if not self.cache_dir:
            return
        p = self._cell_path(a)
        tmp = f"{p}.{threading.get_ident()}.tmp"
        try:
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, p)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass

    def _fetch_piece(self, a, b, slot, stopped=lambda: False):
        data = self._cache_get(a, b)
        if data is not None:
            return data
        data = self._fetch_net(a, b, slot, stopped)
        self._cache_put(a, data)
        return data

    def _fetch_net(self, a, b, slot, stopped=lambda: False):
        """Download bytes a..b (inclusive). Resumes from the break if the connection drops."""
        buf = bytearray()
        want = b - a + 1
        fails = 0
        sl = self.slots[slot] = [0, want]
        while len(buf) < want:
            if self._closed or stopped():
                raise OSError("closed")
            self._go.wait()
            try:
                r = self._open(a + len(buf), b)
                with r:
                    if a + len(buf) > 0 and r.status != 206:
                        raise _Refused("Drive ignored the range request; cannot seek.")
                    while len(buf) < want:
                        if not self._go.is_set():
                            if not self._go.wait(timeout=25):        # paused a long time
                                break                                 # drop the idle connection
                        if self._closed or stopped():
                            raise OSError("closed")
                        chunk = r.read(min(65536, want - len(buf)))
                        if not chunk:
                            break
                        buf += chunk
                        sl[0] = len(buf)
                        with self._lock:
                            self.bytes_fetched += len(chunk)
            except (_Refused, urllib.error.HTTPError):
                raise
            except (OSError, http.client.HTTPException):
                if self._closed or stopped():
                    raise
                fails += 1
                if fails > 6:
                    raise
                time.sleep(min(8, fails))
                continue
            if len(buf) < want and self._go.is_set():
                fails += 1                      # short read without a pause: count it
                if fails > 6:
                    raise OSError("Drive keeps cutting the connection")
        if self.slots[slot] is sl:
            self.slots[slot] = None
        return bytes(buf)

    def serve(self, h, head):
        rng = h.headers.get("Range")
        try:
            if head:
                h.send_response(200)
                h.send_header("Content-Type", "video/x-matroska")
                h.send_header("Accept-Ranges", "bytes")
                if self.size:
                    h.send_header("Content-Length", str(self.size))
                h.end_headers()
                return
            if not self.size:
                return self._serve_plain(h, rng)
            start, end = self._parse_range(rng)
            if start > end:
                h.send_error(416, "Range not satisfiable")
                return
            self._serve_parallel(h, rng, start, end)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass   # ffmpeg closed the connection (normal when it seeks or finishes)
        except _Refused as e:
            try:
                h.send_error(502, "Drive refused")
            except Exception:
                pass
        except urllib.error.HTTPError as e:
            self._note(f"http{e.code}", f"Drive answered HTTP {e.code} to a partial-download request.")
            try:
                h.send_error(502, "Drive error")
            except Exception:
                pass
        except Exception as e:
            self._note("exc:" + type(e).__name__, f"Relay error: {e}")

    def _serve_parallel(self, h, rng, start, end):
        pieces = []                      # cells on a fixed 1 MB grid, so they can be cached
        last = self.size - 1
        pos = (start // self.PIECE) * self.PIECE
        while pos <= end:
            pe = min(last, pos + self.PIECE - 1)
            pieces.append((pos, pe))
            pos = pe + 1
        n = len(pieces)
        results = {}
        cond = threading.Condition()
        st = {"fetch": 0, "write": 0, "stop": False, "err": None}
        max_ahead = self.conns + 2

        def worker(slot):
            while True:
                with cond:
                    while not st["stop"] and st["fetch"] < n and \
                            st["fetch"] - st["write"] >= min(max_ahead, 1 + st["write"]):
                        cond.wait(0.5)
                    if st["stop"] or st["fetch"] >= n:
                        return
                    i = st["fetch"]
                    st["fetch"] += 1
                try:
                    data = self._fetch_piece(pieces[i][0], pieces[i][1], slot,
                                             lambda: st["stop"])
                except Exception as e:
                    data = e
                    self.slots[slot] = None
                with cond:
                    results[i] = data
                    cond.notify_all()

        threads = [threading.Thread(target=worker, args=(k,), daemon=True)
                   for k in range(min(self.conns, n))]
        for t in threads:
            t.start()
        sent_head = False
        try:
            for i in range(n):
                with cond:
                    while i not in results:
                        if self._closed:
                            raise BrokenPipeError()
                        cond.wait(0.5)
                    data = results.pop(i)
                    st["write"] = i + 1
                    cond.notify_all()
                if isinstance(data, Exception):
                    raise data
                cs, ce = pieces[i]
                if cs < start or ce > end:                 # first / last cell: send only what was asked
                    data = data[max(start, cs) - cs: min(end, ce) - cs + 1]
                if not sent_head:
                    if rng:
                        h.send_response(206)
                        h.send_header("Content-Range", f"bytes {start}-{end}/{self.size}")
                    else:
                        h.send_response(200)
                    h.send_header("Content-Type", "video/x-matroska")
                    h.send_header("Accept-Ranges", "bytes")
                    h.send_header("Content-Length", str(end - start + 1))
                    h.end_headers()
                    sent_head = True
                self._go.wait()
                h.wfile.write(data)
        finally:
            with cond:
                st["stop"] = True
                cond.notify_all()
            for k in range(self.conns):
                self.slots[k] = None

    def _serve_plain(self, h, rng):
        headers = browser_headers({"Range": rng} if rng else None, referer=direct_url(self.file_id))
        req = urllib.request.Request(self.upstream, headers=headers)
        with self.opener.open(req, timeout=45) as r:
            ctype = (r.headers.get("Content-Type") or "").lower()
            if "text/html" in ctype:
                _, title, snippet = _page_summary(r.read(300000))
                self._note("html", f'Drive sent a web page instead of video: "{title}" - {snippet}')
                h.send_error(502, "Drive returned HTML")
                return
            h.send_response(r.status)
            h.send_header("Content-Type", "video/x-matroska")
            h.send_header("Accept-Ranges", "bytes")
            for k in ("Content-Length", "Content-Range"):
                if r.headers.get(k):
                    h.send_header(k, r.headers[k])
            h.end_headers()
            while True:
                self._go.wait()
                chunk = r.read(65536)
                if not chunk:
                    break
                h.wfile.write(chunk)
                with self._lock:
                    self.bytes_fetched += len(chunk)


def build_cmd(ffmpeg, url, start, end, out_path, precise=False):
    dur = end - start
    cmd = [
        ffmpeg, "-hide_banner", "-y",
        "-ss", f"{start:.3f}",          # BEFORE -i => seek by range request, no full download
        "-i", url,
        "-t", f"{dur:.3f}",
    ]
    if precise:
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac"]
    else:
        cmd += ["-c", "copy", "-avoid_negative_ts", "make_zero"]
    cmd.append(out_path)
    return cmd


def human_size(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{int(n)} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def fmt_speed(bps):
    """bytes/sec -> '18.2 MB/s  (146 Mbps)'"""
    mb = bps / 1e6
    return f"{mb:.1f} MB/s  ({mb * 8:.0f} Mbps)"


def safe_name(text):
    text = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", text or "").strip(" .")
    return re.sub(r"\s+", " ", text)[:80]


def unique_path(folder, base, ext):
    path = os.path.join(folder, f"{base}.{ext}")
    n = 2
    while os.path.exists(path):
        path = os.path.join(folder, f"{base} ({n}).{ext}")
        n += 1
    return path


def speed_test(seconds=7, nbytes=25000000):
    """Download up to ~25 MB from Cloudflare's speed endpoint. Returns Mbps."""
    req = urllib.request.Request(
        f"https://speed.cloudflare.com/__down?bytes={nbytes}",
        headers={"User-Agent": USER_AGENT})
    t0 = time.time()
    got = 0
    with urllib.request.urlopen(req, timeout=15) as r:
        while time.time() - t0 < seconds:
            c = r.read(65536)
            if not c:
                break
            got += len(c)
    dt = max(time.time() - t0, 0.001)
    return got * 8 / dt / 1e6



# ------------------------------------------- built-in Google sign-in / cookies --
COOKIE_DIR = os.path.join(DATA_DIR, "cookies")
COOKIE_FILE = os.path.join(COOKIE_DIR, "cookies.txt")
PROFILE_DIR = os.path.join(COOKIE_DIR, "profile")      # the tool's own private browser profile


CHROMIUM_EXES = {"chrome.exe": "Google Chrome", "msedge.exe": "Microsoft Edge",
                 "brave.exe": "Brave", "opera.exe": "Opera", "vivaldi.exe": "Vivaldi",
                 "chromium.exe": "Chromium", "launcher.exe": "Opera"}


def default_browser():
    """The Windows default browser as (exe, name), if it is Chromium-based; else None."""
    if not sys.platform.startswith("win"):
        return None
    try:
        import winreg
        key = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            prog = winreg.QueryValueEx(k, "ProgId")[0]
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog + r"\shell\open\command") as k:
            cmd = winreg.QueryValueEx(k, "")[0]
        m = re.match(r'\s*"([^"]+)"', cmd) or re.match(r"\s*(\S+\.exe)", cmd, re.I)
        exe = m.group(1) if m else None
        if exe and os.path.isfile(exe):
            name = CHROMIUM_EXES.get(os.path.basename(exe).lower())
            if name:
                return exe, name
    except Exception:
        pass
    return None


def find_browser():
    """Edge ships with Windows, so it's first. Returns (path, name) or (None, None)."""
    env = os.environ.get("DRIVECLIP_BROWSER")
    if env and os.path.isfile(env):
        return env, os.path.basename(env)
    d = default_browser()
    if d:
        return d
    bases = [os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
             os.environ.get("ProgramFiles", r"C:\Program Files"),
             os.environ.get("LOCALAPPDATA", "")]
    rels = ((r"Microsoft\Edge\Application\msedge.exe", "Microsoft Edge"),
            (r"Google\Chrome\Application\chrome.exe", "Google Chrome"),
            (r"BraveSoftware\Brave-Browser\Application\brave.exe", "Brave"))
    for rel, name in rels:
        for b in bases:
            if b and os.path.isfile(os.path.join(b, rel)):
                return os.path.join(b, rel), name
    for exe, name in (("msedge", "Microsoft Edge"), ("google-chrome", "Google Chrome"),
                      ("chrome", "Google Chrome"), ("chromium", "Chromium")):
        w = shutil.which(exe)
        if w:
            return w, name
    return None, None


class MiniWS:
    """Just enough WebSocket client to talk to the browser's DevTools port."""

    def __init__(self, url, timeout=15):
        u = urllib.parse.urlparse(url)
        self.sock = socket.create_connection((u.hostname, u.port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        path = u.path + (("?" + u.query) if u.query else "")
        self.sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\n"
                           "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("browser closed the connection")
            buf += chunk
        head, _, rest = buf.partition(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise ConnectionError("browser refused the DevTools connection")
        self._buf = rest

    def _read(self, n):
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("browser closed the connection")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _frame(self, opcode, data):
        header = bytearray([0x80 | opcode])
        ln = len(data)
        if ln < 126:
            header.append(0x80 | ln)
        elif ln < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", ln)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", ln)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(bytes(header) + mask + masked)

    def send(self, text):
        self._frame(0x1, text.encode("utf-8"))

    def recv(self):
        msg = b""
        while True:
            b1, b2 = self._read(2)
            fin, op, ln = b1 & 0x80, b1 & 0x0F, b2 & 0x7F
            if ln == 126:
                ln = struct.unpack(">H", self._read(2))[0]
            elif ln == 127:
                ln = struct.unpack(">Q", self._read(8))[0]
            payload = self._read(ln)
            if op == 0x9:
                self._frame(0xA, payload)
                continue
            if op == 0x8:
                raise ConnectionError("browser closed the connection")
            if op in (0x0, 0x1, 0x2):
                msg += payload
                if fin:
                    return msg.decode("utf-8", "replace")

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


class CDP:
    def __init__(self, ws_url):
        self.ws = MiniWS(ws_url)
        self.n = 0

    def call(self, method, params=None):
        self.n += 1
        mid = self.n
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(msg["error"].get("message", "devtools error"))
                return msg.get("result", {})

    def close(self):
        self.ws.close()


def write_netscape(cookies, path, domain_filter="google"):
    now = int(time.time())
    lines = ["# Netscape HTTP Cookie File", "# Written by Drive Clip", ""]
    n = 0
    for c in cookies:
        dom = c.get("domain", "")
        if domain_filter not in dom:
            continue
        exp = c.get("expires", -1)
        exp = int(exp) if exp and exp > 0 else now + 86400     # session cookie -> 1 day
        lines.append("\t".join([dom, "TRUE" if dom.startswith(".") else "FALSE",
                                c.get("path", "/"), "TRUE" if c.get("secure") else "FALSE",
                                str(exp), c["name"], c["value"]]))
        n += 1
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".new"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, path)
    return n


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def export_cookies(mode, log, stop=lambda: False, profile=PROFILE_DIR, out_path=COOKIE_FILE,
                   browser=None, url="https://drive.google.com/drive/my-drive",
                   domain_filter="google", signin_timeout=300, refresh_wait=7,
                   must_have=("SID", "HSID")):
    """
    mode 'signin'  : opens a visible browser window with the tool's own profile; waits until
                     you are signed in to Google, then saves cookies and closes it by itself.
    mode 'refresh' : same profile, invisible; loads Drive for a few seconds so Google renews
                     the session, then saves cookies.
    Returns the number of cookies written. Raises RuntimeError with a plain message.
    """
    exe, name = browser or find_browser()
    if not exe:
        raise RuntimeError("No Edge / Chrome / Brave found on this PC.")
    os.makedirs(profile, exist_ok=True)
    port = _free_port()
    args = [exe, f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
            "--remote-allow-origins=*", "--no-first-run", "--no-default-browser-check",
            "--disable-sync", "--disable-extensions"]
    if mode == "refresh":
        args += ["--headless=new", "--disable-gpu"]
    elif sys.platform.startswith("linux"):
        args += ["--no-sandbox"]
    if os.environ.get("DRIVECLIP_BROWSER_ARGS"):
        args += os.environ["DRIVECLIP_BROWSER_ARGS"].split()
    args.append(url)
    flags = subprocess.CREATE_NO_WINDOW if sys.platform.startswith("win") else 0
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=flags)
    cdp = None
    try:
        noproxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        ws_url = None
        for _ in range(60):
            if stop():
                raise RuntimeError("cancelled")
            if proc.poll() is not None:
                raise RuntimeError("The browser closed right away. Is this profile already open "
                                   "in another window? Close it and try again.")
            try:
                with noproxy.open(f"http://127.0.0.1:{port}/json/version", timeout=2) as r:
                    ws_url = json.loads(r.read().decode())["webSocketDebuggerUrl"]
                break
            except Exception:
                time.sleep(0.5)
        if not ws_url:
            raise RuntimeError("The browser didn't start in time.")
        cdp = CDP(ws_url)
        if mode == "signin":
            log(f"A {name} window opened. Sign in to Google there. It closes itself when done.")
        t0 = time.time()
        signed_since = None
        limit = signin_timeout if mode == "signin" else 30
        cookies = []
        while True:
            if stop():
                raise RuntimeError("cancelled")
            if time.time() - t0 > limit:
                raise RuntimeError("Timed out waiting for sign-in." if mode == "signin" else
                                   "The saved session is no longer signed in. Use Sign in again.")
            if proc.poll() is not None:
                raise RuntimeError("The browser window was closed before sign-in finished.")
            cookies = cdp.call("Storage.getCookies").get("cookies", [])
            names = {c["name"] for c in cookies if domain_filter in c.get("domain", "")}
            signed = all(k in names for k in must_have)
            if mode == "refresh":
                if signed and time.time() - t0 >= refresh_wait:
                    break
            else:
                if signed:
                    signed_since = signed_since or time.time()
                    if time.time() - signed_since >= 5:     # let Drive finish loading
                        break
                else:
                    signed_since = None
            time.sleep(1.5)
        n = write_netscape(cookies, out_path, domain_filter)
        try:
            cdp.call("Browser.close")
        except Exception:
            pass
        return n
    finally:
        if cdp:
            cdp.close()
        try:
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass



_PAGE_JS = """(()=>{const f=document.querySelector('form[action*="download"]');
return JSON.stringify({url:location.href,title:document.title,
text:(document.body?document.body.innerText:'').slice(0,400),
form:f?{action:f.action,fields:[...f.elements].filter(e=>e.name).map(e=>[e.name,e.value])}:null})})()"""


def browser_resolve(file_id, log, stop=lambda: False, profile=PROFILE_DIR, out_path=COOKIE_FILE,
                    browser=None, start_url=None, domain_filter="google", visible=False,
                    timeout=40):
    """
    Let the real browser (with the saved sign-in) do Drive's first steps: open the download
    link, read the 'Download anyway' form, and save the up-to-date cookies.
    Returns (url, note). url is None when even the browser is refused (note says what it saw).
    """
    exe, name = browser or find_browser()
    if not exe:
        return None, "No browser found."
    port = _free_port()
    args = [exe, f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
            "--remote-allow-origins=*", "--no-first-run", "--no-default-browser-check",
            "--disable-sync", "--disable-extensions"]
    if not visible:
        args += ["--headless=new", "--disable-gpu"]
    if sys.platform.startswith("linux"):
        args += ["--no-sandbox"]
    if os.environ.get("DRIVECLIP_BROWSER_ARGS"):
        args += os.environ["DRIVECLIP_BROWSER_ARGS"].split()
    args.append(start_url or direct_url(file_id))
    flags = subprocess.CREATE_NO_WINDOW if sys.platform.startswith("win") else 0
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=flags)
    bro = page = None
    try:
        noproxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        ws_url = page_ws = None
        for _ in range(60):
            if stop():
                return None, "cancelled"
            if proc.poll() is not None:
                return None, f"{name} closed right away (is the sign-in window still open?)."
            try:
                with noproxy.open(f"http://127.0.0.1:{port}/json/version", timeout=2) as r:
                    ws_url = json.loads(r.read().decode())["webSocketDebuggerUrl"]
                with noproxy.open(f"http://127.0.0.1:{port}/json", timeout=2) as r:
                    pages = [t for t in json.loads(r.read().decode()) if t.get("type") == "page"]
                if pages:
                    page_ws = pages[0]["webSocketDebuggerUrl"]
                    break
            except Exception:
                pass
            time.sleep(0.5)
        if not (ws_url and page_ws):
            return None, f"{name} didn't start in time."
        bro, page = CDP(ws_url), CDP(page_ws)
        t0 = time.time()
        seen = None
        url = None
        while time.time() - t0 < timeout:
            if stop():
                return None, "cancelled"
            if proc.poll() is not None:
                return None, f"{name} closed unexpectedly."
            try:
                res = page.call("Runtime.evaluate", {"expression": _PAGE_JS,
                                                     "returnByValue": True})
                seen = json.loads(res["result"]["value"])
            except Exception:
                time.sleep(1)
                continue
            if seen.get("form"):
                f = seen["form"]
                q = urllib.parse.urlencode([tuple(x) for x in f["fields"]])
                url = f["action"] + ("&" if "?" in f["action"] else "?") + q
                break
            low = (seen.get("title", "") + " " + seen.get("text", "")).lower()
            if "quota" in low or "sign in" in low or "accounts.google" in seen.get("url", ""):
                break
            time.sleep(1)
        try:
            cookies = bro.call("Storage.getCookies").get("cookies", [])
            if out_path and any(c["name"] == "SID" for c in cookies):
                write_netscape(cookies, out_path, domain_filter)
        except Exception:
            pass
        try:
            bro.call("Browser.close")
        except Exception:
            pass
        if url:
            return add_authuser(url), ""
        if not seen:
            return None, f"{name} never loaded the Drive page."
        where = urllib.parse.urlparse(seen.get("url", "")).netloc
        return None, (f'{name} itself was shown "{seen.get("title", "")}" on {where}: '
                      f'{" ".join(seen.get("text", "").split())[:160]}')
    finally:
        for c in (page, bro):
            if c:
                c.close()
        try:
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def reload_cookies(opener, path):
    """Re-read the cookie file into an existing opener (after the browser refreshed it)."""
    try:
        opener.jar.clear()
        opener.jar.load(path, ignore_discard=True, ignore_expires=True)
        now = int(time.time())
        for c in opener.jar:
            if c.expires is not None and c.expires <= now:
                c.expires = now + 86400
        return True
    except Exception:
        return False


# ----------------------------------------------------- sizes and link cache --
def find_ffprobe(ffmpeg_path):
    if ffmpeg_path:
        d, f = os.path.split(ffmpeg_path)
        cand = os.path.join(d, f.replace("ffmpeg", "ffprobe").replace("FFMPEG", "ffprobe"))
        if os.path.isfile(cand):
            return cand
    return shutil.which("ffprobe")


def probe_duration(ffprobe, proxy_url, timeout=90):
    """Length in seconds of the video behind the relay, or None. Reads only the file header."""
    try:
        flags = subprocess.CREATE_NO_WINDOW if sys.platform.startswith("win") else 0
        out = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=nw=1:nk=1", proxy_url],
                             capture_output=True, text=True, timeout=timeout,
                             creationflags=flags).stdout.strip()
        d = float(out)
        return d if d > 0 else None
    except Exception:
        return None


def est_cut_bytes(info, start, end):
    """Rough size of a cut: the file's average bitrate times the cut length."""
    try:
        if info and info.get("size") and info.get("duration"):
            return int(info["size"] / info["duration"] * max(0.0, end - start))
    except Exception:
        pass
    return None


class LinkResolver:
    """One shared place that answers 'what is behind this link?' for both the cut queue and
    the background size check, so the browser fallback never runs twice at once."""

    def __init__(self):
        self.lock = threading.RLock()
        self.cache = {}                 # fid -> (time, info)

    def invalidate(self, fid):
        with self.lock:
            self.cache.pop(fid, None)

    def get(self, fid, opener, log, stop=lambda: False, managed=False, ffmpeg=None):
        with self.lock:
            hit = self.cache.get(fid)
            if hit and (hit[1]["ok"] or time.time() - hit[0] < 45):
                return hit[1]
            log("Checking the link" + (" (using your sign-in)..." if getattr(
                opener, "has_cookies", False) else "..."))
            info = probe(fid, opener=opener)
            if (not info["ok"] and "quota" in (info["note"] or "").lower() and managed
                    and os.path.isdir(PROFILE_DIR)):
                log("Drive refused the tool - asking your browser (with your sign-in) to "
                    "open the link instead...")
                burl, bnote = browser_resolve(fid, log, stop=stop)
                if burl:
                    reload_cookies(opener, COOKIE_FILE)
                    log("The browser got through. Continuing with its link.")
                    info = probe(fid, opener=opener, url_override=burl)
                else:
                    info["note"] = bnote or info["note"]
                    log("Browser result: " + (bnote or "no answer"))
            if info["ok"]:
                save_cookies(opener)
                self._duration(fid, info, opener, log, ffmpeg)
            self.cache[fid] = (time.time(), info)
            return info

    def _duration(self, fid, info, opener, log, ffmpeg):
        info["duration"] = None
        ffprobe = find_ffprobe(ffmpeg) if ffmpeg else None
        if not (ffprobe and info.get("size") and info.get("ranges")):
            return
        px = DriveProxy(fid, info["size"], lambda m: None, opener, info["url"], None, conns=2)
        try:
            info["duration"] = probe_duration(ffprobe, px.url)
        finally:
            px.stop()
