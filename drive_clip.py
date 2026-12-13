"""
Drive Clipper - cut only the part you need from a Google Drive video.

Paste a Drive link, add one or more cuts (start/end), press Download all.
ffmpeg reads the video through a local relay that fetches only the bytes it needs, with several
connections at once, so you never download the whole file.

Needs: Python 3.8+ (tkinter is included) and ffmpeg
       (put ffmpeg.exe next to this file, or install it:  winget install Gyan.FFmpeg)
Optional: Pillow (smoother GIF scaling), psutil (live PC download speed).
"""
import io
import json
import math
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
import wave
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

try:
    from PIL import Image, ImageSequence, ImageTk
except Exception:          # Pillow is optional
    Image = ImageSequence = ImageTk = None
try:
    import psutil
except Exception:          # psutil is optional
    psutil = None
try:
    import winsound
except Exception:          # not Windows
    winsound = None

from dc_engine import *    # noqa: F401,F403  (the download engine)
import dc_engine as eng
from dc_engine import (APP_DIR, DATA_DIR, EXE_DIR, SETTINGS_PATH, COOKIE_DIR, COOKIE_FILE, PROFILE_DIR, Meter,
                       DriveProxy, LinkResolver, parse_file_id, parse_time, fmt_time, fmt_dur,
                       human_size, fmt_speed, safe_name, unique_path, find_ffmpeg, speed_test,
                       cookie_age_text, export_cookies, find_browser, est_cut_bytes, build_cmd,
                       make_opener, browser_resolve, reload_cookies, CACHE_DIR, cache_size,
                       clear_cache, prune_cache)

APP_NAME = "Drive Clipper"
ASSETS = os.path.join(APP_DIR, "assets")


def asset(name):
    return os.path.join(ASSETS, name)


# ------------------------------------------------------------------ theme --
THEMES = {
    "dark": dict(
        BG="#060a14", TILE="#131d3d", TILE_HI="#1b2a55", PANEL="#131d3d", PANEL2="#1a2750",
        SIDE="#060a14", INPUT="#0c1429", BORDER="#26376a", SHADOW="#04060d",
        TEXT="#ffffff", DIM="#8da0cf", FAINT="#4a5a8c",
        ACCENT="#2f8cff", ACCENT_HI="#5aa6ff", ACCENT_LO="#1d6fe0", ACCENT_SH="#1a3f85",
        GRAD1="#2f9bff", GRAD2="#a23cff",
        OK="#25c685", ERR="#ff6b7a", WARN="#ffb84a", GREEN="#22b878",
        PILL="#22344f", PILL_HI="#2b4262", PILL_FG="#dfe9ff",
        SEC_FILL="#22344f", SEC_HOVER="#2b4262", SEC_OUT="#22344f", SEC_SH=None,
        SEC_FG="#dfe9ff", GHOST_FILL="#131d3d", GHOST_HOVER="#1b2a55", GHOST_SH=None,
        GHOST_FG="#9db0dd", OFF_FILL="#0f1731", OFF_OUT="#1a2548",
        TOG_OFF="#26376a", KNOB_OFF="#7d8fbf", RING_BG="#1d2b57", BADGE="#1b2a55",
        CANVAS="#0c1429", LOG_FG="#b9c6ea", NAV_ON_FG="#ffffff", SELECT_FG="#ffffff",
        SCROLL="#2c3d75", IDLE_TXT="#3a4c85", TITLEBAR=1, CHART_FILL="#2b1f73",
    ),
    "light": dict(
        BG="#edf0f9", TILE="#ffffff", TILE_HI="#f4f6fd", PANEL="#ffffff", PANEL2="#f1f4fc",
        SIDE="#edf0f9", INPUT="#eef1fa", BORDER="#dfe5f4", SHADOW="#d4dbee",
        TEXT="#141a33", DIM="#6872a0", FAINT="#a7b0d0",
        ACCENT="#2f8cff", ACCENT_HI="#5aa6ff", ACCENT_LO="#1d6fe0", ACCENT_SH="#a9c6f5",
        GRAD1="#2f9bff", GRAD2="#a23cff",
        OK="#12996a", ERR="#e0415a", WARN="#c98200", GREEN="#22b878",
        PILL="#e3e9f8", PILL_HI="#d6dff4", PILL_FG="#2a3560",
        SEC_FILL="#e3e9f8", SEC_HOVER="#d6dff4", SEC_OUT="#e3e9f8", SEC_SH=None,
        SEC_FG="#2a3560", GHOST_FILL="#ffffff", GHOST_HOVER="#eef2fb", GHOST_SH=None,
        GHOST_FG="#4b5578", OFF_FILL="#eceff7", OFF_OUT="#e2e6f1",
        TOG_OFF="#cfd6ea", KNOB_OFF="#ffffff", RING_BG="#e1e7f6", BADGE="#dde7fb",
        CANVAS="#eef1fa", LOG_FG="#2b3350", NAV_ON_FG="#ffffff", SELECT_FG="#ffffff",
        SCROLL="#c9d3ec", IDLE_TXT="#a8b6d8", TITLEBAR=0, CHART_FILL="#d9ccff",
    ),
}


class _Theme:
    name = "dark"


T = _Theme()


def apply_theme(name):
    name = name if name in THEMES else "dark"
    for k, v in THEMES[name].items():
        setattr(T, k, v)
    T.name = name


apply_theme("dark")


def _load_fonts():
    """Ship our own font (Kumbh Sans, renamed DC Sans). Windows loads it privately for this process."""
    files = [os.path.join(ASSETS, "fonts", f"DCSans-{w}.ttf") for w in (400, 500, 600, 700)]
    if not all(os.path.isfile(f) for f in files):
        return False
    if sys.platform.startswith("win"):
        try:
            import ctypes
            n = sum(1 for f in files if ctypes.windll.gdi32.AddFontResourceExW(f, 0x10, 0))
            return n == len(files)
        except Exception:
            return False
    return bool(os.environ.get("DC_FONT"))      # other systems: only if installed (testing)


FONT_OK = _load_fonts()
if FONT_OK:
    _R, _M, _S, _B = "DC Sans", "DC Sans Medium", "DC Sans SemiBold", "DC Sans Bold"
else:
    _R, _M, _S, _B = "Segoe UI", "Segoe UI", "Segoe UI Semibold", "Segoe UI Semibold"
F_BODY = (_R, 10)
F_MED = (_M, 10)
F_BOLD = (_S, 10)
F_SMALL = (_R, 9)
F_SMALL_B = (_S, 9)
F_HEAD = (_S, 14)
F_TITLE = (_B, 17)
F_BIG = (_B, 24)
F_HUGE = (_B, 30)
F_ICON = ("Segoe MDL2 Assets", 12)
ICONS = dict(home="\uE80F", settings="\uE713", pin="\uE718", cut="\uE8C6", more="\uE712",
             folder="\uE8B7", pause="\uE769", play="\uE768", close="\uE711", add="\uE710")
F_MONO = ("Consolas", 9)
F_TIME = (_B, 15)


def mix(c1, c2, t):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


_AA = {}


def _cov(d):
    return 0.0 if d >= 0.5 else (1.0 if d <= -0.5 else 0.5 - d)


def _put(rows):
    img = tk.PhotoImage(master=tk._default_root, width=len(rows[0]), height=len(rows))
    img.put(" ".join("{" + " ".join(r) + "}" for r in rows))
    return img


def capsule_image(w, h, c1, c2, bg, border=None):
    """An anti-aliased pill (fully rounded ends) with a left-to-right gradient c1 -> c2.
    Tk's own canvas shapes have hard, jagged edges, so shapes are drawn as small images."""
    w, h = int(w), int(h)
    key = ("cap", w, h, c1, c2, bg, border)
    img = _AA.get(key)
    if img:
        return img
    r = h / 2.0
    cols = [mix(c1, c2, x / max(1, w - 1)) for x in range(w)]
    rows = []
    for y in range(h):
        py = y + 0.5 - r
        row = []
        for x in range(w):
            px = x + 0.5
            cx = min(max(px, r), w - r)
            d = math.hypot(px - cx, py) - r
            cov = _cov(d)
            if cov <= 0:
                row.append(bg)
                continue
            col = cols[x]
            if border:
                col = mix(border, col, _cov(d + 1.0))
            row.append(col if cov >= 1 else mix(bg, col, cov))
        rows.append(row)
    img = _AA[key] = _put(rows)
    return img


def disc_image(d, color, bg):
    d = int(d)
    key = ("disc", d, color, bg)
    img = _AA.get(key)
    if img:
        return img
    r = d / 2.0
    rows = []
    for y in range(d):
        row = []
        for x in range(d):
            cov = _cov(math.hypot(x + 0.5 - r, y + 0.5 - r) - r)
            row.append(bg if cov <= 0 else (color if cov >= 1 else mix(bg, color, cov)))
        rows.append(row)
    img = _AA[key] = _put(rows)
    return img


def corner_image(r, which, fill, border, bg):
    """One rounded corner of a tile: which = 'tl','tr','bl','br'."""
    r = int(r)
    key = ("corner", r, which, fill, border, bg)
    img = _AA.get(key)
    if img:
        return img
    rows = []
    for y in range(r):
        row = []
        for x in range(r):
            px = x + 0.5 if which in ("tr", "br") else x + 0.5
            py = y + 0.5
            cx = 0.0 if which in ("tr", "br") else float(r)
            cy = 0.0 if which in ("bl", "br") else float(r)
            # centre of the corner circle sits inside the tile
            cx = float(r) if which in ("tl", "bl") else 0.0
            cy = float(r) if which in ("tl", "tr") else 0.0
            d = math.hypot(px - cx, py - cy) - r
            cov = _cov(d)
            col = mix(border, fill, _cov(d + 1.0))
            row.append(bg if cov <= 0 else (col if cov >= 1 else mix(bg, col, cov)))
        rows.append(row)
    img = _AA[key] = _put(rows)
    return img


def ring_image(size, pct, track, c1, c2, bg, band=10, pad=12, inner_bg=None):
    size, pct = int(size), int(pct)
    inner_bg = inner_bg or bg
    key = ("ring", size, pct, track, c1, c2, bg, band, pad, inner_bg)
    img = _AA.get(key)
    if img:
        return img
    c = size / 2.0
    ro = c - pad + band / 2.0
    ri = ro - band
    lim = pct * 3.6
    rows = []
    for y in range(size):
        row = []
        for x in range(size):
            dx, dy = x + 0.5 - c, y + 0.5 - c
            dist = math.hypot(dx, dy)
            cov = min(_cov(dist - ro), _cov(ri - dist))
            if cov <= 0:
                row.append(inner_bg if dist < c else bg)
                continue
            ang = (math.degrees(math.atan2(dx, -dy)) + 360.0) % 360.0
            col = mix(c1, c2, ang / 360.0) if ang <= lim and pct > 0 else track
            under = inner_bg if dist < (ro + ri) / 2 else bg
            row.append(col if cov >= 1 else mix(under, col, cov))
        rows.append(row)
    img = _AA[key] = _put(rows)
    return img


def pill_grad(c, x1, y1, x2, y2, c1, c2, tags="", bg=None):
    """Anti-aliased gradient pill on a canvas (blue to violet in the reference)."""
    w, h = int(x2 - x1), int(y2 - y1)
    if w < 2 or h < 2:
        return
    img = capsule_image(w, h, c1, c2, bg or c["bg"])
    c.create_image(x1, y1, image=img, anchor="nw", tags=tags)


def pill_flat(c, x1, y1, x2, y2, color, tags="", bg=None, border=None):
    w, h = int(x2 - x1), int(y2 - y1)
    if w < 2 or h < 2:
        return
    img = capsule_image(w, h, color, color, bg or c["bg"], border)
    c.create_image(x1, y1, image=img, anchor="nw", tags=tags)


# --------------------------------------------------------------- settings --
DEFAULTS = {
    "save_folder": (os.path.join(DATA_DIR, "Output") if os.path.normcase(DATA_DIR) == os.path.normcase(EXE_DIR)
                    else os.path.join(os.path.expanduser("~"), "Videos", "Drive Clipper")),
    "cookies": "",
    "ffmpeg": "",
    "auto_refresh": True,
    "format": "mkv",
    "precise": False,
    "open_when_done": False,
    "sfx": True,
    "sfx_clicks": True,
    "gif_enabled": True,
    "gif_path": "",
    "theme": "dark",
    "intro": True,
    "conns": 8,
    "cache_on": True,
    "orb_on": True,
    "orb_mode": "circle",
    "orb_size": 100,
    "orb_opacity": 92,
    "orb_thick": 11,
    "orb_text": "percent",
    "orb_color": "violet",
    "orb_bg": "dark",
    "orb_pos": "",
    "orb_actions": {"click": "restore", "double": "pause", "right": "menu",
                    "middle": "folder", "wheel_up": "size+", "wheel_down": "size-"},
    "last_dirs": {},
    "last_link": "",
    "last_speed_mbps": None,
    "queue": [],
    "geometry": "",
}


class Settings:
    def __init__(self):
        self.data = json.loads(json.dumps(DEFAULTS))
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                self.data.update(json.load(f))
        except Exception:
            pass

    def get(self, key, default=None):
        return self.data.get(key, DEFAULTS.get(key) if default is None else default)

    def set(self, key, value):
        self.data[key] = value

    def save(self):
        try:
            tmp = SETTINGS_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2)
            os.replace(tmp, SETTINGS_PATH)
        except Exception:
            pass


# -------------------------------------------------------------------- sfx --
def _make_wav(notes, rate=22050, vol=0.32):
    frames = bytearray()
    for freq, dur in notes:
        n = int(rate * dur)
        for i in range(n):
            t = i / rate
            env = min(1.0, i / (rate * 0.006)) * math.exp(-3.2 * i / n)
            v = math.sin(2 * math.pi * freq * t) + 0.25 * math.sin(4 * math.pi * freq * t)
            frames += struct.pack("<h", int(max(-1, min(1, v * env * vol)) * 32767))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    return buf.getvalue()


SOUNDS = {
    "click": [(1500, 0.025)],
    "add": [(988, 0.05), (1319, 0.07)],
    "start": [(660, 0.08), (990, 0.12)],
    "cut": [(880, 0.08), (1175, 0.13)],
    "done": [(784, 0.1), (988, 0.1), (1319, 0.22)],
    "error": [(330, 0.17), (247, 0.3)],
    "pause": [(740, 0.06), (554, 0.09)],
}


class Sfx:
    def __init__(self, cfg):
        self.cfg = cfg
        self.q = queue.Queue()
        self.cache = {}
        if winsound:
            threading.Thread(target=self._loop, daemon=True).start()

    def play(self, name):
        if not winsound or not self.cfg.get("sfx"):
            return
        if name == "click" and (not self.cfg.get("sfx_clicks") or not self.q.empty()):
            return
        self.q.put(name)

    def _loop(self):
        while True:
            name = self.q.get()
            try:
                data = self.cache.get(name)
                if data is None:
                    data = self.cache[name] = _make_wav(SOUNDS[name])
                winsound.PlaySound(data, winsound.SND_MEMORY)   # blocks this thread only
            except Exception:
                pass


CLICK = lambda: None   # replaced by the app (button click sound)


# ---------------------------------------------------------------- widgets --
def rr(c, x1, y1, x2, y2, r, **kw):
    """Rounded rectangle with true circular corners."""
    import math
    r = max(1, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    pts = []
    for cx, cy, a0 in ((x2 - r, y1 + r, -90), (x2 - r, y2 - r, 0),
                       (x1 + r, y2 - r, 90), (x1 + r, y1 + r, 180)):
        for k in range(0, 10):
            a = math.radians(a0 + k * 10)
            pts += [cx + r * math.cos(a), cy + r * math.sin(a)]
    return c.create_polygon(pts, **kw)


def btn_style(kind):
    if kind == "primary":
        return dict(grad=True, fill=T.GRAD1, hover=T.GRAD1, press=T.GRAD1, outline="",
                    shadow=None, fg="#ffffff")
    if kind == "green":
        return dict(fill=T.GREEN, hover="#2ccb8a", press="#1b9a64", outline="", shadow=None,
                    fg="#ffffff")
    if kind == "white":
        return dict(fill="#ffffff", hover="#eef3ff", press="#dfe8fb", outline="", shadow=None,
                    fg="#1d2a55")
    if kind == "secondary":
        return dict(fill=T.PILL, hover=T.PILL_HI, press=T.PILL, outline="", shadow=None,
                    fg=T.PILL_FG)
    if kind == "nav_on":
        return dict(grad=True, fill=T.GRAD1, hover=T.GRAD1, press=T.GRAD1, outline="",
                    shadow=None, fg="#ffffff")
    if kind == "nav":
        return dict(fill=T.BG, hover=T.TILE, press=T.TILE_HI, outline="", shadow=None,
                    fg=T.DIM)
    return dict(fill=T.GHOST_FILL, hover=T.GHOST_HOVER, press=T.GHOST_FILL, outline=T.BORDER,
                shadow=None, fg=T.GHOST_FG)


ICON_OK = [False]


class Btn(tk.Canvas):
    """Rounded button with a soft shadow edge."""

    def __init__(self, parent, text, command=None, kind="secondary", width=120, height=34,
                 font=F_BOLD, anchor="center", bg=None, icon=None):
        self.icon = icon
        super().__init__(parent, width=width, height=height + 4, bg=bg or parent["bg"],
                         highlightthickness=0, bd=0, cursor="hand2")
        self.w, self.h = width, height
        self.text, self.command, self.kind, self.font = text, command, kind, font
        self.anchor = anchor
        self.enabled = True
        self.state = "normal"
        self.bind("<Enter>", lambda e: self._set("hover"))
        self.bind("<Leave>", lambda e: self._set("normal"))
        self.bind("<ButtonPress-1>", lambda e: self._set("press"))
        self.bind("<ButtonRelease-1>", self._release)
        self.draw()

    def _set(self, s):
        if self.enabled:
            self.state = s
            self.draw()

    def _release(self, e):
        if not self.enabled:
            return
        inside = 0 <= e.x <= self.w and 0 <= e.y <= self.h
        self._set("hover" if inside else "normal")
        if inside and self.command:
            CLICK()
            self.command()

    def set_enabled(self, on):
        self.enabled = on
        self.state = "normal"
        self.configure(cursor="hand2" if on else "arrow")
        self.draw()

    def set_text(self, text):
        self.text = text
        self.draw()

    def set_kind(self, kind):
        self.kind = kind
        self.draw()

    def draw(self):
        self.delete("all")
        w, h = self.w, self.h
        if not self.enabled:
            st = dict(fill=T.OFF_FILL, outline=T.OFF_OUT, fg=T.FAINT)
            fill = st["fill"]
            grad = False
        else:
            st = btn_style(self.kind)
            fill = {"hover": st["hover"], "press": st["press"]}.get(self.state, st["fill"])
            grad = st.get("grad")
        off = 1 if (self.enabled and self.state == "press") else 0
        r = h // 2
        if grad:
            lift = 0.14 if self.state == "hover" else (-0.12 if self.state == "press" else 0)
            c1 = mix(T.GRAD1, "#ffffff", lift) if lift > 0 else mix(T.GRAD1, "#000000", -lift)
            c2 = mix(T.GRAD2, "#ffffff", lift) if lift > 0 else mix(T.GRAD2, "#000000", -lift)
            pill_grad(self, 1, 1 + off, w - 1, h + off, c1, c2)
        else:
            pill_flat(self, 1, 1 + off, w - 1, h + off, fill, border=st.get("outline") or None)
        tx = 20
        if self.icon and ICON_OK[0]:
            self.create_text(20, h / 2 + 1 + off, text=self.icon, fill=st["fg"], font=F_ICON,
                             anchor="w")
            tx = 48
        if self.anchor == "w":
            self.create_text(tx, h / 2 + 1 + off, text=self.text, fill=st["fg"], font=self.font,
                             anchor="w")
        else:
            self.create_text(w / 2 + (12 if self.icon and ICON_OK[0] else 0), h / 2 + 1 + off,
                             text=self.text, fill=st["fg"], font=self.font)


class Slider(tk.Canvas):
    """A gradient slider bound to an IntVar."""

    def __init__(self, parent, var, lo, hi, width=210, fmt=None, command=None):
        super().__init__(parent, width=width, height=30, bg=parent["bg"], highlightthickness=0,
                         bd=0, cursor="hand2")
        self.var, self.lo, self.hi, self.w, self.fmt, self.command = var, lo, hi, width, fmt, command
        self.bind("<Button-1>", self._set)
        self.bind("<B1-Motion>", self._set)
        self.bind("<MouseWheel>", lambda e: self._bump(1 if e.delta > 0 else -1))
        self._tr = var.trace_add("write", lambda *a: self._safe())
        self.bind("<Destroy>", lambda e: self._untrace())
        self.draw()

    def _untrace(self):
        try:
            self.var.trace_remove("write", self._tr)
        except Exception:
            pass

    def _safe(self):
        try:
            self.draw()
        except tk.TclError:
            pass

    def _bump(self, d):
        self.var.set(max(self.lo, min(self.hi, int(self.var.get()) + d)))
        if self.command:
            self.command()

    def _set(self, e):
        tw = self.w - 56
        t = max(0.0, min(1.0, (e.x - 10) / max(1, tw - 20)))
        self.var.set(int(round(self.lo + t * (self.hi - self.lo))))
        if self.command:
            self.command()

    def draw(self):
        self.delete("all")
        tw = self.w - 56
        v = int(self.var.get())
        t = (v - self.lo) / max(1, self.hi - self.lo)
        x = 10 + t * (tw - 20)
        pill_flat(self, 0, 11, tw, 19, T.RING_BG)
        if x > 12:
            pill_grad(self, 0, 11, max(10, x), 19, T.GRAD1, T.GRAD2)
        self.create_image(x - 9, 15 - 9, image=disc_image(18, "#ffffff", T.TILE), anchor="nw")
        self.create_text(self.w - 4, 15, text=self.fmt(v) if self.fmt else str(v), anchor="e",
                         fill=T.DIM, font=F_SMALL_B)


class Toggle(tk.Canvas):
    def __init__(self, parent, var, command=None):
        super().__init__(parent, width=46, height=24, bg=parent["bg"], highlightthickness=0,
                         bd=0, cursor="hand2")
        self.var, self.command = var, command
        self.bind("<Button-1>", self._click)
        self._tr = var.trace_add("write", lambda *a: self._safe_draw())
        self.bind("<Destroy>", lambda e: self._untrace())
        self.draw()

    def _untrace(self):
        try:
            self.var.trace_remove("write", self._tr)
        except Exception:
            pass

    def _safe_draw(self):
        try:
            self.draw()
        except tk.TclError:
            pass

    def _click(self, e):
        CLICK()
        self.var.set(not self.var.get())
        if self.command:
            self.command()

    def draw(self):
        self.delete("all")
        on = bool(self.var.get())
        if on:
            pill_grad(self, 1, 1, 45, 23, T.GRAD1, T.GRAD2)
        else:
            pill_flat(self, 1, 1, 45, 23, T.TOG_OFF)
        x = 34 if on else 12
        kc = "#ffffff" if on else T.KNOB_OFF
        under = mix(T.GRAD1, T.GRAD2, x / 46.0) if on else T.TOG_OFF
        self.create_image(x - 8, 4, image=disc_image(16, kc, under), anchor="nw")


class Ring(tk.Canvas):
    """Circular progress."""

    def __init__(self, parent, size=130):
        super().__init__(parent, width=size, height=size, bg=parent["bg"], highlightthickness=0)
        self.size = size
        self.pct = 0
        self.sub = ""
        self.draw()

    def set(self, pct, sub=None):
        self.pct = max(0, min(100, pct))
        if sub is not None:
            self.sub = sub
        self.draw()

    def draw(self):
        self.delete("all")
        s = self.size
        self.create_image(0, 0, image=ring_image(s, self.pct, T.RING_BG, T.GRAD1, T.GRAD2,
                                                 self["bg"]), anchor="nw")
        self.create_text(s / 2, s / 2 - 7, text=f"{int(self.pct)}", fill=T.TEXT, font=F_BIG)
        self.create_text(s / 2, s / 2 + 20, text=self.sub or "percent", fill=T.DIM, font=F_SMALL)


class SpeedBars(tk.Canvas):
    """Live bar chart of download speed."""

    def __init__(self, parent, width=250, height=56, n=30):
        super().__init__(parent, width=width, height=height, bg=parent["bg"], highlightthickness=0)
        self.w, self.h, self.n = width, height, n
        self.vals = deque([0.0] * n, maxlen=n)
        self.draw()

    def push(self, v):
        self.vals.append(v)
        self.draw()

    def draw(self):
        self.delete("all")
        top = max(max(self.vals), 1e6)
        n = len(self.vals)
        step = self.w / max(1, n - 1)
        pts = [(i * step, self.h - 3 - (v / top) * (self.h - 10)) for i, v in enumerate(self.vals)]
        poly = [0, self.h] + [c for p in pts for c in p] + [self.w, self.h]
        self.create_polygon(poly, fill=T.CHART_FILL, outline="", smooth=True)
        flat = [c for p in pts for c in p]
        for i in range(0, len(pts) - 1):
            col = mix(T.GRAD1, T.GRAD2, i / max(1, len(pts) - 2))
            self.create_line(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], fill=col, width=2)


class ConnBars(tk.Canvas):
    """One little lane per connection, filling as its piece downloads (like a download manager)."""

    def __init__(self, parent, width=360, height=34):
        super().__init__(parent, width=width, height=height, bg=parent["bg"], highlightthickness=0)
        self.w, self.h = width, height
        self.slots = []
        self.draw()

    def set_slots(self, slots):
        self.slots = list(slots)
        self.draw()

    def draw(self):
        self.delete("all")
        n = max(1, len(self.slots) or 8)
        gap = 4
        bw = (self.w - gap * (n - 1)) / n
        for i in range(n):
            x1 = i * (bw + gap)
            rr(self, x1, 0, x1 + bw, self.h, 3, fill=T.RING_BG, outline="")
            sl = self.slots[i] if i < len(self.slots) else None
            if sl and sl[1]:
                frac = max(0.06, min(1.0, sl[0] / sl[1]))
                hh = frac * self.h
                rr(self, x1, self.h - hh, x1 + bw, self.h, 3,
                   fill=mix(T.GRAD1, T.GRAD2, i / max(1, n - 1)), outline="")


class ScrollFrame(tk.Frame):
    def __init__(self, parent, height=170, bg=None):
        bg = bg or T.PANEL
        super().__init__(parent, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, height=height)
        self.vsb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview,
                                 style="Dark.Vertical.TScrollbar")
        self.inner = tk.Frame(self.canvas, bg=bg)
        self.win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.vsb.pack(side="right", fill="y")
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(
            scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self.win, width=e.width))
        for w in (self.canvas, self.inner):
            w.bind("<Enter>", self._bind_wheel)
            w.bind("<Leave>", self._unbind_wheel)

    def _bind_wheel(self, e):
        self.canvas.bind_all("<MouseWheel>", self._wheel)

    def _unbind_wheel(self, e):
        self.canvas.unbind_all("<MouseWheel>")

    def _wheel(self, e):
        self.canvas.yview_scroll(int(-e.delta / 120), "units")


class GifPlayer:
    """Plays an animated GIF on a canvas while the app is working."""

    def __init__(self, canvas, w, h):
        self.c, self.w, self.h = canvas, w, h
        self.frames, self.delays = [], []
        self.idx, self.job, self.item = 0, None, None
        self.path = None
        self.speed = 1.0

    def load(self, path):
        self.stop()
        self.frames, self.delays, self.path = [], [], path
        if not path or not os.path.isfile(path):
            return False
        try:
            if Image is not None:
                im = Image.open(path)
                for fr in ImageSequence.Iterator(im):
                    d = fr.info.get("duration", 80) or 80
                    f = fr.convert("RGBA")
                    scale = max(self.w / f.width, self.h / f.height)      # fill the box, crop the rest
                    nw, nh = max(self.w, math.ceil(f.width * scale)), max(self.h, math.ceil(f.height * scale))
                    f = f.resize((nw, nh), Image.BILINEAR)
                    lx, ty = (nw - self.w) // 2, (nh - self.h) // 2
                    f = f.crop((lx, ty, lx + self.w, ty + self.h))
                    self.frames.append(ImageTk.PhotoImage(f, master=self.c))
                    self.delays.append(max(30, int(d)))
                    if len(self.frames) >= 400:
                        break
            else:
                i = 0
                while i < 400:
                    try:
                        img = tk.PhotoImage(master=self.c, file=path, format=f"gif -index {i}")
                    except tk.TclError:
                        break
                    k = max(1, math.ceil(max(img.width() / self.w, img.height() / self.h)))
                    if k > 1:
                        img = img.subsample(k, k)
                    self.frames.append(img)
                    self.delays.append(80)
                    i += 1
        except Exception:
            self.frames, self.delays = [], []
        return bool(self.frames)

    def resize(self, w, h):
        """The box changed size: re-render the frames to fill it (debounced)."""
        if w < 20 or h < 20 or (w, h) == (self.w, self.h):
            return
        self.w, self.h = w, h
        if getattr(self, "_rj", None):
            try:
                self.c.after_cancel(self._rj)
            except Exception:
                pass

        def go():
            self._rj = None
            was = self.job is not None
            path = self.path
            if path:
                self.load(path)
                if was:
                    self.play()
        self._rj = self.c.after(250, go)

    def play(self):
        if not self.frames or self.job:
            return
        self.idx = 0
        self._tick()

    def _tick(self):
        try:
            if self.item is None:
                self.item = self.c.create_image(self.w / 2, self.h / 2, image=self.frames[0])
            self.c.itemconfigure(self.item, image=self.frames[self.idx])
            d = max(12, int(self.delays[self.idx] / max(0.3, self.speed)))
            self.idx = (self.idx + 1) % len(self.frames)
            self.job = self.c.after(d, self._tick)
        except tk.TclError:
            self.job = None

    def stop(self):
        if self.job:
            try:
                self.c.after_cancel(self.job)
            except Exception:
                pass
            self.job = None
        if self.item is not None:
            try:
                self.c.delete(self.item)
            except Exception:
                pass
            self.item = None


def make_card(parent, title=None, pad=18, bg=None):
    """A big rounded tile (like the reference): rounded fill + thin glassy border."""
    bg = bg or T.TILE
    outer = tk.Frame(parent, bg=parent["bg"])
    outer.grid_rowconfigure(0, weight=1)
    outer.grid_columnconfigure(0, weight=1)
    cv = tk.Canvas(outer, bg=parent["bg"], highlightthickness=0, bd=0, width=10, height=10)
    cv.grid(row=0, column=0, sticky="nsew")

    def paint(e=None):
        cv.delete("all")
        w, h = cv.winfo_width(), cv.winfo_height()
        R = 26
        if w < 2 * R + 4 or h < 2 * R + 4:
            return
        pb = parent["bg"]
        cv.create_rectangle(R, 0, w - R, h, fill=T.BORDER, outline="")
        cv.create_rectangle(0, R, w, h - R, fill=T.BORDER, outline="")
        cv.create_rectangle(R, 1, w - R, h - 1, fill=bg, outline="")
        cv.create_rectangle(1, R, w - 1, h - R, fill=bg, outline="")
        for which, x, y, anc in (("tl", 0, 0, "nw"), ("tr", w, 0, "ne"),
                                 ("bl", 0, h, "sw"), ("br", w, h, "se")):
            cv.create_image(x, y, image=corner_image(R, which, bg, T.BORDER, pb), anchor=anc)
    cv.bind("<Configure>", paint)
    inner = tk.Frame(outer, bg=bg)
    inner.grid(row=0, column=0, sticky="nsew", padx=11, pady=11)
    if title:
        head = tk.Frame(inner, bg=bg)
        head.pack(fill="x", padx=pad - 11, pady=(pad - 11, 8))
        tk.Label(head, text=title, bg=bg, fg=T.TEXT, font=F_HEAD).pack(side="left")
        outer.head = head
    body = tk.Frame(inner, bg=bg)
    body.pack(fill="both", expand=True, padx=pad - 11, pady=(0, pad - 11))
    return outer, body


def label(parent, text, dim=False, bold=False, font=None, **kw):
    return tk.Label(parent, text=text, bg=parent["bg"], fg=T.DIM if dim else T.TEXT,
                    font=font or (F_BOLD if bold else F_BODY), **kw)


def entry(parent, var, width=None, **kw):
    return tk.Entry(parent, textvariable=var, bg=T.INPUT, fg=T.TEXT, insertbackground=T.ACCENT,
                    relief="flat", highlightthickness=1, highlightbackground=T.BORDER,
                    highlightcolor=T.GRAD1, font=F_BODY, width=width or 20,
                    disabledbackground=T.INPUT, disabledforeground=T.DIM,
                    selectbackground=T.ACCENT, selectforeground="#ffffff", **kw)


class TimeEntry(tk.Entry):
    """HH:MM:SS with the colons locked: you can only change the digits.

    Click a digit and type to overwrite it (the caret moves on by itself), or click/Tab into the
    box and just type numbers: they roll in from the right like a calculator (1 2 3 0 -> 00:12:30).
    Up/Down changes the group under the caret, Backspace/Delete zero digits, Ctrl+V pastes a time.
    """

    def __init__(self, parent, var, **kw):
        super().__init__(parent, textvariable=var, bg=T.INPUT, fg=T.TEXT, insertbackground=T.ACCENT,
                         relief="flat", highlightthickness=1, highlightbackground=T.BORDER,
                         highlightcolor=T.ACCENT, font=F_TIME, width=kw.pop("width", 9),
                         justify="center", selectbackground=T.ACCENT, selectforeground="#ffffff",
                         exportselection=False, **kw)
        self.var = var
        self.d = [0] * 6
        self.pos = 0
        self.calc = True
        self._busy = False
        self._load_from_var()
        self._tr = var.trace_add("write", lambda *a: self._on_var())
        self.bind("<Destroy>", lambda e: self._untrace())
        self.bind("<Key>", self._key)
        self.bind("<FocusIn>", self._focus_in)
        self.bind("<FocusOut>", self._focus_out)
        self.bind("<ButtonRelease-1>", self._click)
        self.bind("<ButtonPress-1>", lambda e: self.focus_set() or None)
        self.bind("<B1-Motion>", lambda e: "break")
        self.bind("<Double-Button-1>", lambda e: "break")
        self.bind("<Triple-Button-1>", lambda e: "break")
        self.bind("<MouseWheel>", self._wheel)
        self.bind("<<Paste>>", lambda e: self._paste() or "break")
        self.bind("<<Cut>>", lambda e: "break")

    def _untrace(self):
        try:
            self.var.trace_remove("write", self._tr)
        except Exception:
            pass

    # --- state <-> text
    def value(self):
        d = self.d
        return (d[0] * 10 + d[1]) * 3600 + (d[2] * 10 + d[3]) * 60 + (d[4] * 10 + d[5])

    def _set_seconds(self, sec):
        sec = max(0, min(359999, int(sec)))
        h, rem = divmod(sec, 3600)
        m, s = divmod(rem, 60)
        self.d = [h // 10, h % 10, m // 10, m % 10, s // 10, s % 10]

    def _text(self):
        d = self.d
        return f"{d[0]}{d[1]}:{d[2]}{d[3]}:{d[4]}{d[5]}"

    def _load_from_var(self):
        try:
            self._set_seconds(parse_time(self.var.get()))
        except Exception:
            self._set_seconds(0)

    def _on_var(self):
        if self._busy:
            return
        self._load_from_var()
        self._show()

    def _show(self):
        self._busy = True
        try:
            txt = self._text()
            if self.var.get() != txt:
                self.var.set(txt)
            if self.focus_get() is self:
                self._highlight()
        finally:
            self._busy = False

    def _highlight(self):
        try:
            self.selection_clear()
            if self.calc:
                self.selection_range(0, "end")
                self.icursor("end")
            else:
                i = self.pos + self.pos // 2
                self.selection_range(i, i + 1)
                self.icursor(i + 1)
        except tk.TclError:
            pass

    # --- events
    def _focus_in(self, e):
        self.calc = True
        self.after_idle(self._highlight)

    def _focus_out(self, e):
        self._set_seconds(self.value())      # carry: 00:00:90 -> 00:01:30
        self.calc = True
        self._show()
        try:
            self.selection_clear()
        except tk.TclError:
            pass

    def _click(self, e):
        idx = self.index(f"@{e.x}")
        digits_at = [0, 1, 3, 4, 6, 7]
        self.pos = min(range(6), key=lambda k: abs(digits_at[k] - (idx - 0.5)))
        self.calc = False
        self._highlight()
        return "break"

    def _bump(self, delta):
        group = self.pos // 2
        step = (3600, 60, 1)[group]
        self._set_seconds(self.value() + delta * step)
        self._show()

    def _wheel(self, e):
        self._bump(1 if e.delta > 0 else -1)
        return "break"

    def _paste(self):
        try:
            txt = self.clipboard_get().strip()
        except tk.TclError:
            return
        try:
            self._set_seconds(parse_time(txt))
        except Exception:
            m = re.fullmatch(r"\d{1,6}", txt)
            if not m:
                return
            nums = [int(c) for c in txt.zfill(6)]
            self.d = nums
            self._set_seconds(self.value())
        self._show()

    def _key(self, e):
        k, ch = e.keysym, e.char
        if k in ("Tab", "ISO_Left_Tab", "Return", "KP_Enter", "Escape"):
            return None
        ctrl = bool(e.state & 0x4)
        if ctrl and k.lower() == "v":
            self._paste()
            return "break"
        if ctrl and k.lower() in ("c", "a"):
            return None if k.lower() == "c" else "break"
        if ch and ch.isdigit():
            n = int(ch)
            if self.calc:
                self.d = self.d[1:] + [n]
            else:
                self.d[self.pos] = n
                self.pos = min(5, self.pos + 1)
        elif k == "BackSpace":
            if self.calc:
                self.d = [0] + self.d[:-1]
            else:
                self.pos = max(0, self.pos - 1)
                self.d[self.pos] = 0
        elif k == "Delete":
            if self.calc:
                self.d = [0] * 6
            else:
                self.d[self.pos] = 0
        elif k == "Left":
            self.calc = False
            self.pos = max(0, self.pos - 1)
        elif k == "Right":
            self.calc = False
            self.pos = min(5, self.pos + 1)
        elif k == "Home":
            self.calc, self.pos = False, 0
        elif k == "End":
            self.calc, self.pos = False, 5
        elif k == "Up":
            self._bump(1)
            return "break"
        elif k == "Down":
            self._bump(-1)
            return "break"
        self._show()
        return "break"

    def commit(self):
        """Carry/normalise what is typed (call before reading the value)."""
        self._set_seconds(self.value())
        self._show()
        return self.value()


def ask_text(parent, title, prompt, initial=""):
    """Small themed 'type a name' dialog. Returns the text, or None if cancelled."""
    top = tk.Toplevel(parent)
    top.title(title)
    top.configure(bg=T.PANEL)
    top.resizable(False, False)
    top.transient(parent)
    try:
        top.attributes("-topmost", True)
    except tk.TclError:
        pass
    out = {"v": None}
    tk.Label(top, text=prompt, bg=T.PANEL, fg=T.TEXT, font=F_BODY).pack(padx=18, pady=(16, 6),
                                                                      anchor="w")
    var = tk.StringVar(value=initial)
    e = entry(top, var, width=44)
    e.pack(padx=18, ipady=5, fill="x")

    def ok(*_):
        out["v"] = var.get()
        top.destroy()

    row = tk.Frame(top, bg=T.PANEL)
    row.pack(fill="x", padx=18, pady=14)
    Btn(row, "Save", ok, "primary", 90, 32).pack(side="right")
    Btn(row, "Cancel", top.destroy, "ghost", 90, 32).pack(side="right", padx=8)
    e.bind("<Return>", ok)
    top.bind("<Escape>", lambda ev: top.destroy())
    top.update_idletasks()
    try:
        x = parent.winfo_rootx() + (parent.winfo_width() - top.winfo_width()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - top.winfo_height()) // 3
        top.geometry(f"+{max(0, x)}+{max(0, y)}")
    except tk.TclError:
        pass
    e.focus_set()
    e.select_range(0, "end")
    top.grab_set()
    parent.wait_window(top)
    return out["v"]


# ------------------------------------------------------------ intro splash --
class Intro:
    """Plays the loading video (frames cut from assets/intro.mp4 by ffmpeg on first run)."""
    W, H, FPS = 720, 405, 24

    def __init__(self, root, ffmpeg, on_done):
        self.root, self.ffmpeg, self.on_done = root, ffmpeg, on_done
        self.dir = os.path.join(DATA_DIR, "intro_cache")
        self.video = asset("intro.mp4")
        self.frames = []
        self.job = None
        self.finished = False
        self.top = None
        self.t0 = 0.0
        self.img = None

    def available(self):
        return os.path.isfile(self.video) and bool(self.ffmpeg)

    def _stamp(self):
        try:
            st = os.stat(self.video)
            return f"{st.st_size}-{int(st.st_mtime)}-{self.W}x{self.H}x{self.FPS}"
        except OSError:
            return ""

    def _cache_ok(self):
        try:
            with open(os.path.join(self.dir, "ok.txt")) as f:
                return f.read().strip() == self._stamp() and \
                    any(n.endswith(".png") for n in os.listdir(self.dir))
        except OSError:
            return False

    def _extract(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        os.makedirs(self.dir, exist_ok=True)
        flags = subprocess.CREATE_NO_WINDOW if sys.platform.startswith("win") else 0
        subprocess.run([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", self.video,
                        "-vf", f"fps={self.FPS},scale={self.W}:{self.H}:flags=lanczos",
                        os.path.join(self.dir, "f_%04d.png")], creationflags=flags, timeout=120)
        subprocess.run([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", self.video,
                        "-vn", "-ac", "2", "-ar", "44100", os.path.join(self.dir, "intro.wav")],
                       creationflags=flags, timeout=120)
        with open(os.path.join(self.dir, "ok.txt"), "w") as f:
            f.write(self._stamp())

    def start(self):
        if not self.available():
            return self._finish()
        self.top = tk.Toplevel(self.root)
        self.top.withdraw()                    # show only once it is sized and painted
        self.top.overrideredirect(True)
        self.top.configure(bg="#edf0f9")
        sw, sh = self.top.winfo_screenwidth(), self.top.winfo_screenheight()
        self.top.geometry(f"{self.W}x{self.H}+{(sw - self.W) // 2}+{(sh - self.H) // 2}")
        try:
            self.top.attributes("-topmost", True)
        except tk.TclError:
            pass
        self.cv = tk.Canvas(self.top, width=self.W, height=self.H, bg="#edf0f9",
                            highlightthickness=0)
        self.cv.pack()
        self.top.update_idletasks()
        self.top.deiconify()
        for ev in ("<Button-1>", "<Key>", "<Escape>"):
            self.top.bind(ev, lambda e: self._finish())
        self.top.focus_force()
        if self._cache_ok():
            return self._play()
        self.cv.create_text(self.W / 2, self.H / 2, text="Getting ready...", fill="#6b6f7b",
                            font=("Segoe UI Semibold", 14))
        self.root.update_idletasks()
        res = {"done": False}

        def work():
            try:
                self._extract()
            except Exception:
                pass
            res["done"] = True
        threading.Thread(target=work, daemon=True).start()

        def wait():
            if self.finished:
                return
            if res["done"]:
                if self._cache_ok():
                    self._play()
                else:
                    self._finish()
            else:
                self.top.after(120, wait)
        wait()

    def _play(self):
        try:
            self.frames = sorted(n for n in os.listdir(self.dir) if n.endswith(".png"))
        except OSError:
            self.frames = []
        if not self.frames:
            return self._finish()
        wav = os.path.join(self.dir, "intro.wav")
        if winsound and os.path.isfile(wav):
            try:
                winsound.PlaySound(wav, winsound.SND_FILENAME | winsound.SND_ASYNC)
            except Exception:
                pass
        self.t0 = time.time()
        self._tick()

    def _tick(self):
        if self.finished:
            return
        i = int((time.time() - self.t0) * self.FPS)
        if i >= len(self.frames):
            return self._finish()
        try:
            self.img = tk.PhotoImage(master=self.cv, file=os.path.join(self.dir, self.frames[i]))
            self.cv.delete("all")
            self.cv.create_image(0, 0, image=self.img, anchor="nw")
            self._hud(i / max(1, len(self.frames) - 1))
        except tk.TclError:
            pass
        self.job = self.top.after(8, self._tick)

    STAGES = ((0.00, "Starting Drive Clipper..."), (0.28, "Loading download engine..."),
              (0.52, "Preparing your cuts..."), (0.76, "Almost ready..."), (0.97, "Ready"))

    def _hud(self, p):
        """Status text + progress bar under the logo, like a program loading."""
        p = max(0.0, min(1.0, p))
        txt = [s for t, s in self.STAGES if p >= t][-1]
        x0, x1, y = 90, self.W - 90, self.H - 34
        self.cv.create_text(x0, y - 16, text=txt, anchor="w", fill="#2a3560", font=F_SMALL_B)
        self.cv.create_text(x1, y - 16, text=f"{int(p * 100)}%", anchor="e", fill="#6872a0",
                            font=F_SMALL)
        self.cv.create_line(x0, y, x1, y, width=6, fill="#dbe2f4", capstyle="round")
        if p > 0.01:
            self.cv.create_line(x0, y, x0 + (x1 - x0) * p, y, width=6, fill="#2f8cff",
                                capstyle="round")

    def _finish(self):
        if self.finished:
            return
        self.finished = True
        if winsound:
            try:
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass
        try:
            if self.top:
                self.top.destroy()
        except tk.TclError:
            pass
        self.on_done()


# --------------------------------------------------------------- pin mode --
class PinPanel(tk.Frame):
    """The compact layout the window shrinks into in pin mode: always on top, so you can add
    cuts while you watch the video in your browser."""

    def __init__(self, app):
        super().__init__(app, bg=T.BG)
        self.app = app
        self._build()
        self.update_state()

    def _build(self):
        app = self.app
        c, b = make_card(self, None, pad=12)
        c.pack(fill="both", expand=True, padx=8, pady=8)
        b.grid_columnconfigure(0, weight=1)
        head = tk.Frame(b, bg=T.PANEL)
        head.grid(row=0, column=0, columnspan=2, sticky="ew")
        img = app.icon_image(24)
        if img:
            tk.Label(head, image=img, bg=T.PANEL).pack(side="left")
        tk.Label(head, text=APP_NAME, bg=T.PANEL, fg=T.TEXT, font=F_BOLD).pack(side="left", padx=8)
        Btn(head, "⤢ Open", self.close, "ghost", 70, 24, font=F_SMALL_B).pack(side="right")

        lk = tk.Frame(b, bg=T.PANEL)
        lk.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        entry(lk, app.link, width=24).pack(side="left", fill="x", expand=True, ipady=4)
        Btn(lk, "Paste", app.paste_link, "ghost", 58, 26, font=F_SMALL_B).pack(side="left",
                                                                              padx=(6, 0))
        self.info = tk.Label(b, text="", bg=T.PANEL, fg=T.DIM, font=F_SMALL, anchor="w")
        self.info.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(3, 0))

        row = tk.Frame(b, bg=T.PANEL)
        row.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self.tes = []
        for text, var in (("Start", app.start_v), ("End", app.end_v)):
            col = tk.Frame(row, bg=T.PANEL)
            col.pack(side="left", padx=(0, 10))
            tk.Label(col, text=text, bg=T.PANEL, fg=T.DIM, font=F_SMALL).pack(anchor="w")
            te = TimeEntry(col, var, width=9)
            te.pack(ipady=4, pady=(2, 0))
            te.bind("<Return>", lambda e: app.add_cut())
            self.tes.append(te)
        self.len_lbl = tk.Label(row, text="", bg=T.PANEL, fg=T.ACCENT_HI, font=F_BOLD)
        self.len_lbl.pack(side="right", anchor="s", pady=(0, 4))

        nm = entry(b, app.name_v, width=24)
        nm.grid(row=4, column=0, columnspan=2, sticky="ew", ipady=4, pady=(8, 0))
        nm.bind("<Return>", lambda e: app.add_cut())
        tk.Label(b, text="name (optional)", bg=T.PANEL, fg=T.FAINT, font=F_SMALL).grid(
            row=5, column=0, sticky="w")

        Btn(b, "+  Add cut", app.add_cut, "primary", 296, 36).grid(
            row=6, column=0, columnspan=2, pady=(6, 0))
        self.sum = tk.Label(b, text="", bg=T.PANEL, fg=T.TEXT, font=F_BOLD, anchor="w")
        self.sum.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(8, 0))

        btns = tk.Frame(b, bg=T.PANEL)
        btns.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        self.go = Btn(btns, "Download all", app.run_queue, "secondary", 132, 30)
        self.go.pack(side="left")
        self.pause = Btn(btns, "Pause", app.toggle_pause, "ghost", 74, 30)
        self.pause.pack(side="left", padx=6)
        self.cancel = Btn(btns, "Cancel", app.cancel, "ghost", 74, 30)
        self.cancel.pack(side="left")
        self.bar = tk.Canvas(b, width=296, height=8, bg=T.PANEL, highlightthickness=0)
        self.bar.grid(row=9, column=0, columnspan=2, pady=(8, 0))
        self.stat = tk.Label(b, text="", bg=T.PANEL, fg=T.DIM, font=F_SMALL, anchor="w")
        self.stat.grid(row=10, column=0, columnspan=2, sticky="ew")

    def update_state(self):
        app = self.app
        try:
            self.sum.configure(text=app.summary_text())
            self.info.configure(text=app.link_info_text())
            try:
                self.len_lbl.configure(text=fmt_dur(max(0, parse_time(app.end_v.get())
                                                        - parse_time(app.start_v.get()))))
            except Exception:
                self.len_lbl.configure(text="")
            self.go.set_enabled(not app.running)
            self.pause.set_enabled(app.running)
            self.pause.set_text("Resume" if app.paused else "Pause")
            self.cancel.set_enabled(app.running)
            self.bar.delete("all")
            rr(self.bar, 0, 0, 296, 8, 4, fill=T.RING_BG, outline="")
            pct = app.ring.pct if app.running else 0
            if pct > 0:
                rr(self.bar, 0, 0, max(8, 296 * pct / 100.0), 8, 4, fill=T.ACCENT, outline="")
            self.stat.configure(text=app.status_line())
        except tk.TclError:
            pass

    def close(self):
        self.app.close_pin()


# ------------------------------------------------------------- main window --
class UIMixin:
    # ---- look
    def _dark_title(self, win=None):
        """Colour the Windows title bar to match the app (Windows 11), instead of the system accent."""
        win = win or self
        try:
            import ctypes
            win.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
            dwm = ctypes.windll.dwmapi

            def put(attr, val):
                dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(ctypes.c_int(val)), 4)

            def colorref(hexcol):
                r, g, bl = (int(hexcol[i:i + 2], 16) for i in (1, 3, 5))
                return r | (g << 8) | (bl << 16)
            put(20, T.TITLEBAR)                    # dark / light window frame
            put(35, colorref(T.BG))                # title bar colour
            put(34, colorref(T.BG))                # border colour
            put(36, colorref(T.TEXT))              # title text colour
        except Exception:
            pass

    def icon_image(self, size):
        for n in (size, 64, 128, 32, 24):
            p = asset(f"logo_{n}.png")
            if os.path.isfile(p):
                try:
                    img = tk.PhotoImage(master=self, file=p)
                    k = max(1, round(img.width() / size))
                    if k > 1:
                        img = img.subsample(k, k)
                    self._imgs.append(img)
                    return img
                except tk.TclError:
                    continue
        return None

    def _style(self):
        st = ttk.Style(self)
        try:
            st.theme_use("clam")
        except tk.TclError:
            pass
        st.configure("Dark.TCombobox", fieldbackground=T.INPUT, background=T.INPUT,
                     foreground=T.TEXT, arrowcolor=T.ACCENT, bordercolor=T.BORDER,
                     lightcolor=T.BORDER, darkcolor=T.BORDER, selectbackground=T.INPUT,
                     selectforeground=T.TEXT, padding=5)
        st.map("Dark.TCombobox", fieldbackground=[("readonly", T.INPUT)],
               foreground=[("readonly", T.TEXT)], selectbackground=[("readonly", T.INPUT)],
               selectforeground=[("readonly", T.TEXT)])
        st.configure("Dark.Vertical.TScrollbar", background=T.SCROLL, troughcolor=T.PANEL,
                     bordercolor=T.PANEL, arrowcolor=T.PANEL, lightcolor=T.SCROLL,
                     darkcolor=T.SCROLL, gripcount=0, arrowsize=1, relief="flat")
        st.map("Dark.Vertical.TScrollbar",
               background=[("active", T.ACCENT_LO), ("pressed", T.ACCENT), ("!active", T.SCROLL)],
               lightcolor=[("active", T.ACCENT_LO), ("!active", T.SCROLL)],
               darkcolor=[("active", T.ACCENT_LO), ("!active", T.SCROLL)])
        self.option_add("*TCombobox*Listbox.background", T.INPUT)
        self.option_add("*TCombobox*Listbox.foreground", T.TEXT)
        self.option_add("*TCombobox*Listbox.selectBackground", T.ACCENT)
        self.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")

    # ---- (re)build everything; used at start and when the theme changes
    def _build_all(self):
        for w in self.winfo_children():
            if not isinstance(w, tk.Toplevel):
                w.destroy()
        self._imgs = []
        self.configure(bg=T.BG)
        try:
            from tkinter import font as _tkf
            ICON_OK[0] = "Segoe MDL2 Assets" in _tkf.families(self)
        except Exception:
            ICON_OK[0] = False
        self._style()
        self.side = tk.Frame(self, bg=T.BG)            # the top bar
        self.side.pack(side="top", fill="x")
        self.content = tk.Frame(self, bg=T.BG)
        self.content.pack(side="top", fill="both", expand=True)
        self._sidebar()
        self.page_clip = tk.Frame(self.content, bg=T.BG)
        self.page_settings = tk.Frame(self.content, bg=T.BG)
        self.page_orb = tk.Frame(self.content, bg=T.BG)
        self.pages = {"clip": self.page_clip, "orb": self.page_orb,
                      "settings": self.page_settings}
        self._build_clip()
        self._build_orb()
        self._build_settings()
        self.show_page(self.cur_page)
        self.after(60, self._dark_title)

    def _sidebar(self):
        """The top bar: logo, page pills, speed, theme, pin."""
        s = self.side
        row = tk.Frame(s, bg=T.BG)
        row.pack(fill="x", padx=26, pady=(16, 2))
        img = self.icon_image(40)
        if img:
            tk.Label(row, image=img, bg=T.BG).pack(side="left")
        tt = tk.Frame(row, bg=T.BG)
        tt.pack(side="left", padx=(10, 26))
        tk.Label(tt, text="Drive Clipper", bg=T.BG, fg=T.TEXT, font=F_TITLE).pack(anchor="w")
        tk.Label(tt, text="clips straight from Drive", bg=T.BG, fg=T.DIM,
                 font=F_SMALL).pack(anchor="w")
        self.nav_btns = {}
        for key, text, ic in (("clip", "Home", "home"), ("orb", "Mini orb", "pin"),
                              ("settings", "Settings", "settings")):
            b = Btn(row, text, command=lambda k=key: self.show_page(k), kind="nav", width=124,
                    height=38, font=F_BOLD, icon=ICONS[ic])
            b.pack(side="left", padx=3)
            self.nav_btns[key] = b
        Btn(row, "Pin", self.open_pin, "secondary", 92, 38, icon=ICONS["pin"]).pack(side="right")
        tr = tk.Frame(row, bg=T.BG)
        tr.pack(side="right", padx=18)
        tk.Label(tr, text="Dark", bg=T.BG, fg=T.DIM, font=F_SMALL).pack(side="left", padx=(0, 8))
        Toggle(tr, self.dark_v, command=self.toggle_theme).pack(side="left")
        pill = tk.Frame(row, bg=T.PILL, cursor="hand2")
        pill.pack(side="right", padx=4)
        self.pill = tk.Label(pill, text="", bg=T.PILL, fg=T.PILL_FG, font=F_BOLD, padx=16, pady=8,
                             cursor="hand2")
        self.pill.pack()
        for w in (pill, self.pill):
            w.bind("<Button-1>", lambda e: self.run_speed_test())
        self.set_pill_idle()

    def show_page(self, key):
        self.cur_page = key
        for k, p in self.pages.items():
            p.pack_forget()
        self.pages[key].pack(fill="both", expand=True, padx=22, pady=(10, 20))
        if key == "settings" and hasattr(self, "cache_lbl"):
            self.refresh_cache_lbl()
        for k, b in self.nav_btns.items():
            b.set_kind("nav_on" if k == key else "nav")

    # ---- clip page (a grid of tiles)
    def _build_clip(self):
        page = self.page_clip
        for col, wt in ((0, 11), (1, 10), (2, 10)):
            page.grid_columnconfigure(col, weight=wt, uniform="c")
        page.grid_rowconfigure(0, weight=1)
        c0 = tk.Frame(page, bg=T.BG)
        c1 = tk.Frame(page, bg=T.BG)
        c2 = tk.Frame(page, bg=T.BG)
        c0.grid(row=0, column=0, sticky="nsew", padx=(0, 7))
        c1.grid(row=0, column=1, sticky="nsew", padx=7)
        c2.grid(row=0, column=2, sticky="nsew", padx=(7, 0))

        # ---- tile: drive link
        c, b = make_card(c0, "Drive link")
        c.pack(fill="x", pady=(0, 14))
        lrow = tk.Frame(b, bg=T.TILE)
        lrow.pack(fill="x")
        ef = tk.Frame(lrow, bg=T.INPUT, highlightthickness=1, highlightbackground=T.BORDER,
                      highlightcolor=T.GRAD1)
        ef.pack(side="left", fill="x", expand=True)
        le = tk.Entry(ef, textvariable=self.link, bg=T.INPUT, fg=T.TEXT, relief="flat",
                      insertbackground=T.GRAD1, font=F_BODY, highlightthickness=0,
                      selectbackground=T.GRAD1, selectforeground="#ffffff")
        le.pack(fill="x", ipady=9, padx=12)
        Btn(lrow, "Paste", self.paste_link, "primary", 88, 38).pack(side="left", padx=(10, 0))
        stats = tk.Frame(b, bg=T.TILE)
        stats.pack(fill="x", pady=(16, 0))
        self.stat_size = self._big_stat(stats, "Size")
        self.stat_len = self._big_stat(stats, "Length")
        self.stat_rate = self._big_stat(stats, "Avg rate")
        self.link_info = tk.Label(b, text="", bg=T.TILE, fg=T.DIM, font=F_SMALL, anchor="w")
        self.link_info.pack(fill="x", pady=(8, 0))
        srow = tk.Frame(b, bg=T.TILE)
        srow.pack(fill="x", pady=(10, 0))
        Btn(srow, "Browse", lambda: self.pick_dir("save", self.folder), "secondary", 84,
            34, font=F_SMALL_B).pack(side="right")
        tk.Label(srow, text="Save to", bg=T.TILE, fg=T.DIM, font=F_SMALL).pack(side="left")
        tk.Entry(srow, textvariable=self.folder, bg=T.TILE, fg=T.TEXT, relief="flat",
                 font=F_SMALL, highlightthickness=0, insertbackground=T.ACCENT).pack(
            side="left", fill="x", expand=True, ipady=4, padx=8)
        crow = tk.Frame(b, bg=T.TILE)
        crow.pack(fill="x", pady=(8, 0))
        Btn(crow, "Clear", self.clear_cookies, "ghost", 62, 32, font=F_SMALL_B).pack(side="right")
        Btn(crow, "Refresh", self.refresh_cookies, "ghost", 74, 32,
            font=F_SMALL_B).pack(side="right", padx=(0, 6))
        Btn(crow, "Sign in", self.sign_in, "secondary", 76, 32,
            font=F_SMALL_B).pack(side="right", padx=(0, 6))
        self.chip = tk.Label(crow, text="", bg=T.TILE, font=F_SMALL, anchor="w",
                             wraplength=190, justify="left")
        self.chip.pack(side="left", fill="x", expand=True)

        # ---- tile: new cut
        c, b = make_card(c0, "New cut")
        c.pack(fill="both", expand=True)
        row = tk.Frame(b, bg=T.TILE)
        row.pack(fill="x")
        self.time_entries = []
        for text, var in (("Start", self.start_v), ("End", self.end_v)):
            col = tk.Frame(row, bg=T.TILE)
            col.pack(side="left", padx=(0, 12))
            tk.Label(col, text=text, bg=T.TILE, fg=T.DIM, font=F_SMALL).pack(anchor="w")
            te = TimeEntry(col, var, width=8)
            te.pack(ipady=7, pady=(3, 0))
            te.bind("<Return>", lambda ev: self.add_cut())
            self.time_entries.append(te)
        col = tk.Frame(row, bg=T.TILE)
        col.pack(side="left")
        tk.Label(col, text="Length", bg=T.TILE, fg=T.DIM, font=F_SMALL).pack(anchor="w")
        self.len_lbl = tk.Label(col, text="", bg=T.TILE, fg=T.TEXT, font=F_TIME, anchor="w")
        self.len_lbl.pack(anchor="w", pady=(6, 0))
        nrow = tk.Frame(b, bg=T.TILE)
        nrow.pack(fill="x", pady=(14, 0))
        nf = tk.Frame(nrow, bg=T.INPUT, highlightthickness=1, highlightbackground=T.BORDER,
                      highlightcolor=T.GRAD1)
        nf.pack(side="left", fill="x", expand=True)
        ne = tk.Entry(nf, textvariable=self.name_v, bg=T.INPUT, fg=T.TEXT, relief="flat",
                      font=F_BODY, highlightthickness=0, insertbackground=T.GRAD1)
        ne.pack(fill="x", ipady=8, padx=12)
        ne.bind("<Return>", lambda ev: self.add_cut())
        tk.Label(b, text="Name (optional) - leave empty for an automatic name", bg=T.TILE,
                 fg=T.FAINT, font=F_SMALL, anchor="w").pack(fill="x", pady=(4, 0))
        arow = tk.Frame(b, bg=T.TILE)
        arow.pack(fill="x", pady=(12, 0))
        Btn(arow, "Add cut", self.add_cut, "primary", 130, 40, icon=ICONS["add"]).pack(side="left")
        self.est_lbl = tk.Label(arow, text="", bg=T.TILE, fg=T.DIM, font=F_SMALL)
        self.est_lbl.pack(side="left", padx=14)
        self.hero_bar = tk.Canvas(b, height=34, bg=T.TILE, highlightthickness=0)
        self.hero_bar.pack(fill="x", pady=(16, 0), side="bottom")
        self.hero_bar.bind("<Configure>", lambda e: self.draw_hero_bar())
        self.start_v.trace_add("write", lambda *a: self._cut_changed())
        self.end_v.trace_add("write", lambda *a: self._cut_changed())

        # ---- tile: cuts
        c, b = make_card(c1, "My cuts")
        c.pack(fill="both", expand=True)
        top = tk.Frame(b, bg=T.TILE)
        top.pack(fill="x")
        self.q_sum = tk.Label(top, text="", bg=T.TILE, fg=T.DIM, font=F_SMALL)
        self.q_sum.pack(side="left")
        self.q_count = tk.Label(top, text="", bg=T.TILE, fg=T.DIM, font=F_SMALL)
        self.q_count.pack(side="right")
        btns = tk.Frame(b, bg=T.TILE)
        btns.pack(side="bottom", fill="x", pady=(10, 0))
        btns2 = tk.Frame(b, bg=T.TILE)
        btns2.pack(side="bottom", fill="x", pady=(10, 0))
        self.qframe = ScrollFrame(b, height=150)
        self.qframe.pack(fill="both", expand=True, pady=(8, 0))
        self.go_btn = Btn(btns, "Download all", self.run_queue, "primary", 152, 42)
        self.go_btn.pack(side="left")
        self.pause_btn = Btn(btns, "Pause", self.toggle_pause, "secondary", 88, 42)
        self.pause_btn.pack(side="left", padx=8)
        self.cancel_btn = Btn(btns, "Cancel", self.cancel, "ghost", 88, 42)
        self.cancel_btn.pack(side="left")
        Btn(btns2, "Clear done", self.clear_done, "ghost", 100, 34, font=F_SMALL_B).pack(side="left")
        Btn(btns2, "Open folder", self.open_folder, "ghost", 104, 34,
            font=F_SMALL_B).pack(side="left", padx=8)

        # ---- tile: progress
        c, b = make_card(c2, "Progress")
        c.pack(fill="x", pady=(0, 14))
        self.gif_canvas = tk.Canvas(b, width=340, height=110, bg=T.CANVAS, highlightthickness=0)
        self.gif_canvas.pack(fill="x")
        self.gif = GifPlayer(self.gif_canvas, 340, 110)
        self.gif_canvas.bind("<Configure>", self._gif_fit)
        self.draw_idle_canvas()
        info = tk.Frame(b, bg=T.TILE)
        info.pack(fill="x", pady=(12, 0))
        self.ring = Ring(info, 124)
        self.ring.pack(side="left")
        stt = tk.Frame(info, bg=T.TILE)
        stt.pack(side="left", fill="both", expand=True, padx=(10, 0))
        self.st_cut = self._stat(stt, "Cut", "idle")
        self.st_speed = self._stat(stt, "Speed", "-")
        self.st_avg = self._stat(stt, "Avg / peak", "-")
        self.st_fetch = self._stat(stt, "Fetched", "0 B")
        self.st_eta = self._stat(stt, "ETA", "-")

        # ---- tile: live
        c, b = make_card(c2, "Live")
        c.pack(fill="x", pady=(0, 14))
        self.bars = SpeedBars(b, 300, 58, 36)
        self.bars.pack(fill="x")
        crow2 = tk.Frame(b, bg=T.TILE)
        crow2.pack(fill="x", pady=(10, 0))
        tk.Label(crow2, text="Connections", bg=T.TILE, fg=T.DIM, font=F_SMALL).pack(side="left")
        self.conn_lbl = tk.Label(crow2, text="", bg=T.TILE, fg=T.DIM, font=F_SMALL)
        self.conn_lbl.pack(side="right")
        self.conn_bars = ConnBars(b, 300, 24)
        self.conn_bars.pack(fill="x", pady=(5, 0))

        # ---- tile: log
        c, b = make_card(c2, "Log")
        c.pack(fill="both", expand=True)
        self.logbox = tk.Text(b, height=4, wrap="word", state="disabled", bg=T.CANVAS,
                              fg=T.LOG_FG, font=F_MONO, relief="flat", highlightthickness=0,
                              padx=8, pady=6)
        self.logbox.pack(fill="both", expand=True)
        self.logbox.configure(state="normal")
        self.logbox.insert("end", "\n".join(self.log_lines[-300:]) + ("\n" if self.log_lines else ""))
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def _gif_fit(self, e):
        self.gif.resize(e.width, e.height)
        if not self.running or self.paused:
            self.draw_idle_canvas()

    def _big_stat(self, parent, name):
        col = tk.Frame(parent, bg=T.TILE)
        col.pack(side="left", expand=True, fill="x")
        v = tk.Label(col, text="-", bg=T.TILE, fg=T.TEXT, font=F_BIG)
        v.pack()
        tk.Label(col, text=name, bg=T.TILE, fg=T.DIM, font=F_SMALL).pack()
        return v

    def draw_hero_bar(self):
        try:
            c = self.hero_bar
            c.delete("all")
            w = max(40, c.winfo_width())
            p = max(0.0, min(100.0, getattr(self, "ring_pct", 0)))
            c.create_text(2, 8, text="Overall progress", anchor="w", fill=T.TEXT, font=F_BOLD)
            c.create_text(w - 2, 8, text=f"{int(p)}%", anchor="e", fill=T.TEXT, font=F_BOLD)
            pill_flat(c, 0, 22, w, 32, T.RING_BG)
            if p > 0:
                pill_grad(c, 0, 22, max(12, w * p / 100.0), 32, T.GRAD1, T.GRAD2)
        except (tk.TclError, AttributeError):
            pass

    def _stat(self, parent, name, val):
        row = tk.Frame(parent, bg=T.TILE)
        row.pack(fill="x", pady=2)
        tk.Label(row, text=name, bg=T.TILE, fg=T.DIM, font=F_SMALL, width=9,
                 anchor="w").pack(side="left")
        v = tk.Label(row, text=val, bg=T.TILE, fg=T.TEXT, font=F_BOLD, anchor="w")
        v.pack(side="left")
        return v

    def draw_idle_canvas(self):
        c = self.gif_canvas
        c.delete("idle")
        cx = max(150, c.winfo_width() // 2)
        c.create_text(cx, 44, text="Standing by", fill=T.DIM, font=F_HEAD, tags="idle")
        c.create_text(cx, 70, text="your animation plays here while cutting", fill=T.FAINT,
                      font=F_SMALL, tags="idle")

    # ---- settings page
    def _build_settings(self):
        sf = ScrollFrame(self.page_settings, height=300, bg=T.BG)
        sf.pack(fill="both", expand=True)
        page = sf.inner
        page.grid_columnconfigure(0, weight=1, uniform="s")
        page.grid_columnconfigure(1, weight=1, uniform="s")
        left = tk.Frame(page, bg=T.BG)
        right = tk.Frame(page, bg=T.BG)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        right.grid(row=0, column=1, sticky="nsew", padx=(10, 0))

        c, b = make_card(left, "Google sign-in")
        c.pack(fill="x", pady=(0, 12))
        self.set_chip = tk.Label(b, text="", bg=T.PANEL, font=F_SMALL, anchor="w", justify="left",
                                 wraplength=400)
        self.set_chip.pack(fill="x")
        br = tk.Frame(b, bg=T.PANEL)
        br.pack(fill="x", pady=(10, 4))
        Btn(br, "Sign in & save", self.sign_in, "primary", 124, 32).pack(side="left")
        Btn(br, "Refresh now", self.refresh_cookies, "secondary", 104, 32).pack(side="left", padx=8)
        Btn(br, "Clear cookies", self.clear_cookies, "ghost", 104, 32).pack(side="left")
        self._toggle_row(b, "Refresh automatically before downloads", None, self.auto_refresh)
        self.browser_lbl = label(b, "", dim=True, font=F_SMALL, wraplength=400, justify="left",
                                 anchor="w")
        self.browser_lbl.pack(fill="x", pady=(2, 0))
        label(b, "Sign in once in the window the tool opens. It uses its own private profile "
                 "(folder: cookies) and never touches your normal browser. Cookies stay on this PC.",
              dim=True, font=F_SMALL, wraplength=400, justify="left", anchor="w").pack(
            fill="x", pady=(6, 0))

        c, b = make_card(left, "Downloads")
        c.pack(fill="x", pady=(0, 12))
        r = tk.Frame(b, bg=T.PANEL)
        r.pack(fill="x", pady=3)
        t = tk.Frame(r, bg=T.PANEL)
        t.pack(side="left")
        label(t, "Connections").pack(anchor="w")
        label(t, "Like a download manager: more connections = faster, up to what your line "
                 "and Drive allow.", dim=True, font=F_SMALL, wraplength=290,
              justify="left", anchor="w").pack(anchor="w")
        ttk.Combobox(r, textvariable=self.conns_v, values=[str(i) for i in (1, 2, 4, 6, 8, 12, 16)],
                     width=5, state="readonly", style="Dark.TCombobox").pack(side="right")
        r = tk.Frame(b, bg=T.PANEL)
        r.pack(fill="x", pady=(6, 0))
        label(r, "File format").pack(side="left")
        ttk.Combobox(r, textvariable=self.fmt, values=("mkv", "mp4"), width=7, state="readonly",
                     style="Dark.TCombobox").pack(side="right")
        self._toggle_row(b, "Frame-accurate cuts", "Slower: re-encodes so the cut starts exactly "
                         "where you say.", self.precise)
        self._toggle_row(b, "Open folder when finished", None, self.open_done)

        c, b = make_card(left, "Resume & cache")
        c.pack(fill="x", pady=(0, 12))
        self._toggle_row(b, "Keep downloaded pieces to resume",
                         "If you close the tool or it crashes mid-cut, the next try carries on "
                         "instead of starting over.", self.cache_on)
        self.cache_lbl = label(b, "", dim=True, font=F_SMALL, wraplength=400, justify="left",
                               anchor="w")
        self.cache_lbl.pack(fill="x", pady=(6, 0))
        cr = tk.Frame(b, bg=T.PANEL)
        cr.pack(fill="x", pady=(10, 0))
        Btn(cr, "Open cache folder", self.open_cache, "secondary", 150, 34).pack(side="left")
        Btn(cr, "Clear cache", self.clear_cache_ui, "ghost", 110, 34).pack(side="left", padx=8)
        self.refresh_cache_lbl()

        c, b = make_card(left, "Folders & files")
        c.pack(fill="x")
        b.grid_columnconfigure(0, weight=1)
        rows = (
            ("Save folder", self.folder, lambda: self.pick_dir("save", self.folder)),
            ("Cookies file override (advanced, blank = use sign-in above)", self.cookies,
             lambda: self.pick_file("cookies", self.cookies,
                                    [("cookies", "*.txt"), ("all", "*.*")])),
            ("ffmpeg (blank = auto)", self.ffmpeg_v, lambda: self.pick_file(
                "ffmpeg", self.ffmpeg_v, [("ffmpeg", "ffmpeg*.exe"), ("all", "*.*")])),
        )
        for i, (text, var, cmd) in enumerate(rows):
            label(b, text, dim=True, font=F_SMALL).grid(row=i * 2, column=0, columnspan=3,
                                                         sticky="w", pady=(6, 0))
            entry(b, var).grid(row=i * 2 + 1, column=0, columnspan=2, sticky="ew", ipady=5,
                               padx=(0, 8))
            Btn(b, "Browse", cmd, "ghost", 74, 30).grid(row=i * 2 + 1, column=2)

        c, b = make_card(right, "Appearance")
        c.pack(fill="x", pady=(0, 12))
        self._toggle_row(b, "Dark mode", "Off = light mode.", self.dark_v, command=self.toggle_theme)
        self._toggle_row(b, "Play the intro when the app opens",
                         "Click or press a key to skip it.", self.intro_v)

        c, b = make_card(right, "Sound")
        c.pack(fill="x", pady=(0, 12))
        self._toggle_row(b, "Sound effects", "Start, cut done, all done, error.", self.sfx_on)
        self._toggle_row(b, "Button click sounds", None, self.sfx_clicks)
        r = tk.Frame(b, bg=T.PANEL)
        r.pack(fill="x", pady=(8, 0))
        for text, name in (("Start", "start"), ("Done", "done"), ("Error", "error")):
            Btn(r, text, lambda n=name: self.sfx.play(n), "ghost", 70, 28).pack(side="left",
                                                                              padx=(0, 6))
        if not winsound:
            label(b, "Sounds play on Windows only.", dim=True, font=F_SMALL).pack(anchor="w",
                                                                                 pady=(8, 0))

        c, b = make_card(right, "Animation")
        c.pack(fill="x", pady=(0, 12))
        self._toggle_row(b, "Show GIF while working", None, self.gif_on, command=self.load_gif)
        label(b, "GIF file (blank = the built-in one)", dim=True,
              font=F_SMALL).pack(anchor="w", pady=(8, 0))
        r = tk.Frame(b, bg=T.PANEL)
        r.pack(fill="x", pady=(2, 0))
        entry(r, self.gif_path).pack(side="left", fill="x", expand=True, ipady=5)
        Btn(r, "Browse", lambda: self.pick_file("gif", self.gif_path, [("GIF", "*.gif")],
                                                after=self.load_gif), "ghost", 74, 30).pack(
            side="left", padx=(8, 0))

        c, b = make_card(right, "Network")
        c.pack(fill="x")
        r = tk.Frame(b, bg=T.PANEL)
        r.pack(fill="x")
        Btn(r, "Test internet speed", self.run_speed_test, "secondary", 170, 34).pack(side="left")
        self.speed_lbl = tk.Label(r, text=self._last_speed_text(), bg=T.PANEL, fg=T.ACCENT_HI,
                                  font=F_BOLD)
        self.speed_lbl.pack(side="left", padx=12)
        label(b, "The test downloads about 25 MB from Cloudflare. While cutting, the speed meter "
                 "shows the real Drive speed instead.", dim=True, font=F_SMALL,
              wraplength=400, justify="left", anchor="w").pack(anchor="w", pady=(8, 0))
        label(b, "Live PC speed when idle: " + ("on" if psutil else
                                                "off  (pip install psutil to enable)"),
              dim=True, font=F_SMALL).pack(anchor="w", pady=(4, 0))

    def _toggle_row(self, parent, text, desc, var, command=None):
        r = tk.Frame(parent, bg=T.PANEL)
        r.pack(fill="x", pady=5)
        t = tk.Frame(r, bg=T.PANEL)
        t.pack(side="left", fill="x", expand=True)
        label(t, text).pack(anchor="w")
        if desc:
            label(t, desc, dim=True, font=F_SMALL).pack(anchor="w")
        Toggle(r, var, command).pack(side="right")


# ------------------------------------------------------------- mini orb --
ORB_KEY = "#010203"            # this colour is see-through on Windows
ORB_COLORS = {                 # name -> (label, ring start, ring end)
    "violet": ("Blue-violet", "#2f9bff", "#a23cff"),
    "blue": ("Blue", "#2f8cff", "#6fc0ff"),
    "green": ("Green", "#19b36b", "#8af2c0"),
    "sunset": ("Sunset", "#ffb84a", "#ff5d7a"),
    "white": ("White", "#e8edff", "#ffffff"),
}
ORB_BODY = {"dark": ("#0f1730", "#26376a", "#ffffff"),
            "light": ("#f4f6fd", "#d6ddf0", "#141a33"),
            "none": (None, "#3a4a78", "#ffffff")}
ORB_ACTIONS = [("none", "Do nothing"), ("restore", "Open the tool"), ("pause", "Pause / Resume"),
               ("start", "Start downloads"), ("cancel", "Cancel downloads"),
               ("folder", "Open save folder"), ("menu", "Show menu"), ("pin", "Open pin mode"),
               ("opacity+", "More solid"), ("opacity-", "More see-through"),
               ("size+", "Bigger"), ("size-", "Smaller")]
ORB_EVENTS = [("click", "Left click"), ("double", "Double click"), ("right", "Right click"),
              ("middle", "Middle click"), ("wheel_up", "Wheel up"), ("wheel_down", "Wheel down")]


def work_area(win):
    """(left, top, right, bottom) of the screen minus the taskbar."""
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    if sys.platform.startswith("win"):
        try:
            import ctypes
            from ctypes import wintypes
            rc = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rc), 0):
                return rc.left, rc.top, rc.right, rc.bottom
        except Exception:
            pass
    return 0, 0, sw, sh - 48


def orb_geometry(win, mode, size):
    """Width, height and default position for the orb."""
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    l, t, r, b = work_area(win)
    if mode == "circle":
        return size, size, r - size - 28, b - size - 28
    h = int(28 + (size - 64) * 20 / 116)
    h = max(28, min(48, h))
    w = int(h * 8)
    tb = max(sh - b, 0) or 48                  # taskbar height (bottom taskbar)
    y = b + (tb - h) // 2 if sh - b > 0 else sh - h - 4
    x = r - w - 330                            # leave room for the clock and tray icons
    return w, h, max(0, x), y


def orb_render(cv, app, mode, w, h, st, key, logo=None):
    """Draw the orb (circle or taskbar bar) on a canvas. Shared by the real orb and the preview."""
    cfg = app.cfg
    _, c1, c2 = ORB_COLORS.get(cfg.get("orb_color"), ORB_COLORS["violet"])
    body, track, fg = ORB_BODY.get(cfg.get("orb_bg"), ORB_BODY["dark"])
    pct = int(max(0, min(100, st["pct"])))
    which = cfg.get("orb_text")
    idle = not st["running"] and not st["done"]
    cv.delete("all")
    cv._keep = []
    fam = F_BIG[0]
    if mode == "circle":
        size = min(w, h)
        band = max(4, int(size * int(cfg.get("orb_thick")) / 100.0))
        pad = band // 2 + 2
        inner = body or key
        if body:
            img = disc_image(size - 2, body, key)
            cv.create_image(1, 1, image=img, anchor="nw")
        cv.create_image(0, 0, image=ring_image(size, pct if not idle else 0, track, c1, c2, key,
                                               band, pad, inner_bg=inner), anchor="nw")
        cx = cy = size / 2.0
        big = max(10, int(size * 0.21))
        small = max(7, int(size * 0.095))
        if idle or which == "logo" or st["done"] and which == "logo":
            if logo:
                cv.create_image(cx, cy, image=logo)
        elif st["done"]:
            cv.create_text(cx, cy, text="✓", fill=fg, font=(fam, big))
            cv.create_text(cx, cy + big * 0.95, text="done", fill=fg, font=(F_SMALL[0], small))
        else:
            if which == "speed":
                main, sub = st["speed_num"], st["speed_unit"]
            elif which == "eta":
                main, sub = st["eta"], "left"
            else:
                main, sub = f"{pct}%", ("paused" if st["paused"] else st["speed_txt"])
            cv.create_text(cx, cy - small * 0.5, text=main, fill=fg, font=(fam, big))
            cv.create_text(cx, cy + big * 0.8, text=sub, fill=fg, font=(F_SMALL[0], small))
    else:
        bodycol = body or "#0f1730"
        cv.create_image(0, 0, image=capsule_image(w, h, bodycol, bodycol, key,
                                                  border=track), anchor="nw")
        rs = h - 8
        band = max(3, int(rs * 0.14))
        cv.create_image(4, 4, image=ring_image(rs, pct if not idle else 0, track, c1, c2, bodycol,
                                               band, band // 2 + 1), anchor="nw")
        if idle and logo:
            cv.create_image(4 + rs / 2.0, 4 + rs / 2.0, image=logo)
        ts = max(9, int(h * 0.36))
        if st["done"]:
            txt = "Done"
        elif idle:
            txt = "Drive Clipper"
        else:
            txt = f"{pct}%"
        cv.create_text(rs + 14, h / 2.0, text=txt, anchor="w", fill=fg, font=(fam, ts))
        if st["running"]:
            sub = "paused" if st["paused"] else f"{st['speed_txt']}  ·  {st['eta']}"
            cv.create_text(w - 14, h / 2.0, text=sub, anchor="e", fill=fg,
                           font=(F_SMALL[0], max(8, int(h * 0.28))))


class Orb(tk.Toplevel):
    """A small always-on-top window that shows the download progress while the tool is minimized."""

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.overrideredirect(True)
        self.configure(bg=ORB_KEY)
        try:
            self.attributes("-topmost", True)
            self.attributes("-transparentcolor", ORB_KEY)
        except tk.TclError:
            pass
        self.cv = tk.Canvas(self, bg=ORB_KEY, highlightthickness=0, bd=0)
        self.cv.pack(fill="both", expand=True)
        self._drag = None
        self._moved = False
        self._clicks = 0
        self._timer = None
        self._last = None
        self._logo = None
        c = self.cv
        c.bind("<ButtonPress-1>", self._press)
        c.bind("<B1-Motion>", self._motion)
        c.bind("<ButtonRelease-1>", self._release)
        c.bind("<Button-3>", lambda e: app.orb_action(app.orb_act("right")))
        c.bind("<Button-2>", lambda e: app.orb_action(app.orb_act("middle")))
        c.bind("<MouseWheel>", lambda e: app.orb_action(
            app.orb_act("wheel_up" if e.delta > 0 else "wheel_down")))
        self.apply()

    # ---- placement / look
    def apply(self):
        app = self.app
        mode = app.cfg.get("orb_mode")
        size = int(app.cfg.get("orb_size"))
        w, h, x, y = orb_geometry(self, mode, size)
        pos = app.cfg.get("orb_pos")
        if mode == "circle" and pos:
            try:
                px, py = [int(v) for v in pos.split(",")]
                x, y = px, py
            except ValueError:
                pass
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        x = max(0, min(x, sw - w))
        y = max(0, min(y, sh - h))
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.w, self.h = w, h
        try:
            self.attributes("-alpha", max(0.2, min(1.0, int(app.cfg.get("orb_opacity")) / 100.0)))
        except tk.TclError:
            pass
        self._logo = app.icon_image(max(16, int((min(w, h) - 8) * 0.5)))
        self._last = None
        self.update_state()

    def update_state(self):
        st = self.app.orb_state()
        sig = (tuple(sorted(st.items())), self.app.cfg.get("orb_color"),
               self.app.cfg.get("orb_text"), self.app.cfg.get("orb_bg"),
               self.app.cfg.get("orb_thick"), self.app.cfg.get("orb_mode"), self.w, self.h)
        if sig == self._last:
            return
        self._last = sig
        orb_render(self.cv, self.app, self.app.cfg.get("orb_mode"), self.w, self.h, st, ORB_KEY,
                   self._logo)

    # ---- mouse
    def _press(self, e):
        self._drag = (e.x_root - self.winfo_x(), e.y_root - self.winfo_y())
        self._moved = False

    def _motion(self, e):
        if not self._drag or self.app.cfg.get("orb_mode") != "circle":
            return
        nx, ny = e.x_root - self._drag[0], e.y_root - self._drag[1]
        if abs(nx - self.winfo_x()) + abs(ny - self.winfo_y()) > 3:
            self._moved = True
        if self._moved:
            self.geometry(f"+{nx}+{ny}")

    def _release(self, e):
        if self._moved:
            self.app.cfg.set("orb_pos", f"{self.winfo_x()},{self.winfo_y()}")
            self.app.cfg.save()
            return
        self._clicks += 1
        if self._timer:
            self.after_cancel(self._timer)
        self._timer = self.after(260, self._fire)

    def _fire(self):
        n, self._clicks, self._timer = self._clicks, 0, None
        self.app.orb_action(self.app.orb_act("double" if n >= 2 else "click"))


class OrbMixin:
    # ---- settings values
    def _orb_vars(self):
        c = self.cfg
        self.orb_on_v = tk.BooleanVar(value=c.get("orb_on"))
        self.orb_mode_v = tk.StringVar(value=c.get("orb_mode"))
        self.orb_size_v = tk.IntVar(value=int(c.get("orb_size")))
        self.orb_op_v = tk.IntVar(value=int(c.get("orb_opacity")))
        self.orb_thick_v = tk.IntVar(value=int(c.get("orb_thick")))
        self.orb_text_v = tk.StringVar(value=c.get("orb_text"))
        self.orb_color_v = tk.StringVar(value=c.get("orb_color"))
        self.orb_bg_v = tk.StringVar(value=c.get("orb_bg"))
        for key, var in (("orb_on", self.orb_on_v), ("orb_mode", self.orb_mode_v),
                         ("orb_size", self.orb_size_v), ("orb_opacity", self.orb_op_v),
                         ("orb_thick", self.orb_thick_v), ("orb_text", self.orb_text_v),
                         ("orb_color", self.orb_color_v), ("orb_bg", self.orb_bg_v)):
            var.trace_add("write", lambda *a, k=key, v=var: self._orb_changed(k, v))

    def _orb_changed(self, key, var):
        try:
            self.cfg.set(key, var.get())
        except tk.TclError:
            return
        self.cfg.save()
        self.orb_apply()

    def orb_act(self, ev):
        return self.cfg.get("orb_actions", {}).get(ev, "none")

    # ---- page
    def _build_orb(self):
        page = self.page_orb
        for col in range(3):
            page.grid_columnconfigure(col, weight=1, uniform="o")
        page.grid_rowconfigure(0, weight=1)

        # tile 1: general
        c, b = make_card(page, "Mini orb")
        c.grid(row=0, column=0, sticky="nsew", padx=(0, 7))
        label(b, "When you minimize the tool, a small window stays on top and shows the "
                 "download progress.", dim=True, font=F_SMALL, wraplength=330, justify="left",
              anchor="w").pack(anchor="w", pady=(0, 8))
        self._toggle_row(b, "Show it when minimized", "", self.orb_on_v)
        label(b, "Shape", dim=True, font=F_SMALL).pack(anchor="w", pady=(10, 4))
        self._seg(b, self.orb_mode_v, (("circle", "Floating circle"), ("bar", "On the taskbar")))
        self._slider_row(b, "Size", self.orb_size_v, 64, 180, lambda v: f"{v}")
        self._slider_row(b, "Opacity", self.orb_op_v, 30, 100, lambda v: f"{v}%")
        self._slider_row(b, "Ring thickness", self.orb_thick_v, 6, 18, lambda v: f"{v}")
        Btn(b, "Preview for 8 seconds", self.orb_preview, "primary", 200, 40).pack(
            anchor="w", pady=(18, 0))

        # tile 2: design
        c, b = make_card(page, "Design")
        c.grid(row=0, column=1, sticky="nsew", padx=7)
        self.orb_prev = tk.Canvas(b, width=300, height=170, bg=T.CANVAS, highlightthickness=0)
        self.orb_prev.pack(fill="x")
        label(b, "Centre shows", dim=True, font=F_SMALL).pack(anchor="w", pady=(12, 4))
        self._seg(b, self.orb_text_v, (("percent", "Percent"), ("speed", "Speed"),
                                       ("eta", "ETA"), ("logo", "Logo")), w=70)
        label(b, "Colour", dim=True, font=F_SMALL).pack(anchor="w", pady=(12, 4))
        sw = tk.Frame(b, bg=T.TILE)
        sw.pack(anchor="w")
        self._swatches = {}
        for key, (name, c1, c2) in ORB_COLORS.items():
            cv = tk.Canvas(sw, width=40, height=40, bg=T.TILE, highlightthickness=0, cursor="hand2")
            cv.pack(side="left", padx=(0, 8))
            cv.bind("<Button-1>", lambda e, k=key: self.orb_color_v.set(k))
            self._swatches[key] = cv
        self.orb_color_v.trace_add("write", lambda *a: self._draw_swatches())
        label(b, "Background", dim=True, font=F_SMALL).pack(anchor="w", pady=(12, 4))
        self._seg(b, self.orb_bg_v, (("dark", "Dark"), ("light", "Light"), ("none", "Ring only")),
                  w=92)
        self._draw_swatches()

        # tile 3: mouse
        c, b = make_card(page, "Mouse")
        c.grid(row=0, column=2, sticky="nsew", padx=(7, 0))
        label(b, "Choose what each click or wheel turn does on the orb. Drag the circle to move it.",
              dim=True, font=F_SMALL, wraplength=330, justify="left", anchor="w").pack(
            anchor="w", pady=(0, 8))
        names = [n for _, n in ORB_ACTIONS]
        self._orb_combos = {}
        for ev, evname in ORB_EVENTS:
            r = tk.Frame(b, bg=T.TILE)
            r.pack(fill="x", pady=5)
            label(r, evname).pack(side="left")
            cb = ttk.Combobox(r, values=names, width=17, state="readonly", style="Dark.TCombobox")
            cb.pack(side="right")
            cur = self.orb_act(ev)
            cb.set(dict(ORB_ACTIONS).get(cur, "Do nothing"))
            cb.bind("<<ComboboxSelected>>", lambda e, k=ev, w=cb: self._orb_set_action(k, w))
            self._orb_combos[ev] = cb
        label(b, "On the taskbar bar, the wheel and clicks work the same; only dragging is off.",
              dim=True, font=F_SMALL, wraplength=330, justify="left", anchor="w").pack(
            anchor="w", pady=(10, 0))
        self._draw_orb_preview()

    def _seg(self, parent, var, options, w=None):
        row = tk.Frame(parent, bg=T.TILE)
        row.pack(anchor="w")
        btns = {}

        def refresh(*a):
            for k, bt in btns.items():
                try:
                    bt.set_kind("nav_on" if var.get() == k else "secondary")
                except tk.TclError:
                    pass
        for key, text in options:
            bw = w or 150
            bt = Btn(row, text, lambda k=key: var.set(k), "secondary", bw, 36, font=F_SMALL_B)
            bt.pack(side="left", padx=(0, 6))
            btns[key] = bt
        var.trace_add("write", refresh)
        refresh()

    def _slider_row(self, parent, text, var, lo, hi, fmt):
        r = tk.Frame(parent, bg=T.TILE)
        r.pack(fill="x", pady=(14, 0))
        label(r, text, dim=True, font=F_SMALL).pack(anchor="w")
        Slider(r, var, lo, hi, width=300, fmt=fmt).pack(anchor="w")

    def _draw_swatches(self):
        for key, cv in self._swatches.items():
            try:
                cv.delete("all")
                _, c1, c2 = ORB_COLORS[key]
                if self.orb_color_v.get() == key:
                    cv.create_image(0, 0, image=ring_image(40, 100, T.TEXT, T.TEXT, T.TEXT,
                                                           T.TILE, 3, 2), anchor="nw")
                cv.create_image(6, 6, image=capsule_image(28, 28, c1, c2, T.TILE
                                                          if self.orb_color_v.get() != key
                                                          else T.TILE, border=None),
                                anchor="nw")
            except tk.TclError:
                pass

    def _orb_set_action(self, ev, widget):
        label_to_key = {n: k for k, n in ORB_ACTIONS}
        acts = dict(self.cfg.get("orb_actions", {}))
        acts[ev] = label_to_key.get(widget.get(), "none")
        self.cfg.set("orb_actions", acts)
        self.cfg.save()

    def _draw_orb_preview(self):
        try:
            cv = self.orb_prev
            cv.delete("all")
        except (tk.TclError, AttributeError):
            return
        st = dict(pct=62, running=True, paused=False, done=False, speed_txt="3.0 MB/s",
                  speed_num="3.0", speed_unit="MB/s", eta="0:08")
        mode = self.cfg.get("orb_mode")
        size = int(self.cfg.get("orb_size"))
        w, h, _, _ = orb_geometry(self, mode, size)
        if mode == "circle":
            k = min(1.0, 150.0 / max(1, size))
            w = h = int(size * k)
        else:
            k = min(1.0, 280.0 / w)
            w, h = int(w * k), int(h * k)
        tmp = tk.Canvas(cv, width=w, height=h, bg=T.CANVAS, highlightthickness=0)
        cv.create_window(150, 85, window=tmp)
        orb_render(tmp, self, mode, w, h, st, T.CANVAS, self.icon_image(max(16, int(min(w, h) * .45))))

    # ---- show / hide / update
    def orb_state(self):
        sp = getattr(self, "speed", 0.0) or 0.0
        txt = f"{sp / 1e6:.1f} MB/s"
        try:
            eta = self.st_eta.cget("text")
        except (tk.TclError, AttributeError):
            eta = "-"
        done = (not self.running) and self.ring_sub == "all done"
        return dict(pct=int(self.ring_pct), running=bool(self.running), paused=bool(self.paused),
                    done=done, speed_txt=txt, speed_num=f"{sp / 1e6:.1f}", speed_unit="MB/s",
                    eta=eta if eta not in ("", "-", "…") else "…")

    def orb_apply(self):
        if getattr(self, "orb", None):
            try:
                self.orb.apply()
            except tk.TclError:
                self.orb = None
        self._draw_orb_preview()

    def orb_update(self):
        if getattr(self, "orb", None):
            try:
                self.orb.update_state()
            except tk.TclError:
                self.orb = None

    def orb_show(self):
        if getattr(self, "orb", None):
            return
        self.orb = Orb(self)

    def orb_hide(self):
        o = getattr(self, "orb", None)
        self.orb = None
        if o:
            try:
                o.destroy()
            except tk.TclError:
                pass

    def orb_preview(self):
        self.orb_hide()
        self.orb_show()
        self._orb_preview_on = True
        self.after(8000, self._orb_preview_end)

    def _orb_preview_end(self):
        if getattr(self, "_orb_preview_on", False):
            self._orb_preview_on = False
            if self.state() != "iconic":
                self.orb_hide()

    def _on_unmap(self, e):
        if e.widget is self:
            self.after(150, self._maybe_orb)

    def _maybe_orb(self):
        if self.cfg.get("orb_on") and self.state() == "iconic":
            self.orb_show()

    def _on_map(self, e):
        if e.widget is self and not getattr(self, "_orb_preview_on", False):
            self.orb_hide()

    # ---- actions
    def orb_restore(self):
        self.orb_hide()
        try:
            self.deiconify()
            self.lift()
            self.focus_force()
        except tk.TclError:
            pass

    def orb_action(self, key):
        if key == "restore":
            self.orb_restore()
        elif key == "pause":
            if self.running:
                self.toggle_pause()
        elif key == "start":
            if not self.running:
                self.run_queue()
        elif key == "cancel":
            if self.running:
                self.cancel()
        elif key == "folder":
            self.open_folder()
        elif key == "pin":
            self.orb_restore()
            self.open_pin()
        elif key in ("opacity+", "opacity-"):
            v = int(self.cfg.get("orb_opacity")) + (10 if key == "opacity+" else -10)
            self.orb_op_v.set(max(30, min(100, v)))
        elif key in ("size+", "size-"):
            v = int(self.cfg.get("orb_size")) + (12 if key == "size+" else -12)
            self.orb_size_v.set(max(64, min(180, v)))
        elif key == "menu":
            self._orb_menu()

    def _orb_menu(self):
        o = self.orb
        if not o:
            return
        m = tk.Menu(o, tearoff=0, bg=T.TILE, fg=T.TEXT, activebackground=T.GRAD1,
                    activeforeground="#ffffff", bd=0, font=F_BODY)
        m.add_command(label="Open Drive Clipper", command=self.orb_restore)
        if self.running:
            m.add_command(label="Resume" if self.paused else "Pause", command=self.toggle_pause)
            m.add_command(label="Cancel downloads", command=self.cancel)
        else:
            m.add_command(label="Start downloads", command=self.run_queue)
        m.add_command(label="Open save folder", command=self.open_folder)
        m.add_separator()
        m.add_command(label="Hide the orb", command=self.orb_hide)
        x, y = o.winfo_pointerxy()
        m.tk_popup(x, y)


# ------------------------------------------------------------------ logic --
class LogicMixin:
    # ---- variables
    def _vars(self):
        c = self.cfg
        self.link = tk.StringVar(value=c.get("last_link", ""))
        self.start_v = tk.StringVar(value="00:00:00")
        self.end_v = tk.StringVar(value="00:01:00")
        self.name_v = tk.StringVar()
        self.folder = tk.StringVar(value=c.get("save_folder"))
        old = c.get("cookies") or ""
        if os.path.basename(old).lower() == "cookies.txt" and \
                os.path.normcase(os.path.dirname(old)) == os.path.normcase(APP_DIR):
            old = ""                      # the old hand-exported file; the tool manages its own now
            c.set("cookies", "")
        self.cookies = tk.StringVar(value=old)         # manual override (advanced)
        self.auto_refresh = tk.BooleanVar(value=c.get("auto_refresh"))
        self.ffmpeg_v = tk.StringVar(value=c.get("ffmpeg"))
        self.fmt = tk.StringVar(value=c.get("format"))
        self.precise = tk.BooleanVar(value=c.get("precise"))
        self.open_done = tk.BooleanVar(value=c.get("open_when_done"))
        self.sfx_on = tk.BooleanVar(value=c.get("sfx"))
        self.sfx_clicks = tk.BooleanVar(value=c.get("sfx_clicks"))
        self.gif_on = tk.BooleanVar(value=c.get("gif_enabled"))
        self.gif_path = tk.StringVar(value=c.get("gif_path"))
        self.dark_v = tk.BooleanVar(value=(c.get("theme") != "light"))
        self.intro_v = tk.BooleanVar(value=c.get("intro"))
        self.conns_v = tk.StringVar(value=str(c.get("conns")))
        self.cache_on = tk.BooleanVar(value=c.get("cache_on"))
        self.cache_on.trace_add("write", lambda *a: self._remember("cache_on", self.cache_on))
        for key, var in (("save_folder", self.folder), ("cookies", self.cookies),
                         ("ffmpeg", self.ffmpeg_v), ("format", self.fmt),
                         ("auto_refresh", self.auto_refresh), ("precise", self.precise),
                         ("open_when_done", self.open_done), ("sfx", self.sfx_on),
                         ("sfx_clicks", self.sfx_clicks), ("gif_enabled", self.gif_on),
                         ("gif_path", self.gif_path), ("last_link", self.link),
                         ("intro", self.intro_v)):
            var.trace_add("write", lambda *a, k=key, v=var: self._remember(k, v))
        self.conns_v.trace_add("write", lambda *a: self._remember_conns())
        self.cookies.trace_add("write", lambda *a: self.update_chips())
        self.auto_refresh.trace_add("write", lambda *a: self.update_chips())
        self.link.trace_add("write", lambda *a: self._link_changed())

    def _remember(self, key, var):
        self.cfg.set(key, var.get())
        self.cfg.save()

    def _remember_conns(self):
        try:
            n = max(1, min(16, int(self.conns_v.get())))
        except ValueError:
            return
        self.cfg.set("conns", n)
        self.cfg.save()

    def conns(self):
        try:
            return max(1, min(16, int(self.conns_v.get())))
        except ValueError:
            return 8

    # ---- browsing helpers: browsing remembers the last folder you used
    def _start_dir(self, kind, current=""):
        cur = (current or "").strip().strip('"')
        if cur:
            d = cur if os.path.isdir(cur) else os.path.dirname(cur)
            if d and os.path.isdir(d):
                return d
        d = self.cfg.get("last_dirs", {}).get(kind)
        return d if d and os.path.isdir(d) else None

    def _remember_dir(self, kind, path):
        d = path if os.path.isdir(path) else os.path.dirname(path)
        dirs = dict(self.cfg.get("last_dirs", {}))
        dirs[kind] = d
        self.cfg.set("last_dirs", dirs)
        self.cfg.save()

    def pick_dir(self, kind, var):
        d = filedialog.askdirectory(initialdir=self._start_dir(kind, var.get()))
        if d:
            var.set(d)
            self._remember_dir(kind, d)

    def pick_file(self, kind, var, types, after=None):
        f = filedialog.askopenfilename(initialdir=self._start_dir(kind, var.get()),
                                       filetypes=types)
        if f:
            var.set(f)
            self._remember_dir(kind, f)
            if after:
                after()

    def paste_link(self):
        try:
            self.link.set(self.clipboard_get().strip())
        except tk.TclError:
            pass

    # ---- theme / pin
    def toggle_theme(self):
        name = "dark" if self.dark_v.get() else "light"
        self.cfg.set("theme", name)
        self.cfg.save()
        self.after(10, lambda: self._rebuild(name))

    def _rebuild(self, name):
        apply_theme(name)
        self._build_all()
        self._restore()

    def _restore(self):
        self.set_busy(self.running)
        self.ring.set(self.ring_pct, self.ring_sub)
        self.refresh_queue()
        self.update_chips()
        self.load_gif()
        self.set_pill_idle()
        self._cut_changed()
        self.set_idle_visible(not self.running)
        self.after(80, self.draw_hero_bar)
        if self.pin_mode:
            self._show_pin_layout()

    def open_pin(self):
        if self.pin_mode:
            return
        self.pin_mode = True
        self._saved_geo = self.geometry()
        self._show_pin_layout()

    def _show_pin_layout(self):
        self.side.pack_forget()
        self.content.pack_forget()
        self.pin = PinPanel(self)
        self.pin.pack(fill="both", expand=True)
        self.minsize(10, 10)
        self.resizable(False, False)
        self.title(f"{APP_NAME} - pinned")
        try:
            self.attributes("-topmost", True)
        except tk.TclError:
            pass
        pos = self.cfg.get("pin_pos", "")
        self.geometry(f"352x520{pos}")

    def close_pin(self):
        if not self.pin_mode:
            return
        try:
            self.cfg.set("pin_pos", f"+{self.winfo_x()}+{self.winfo_y()}")
            self.cfg.save()
        except Exception:
            pass
        self.pin_mode = False
        if self.pin:
            self.pin.destroy()
            self.pin = None
        try:
            self.attributes("-topmost", False)
        except tk.TclError:
            pass
        self.title(APP_NAME)
        self.resizable(True, True)
        self.minsize(1240, 770)
        self.side.pack(side="top", fill="x")
        self.content.pack(side="top", fill="both", expand=True)
        self.geometry(self._saved_geo or "1320x820")
        self.update_chips()

    def poke_pin(self):
        if self.pin:
            self.pin.update_state()

    # ---- cookies: sign in / refresh / clear
    def cookie_path(self):
        """Manual override first, else the tool's own file. None = public-link mode."""
        manual = self.cookies.get().strip().strip('"')
        if manual:
            return manual
        return COOKIE_FILE if os.path.isfile(COOKIE_FILE) else None

    def managed(self):
        return not self.cookies.get().strip()

    def update_chips(self):
        if not hasattr(self, "chip"):
            return
        path = self.cookie_path()
        manual = not self.managed()
        if self.cookie_busy:
            text, col = self.cookie_msg, T.ACCENT_HI
        elif manual and not os.path.isfile(path):
            text, col = "●  cookies file not found", T.ERR
        elif path:
            age, mins = cookie_age_text(path)
            auto = self.auto_refresh.get() and not manual and os.path.isdir(PROFILE_DIR)
            if auto:
                text, col = f"●  signed in to Google ({age}, refreshes automatically)", T.OK
            elif mins is not None and mins > 45:
                text = f"●  signed in, but cookies are {age}. Press Refresh if Drive says 'Quota exceeded'"
                col = T.WARN
            else:
                text, col = f"●  signed in to Google ({age})", T.OK
        else:
            text, col = "○  not signed in (public links only). Press Sign in for big files", T.DIM
        try:
            self.chip.configure(text=text, fg=col)
            if hasattr(self, "set_chip"):
                self.set_chip.configure(text=text, fg=col)
                exe, name = find_browser()
                self.browser_lbl.configure(text=f"Browser used: {name}" if exe else
                                           "No Edge, Chrome or Brave found on this PC.")
        except tk.TclError:
            pass

    def _cookie_job(self, mode, done=None):
        if self.cookie_busy:
            return
        if self.running and mode != "refresh":
            messagebox.showinfo(APP_NAME, "Wait for the downloads to finish first.")
            return
        self.cookie_busy = True
        self.cookie_stop = False
        self.cookie_msg = ("Opening the sign-in window..." if mode == "signin"
                           else "Refreshing the Google session...")
        self.update_chips()
        self.sfx.play("start")

        def work():
            try:
                n = export_cookies(mode, lambda m: self.ui(self.log, m),
                                   stop=lambda: self.cookie_stop)
                self.ui(self.log, f"Saved {n} Google cookies to the cookies folder.")
                ok = True
            except Exception as ex:
                self.ui(self.log, f"Cookies: {ex}")
                ok = False
            self.cookie_busy = False
            self.ui(self.update_chips)
            self.ui(self.sfx.play, "done" if ok else "error")
            if done:
                self.ui(done, ok)
        threading.Thread(target=work, daemon=True).start()

    def sign_in(self):
        if not find_browser()[0]:
            messagebox.showerror(APP_NAME, "No Edge, Chrome or Brave found on this PC.")
            return
        self._cookie_job("signin")

    def refresh_cookies(self):
        if not os.path.isdir(PROFILE_DIR):
            self.sign_in()
            return
        self._cookie_job("refresh", lambda ok: None if ok else self.log(
            "Refresh failed. Press Sign in to log in again."))

    def clear_cookies(self):
        if self.cookie_busy:
            self.cookie_stop = True
            self.log("Cancelling...")
            return
        extra = ""
        manual = self.cookies.get().strip().strip('"')
        old = os.path.join(APP_DIR, "Cookies.txt")
        targets = [COOKIE_DIR]
        for f in (manual, old):
            if f and os.path.isfile(f) and f not in targets:
                targets.append(f)
        if len(targets) > 1:
            extra = "\nAlso deletes the older cookies file:\n" + "\n".join(targets[1:])
        if not messagebox.askyesno("Clear cookies",
                                   "Delete the saved Google sign-in (the cookies folder) and sign "
                                   "out of the tool's private browser?" + extra):
            return
        failed = []
        for t in targets:
            try:
                if os.path.isdir(t):
                    shutil.rmtree(t)
                elif os.path.isfile(t):
                    os.remove(t)
            except Exception as ex:
                failed.append(f"{os.path.basename(t)}: {ex}")
        self.cookies.set("")
        self.finfo.clear()
        self.resolver.cache.clear()
        self.update_chips()
        if failed:
            self.log("Couldn't delete everything: " + "; ".join(failed))
        else:
            self.log("Cookies cleared. You're signed out.")
        self.sfx.play("click")

    # ---- gif
    def load_gif(self):
        self.gif.stop()
        if not self.gif_on.get():
            self.gif.frames = []
            return
        path = self.gif_path.get().strip().strip('"') or next((p for p in (os.path.join(DATA_DIR, "working.gif"), asset("working.gif"))
                                                         if os.path.isfile(p)), "")
        self.gif.load(path)
        if self.running and not self.paused:
            self.set_idle_visible(False)
            self.gif.play()

    def set_idle_visible(self, on):
        try:
            self.gif_canvas.itemconfigure("idle", state="normal" if on else "hidden")
        except tk.TclError:
            pass

    # ---- log / ui plumbing
    def log(self, msg):
        self.log_lines.append(msg)
        del self.log_lines[:-400]
        try:
            self.logbox.configure(state="normal")
            self.logbox.insert("end", msg + "\n")
            self.logbox.see("end")
            self.logbox.configure(state="disabled")
        except (tk.TclError, AttributeError):
            pass

    def ui(self, fn, *a):
        """Called from worker threads: hand the update to the window's own thread."""
        self._uiq.put((fn, a))

    def _pump(self):
        try:
            while True:
                fn, a = self._uiq.get_nowait()
                try:
                    fn(*a)
                except Exception as ex:      # never let one bad update kill the pump
                    print("ui update failed:", ex, file=sys.stderr)
        except queue.Empty:
            pass
        self.after(25, self._pump)

    # ---- resume cache
    def refresh_cache_lbl(self):
        try:
            self.cache_lbl.configure(text=f"Folder: {CACHE_DIR}   ·   using {human_size(cache_size())}")
        except (tk.TclError, AttributeError):
            pass

    def open_cache(self):
        os.makedirs(CACHE_DIR, exist_ok=True)
        if sys.platform.startswith("win"):
            os.startfile(CACHE_DIR)  # noqa
        else:
            subprocess.Popen(["xdg-open", CACHE_DIR])

    def clear_cache_ui(self):
        if self.running:
            messagebox.showinfo(APP_NAME, "Wait for the downloads to finish, then clear the cache.")
            return
        n = cache_size()
        if not n:
            self.log("The cache is already empty.")
            self.refresh_cache_lbl()
            return
        if messagebox.askyesno("Clear cache", f"Delete {human_size(n)} of saved pieces?\n"
                               "Cuts that were half-way will start again from the beginning."):
            freed = clear_cache()
            self.log(f"Cache cleared ({human_size(freed)} freed).")
            self.refresh_cache_lbl()

    def _tidy_cache(self):
        """After a clean run, delete the saved pieces of videos that have nothing left to do."""
        if self.cancelled:
            return
        left = {i["fid"] for i in self.items if i["status"] != "done"}
        for fid in {i["fid"] for i in self.items if i["status"] == "done"} - left:
            clear_cache(fid)
        self.refresh_cache_lbl()

    def open_folder(self):
        d = self.folder.get()
        if os.path.isdir(d):
            if sys.platform.startswith("win"):
                os.startfile(d)  # noqa
            elif sys.platform == "darwin":
                subprocess.Popen(["open", d])
            else:
                subprocess.Popen(["xdg-open", d])

    # ---- speed readout
    def _last_speed_text(self):
        v = self.cfg.get("last_speed_mbps")
        return f"Last test: {v:.0f} Mbps" if v else "No test yet"

    def set_pill_idle(self):
        try:
            if psutil:
                self.pill.configure(text="↓ 0.0 Mbps   · PC")
            else:
                v = self.cfg.get("last_speed_mbps")
                self.pill.configure(text=f"↓ {v:.0f} Mbps · last test" if v
                                    else "↓ click to test speed")
        except tk.TclError:
            pass

    def run_speed_test(self):
        if self._testing or self.running:
            return
        self._testing = True
        self.pill.configure(text="↓ testing...")
        if hasattr(self, "speed_lbl"):
            self.speed_lbl.configure(text="testing...")

        def work():
            try:
                mbps = speed_test()
                self.ui(self._speed_done, mbps, None)
            except Exception as e:
                self.ui(self._speed_done, None, str(e))
        threading.Thread(target=work, daemon=True).start()

    def _speed_done(self, mbps, err):
        self._testing = False
        if err:
            self.log(f"Speed test failed: {err}")
            self.speed_lbl.configure(text="test failed")
        else:
            self.cfg.set("last_speed_mbps", round(mbps, 1))
            self.cfg.save()
            self.speed_lbl.configure(text=self._last_speed_text())
            self.log(f"Internet speed: about {mbps:.0f} Mbps ({mbps / 8:.1f} MB/s).")
        self.set_pill_idle()

    def tick(self):
        now = time.time()
        try:
            if self.running:
                px = self.cur_proxy
                total = self.done_bytes + (px.bytes_fetched if px else 0)
                self.meter.add(total, now)
                speed = 0.0 if self.paused else self.meter.rate()
                self.speed = speed
                self.pill.configure(text="⏸ paused" if self.paused else
                                    f"↓ {speed / 1e6:.1f} MB/s · {speed * 8 / 1e6:.0f} Mbps")
                self.st_speed.configure(text="paused" if self.paused else
                                        f"{fmt_speed(speed)}  ({speed * 8 / 1e6:.0f} Mbps)")
                self.st_avg.configure(text=f"{self.meter.average() / 1e6:.1f} / "
                                           f"{self.meter.peak / 1e6:.1f} MB/s")
                self.st_fetch.configure(text=human_size(total))
                self.bars.push(speed)
                slots = list(px.slots) if px else []
                self.conn_bars.set_slots([list(s) if s else None for s in slots])
                active = sum(1 for s in slots if s)
                self.conn_lbl.configure(text=f"{active} of {self.conns()} active")
                # ETA from how fast the video itself is being cut (smooth), else from bytes
                done_media = self.cuts_done_sec + self.cur_dur * self.cut_pct / 100.0
                self.pmeter.add(done_media, now)
                left = max(0.0, self.q_total_sec - done_media)
                mrate = self.pmeter.rate()
                if self.paused:
                    self.st_eta.configure(text="paused")
                elif mrate > 0.02 and done_media > 0:
                    self.st_eta.configure(text=fmt_dur(left / mrate))
                elif self.est_left_bytes() and speed > 20000:
                    self.st_eta.configure(text="~" + fmt_dur(self.est_left_bytes() / speed))
                else:
                    self.st_eta.configure(text="…")
            elif psutil and not self._testing:
                cur = psutil.net_io_counters().bytes_recv
                if self.net_last is not None:
                    dt = max(now - self.last_t, 0.001)
                    inst = max(0.0, (cur - self.net_last[0]) / dt)
                    self.net_speed = 0.5 * self.net_speed + 0.5 * inst
                    self.pill.configure(text=f"↓ {self.net_speed * 8 / 1e6:.1f} Mbps   · PC")
                self.net_last = (cur,)
        except Exception:
            pass
        self.last_t = now
        self.poke_pin()
        self.orb_update()
        self.after(500, self.tick)

    def est_left_bytes(self):
        tot = 0
        for it in self.items:
            if it["status"] in ("queued", "running"):
                e = est_cut_bytes(self.finfo.get(it["fid"]), it["s"], it["e"])
                if e:
                    tot += e
        return tot

    def status_line(self):
        if not self.running:
            return ""
        try:
            return f"{self.st_speed.cget('text')}   ·   ETA {self.st_eta.cget('text')}"
        except tk.TclError:
            return ""

    # ---- sizes / link info
    def _link_changed(self):
        if self._link_job:
            try:
                self.after_cancel(self._link_job)
            except Exception:
                pass
        self._link_job = self.after(900, self._link_settled)
        self._set_link_info()

    def _link_settled(self):
        self._link_job = None
        try:
            fid = parse_file_id(self.link.get())
        except ValueError:
            self._set_link_info()
            return
        self.analyze(fid)

    def current_fid(self):
        try:
            return parse_file_id(self.link.get())
        except ValueError:
            return None

    def link_info_text(self):
        fid = self.current_fid()
        if not fid:
            return ""
        inf = self.finfo.get(fid)
        if not inf:
            return ""
        if inf.get("state") == "pending":
            return "Checking the link..."
        if inf.get("state") == "fail":
            n = inf.get("note") or "Drive refused the request."
            return "Can't read it: " + (n if len(n) <= 70 else n[:67] + "...")
        return "✓ ready - partial download works" if inf.get("ranges") else \
            "Drive ignores partial downloads for this file"

    def _set_link_info(self):
        try:
            inf = self.finfo.get(self.current_fid() or "", {})
            ok = inf.get("state") == "ok"
            self.stat_size.configure(text=human_size(inf["size"]) if ok and inf.get("size") else "-")
            self.stat_len.configure(text=fmt_dur(inf["duration"]) if ok and inf.get("duration")
                                    else "-")
            self.stat_rate.configure(
                text=f"{inf['size'] * 8 / inf['duration'] / 1e6:.0f} Mbps"
                if ok and inf.get("size") and inf.get("duration") else "-")
        except (tk.TclError, AttributeError):
            pass
        try:
            txt = self.link_info_text()
            bad = txt.startswith("Can't")
            self.link_info.configure(text=txt, fg=T.ERR if bad else (T.OK if txt.startswith("✓")
                                                                    else T.DIM))
        except (tk.TclError, AttributeError):
            pass
        self._cut_changed()

    def analyze(self, fid, force=False):
        """Check the link in the background and learn the file's size and length."""
        cur = self.finfo.get(fid)
        if cur and not force and cur.get("state") in ("pending", "ok"):
            return
        ffmpeg = find_ffmpeg(self.ffmpeg_v.get().strip().strip('"'))
        cp = self.cookie_path()
        if cp and not self.managed() and not os.path.isfile(cp):
            return
        self.finfo[fid] = {"state": "pending"}
        self._set_link_info()
        managed = bool(cp) and cp == COOKIE_FILE

        def work():
            try:
                opener = make_opener(cp)
                info = self.resolver.get(fid, opener, lambda m: self.ui(self.log, m),
                                         managed=managed, ffmpeg=ffmpeg)
                res = dict(info)
                res["state"] = "ok" if info["ok"] else "fail"
            except Exception as ex:
                res = {"state": "fail", "note": str(ex)}
            self.ui(self._analyzed, fid, res)
        threading.Thread(target=work, daemon=True).start()

    def _analyzed(self, fid, res):
        self.finfo[fid] = res
        self._set_link_info()
        self.refresh_queue()

    def _cut_changed(self):
        try:
            s, e = parse_time(self.start_v.get()), parse_time(self.end_v.get())
            dur = max(0.0, e - s)
            self.len_lbl.configure(text=fmt_dur(dur) if e > s else "-")
            est = est_cut_bytes(self.finfo.get(self.current_fid()), s, e) if e > s else None
            self.est_lbl.configure(text=f"This cut is about {human_size(est)}" if est else "")
        except (ValueError, tk.TclError, AttributeError):
            pass
        self.poke_pin()

    def item_size_text(self, it):
        if it["status"] == "done" and it.get("size"):
            return human_size(it["size"])
        est = est_cut_bytes(self.finfo.get(it["fid"]), it["s"], it["e"])
        if est:
            return "≈ " + human_size(est)
        inf = self.finfo.get(it["fid"])
        return "…" if inf and inf.get("state") == "pending" else ""

    def summary_text(self):
        n = len(self.items)
        if not n:
            return "No cuts yet"
        dur = sum(i["e"] - i["s"] for i in self.items)
        total, unknown = 0, 0
        for it in self.items:
            if it["status"] == "done" and it.get("size"):
                total += it["size"]
                continue
            e = est_cut_bytes(self.finfo.get(it["fid"]), it["s"], it["e"])
            if e:
                total += e
            else:
                unknown += 1
        txt = f"{n} cut{'s' if n != 1 else ''}  ·  {fmt_dur(dur)}"
        if total:
            txt += f"  ·  ≈ {human_size(total)}" + ("+" if unknown else "")
        elif any(self.finfo.get(i["fid"], {}).get("state") == "pending" for i in self.items):
            txt += "  ·  size: checking..."
        return txt

    # ---- queue
    def _load_queue(self):
        for q in self.cfg.get("queue", []):
            try:
                self.items.append(dict(fid=q["fid"], s=float(q["s"]), e=float(q["e"]),
                                       name=q.get("name", ""), status="queued", note=""))
            except Exception:
                pass

    def _save_queue(self):
        self.cfg.set("queue", [dict(fid=i["fid"], s=i["s"], e=i["e"], name=i["name"])
                               for i in self.items if i["status"] != "done"])
        self.cfg.save()

    def add_cut(self):
        try:
            fid = parse_file_id(self.link.get())
            for te in self.time_entries:
                te.commit()
            s, e = parse_time(self.start_v.get()), parse_time(self.end_v.get())
            if e <= s:
                raise ValueError("End must be after Start.")
        except ValueError as err:
            self.sfx.play("error")
            messagebox.showerror(APP_NAME, str(err))
            return
        self.items.append(dict(fid=fid, s=s, e=e, name=safe_name(self.name_v.get()),
                               status="queued", note=""))
        self.sfx.play("add")
        # next cut starts where this one ended - handy for back-to-back clips
        self.start_v.set(fmt_time(e))
        self.end_v.set(fmt_time(e + (e - s)))
        self.name_v.set("")
        self._save_queue()
        self.analyze(fid)
        self.refresh_queue()

    def remove_item(self, item):
        if item["status"] == "running":
            return
        self.items.remove(item)
        self._save_queue()
        self.refresh_queue()

    def clear_done(self):
        self.items = [i for i in self.items if i["status"] not in ("done", "failed")]
        self._save_queue()
        self.refresh_queue()

    def auto_base(self, it):
        return f"clip_{it['fid'][:8]}_{fmt_time(it['s'], '-')}_to_{fmt_time(it['e'], '-')}"

    def rename_item(self, it):
        if it["status"] == "running":
            messagebox.showinfo(APP_NAME, "Wait until this cut finishes, then rename it.")
            return
        out = it.get("out")
        has_file = it["status"] == "done" and out and os.path.isfile(out)
        cur = os.path.splitext(os.path.basename(out))[0] if has_file else (
            it["name"] or self.auto_base(it))
        new = ask_text(self, "Rename cut", "Name for this cut:", cur)
        if new is None:
            return
        new = safe_name(new)
        if not new:
            return
        if has_file:
            ext = os.path.splitext(out)[1].lstrip(".")
            if new == cur:
                return
            dst = unique_path(os.path.dirname(out), new, ext)
            try:
                os.rename(out, dst)
            except OSError as ex:
                messagebox.showerror(APP_NAME, f"Couldn't rename the file: {ex}")
                return
            it["out"] = dst
            it["note"] = os.path.basename(dst) + (f"  ·  {human_size(it['size'])}"
                                                 if it.get("size") else "")
            self.log(f"Renamed to {os.path.basename(dst)}")
        it["name"] = new
        self.sfx.play("add")
        self._save_queue()
        self.refresh_queue()

    def refresh_queue(self):
        try:
            inner = self.qframe.inner
        except AttributeError:
            return
        for w in inner.winfo_children():
            w.destroy()
        self._water_cv = None
        for n, it in enumerate(self.items):
            self._cut_row(inner, it, n).pack(fill="x", pady=4)
        todo = sum(1 for i in self.items if i["status"] in ("queued", "failed", "cancelled"))
        self.q_sum.configure(text=self.summary_text())
        self.q_count.configure(text=f"{todo} to do" if self.items else "")
        if not self.items:
            tk.Label(inner, text="No cuts yet.\nSet a start and end, then press Add cut.",
                     bg=T.TILE, fg=T.FAINT, font=F_BODY, justify="center").pack(pady=36)
        self.poke_pin()

    def _cut_row(self, parent, it, n):
        H = 56
        c = tk.Canvas(parent, height=H, bg=T.TILE, highlightthickness=0, bd=0)
        st = it["status"]
        paused = st == "running" and self.paused
        title = it["name"] or f"{fmt_time(it['s'])} → {fmt_time(it['e'])}"
        sub = (f"{fmt_time(it['s'])} → {fmt_time(it['e'])}  ·  {fmt_dur(it['e'] - it['s'])}"
               if it["name"] else f"cut {n + 1}  ·  {fmt_dur(it['e'] - it['s'])}")
        sz = self.item_size_text(it)
        label = "paused" if paused else st
        right = f"{sz}  ·  {label}" if sz else label

        def paint(e=None):
            c.delete("all")
            w = c.winfo_width()
            if w < 60:
                return
            hot = st == "running"
            if hot:
                self._water_register(c, w - 2, H - 4, 1, 2)
            else:
                pill_flat(c, 1, 2, w - 1, H - 2, T.PILL)
            light = T.name == "light"
            if hot:
                fg = "#101830" if light else "#ffffff"
                dim = "#18204a" if light else "#d9d3ff"
            else:
                fg, dim = T.PILL_FG, T.DIM
            # status dot
            cx, cy = 28, H // 2
            if st == "done":
                c.create_image(cx - 11, cy - 11, anchor="nw",
                               image=disc_image(22, T.GREEN, T.PILL))
                c.create_text(cx, cy, text="✓", fill="#ffffff", font=(F_BOLD[0], 11, "bold"))
            elif st == "failed":
                c.create_image(cx - 11, cy - 11, anchor="nw",
                               image=disc_image(22, T.ERR, T.PILL))
                c.create_text(cx, cy, text="!", fill="#ffffff", font=(F_BOLD[0], 11, "bold"),
                              tags="note")
            else:
                c.create_image(cx - 11, cy - 11, anchor="nw",
                               image=disc_image(22, T.BG if not hot else "#ffffff",
                                                T.GRAD1 if (hot and self.cut_pct > 8) else T.PILL))
                c.create_text(cx, cy, text=str(n + 1), fill=T.GRAD1 if not hot else T.GRAD2,
                              font=(F_BOLD[0], 10, "bold"))
            t = title if len(title) <= 22 else title[:21] + "…"
            c.create_text(52, 20, text=t, anchor="w", fill=fg, font=F_BOLD, tags="name")
            c.create_text(52, 38, text=sub, anchor="w", fill=dim, font=F_SMALL)
            rt = c.create_text(w - 42, 20, text=right, anchor="e", fill=fg, font=F_SMALL_B)
            if hot:
                c._water["rt"] = rt
                c._water["right"] = f"{sz}  ·  " if sz else ""
            if st in ("failed", "cancelled") and it.get("note"):
                nt = it["note"] if len(it["note"]) <= 34 else it["note"][:33] + "…"
                c.create_text(w - 42, 38, text=nt, anchor="e", fill=T.ERR, font=F_SMALL)
            c.create_text(w - 20, cy, text="⋮", fill=fg, font=(F_BOLD[0], 15, "bold"), tags="menu")

        c.bind("<Configure>", paint)
        c.tag_bind("name", "<Button-1>", lambda e: self.rename_item(it))
        c.tag_bind("menu", "<Button-1>", lambda e: self._card_menu(c, it, e))
        for tag in ("name", "menu"):
            c.tag_bind(tag, "<Enter>", lambda e: c.configure(cursor="hand2"))
            c.tag_bind(tag, "<Leave>", lambda e: c.configure(cursor=""))
        return c

    # ---- the "water" fill inside the running cut
    def _water_register(self, c, w, h, x0, y0):
        D = capsule_image(w, h, T.PILL, T.PILL, T.TILE)
        B = capsule_image(w, h, T.GRAD1, T.GRAD2, T.TILE)
        F = tk.PhotoImage(master=self, width=w, height=h)
        F.tk.call(F.name, "copy", D.name)
        item = c.create_image(x0, y0, image=F, anchor="nw")
        c._water = dict(F=F, D=D, B=B, w=w, h=h, item=item)
        self._water_cv = c
        self._water_frame()
        if not self._water_job:
            self._water_job = self.after(90, self._water_loop)

    def _water_frame(self):
        c = getattr(self, "_water_cv", None)
        d = getattr(c, "_water", None) if c else None
        if not d:
            return
        try:
            F, w, h = d["F"], d["w"], d["h"]
            F.tk.call(F.name, "copy", d["D"].name)
            pct = max(0.0, min(100.0, self.cut_pct if self.running else 0.0))
            fx = w * pct / 100.0
            if fx >= 1:
                t = time.time() * (0.0 if self.paused else 3.2)
                amp = 0.0 if pct >= 99.5 else min(3.2, fx / 4.0)
                for y in range(h):
                    x = int(max(0, min(w, fx + amp * math.sin(y * 0.23 + t)
                                       + amp * 0.5 * math.sin(y * 0.11 - t * 1.3))))
                    if x > 0:
                        F.tk.call(F.name, "copy", d["B"].name, "-from", 0, y, x, y + 1,
                                  "-to", 0, y)
            if d.get("rt"):
                c.itemconfigure(d["rt"], text=f"{d.get('right', '')}{int(pct)}%")
        except tk.TclError:
            self._water_cv = None

    def _water_loop(self):
        self._water_job = None
        if getattr(self, "_water_cv", None) is None or not self.running:
            return
        if not self.paused:
            self._water_frame()
        self._water_job = self.after(90, self._water_loop)

    def _card_menu(self, widget, it, ev):
        m = tk.Menu(self, tearoff=0, bg=T.TILE, fg=T.TEXT, activebackground=T.GRAD1,
                    activeforeground="#ffffff", bd=0, font=F_BODY)
        m.add_command(label="Rename", command=lambda: self.rename_item(it))
        if it.get("out") and it["status"] == "done":
            m.add_command(label="Show in folder", command=lambda: self._show_file(it))
        m.add_command(label="Remove", command=lambda: self.remove_item(it))
        m.tk_popup(ev.x_root, ev.y_root)

    def _show_file(self, it):
        p = it.get("out")
        if p and os.path.isfile(p) and sys.platform.startswith("win"):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(p)])
        else:
            self.open_folder()

    # ---- running
    def set_busy(self, busy):
        try:
            self.go_btn.set_enabled(not busy)
            self.cancel_btn.set_enabled(busy)
            self.pause_btn.set_enabled(busy)
            self.pause_btn.set_text("Resume" if self.paused else "Pause")
        except (tk.TclError, AttributeError):
            pass
        self.poke_pin()

    def set_progress(self, pct, sub=None):
        self.cut_pct = pct
        try:
            self.gif.speed = 1.0 + 3.0 * (max(0.0, min(100.0, pct)) / 100.0) ** 2   # faster near the end
        except AttributeError:
            pass
        overall = ((self.q_idx - 1) + pct / 100.0) / max(1, self.q_total) * 100
        self.ring_pct = overall
        if sub is not None:
            self.ring_sub = sub
        self.draw_hero_bar()
        self.orb_update()
        try:
            self.ring.set(overall, sub)
        except tk.TclError:
            pass

    def toggle_pause(self):
        if not self.running:
            return
        self.paused = not self.paused
        px = self.cur_proxy
        if px:
            (px.pause if self.paused else px.resume)()
        if self.paused:
            self.gif.stop()
            self.set_idle_visible(True)
            self.ring_sub = "paused"
            self.ring.set(self.ring.pct, "paused")
            self.log("Paused. Nothing is downloading. Press Resume to carry on.")
        else:
            self.set_idle_visible(False)
            self.gif.play()
            self.ring.set(self.ring.pct, self.ring_sub if self.ring_sub != "paused" else "")
            self.log("Resumed.")
        self.pause_btn.set_text("Resume" if self.paused else "Pause")
        self.sfx.play("pause")
        self.refresh_queue()

    def cancel(self):
        self.cancelled = True
        px = self.cur_proxy
        if px:
            px.resume()
        self.paused = False
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()

    def run_queue(self):
        if self.running:
            return
        pending = [i for i in self.items if i["status"] in ("queued", "failed", "cancelled")]
        if not pending:
            self.log("Nothing to download. Add a cut first.")
            self.sfx.play("error")
            return
        try:
            ffmpeg = find_ffmpeg(self.ffmpeg_v.get().strip().strip('"'))
            if not ffmpeg:
                raise ValueError("ffmpeg not found (see the log).")
            folder = self.folder.get().strip()
            if not folder:
                raise ValueError("Choose a save folder.")
            os.makedirs(folder, exist_ok=True)
            if self.cookie_busy:
                raise ValueError("Wait for the sign-in / refresh to finish first.")
            cookie_path = self.cookie_path()
            if not self.managed() and not os.path.isfile(cookie_path):
                raise ValueError("Cookies file not found.")
        except ValueError as err:
            self.sfx.play("error")
            messagebox.showerror(APP_NAME, str(err))
            return
        self.running = True
        self.cancelled = False
        self.paused = False
        self.done_bytes = 0
        self.meter.reset()
        self.pmeter.reset()
        self.speed = 0.0
        self.cuts_done_sec = 0.0
        self.cur_dur = 0.0
        self.cut_pct = 0.0
        self.q_total_sec = sum(i["e"] - i["s"] for i in pending)
        self.q_total = len(pending)
        self.q_idx = 0
        self.ring_pct, self.ring_sub = 0, "starting"
        self.set_busy(True)
        self.set_idle_visible(False)
        self.gif.play()
        self.ring.set(0, "starting")
        self.sfx.play("start")
        threading.Thread(target=self.queue_worker,
                         args=(pending, ffmpeg, folder, cookie_path, self.fmt.get(),
                               self.precise.get(), self.conns()),
                         daemon=True).start()

    def queue_worker(self, pending, ffmpeg, folder, cookie_path, ext, precise, conns):
        ok = fail = 0
        try:
            if (cookie_path == COOKIE_FILE and self.auto_refresh.get()
                    and os.path.isdir(PROFILE_DIR)):
                age, mins = cookie_age_text(COOKIE_FILE)
                if mins is None or mins > 20:
                    self.ui(self.log, "Refreshing your Google session first...")
                    self.ui(self.set_progress, 0, "refreshing")
                    try:
                        n = export_cookies("refresh", lambda m: self.ui(self.log, m),
                                           stop=lambda: self.cancelled)
                        self.ui(self.log, f"Session refreshed ({n} cookies).")
                    except Exception as ex:
                        self.ui(self.log, f"Couldn't refresh ({ex}). Using the saved cookies.")
                    self.ui(self.update_chips)
            try:
                opener = make_opener(cookie_path)
            except ValueError as ex:
                for it in pending:
                    it["status"], it["note"] = "failed", str(ex)[:58]
                self.ui(self.log, str(ex))
                self.ui(self.refresh_queue)
                return
            for n, item in enumerate(pending, 1):
                while self.paused and not self.cancelled:
                    time.sleep(0.2)
                if self.cancelled:
                    break
                self.q_idx = n
                item["status"] = "running"
                item["note"] = ""
                self.cur_dur = item["e"] - item["s"]
                self.ui(self.refresh_queue)
                self.ui(self.st_cut.configure,
                        {"text": f"{n} of {self.q_total}  ({fmt_time(item['s'])})"})
                self.ui(self.set_progress, 0, "probing")
                try:
                    status, note = self.process(item, ffmpeg, folder, opener, ext, precise,
                                                cookie_path, conns)
                except Exception as ex:
                    status, note = "failed", str(ex)
                item["status"], item["note"] = status, note
                self.cuts_done_sec += self.cur_dur
                self.cur_dur = 0.0
                self.cut_pct = 0.0
                if status == "done":
                    ok += 1
                    self.ui(self.sfx.play, "cut")
                elif status == "failed":
                    fail += 1
                    self.ui(self.log, f"Cut {n} failed: {note}")
                self.ui(self.refresh_queue)
            if self.cancelled:
                for it in pending:
                    if it["status"] in ("running",):
                        it["status"] = "cancelled"
        finally:
            self.ui(self.finish_all, ok, fail)

    def process(self, item, ffmpeg, folder, opener, ext, precise, cookie_path, conns):
        fid = item["fid"]
        managed = cookie_path == COOKIE_FILE
        for attempt in (1, 2):
            info = self.resolver.get(fid, opener, lambda m: self.ui(self.log, m),
                                     stop=lambda: self.cancelled, managed=managed, ffmpeg=ffmpeg)
            res = dict(info)
            res["state"] = "ok" if info["ok"] else "fail"
            self.finfo[fid] = res
            if not info["ok"]:
                return "failed", info["note"] or "Drive refused the request."
            if attempt == 1:
                self.ui(self.log, f"OK. File is {human_size(info['size'])}"
                        + (f", {fmt_dur(info['duration'])} long" if info.get("duration") else "")
                        + (" and supports partial download." if info["ranges"] else
                           ". Warning: Drive ignores partial requests; reading from the start."))
            self.ui(self._set_link_info)
            base = item["name"] or self.auto_base(item)
            out = item.get("out") or unique_path(folder, base, ext)
            item["out"] = out
            status, note, html = self.cut_one(item, info, ffmpeg, out, opener, precise, conns)
            if status == "failed" and html and attempt == 1:
                self.ui(self.log, "Drive link expired - refreshing it and retrying once...")
                self.resolver.invalidate(fid)
                continue
            return status, note
        return "failed", "gave up"

    def cut_one(self, item, info, ffmpeg, out, opener, precise, conns):
        s, e = item["s"], item["e"]
        total = e - s

        def refresher():
            u, note = browser_resolve(item["fid"], lambda m: self.ui(self.log, m),
                                      stop=lambda: self.cancelled)
            if u:
                reload_cookies(opener, COOKIE_FILE)
                return u
            self.ui(self.log, "Browser result: " + (note or "no answer"))
            return None
        can_refresh = (getattr(opener, "cookie_path", None) == COOKIE_FILE
                       and os.path.isdir(PROFILE_DIR))
        proxy = DriveProxy(item["fid"], info["size"], lambda m: self.ui(self.log, m), opener,
                           info["url"], refresher if can_refresh else None, conns=conns,
                           cache=self.cache_on.get())
        if proxy.cache_dir and os.path.isdir(proxy.cache_dir):
            have = sum(1 for n in os.listdir(proxy.cache_dir) if n.endswith(".p"))
            if have:
                self.ui(self.log, f"Found {have} MB saved from an earlier try. Carrying on from there.")
        if self.paused:
            proxy.pause()
        self.cur_proxy = proxy
        self.cut_t0 = time.time()
        try:
            cmd = build_cmd(ffmpeg, proxy.url, s, e, out, precise)
            self.ui(self.log, f"Cutting {fmt_time(s)} -> {fmt_time(e)} with {conns} connection"
                              f"{'s' if conns != 1 else ''} ...")
            flags = subprocess.CREATE_NO_WINDOW if sys.platform.startswith("win") else 0
            self.proc = subprocess.Popen(cmd, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                         creationflags=flags)
            buf = b""
            tail = []
            while True:
                chunk = self.proc.stderr.read(256)
                if not chunk:
                    break
                buf += chunk
                parts = re.split(rb"[\r\n]", buf)
                buf = parts.pop()
                for p in parts:
                    line = p.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    tail.append(line)
                    tail = tail[-12:]
                    m = re.search(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", line)
                    if m:
                        done = (int(m.group(1)) * 3600 + int(m.group(2)) * 60
                                + float(m.group(3)))
                        pct = min(100.0, done / total * 100)
                        self.ui(self.set_progress, pct, f"{fmt_dur(done)} / {fmt_dur(total)}")
            rc = self.proc.wait()
            if self.cancelled:
                if os.path.exists(out):
                    try:
                        os.remove(out)
                    except OSError:
                        pass
                item.pop("out", None)
                return "cancelled", "", False
            if rc == 0 and os.path.exists(out):
                size = os.path.getsize(out)
                item["size"] = size
                self.ui(self.set_progress, 100, "done")
                save_cookies(opener)
                extra = (f", {human_size(proxy.bytes_cached)} from the saved cache"
                         if proxy.bytes_cached else "")
                self.ui(self.log, f"Saved: {out}  ({human_size(size)}, fetched "
                                  f"{human_size(proxy.bytes_fetched)} from Drive{extra})")
                return "done", os.path.basename(out) + f"  ·  {human_size(size)}", False
            item.pop("out", None)
            err = proxy.error or "; ".join(tail[-2:]) or f"ffmpeg code {rc}"
            return "failed", err, bool(proxy.error and "web page" in proxy.error)
        finally:
            self.done_bytes += proxy.bytes_fetched
            self.cur_proxy = None
            proxy.stop()

    def finish_all(self, ok, fail):
        self.running = False
        self.paused = False
        self.set_busy(False)
        self.gif.stop()
        self.set_idle_visible(True)
        self.st_cut.configure(text="idle")
        self.st_eta.configure(text="-")
        self.st_speed.configure(text="-")
        self.conn_bars.set_slots([])
        self.conn_lbl.configure(text="")
        self.set_pill_idle()
        self._tidy_cache()
        self.after(50, self.draw_hero_bar)
        for it in self.items:
            if it["status"] == "running":
                it["status"] = "cancelled"
        self._save_queue()
        self.refresh_queue()
        if self.cancelled:
            self.log("Cancelled.")
            self.ring_sub = "cancelled"
            self.ring.set(self.ring.pct, "cancelled")
            self.sfx.play("error")
        elif fail:
            self.log(f"Finished: {ok} saved, {fail} failed.")
            self.ring_sub = "errors"
            self.ring.set(self.ring.pct if ok else 0, "errors")
            self.sfx.play("error")
        else:
            self.log(f"All done: {ok} clip(s) saved.")
            self.ring_pct, self.ring_sub = 100, "all done"
            self.ring.set(100, "all done")
            self.sfx.play("done")
            if self.open_done.get():
                self.open_folder()


# -------------------------------------------------------------------- app --
class App(UIMixin, LogicMixin, OrbMixin, tk.Tk):
    def __init__(self, intro=True):
        super().__init__()
        self.cfg = Settings()
        apply_theme(self.cfg.get("theme"))
        self.sfx = Sfx(self.cfg)
        self._uiq = queue.Queue()
        global CLICK
        CLICK = lambda: self.sfx.play("click")
        try:                                   # own taskbar identity + icon
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("DriveClipper.App")
        except Exception:
            pass

        self.withdraw()                        # stay hidden while building: no blank-window flash
        self.title(APP_NAME)
        self.configure(bg=T.BG)
        self.geometry(self.cfg.get("geometry") or "1320x820")
        self.minsize(1240, 770)
        self._imgs = []
        ico = asset("logo.ico")
        if os.path.isfile(ico) and sys.platform.startswith("win"):
            try:
                self.iconbitmap(ico)
            except tk.TclError:
                pass
        else:
            im = self.icon_image(64)
            if im:
                try:
                    self.iconphoto(True, im)
                except tk.TclError:
                    pass

        self.items = []
        self.finfo = {}
        self.resolver = LinkResolver()
        self.log_lines = []
        self.running = False
        self.paused = False
        self.cancelled = False
        self.proc = None
        self.cur_proxy = None
        self.done_bytes = 0
        self.q_idx = self.q_total = 0
        self.q_total_sec = self.cuts_done_sec = self.cur_dur = 0.0
        self.cut_pct = 0.0
        self.cut_t0 = 0.0
        self.last_t = time.time()
        self.meter = Meter(4.0)
        self.pmeter = Meter(8.0)
        self.speed = 0.0
        self.net_last = None
        self.net_speed = 0.0
        self._testing = False
        self._link_job = None
        self.ring_pct, self.ring_sub = 0, ""
        self.cookie_busy = False
        self.cookie_stop = False
        self.cookie_msg = ""
        self.cur_page = "clip"
        self.pin_mode = False
        self.pin = None
        self._saved_geo = ""

        self.orb = None
        self._water_cv = None
        self._water_job = None
        self._orb_preview_on = False
        prune_cache(14)
        self._vars()
        self._orb_vars()
        ff = find_ffmpeg(self.ffmpeg_v.get())
        self.log(f"ffmpeg: {ff}" if ff else
                 "ffmpeg NOT found. Put ffmpeg.exe next to this script, or run: "
                 "winget install Gyan.FFmpeg  (then reopen).")
        self._load_queue()
        self._build_all()
        self._restore()
        self.bind("<Unmap>", self._on_unmap)
        self.bind("<Map>", self._on_map)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(25, self._pump)
        self.after(500, self.tick)
        self.after(400, self._link_settled)

        self.intro = None
        if intro and self.cfg.get("intro") and not self.cfg.get("_intro_off"):
            it = Intro(self, ff, self._intro_done)
            if it.available():
                self.intro = it
                self.after(30, it.start)
        if self.intro is None:
            self.update_idletasks()
            self.deiconify()

    def _intro_done(self):
        self.intro = None
        try:
            self.deiconify()
            self.lift()
            self.focus_force()
        except tk.TclError:
            pass

    def on_close(self):
        try:
            if self.pin_mode:
                self.cfg.set("pin_pos", f"+{self.winfo_x()}+{self.winfo_y()}")
            else:
                self.cfg.set("geometry", self.geometry())
            self.cfg.save()
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
        finally:
            self.destroy()


def main():
    for name in ("stdin", "stdout", "stderr"):          # a windowed .exe has no console streams
        if getattr(sys, name, None) is None:
            try:
                setattr(sys, name, open(os.devnull, "r" if name == "stdin" else "w"))
            except OSError:
                pass
    try:
        App().mainloop()
    except Exception:
        err = traceback.format_exc()
        try:
            with open(os.path.join(DATA_DIR, "error.log"), "w", encoding="utf-8") as f:
                f.write(err)
            messagebox.showerror(APP_NAME, "Drive Clipper crashed. Details were saved to:\n"
                                           + os.path.join(DATA_DIR, "error.log") + "\n\n" + err[-600:])
        except Exception:
            print(err)


if __name__ == "__main__":
    main()
