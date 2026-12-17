#!/usr/bin/env python3
"""
Lumitron screen-mirror worker (runs under the *system* python3).

Spawned by the lumitron daemon (`lumitron_host.screen.ScreenMirror`). It needs PyGObject
(Gio/GLib/Gst/GstVideo) and numpy from the system packages, which the daemon's
uv venv deliberately does not carry, so it lives in its own process and talks
JSON lines over stdin/stdout:

  stdin  (commands):  {"cmd": "capture_start"} | {"cmd": "capture_stop"}
                      {"cmd": "contrast", "step": -8..8}
                      {"cmd": "rect", "x", "y", "w", "h", "sw", "sh"}   physical px
                      {"cmd": "sampler", "name": "box|linear|nearest|contrast"}
                      {"cmd": "mode", "mode": "preview|stream|still|cancel|idle"}
                      {"cmd": "select_begin"} | {"cmd": "quit"}
  stdout (events):    {"ev": "capture", "state": "started|stopped|failed", ...}
                      {"ev": "peers", "peers": [...]} | {"ev": "stats", ...}
                      {"ev": "still_done"} | {"ev": "log", "msg": ...}

Capture: xdg-desktop-portal ScreenCast (monitor, cursor hidden, persistent
restore token) -> pipewiresrc -> appsink. Whole frames are mapped and cropped in
numpy so the box can move over a static screen without waiting for damage.

Wire format: Lumitron Screen Protocol v1 (see lumitron/demo_screenshot.py).

``MirrorCore`` is everything but the capture and the event loop (sampling, encoding, panels, modes), so the
Windows worker (``oslayer/windows/screen_worker.py``: GDI grabs of the box's neighbourhood, a plain thread loop)
shares it. ``{"cmd": "scope", "hosts": [ip, ...] | null}`` limits streaming to the paired panel: a screen-scene
``BPONG S`` carries no device id, so discovery alone also finds other PCs' panels.
"""

from __future__ import annotations

import base64
import json
import os
import random
import socket
import sys
import time
from pathlib import Path

import numpy as np

try:  # Linux capture only: the portable MirrorCore (and the Windows worker on top of it) needs just numpy
    import gi

    gi.require_version("Gst", "1.0")
    gi.require_version("GstVideo", "1.0")
    from gi.repository import Gio, GLib, Gst, GstVideo
except (ImportError, ValueError):
    Gio = GLib = Gst = GstVideo = None

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
SCREENCAST_IFACE = "org.freedesktop.portal.ScreenCast"
REQUEST_IFACE = "org.freedesktop.portal.Request"
SESSION_IFACE = "org.freedesktop.portal.Session"

MAX_PAYLOAD = 1400          # keeps every datagram below the 1472-byte UDP MTU payload
FLAG_END = 1
FLAG_FULL = 2
SETTLE_S = 0.5              # one full refresh this long after the last change
STILL_RESENDS_S = (0.15, 0.5)
SHOW_PROBE_INTERVAL_S = 0.15
SHOW_READY_TIMEOUT_S = 4.0
PEER_TTL_S = 20.0
PROBE_INTERVAL_S = 3.0
SWEEP_INTERVAL_S = 6.0

SAMPLERS = ("linear", "detail", "sharp", "pixel", "outline")
PIXEL_SAMPLERS = ("pixel", "outline")      # art-grid aware; "outline" adds dark-outline priority
CONTRAST_STEPS = 8            # contrast range is -8..+8 steps
CONTRAST_BASE = 1.12          # factor per step (+8 ~= 2.5x, -8 ~= 0.4x)

# Channel indices (R, G, B) inside a 4-byte pixel for each 8-bit format
_FMT_RGB_IDX = {
    "BGRx": (2, 1, 0), "BGRA": (2, 1, 0),
    "RGBx": (0, 1, 2), "RGBA": (0, 1, 2),
    "xRGB": (1, 2, 3), "ARGB": (1, 2, 3),
    "xBGR": (3, 2, 1), "ABGR": (3, 2, 1),
}

_SRGB_TO_LIN = np.array(
    [(v / 255.0) / 12.92 if v <= 10 else (((v / 255.0) + 0.055) / 1.055) ** 2.4 for v in range(256)],
    dtype=np.float32,
)


def emit(ev: str, **kw) -> None:
    kw["ev"] = ev
    try:
        sys.stdout.write(json.dumps(kw) + "\n")
        sys.stdout.flush()
    except (BrokenPipeError, OSError):
        os._exit(0)


def log(msg: str) -> None:
    emit("log", msg=msg)


# =============================================================================
# Samplers (frame -> panel pixels)
# =============================================================================
def _box_axis(arr: np.ndarray, n_out: int, axis: int) -> np.ndarray:
    """
    Exact area-average resample along one axis via a prefix sum (integral image).
    Fractional cell edges interpolate the prefix sum, which is exact for
    piecewise-constant pixels, so non-integer box sizes (Alt+wheel) stay correct.
    """
    n_in = arr.shape[axis]
    if n_in == n_out:
        return arr.astype(np.float32, copy=False)
    c = np.cumsum(arr, axis=axis, dtype=np.float64)
    pad = [(0, 0)] * arr.ndim
    pad[axis] = (1, 0)
    c = np.pad(c, pad)
    edges = np.arange(n_out + 1, dtype=np.float64) * (n_in / n_out)
    i0 = np.minimum(np.floor(edges).astype(np.intp), n_in - 1)
    f = edges - i0
    lo = np.take(c, i0, axis=axis)
    hi = np.take(c, i0 + 1, axis=axis)
    shape = [1] * arr.ndim
    shape[axis] = n_out + 1
    s_at = lo + (hi - lo) * f.reshape(shape)
    out = np.diff(s_at, axis=axis) / (n_in / n_out)
    return out.astype(np.float32)


def _box(src: np.ndarray, cols: int, rows: int) -> np.ndarray:
    return _box_axis(_box_axis(src, cols, 1), rows, 0)


def _lin_to_srgb_u8(lin: np.ndarray) -> np.ndarray:
    lin = np.clip(lin, 0.0, 1.0)
    s = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * np.power(lin, 1.0 / 2.4) - 0.055)
    return np.clip(s * 255.0 + 0.5, 0, 255).astype(np.uint8)


def _cell_ids(h: int, w: int, cols: int, rows: int) -> np.ndarray:
    """(h, w) index of the panel cell each source pixel falls in (floor mapping)."""
    cy = (np.arange(h) * rows) // h
    cx = (np.arange(w) * cols) // w
    return cy[:, None] * cols + cx[None, :]


def _cell_mean(vals: np.ndarray, ids: np.ndarray, n: int) -> np.ndarray:
    """Per-cell mean of (h, w, 3) values -> (n, 3)."""
    flat = ids.ravel()
    cnt = np.bincount(flat, minlength=n).astype(np.float64)
    cnt[cnt == 0] = 1.0
    v = vals.reshape(-1, 3)
    return np.stack([np.bincount(flat, weights=v[:, c], minlength=n) for c in range(3)], axis=1) / cnt[:, None]


def _limit_samples(region: np.ndarray, budget: int = 400_000) -> np.ndarray:
    """Stride huge regions so per-pixel samplers stay fast (cells still get >= ~600 samples)."""
    h, w = region.shape[:2]
    if h * w <= budget:
        return region
    step = int(np.ceil(np.sqrt(h * w / budget)))
    return region[::step, ::step]


def _sample_detail(region: np.ndarray, cols: int, rows: int, lam: float = 1.0) -> np.ndarray:
    """
    Detail-preserving downscaling (DPID; Weber et al., SIGGRAPH Asia 2016).
    Each cell is a weighted mean where a pixel's weight is its (perceptual, sRGB)
    distance from a smoothed local reference raised to lambda, so thin lines,
    text and texture that a plain average would wash out keep their contrast.
    Weights come from sRGB distances; the averaging itself is in linear light.
    """
    region = _limit_samples(region)
    h, w = region.shape[:2]
    n = rows * cols
    ids = _cell_ids(h, w, cols, rows)
    srgb = region.astype(np.float32) / 255.0
    lin = _SRGB_TO_LIN[region]

    # Reference: cell means smoothed with a 3x3 [1 2 1] kernel (as in the paper's guidance image)
    ref = _cell_mean(srgb, ids, n).reshape(rows, cols, 3)
    pad = np.pad(ref, ((1, 1), (1, 1), (0, 0)), mode="edge")
    k = np.array([1.0, 2.0, 1.0])
    sm = sum(k[a] * pad[a:a + rows, :, :] for a in range(3)) / 4.0
    pad = np.pad(sm, ((0, 0), (1, 1), (0, 0)), mode="edge")
    sm = sum(k[a] * pad[:, a:a + cols, :] for a in range(3)) / 4.0
    ref_px = sm.reshape(n, 3)[ids]                                   # (h, w, 3)

    d = np.sqrt(((srgb - ref_px) ** 2).sum(axis=2)) / np.sqrt(3.0)   # 0..1
    wgt = np.power(d, lam) + 1e-4                                    # epsilon: flat cells fall back to the mean
    flat = ids.ravel()
    wsum = np.bincount(flat, weights=wgt.ravel(), minlength=n)
    lw = lin.reshape(-1, 3) * wgt.reshape(-1, 1)
    out = np.stack([np.bincount(flat, weights=lw[:, c], minlength=n) for c in range(3)], axis=1) / wsum[:, None]
    return _lin_to_srgb_u8(out.reshape(rows, cols, 3))


# ---- Pixel art: art-grid detection + outline-preserving vote -----------------
GRID_MIN_PITCH = 2.0          # screen px per art pixel
GRID_MAX_PITCH = 64.0
GRID_MIN_SCORE = 0.6          # phase coherence of colour edges at the grid frequency (0..1)
GRID_EDGE_T = 28              # max channel step that counts as a colour edge (ignores JPEG ringing)
GRID_WINDOW = 384             # detection window around the box (px), grown with big boxes
GRID_WINDOW_MAX = 768
DARK_RATIO = 0.5              # outline colour: luma <= half the cell's main colour ...
DARK_MIN_GAP = 0.12           # ... and at least this much darker (0..1 luma)
DARK_MIN_SHARE = 0.15         # ... covering at least this share of the cell (no-grid fallback)
_LUMA = np.array([0.2126, 0.7152, 0.0722])


def detect_grid(win: np.ndarray):
    """
    Find the pixel-art grid in a (h, w, 3) uint8 window. Pixel art upscaled on screen
    has colour edges only on a lattice, so the edge-position signal along each axis is
    strongly periodic. The fundamental (largest pitch whose edges stay phase-coherent)
    is the art-pixel size; fractional pitches (non-integer scaling) work too.
    Returns (pitch, phase_x, phase_y, score) in window px (art pixels start at
    phase + m * pitch), or None.
    """
    h, w = win.shape[:2]
    if h < 16 or w < 16:
        return None
    a = win.astype(np.int16)
    ex = (np.abs(a[:, 1:] - a[:, :-1]).max(axis=2) > GRID_EDGE_T).sum(axis=0).astype(np.float64)
    ey = (np.abs(a[1:] - a[:-1]).max(axis=2) > GRID_EDGE_T).sum(axis=1).astype(np.float64)
    tot = ex.sum() + ey.sum()
    if tot <= 0 or np.count_nonzero(ex) + np.count_nonzero(ey) < 8:
        return None
    n = max(w, h)
    m = 1 << int(np.ceil(np.log2(n * 8)))                           # 8x zero padding: fine pitch resolution
    s = (np.abs(np.fft.rfft(ex, m)) + np.abs(np.fft.rfft(ey, m))) / tot
    pmax = min(GRID_MAX_PITCH, min(w, h) / 4.0)                    # need >= 4 periods in view
    lo = int(np.ceil(m / pmax))
    hi = min(len(s) - 2, int(m / GRID_MIN_PITCH))
    if hi <= lo:
        return None
    band = s[lo:hi + 1]
    smax = float(band.max())
    thr = max(GRID_MIN_SCORE, 0.8 * smax)                          # every lattice harmonic scores high;
    above = np.nonzero(band >= thr)[0]                              # the lowest one is the art pixel
    if len(above) == 0:
        return None
    k = lo + int(above[0])
    while k < hi and s[k + 1] > s[k]:                               # climb to the peak of that lobe
        k += 1
    y0, y1, y2 = s[k - 1], s[k], s[k + 1]
    den = y0 - 2 * y1 + y2
    kf = k + (0.5 * (y0 - y2) / den if den < 0 else 0.0)            # parabolic refinement
    f = kf / m
    pitch = 1.0 / f

    def phase(e):
        if e.sum() <= 0:
            return 0.0
        z = (e * np.exp(-2j * np.pi * f * np.arange(len(e)))).sum()
        # edge index j sits on the boundary that starts pixel j + 1
        return float((1.0 - np.angle(z) / (2 * np.pi * f)) % pitch)

    return pitch, phase(ex), phase(ey), float(s[k])


def _vote(colors: np.ndarray, ids: np.ndarray, n: int, min_share: float = DARK_MIN_SHARE, outline: bool = True):
    """
    Per-cell colour vote with outline priority. colors (N, 3) 0..255, ids (N,) cell index.
    Colours are bucketed (4 bits/channel) so compression noise doesn't split votes.
    The cell gets its dominant bucket's mean colour, unless a clearly darker bucket
    (outline, eye, seam) covers enough of the cell: then the dark one wins, so thin
    outlines survive downscaling instead of being outvoted by the fill.
    Returns (n, 3) float colours and (n,) bool "cell had any elements".
    """
    colors = np.asarray(colors, dtype=np.float64)
    ids = ids.astype(np.int64)
    q = np.clip(colors, 0, 255).astype(np.int64) >> 4
    key = (ids << 12) | (q[:, 0] << 8) | (q[:, 1] << 4) | q[:, 2]
    uniq, inv, counts = np.unique(key, return_inverse=True, return_counts=True)
    g = len(uniq)
    gmean = np.stack([np.bincount(inv, weights=colors[:, c], minlength=g) for c in range(3)], axis=1) / counts[:, None]
    gcell = uniq >> 12
    cell_n = np.bincount(ids, minlength=n).astype(np.float64)
    safe_n = np.maximum(cell_n, 1.0)
    cmean = np.stack([np.bincount(ids, weights=colors[:, c], minlength=n) for c in range(3)], axis=1) / safe_n[:, None]

    # Dominant bucket (ties -> closest to the cell mean)
    score = counts * 1024.0 - np.abs(gmean - cmean[gcell]).sum(axis=1)
    order = np.lexsort((score, gcell))
    last = np.r_[gcell[order][1:] != gcell[order][:-1], True]
    dom = np.zeros(n, dtype=np.int64)
    dom[gcell[order[last]]] = order[last]
    if not outline:
        return gmean[dom], cell_n > 0

    # Darkest bucket with enough coverage
    lum = gmean @ _LUMA / 255.0
    minc = np.maximum(1.0, np.ceil(min_share * cell_n))
    lum_ok = np.where(counts >= minc[gcell], lum, np.inf)
    order = np.lexsort((-lum_ok, gcell))                            # darkest qualifying bucket is last
    last = np.r_[gcell[order][1:] != gcell[order][:-1], True]
    dark = dom.copy()
    dark[gcell[order[last]]] = order[last]

    ld, lm = lum_ok[dark], lum[dom]
    use_dark = np.isfinite(ld) & (ld <= DARK_RATIO * lm) & (lm - ld >= DARK_MIN_GAP)
    pick = np.where(use_dark, dark, dom)
    return gmean[pick], cell_n > 0


def _sample_pixel(region: np.ndarray, cols: int, rows: int, outline: bool) -> np.ndarray:
    """Pixel-art fallback when no art grid is found: colour vote over screen pixels."""
    region = _limit_samples(region)
    h, w = region.shape[:2]
    ids = _cell_ids(h, w, cols, rows).ravel()
    out, _ = _vote(region.reshape(-1, 3), ids, rows * cols, outline=outline)
    return np.clip(out + 0.5, 0, 255).astype(np.uint8).reshape(rows, cols, 3)


def _art_means(crop_fn, p: float, phx: float, phy: float, ax: np.ndarray, ay: np.ndarray) -> np.ndarray:
    """
    Colour of art pixels (ax, ay): the mean of each one's central half, read from the
    frame via crop_fn(x, y, w, h) -> (h, w, 3). Ignores anti-aliased / ringing borders.
    """
    hw = max(0.5, p * 0.25)
    cx = phx + (ax + 0.5) * p
    cy = phy + (ay + 0.5) * p
    x0 = np.round(cx - hw).astype(np.int64)
    x1 = np.maximum(x0 + 1, np.round(cx + hw).astype(np.int64))
    y0 = np.round(cy - hw).astype(np.int64)
    y1 = np.maximum(y0 + 1, np.round(cy + hw).astype(np.int64))
    bx, by = int(x0.min()), int(y0.min())
    reg = crop_fn(bx, by, int(x1.max()) - bx, int(y1.max()) - by).astype(np.float64)
    ii = np.pad(reg.cumsum(0).cumsum(1), ((1, 0), (1, 0), (0, 0)))
    X0, X1 = (x0 - bx)[None, :], (x1 - bx)[None, :]
    Y0, Y1 = (y0 - by)[:, None], (y1 - by)[:, None]
    tot = ii[Y1, X1] - ii[Y0, X1] - ii[Y1, X0] + ii[Y0, X0]
    area = ((Y1 - Y0) * (X1 - X0)).astype(np.float64)[..., None]
    return tot / area


def sample_pixel_grid(crop_fn, x: float, y: float, w: float, h: float, cols: int, rows: int, grid,
                      outline: bool = False) -> np.ndarray:
    """
    Grid-aware pixel art. The box (x, y, w, h) is first aligned to the art grid (moves at
    most half an art pixel). Then:
      <= 1 art px per LED: each LED takes the art pixel under its centre (lossless when
                           the box is snapped to whole art pixels)
      >  1 art px per LED: colour vote over the art pixels in each LED cell; with
                           outline=True a clearly darker colour crossing the cell wins
    """
    p, phx, phy = grid[0], grid[1], grid[2]
    x = phx + round((x - phx) / p) * p
    y = phy + round((y - phy) / p) * p
    cw, ch = w / cols, h / rows
    # Nearest art pixel under every LED centre
    nx = np.floor((x + (np.arange(cols) + 0.5) * cw - phx) / p).astype(np.int64)
    ny = np.floor((y + (np.arange(rows) + 0.5) * ch - phy) / p).astype(np.int64)
    if cw <= p * 1.02 and ch <= p * 1.02:
        ux, ix = np.unique(nx, return_inverse=True)
        uy, iy = np.unique(ny, return_inverse=True)
        art = _art_means(crop_fn, p, phx, phy, ux, uy)
        out = art[iy[:, None], ix[None, :]]
        return np.clip(out + 0.5, 0, 255).astype(np.uint8)
    # Art pixels whose centres fall inside the box, voted per LED cell
    ax = np.arange(int(np.ceil((x - phx) / p - 0.5)), int(np.floor((x + w - phx) / p - 0.5)) + 1)
    ay = np.arange(int(np.ceil((y - phy) / p - 0.5)), int(np.floor((y + h - phy) / p - 0.5)) + 1)
    if len(ax) == 0 or len(ay) == 0:
        return np.zeros((rows, cols, 3), dtype=np.uint8)
    art = _art_means(crop_fn, p, phx, phy, ax, ay)
    cx = np.clip(np.floor((phx + (ax + 0.5) * p - x) / cw), 0, cols - 1).astype(np.int64)
    cy = np.clip(np.floor((phy + (ay + 0.5) * p - y) / ch), 0, rows - 1).astype(np.int64)
    ids = (cy[:, None] * cols + cx[None, :]).ravel()
    # A dark colour must cover about one full line through the cell (r of r*r art pixels):
    # straight and diagonal outlines survive, lone dark corners and specks don't spread.
    r = np.sqrt(cw * ch) / p
    voted, has = _vote(art.reshape(-1, 3), ids, rows * cols, min_share=min(0.5, 0.95 / r), outline=outline)
    if not has.all():                                               # (rare) empty cells: nearest art pixel
        ux, ix = np.unique(nx, return_inverse=True)
        uy, iy = np.unique(ny, return_inverse=True)
        nn = _art_means(crop_fn, p, phx, phy, ux, uy)[iy[:, None], ix[None, :]].reshape(-1, 3)
        voted = np.where(has[:, None], voted, nn)
    return np.clip(voted + 0.5, 0, 255).astype(np.uint8).reshape(rows, cols, 3)


def _sharpen(out: np.ndarray, amount: float = 0.6) -> np.ndarray:
    """Light unsharp mask on the tiny panel image (3x3 [1 2 1] blur)."""
    f = out.astype(np.float32)
    k = np.array([1.0, 2.0, 1.0])
    rows, cols = f.shape[:2]
    pad = np.pad(f, ((1, 1), (0, 0), (0, 0)), mode="edge")
    b = sum(k[a] * pad[a:a + rows] for a in range(3)) / 4.0
    pad = np.pad(b, ((0, 0), (1, 1), (0, 0)), mode="edge")
    b = sum(k[a] * pad[:, a:a + cols] for a in range(3)) / 4.0
    return np.clip(f + amount * (f - b) + 0.5, 0, 255).astype(np.uint8)


def sample_region(region: np.ndarray, cols: int, rows: int, sampler: str) -> np.ndarray:
    """
    region: (h, w, 3) uint8 RGB -> (rows, cols, 3) uint8 RGB.
      linear  "Smooth":    exact area average in linear light (general purpose)
      detail  "Detail":    DPID detail-preserving downscale (photos, text, thin lines)
      sharp   "Sharp":     Smooth + light unsharp mask (photos at moderate zoom)
      pixel   "Pixel art":     grid-aware majority colour (see sample_pixel_grid); no-grid fallback here
      outline "Pixel outline": the same, but clearly darker outlines win their cells when zoomed out
    """
    h, w = region.shape[:2]
    if w == cols and h == rows:
        return np.ascontiguousarray(region)                          # 1:1 is exact for every mode
    if sampler in PIXEL_SAMPLERS:
        return _sample_pixel(region, cols, rows, sampler == "outline")
    if sampler == "detail":
        return _sample_detail(region, cols, rows)
    smooth = _lin_to_srgb_u8(_box(_SRGB_TO_LIN[region], cols, rows))
    if sampler == "sharp":
        return _sharpen(smooth)
    return smooth


def apply_contrast(out: np.ndarray, step: int) -> np.ndarray:
    """
    Contrast about mid-grey in sRGB (perceptual) space. Positive steps push darks
    below the panel's black point (velvet blacks) and brights toward full; negative
    steps flatten toward grey. Applied to the tiny resampled frame, so it's free.
    """
    if step == 0:
        return out
    f = CONTRAST_BASE ** step
    v = (out.astype(np.float32) - 127.5) * f + 127.5
    return np.clip(v + 0.5, 0, 255).astype(np.uint8)


def cover_rect(x: float, y: float, w: float, h: float, cols: int, rows: int):
    """Shrink (x, y, w, h) about its centre to the panel's aspect ratio."""
    want = cols / rows
    if w / h > want:
        nw = h * want
        return x + (w - nw) / 2.0, y, nw, h
    nh = w / want
    return x, y + (h - nh) / 2.0, w, nh


# =============================================================================
# Delta-band encoder
# =============================================================================
def encode(prev: bytes | None, cur: bytes, cols: int, rows: int, seq: int, force_full: bool = False) -> list[bytes]:
    row_bytes = cols * 3
    max_rows = max(1, MAX_PAYLOAD // row_bytes)
    full_runs = [(0, rows)]
    if force_full or prev is None or len(prev) != len(cur):
        runs, flags = full_runs, FLAG_FULL
    else:
        a = np.frombuffer(prev, dtype=np.uint8).reshape(rows, row_bytes)
        b = np.frombuffer(cur, dtype=np.uint8).reshape(rows, row_bytes)
        changed = np.any(a != b, axis=1)
        if not changed.any():
            return []
        runs = []
        r = 0
        while r < rows:
            if changed[r]:
                s = r
                while r < rows and changed[r]:
                    r += 1
                # Merging across a gap of <= 2 rows is cheaper than another header + datagram
                if runs and s - (runs[-1][0] + runs[-1][1]) <= 2:
                    runs[-1] = (runs[-1][0], r - runs[-1][0])
                else:
                    runs.append((s, r - s))
            else:
                r += 1
        flags = 0
        full_pkts = -(-rows // max_rows)
        delta_pkts = sum(-(-n // max_rows) for _, n in runs)
        if delta_pkts >= full_pkts:
            runs, flags = full_runs, FLAG_FULL

    bands = []
    for y0, n in runs:
        y = y0
        while y < y0 + n:
            k = min(max_rows, y0 + n - y)
            bands.append((y, k))
            y += k
    out = []
    last = len(bands) - 1
    for i, (y, k) in enumerate(bands):
        f = flags | (FLAG_END if i == last else 0)
        out.append(bytes((70, seq & 255, f, y, k)) + cur[y * row_bytes:(y + k) * row_bytes])
    return out


# =============================================================================
# LAN discovery helpers (same unicast BPING approach as lumitron_host.mouse)
# =============================================================================
def _local_ipv4() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.0.2.1", 80))  # RFC 5737; picks the default route, sends nothing
            return str(s.getsockname()[0])
        finally:
            s.close()
    except OSError:
        return ""


def _arp_peers() -> list[str]:
    ips = []
    try:
        for line in Path("/proc/net/arp").read_text(encoding="utf-8").splitlines()[1:]:
            parts = line.split()
            if len(parts) < 4 or parts[2] == "0x0" or parts[3] == "00:00:00:00:00:00":
                continue
            if parts[0].startswith("127.") or parts[0].endswith(".255"):
                continue
            ips.append(parts[0])
    except Exception:
        pass
    return ips


class Peer:
    def __init__(self, ip: str, cols: int, rows: int, boot: int):
        self.ip = ip
        self.cols = cols
        self.rows = rows
        self.boot = boot
        self.last_seen = time.monotonic()
        self.alive = True
        self.prev: bytes | None = None      # what the panel is showing (as far as we know)
        self.need_full = True
        self.settled = True
        self.last_change = 0.0
        self.seq = random.randrange(256)

    def info(self) -> dict:
        return {"ip": self.ip, "cols": self.cols, "rows": self.rows, "boot": self.boot,
                "alive": self.alive, "has_image": self.prev is not None}


# =============================================================================
# Worker
# =============================================================================
class MirrorCore:
    """The platform-free half of the worker. Subclasses supply the capture (``capture_start``,
    ``_teardown_capture``, ``_pull_frame`` filling ``frame``), the loop (``_stop_loop``, ``_schedule_sweep``) and
    LAN neighbour hints."""

    def __init__(self, port: int, target: str, fps: int, send_localhost: bool,
                 neighbour_ips=None, token_path: Path | None = None):
        self.port = port
        self.target = (target or "").strip()
        self.fps = max(5, min(60, fps))
        self.send_localhost = send_localhost
        self.token_path = token_path
        self._neighbour_ips = neighbour_ips or _arp_peers

        # Capture state
        self.capture_state = "stopped"
        self.frame: np.ndarray | None = None        # (H, W, 4) uint8 view of last frame bytes
        self.frame_origin = (0, 0)                  # where frame[0, 0] sits in stream px (Windows grabs a part)
        self.frame_rgb_idx = (2, 1, 0)
        self.frame_ts = 0.0
        self.frame_gen = 0
        self.stream_pos: tuple[float, float] | None = None    # logical px (region / monitor offset)
        self.stream_size: tuple[float, float] | None = None   # logical px
        self._geometry_reported = False

        # Selection & output state
        self.rect = None                            # (x, y, w, h, sw, sh, lw, lh); physical px + logical screen size
        self.sampler = "linear"
        self.contrast = 0
        self.mode = "idle"
        self.params_gen = 0
        self._rendered_key = None
        self.outputs: dict[tuple[int, int], bytes] = {}
        self.last_crop: tuple[int, int, int, int] | None = None
        self._log_next_crop = False
        self.still_resends: list[float] = []
        self._pending_show: dict | None = None
        self.snapshot: dict[str, bytes | None] = {}
        self.grid: tuple[float, float, float, float] | None = None   # pitch, phase x/y (stream px), score
        self._grid_key = None
        self._grid_t = 0.0
        self._grid_frame = -1
        self._grid_sent = None

        # Network
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        try:
            self.sock.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, 0x10)
        except OSError:
            pass
        self.sock.bind(("0.0.0.0", 0))
        self.peers: dict[str, Peer] = {}
        self.scope: set[str] | None = None          # None: LAN discovery; else only these panels (+ localhost)
        self._last_probe = 0.0
        self._last_sweep = 0.0
        self._sweep_iter = None

        # Stats
        self.pkts = 0
        self.bytes = 0
        self.frames_sent = 0
        self._stats_t = time.monotonic()
        self._stats_pkts = 0
        self._stats_bytes = 0
        self._stats_frames = 0
        self._stdin_buf = b""

    # ------------------------------------------------------------------ loop / capture hooks
    def capture_start(self) -> None:
        raise NotImplementedError

    def _teardown_capture(self) -> None:
        raise NotImplementedError

    def _pull_frame(self) -> bool:
        raise NotImplementedError

    def _stop_loop(self) -> None:
        raise NotImplementedError

    def _schedule_sweep(self, step) -> None:
        """Call ``step()`` every ~15 ms until it returns False."""
        raise NotImplementedError

    def quit(self) -> None:
        self.capture_stop()
        self._stop_loop()

    # ------------------------------------------------------------------ commands
    def _on_command_line(self, line: bytes) -> None:
        if line.strip():
            try:
                self._handle(json.loads(line))
            except Exception as e:  # keep the worker alive on bad input
                log(f"command error: {e!r}")

    def _allowed(self, ip: str) -> bool:
        if self._pending_show is not None and ip == self._pending_show["host"]:
            return True
        return self.scope is None or ip in self.scope or ip == "127.0.0.1"

    def _set_scope(self, hosts) -> None:
        scope = None if hosts is None else {str(h) for h in hosts if h}
        if scope == self.scope:
            return
        self.scope = scope
        dropped = [ip for ip in self.peers if not self._allowed(ip)]
        for ip in dropped:
            del self.peers[ip]
        log(f"scope {sorted(scope) if scope is not None else 'LAN discovery'}"
            + (f"; dropped {', '.join(dropped)}" if dropped else ""))
        if dropped:
            self._rendered_key = None
            emit("peers", peers=[p.info() for p in self.peers.values()])
        if self.capture_state != "stopped" or self.peers:
            self._probe(force=True)

    def _handle(self, msg: dict) -> None:
        cmd = msg.get("cmd")
        if cmd == "rect":
            self.rect = (float(msg["x"]), float(msg["y"]), float(msg["w"]), float(msg["h"]),
                         float(msg.get("sw") or 0), float(msg.get("sh") or 0),
                         float(msg.get("lw") or 0), float(msg.get("lh") or 0))
            self.params_gen += 1
            self._check_geometry()
        elif cmd == "sampler":
            name = str(msg.get("name", "linear"))
            if name in SAMPLERS:
                self.sampler = name
                self.params_gen += 1
        elif cmd == "contrast":
            step = max(-CONTRAST_STEPS, min(CONTRAST_STEPS, int(msg.get("step", 0))))
            if step != self.contrast:
                self.contrast = step
                self.params_gen += 1
        elif cmd == "mode":
            self._set_mode(str(msg.get("mode", "idle")))
        elif cmd == "select_begin":
            self.snapshot = {ip: p.prev for ip, p in self.peers.items()}
        elif cmd == "capture_start":
            self.capture_start()
        elif cmd == "capture_stop":
            self.capture_stop()
        elif cmd == "dump":
            self._dump(str(msg.get("path", "/tmp/lumitron-screen-dump.ppm")))
        elif cmd == "grab":
            self._cmd_grab(msg)
        elif cmd == "show":
            self._cmd_show(msg)
        elif cmd == "scope":
            self._set_scope(msg.get("hosts"))
        elif cmd == "quit":
            self.quit()

    def _probe_one(self, ip: str) -> None:
        try:
            self.sock.sendto(b"BPING\n", (ip, self.port))
        except OSError:
            pass

    def _cancel_pending_show(self, error: str = "cancelled") -> None:
        if self._pending_show is not None:
            ps = self._pending_show
            self._pending_show = None
            emit("shown", id=ps["id"], ok=False, error=error)

    def _cmd_grab(self, msg: dict) -> None:
        req_id = msg.get("id")
        host = str(msg.get("host") or "").strip()
        p = self.peers.get(host) if host else None
        if p is None or p.prev is None:
            emit("grab", id=req_id, ok=False)
            return
        emit("grab", id=req_id, ok=True, cols=p.cols, rows=p.rows,
             rgb=base64.b64encode(p.prev).decode("ascii"))

    def _cmd_show(self, msg: dict) -> None:
        req_id = msg.get("id")
        host = str(msg.get("host") or "").strip()
        try:
            cols, rows = int(msg["cols"]), int(msg["rows"])
            rgb = base64.b64decode(str(msg["rgb"]))
        except Exception as e:
            emit("shown", id=req_id, ok=False, error=f"bad show payload: {e}")
            return
        if not host or not (1 <= cols <= 64 and 1 <= rows <= 64) or len(rgb) != cols * rows * 3:
            emit("shown", id=req_id, ok=False, error="bad show dimensions or RGB length")
            return
        self.capture_stop()
        self._cancel_pending_show("superseded")
        p = self.peers.get(host)
        if p is None:
            p = self.peers[host] = Peer(host, cols, rows, -1)
        else:
            p.cols, p.rows = cols, rows
        p.prev = rgb
        p.need_full = True
        p.settled = True
        self.mode = "still"
        self.still_resends = []
        now = time.monotonic()
        self._pending_show = {
            "id": req_id,
            "host": host,
            "cols": cols,
            "rows": rows,
            "deadline": now + SHOW_READY_TIMEOUT_S,
            "next_probe": now + SHOW_PROBE_INTERVAL_S,
        }
        self._probe_one(host)

    def _check_geometry(self) -> None:
        """
        A region/window share without a reported position cannot be mapped to the
        overlay (KDE omits it), so the box and the captured pixels would disagree.
        Report it once and forget the restore token so the next dialog asks again.
        """
        if self._geometry_reported or self.capture_state != "started" or self.rect is None:
            return
        lw, lh = self.rect[6], self.rect[7]
        if lw <= 0 or lh <= 0 or not self.stream_size or self.stream_pos is not None:
            return
        zw, zh = self.stream_size
        if abs(zw - lw) <= 2 and abs(zh - lh) <= 2:
            return
        self._geometry_reported = True
        try:
            if self.token_path is not None:
                self.token_path.unlink()
        except OSError:
            pass
        log(f"shared area {zw:.0f}x{zh:.0f} != screen {lw:.0f}x{lh:.0f} with no position; need a full-screen share")
        emit("capture", state="mismatch", stream=[zw, zh], screen=[lw, lh])

    def _set_mode(self, mode: str) -> None:
        log(f"mode {self.mode} -> {mode} | rect={self.rect} last_crop={self.last_crop}")
        self._cancel_pending_show("mode changed")
        self._log_next_crop = True
        now = time.monotonic()
        if mode == "still":
            # Freeze NOW from the frame the user was looking at. The selector overlay is
            # excluded from capture, so there's no need to wait for a post-overlay frame,
            # and the daemon holds KDE's Dim Inactive off until "still_sent" arrives.
            self.mode = "still"
            self._rendered_key = None
            self._render_outputs()
            for p in self.peers.values():
                out = self.outputs.get((p.cols, p.rows))
                if p.alive and out is not None:
                    self._send(p, encode(None, out, p.cols, p.rows, p.seq, force_full=True))
                    p.prev = out
                    p.settled = True
                    p.need_full = False
            self.still_resends = [now + d for d in STILL_RESENDS_S]
            emit("still_sent", crop=self.last_crop)
            return
        elif mode == "cancel":
            for ip, prev in self.snapshot.items():
                p = self.peers.get(ip)
                if p is not None and prev is not None:
                    self._send(p, encode(None, prev, p.cols, p.rows, p.seq, force_full=True))
                    p.prev = prev
                    p.settled = True
            self.mode = "idle"
        elif mode in ("preview", "stream", "idle"):
            self.mode = mode
        self._rendered_key = None


    # ------------------------------------------------------------------ capture
    def _capture_failed(self, why: str) -> None:
        log(f"capture failed: {why}")
        self._teardown_capture()
        emit("capture", state="failed", error=why)

    def capture_stop(self) -> None:
        was = self.capture_state
        self._teardown_capture()
        if was != "stopped":
            emit("capture", state="stopped")

    def _fw(self) -> int:
        return 0 if self.frame is None else int(self.frame.shape[1])

    def _fh(self) -> int:
        return 0 if self.frame is None else int(self.frame.shape[0])


    # ------------------------------------------------------------------ frames
    def _render_outputs(self) -> bool:
        """Resample the current rect for each distinct panel size. Returns True if anything changed."""
        if self.frame is None or self.rect is None:
            return False
        key = (self.frame_gen, self.params_gen, tuple(sorted({(p.cols, p.rows) for p in self.peers.values()})))
        if key == self._rendered_key:
            return False
        self._rendered_key = key
        fw, fh = self._fw(), self._fh()
        x, y, w, h, sw, sh, lw, lh = self.rect
        if lw > 0 and lh > 0 and sw > 0 and sh > 0 and self.stream_size:
            # Overlay physical px -> desktop logical px -> stream px (handles region/window shares)
            px, py = self.stream_pos or (0.0, 0.0)
            zw, zh = self.stream_size
            kx = (lw / sw) * (fw / zw)
            ky = (lh / sh) * (fh / zh)
            x, y = (x * lw / sw - px) * (fw / zw), (y * lh / sh - py) * (fh / zh)
            w, h = w * kx, h * ky
        else:
            sx = fw / sw if sw > 0 else 1.0
            sy = fh / sh if sh > 0 else 1.0
            x, y, w, h = x * sx, y * sy, w * sx, h * sy
        changed = False
        grid = self._update_grid(x, y, w, h) if self.sampler in PIXEL_SAMPLERS else None
        sizes = {(p.cols, p.rows) for p in self.peers.values() if p.alive}
        for cols, rows in sizes:
            cx, cy, cw, ch = cover_rect(x, y, w, h, cols, rows)
            iw = max(1, int(round(cw)))
            ih = max(1, int(round(ch)))
            ix = int(round(cx))
            iy = int(round(cy))
            if (ix, iy, iw, ih) != self.last_crop or self._log_next_crop:
                if self._log_next_crop:
                    log(f"crop after mode change ({self.mode}): {(ix, iy, iw, ih)} was {self.last_crop}")
                    self._log_next_crop = False
                self.last_crop = (ix, iy, iw, ih)
            if grid is not None:
                img = sample_pixel_grid(self._crop_padded, cx, cy, cw, ch, cols, rows, grid,
                                        outline=self.sampler == "outline")
            else:
                img = sample_region(self._crop_padded(ix, iy, iw, ih), cols, rows, self.sampler)
            out = apply_contrast(img, self.contrast).tobytes()
            if self.outputs.get((cols, rows)) != out:
                self.outputs[(cols, rows)] = out
                changed = True
        return changed

    def _update_grid(self, x: float, y: float, w: float, h: float):
        """
        Detect the pixel-art grid around the box (stream px). Re-run when the box moves to
        new content, or at most twice a second for changing frames. Small pitch jitter keeps
        the previous pitch so the selector's snapping doesn't wobble.
        """
        now = time.monotonic()
        key = (int((x + w / 2) // 16), int((y + h / 2) // 16), int(w // 16))
        if key == self._grid_key and now - self._grid_t < 0.5:
            return self.grid
        if key == self._grid_key and self.frame_gen == self._grid_frame:
            return self.grid
        self._grid_key, self._grid_t, self._grid_frame = key, now, self.frame_gen
        fw, fh = self._fw(), self._fh()
        side_w = int(min(fw, max(GRID_WINDOW, min(GRID_WINDOW_MAX, w * 1.25))))
        side_h = int(min(fh, max(GRID_WINDOW, min(GRID_WINDOW_MAX, h * 1.25))))
        wx = int(max(0, min(fw - side_w, x + w / 2 - side_w / 2)))
        wy = int(max(0, min(fh - side_h, y + h / 2 - side_h / 2)))
        g = detect_grid(self._crop_padded(wx, wy, side_w, side_h))
        if g is None:
            self.grid = None
        else:
            p = g[0]
            if self.grid is not None and abs(p - self.grid[0]) / self.grid[0] < 0.015:
                p = self.grid[0]
            self.grid = (p, (g[1] + wx) % p, (g[2] + wy) % p, g[3])
        sent = None if self.grid is None else tuple(round(float(v), n) for v, n in zip(self.grid[:3], (3, 2, 2)))
        if sent != self._grid_sent:
            self._grid_sent = sent
            if self.grid is None:
                emit("grid", pitch=0)
            else:
                emit("grid", pitch=sent[0], phase=[sent[1], sent[2]], score=round(float(self.grid[3]), 2))
        return self.grid

    def _dump(self, path: str) -> None:
        if self.frame is None:
            log("dump: no frame yet")
            return
        img = np.ascontiguousarray(self.frame[..., list(self.frame_rgb_idx)])
        if self.last_crop is not None:
            ix, iy, iw, ih = self.last_crop
            fh, fw = img.shape[:2]
            for (x0, y0, x1, y1) in ((ix - 3, iy - 3, ix + iw + 3, iy - 2), (ix - 3, iy + ih + 2, ix + iw + 3, iy + ih + 3),
                                     (ix - 3, iy - 3, ix - 2, iy + ih + 3), (ix + iw + 2, iy - 3, ix + iw + 3, iy + ih + 3)):
                img[max(0, y0):max(0, min(fh, y1)), max(0, x0):max(0, min(fw, x1))] = (255, 0, 255)
        with open(path, "wb") as f:
            f.write(b"P6 %d %d 255\n" % (img.shape[1], img.shape[0]))
            f.write(img.tobytes())
        log(f"dump: wrote {path} crop={self.last_crop} mode={self.mode}")

    def _crop_padded(self, ix: int, iy: int, iw: int, ih: int) -> np.ndarray:
        """RGB crop of the current frame; anything outside the shared area is black."""
        ox, oy = self.frame_origin
        ix, iy = ix - ox, iy - oy                  # into frame coordinates
        fh, fw = self.frame.shape[:2]
        chans = list(self.frame_rgb_idx)
        x0, y0 = max(0, ix), max(0, iy)
        x1, y1 = min(fw, ix + iw), min(fh, iy + ih)
        if x0 == ix and y0 == iy and x1 == ix + iw and y1 == iy + ih:
            return self.frame[iy:iy + ih, ix:ix + iw][..., chans]
        out = np.zeros((ih, iw, 3), dtype=np.uint8)
        if x1 > x0 and y1 > y0:
            out[y0 - iy:y1 - iy, x0 - ix:x1 - ix] = self.frame[y0:y1, x0:x1][..., chans]
        return out

    def _send(self, peer: Peer, pkts: list[bytes]) -> None:
        if not pkts:
            return
        for p in pkts:
            try:
                self.sock.sendto(p, (peer.ip, self.port))
                self.pkts += 1
                self.bytes += len(p)
            except OSError:
                pass
        peer.seq = (peer.seq + 1) & 255
        self.frames_sent += 1

    def _push_live(self, now: float) -> None:
        for p in self.peers.values():
            if not p.alive:
                continue
            out = self.outputs.get((p.cols, p.rows))
            if out is None:
                continue
            if p.need_full:
                self._send(p, encode(None, out, p.cols, p.rows, p.seq, force_full=True))
                p.need_full = False
                p.prev = out
                p.settled = True
                continue
            pkts = encode(p.prev, out, p.cols, p.rows, p.seq)
            if pkts:
                self._send(p, pkts)
                p.prev = out
                p.settled = False
                p.last_change = now
            elif not p.settled and now - p.last_change >= SETTLE_S:
                # Settle refresh: one full frame repairs any band lost while things were moving
                self._send(p, encode(None, out, p.cols, p.rows, p.seq, force_full=True))
                p.settled = True

    def _tick(self) -> bool:
        now = time.monotonic()
        if self._pending_show is not None:
            ps = self._pending_show
            if now >= ps["deadline"]:
                self._pending_show = None
                self.mode = "idle"
                emit("shown", id=ps["id"], ok=False, error="panel did not answer screen probe")
            elif now >= ps["next_probe"]:
                ps["next_probe"] = now + SHOW_PROBE_INTERVAL_S
                self._probe_one(ps["host"])

        if self.capture_state == "started":
            self._pull_frame()

        if self.mode in ("preview", "stream"):
            self._render_outputs()
            self._push_live(now)
        elif self.mode == "still" and self.still_resends:
            if now >= self.still_resends[0]:
                self.still_resends.pop(0)
                for p in self.peers.values():
                    if p.alive and p.prev is not None:
                        self._send(p, encode(None, p.prev, p.cols, p.rows, p.seq, force_full=True))
                if not self.still_resends:
                    self.mode = "idle"
                    emit("still_done")

        # Held image keeper: a rebooted / returning panel gets the last image back
        pending_host = self._pending_show["host"] if self._pending_show is not None else None
        if self.mode in ("idle", "still"):
            for p in self.peers.values():
                if p.ip == pending_host:
                    continue
                if p.alive and p.need_full and p.prev is not None:
                    self._send(p, encode(None, p.prev, p.cols, p.rows, p.seq, force_full=True))
                    p.need_full = False
        return True


    # ------------------------------------------------------------------ discovery
    def _on_udp(self, _ch=None, _cond=None) -> bool:
        changed = False
        while True:
            try:
                data, addr = self.sock.recvfrom(256)
            except (BlockingIOError, OSError):
                break
            parts = data.split()
            if len(parts) < 5 or parts[0] != b"BPONG" or parts[1] != b"S":
                continue
            try:
                cols, rows, boot = int(parts[2]), int(parts[3]), int(parts[4])
            except ValueError:
                continue
            if not (1 <= cols <= 64 and 1 <= rows <= 64):
                continue
            ip = addr[0]
            if not self._allowed(ip):
                continue
            p = self.peers.get(ip)
            now = time.monotonic()
            if self._pending_show is not None and ip == self._pending_show["host"]:
                ps = self._pending_show
                self._pending_show = None
                if p is None:
                    p = self.peers[ip] = Peer(ip, cols, rows, boot)
                if (cols, rows) != (ps["cols"], ps["rows"]):
                    p.cols, p.rows, p.boot = cols, rows, boot
                    p.prev = None
                    p.alive = True
                    p.last_seen = now
                    self.mode = "idle"
                    emit("shown", id=ps["id"], ok=False,
                         error=f"panel size {cols}x{rows} does not match {ps['cols']}x{ps['rows']}")
                    changed = True
                else:
                    p.boot = boot
                    p.alive = True
                    p.last_seen = now
                    p.need_full = False
                    if p.prev is not None:
                        self._send(p, encode(None, p.prev, p.cols, p.rows, p.seq, force_full=True))
                    self.still_resends = [now + d for d in STILL_RESENDS_S]
                    self.mode = "still"
                    emit("shown", id=ps["id"], ok=True, boot=boot)
                    changed = True
            elif p is None:
                p = self.peers[ip] = Peer(ip, cols, rows, boot)
                log(f"panel discovered: {ip} {cols}x{rows}")
                changed = True
            else:
                if p.boot != boot or not p.alive or (p.cols, p.rows) != (cols, rows):
                    if (p.cols, p.rows) != (cols, rows):
                        p.prev = None
                    p.cols, p.rows, p.boot = cols, rows, boot
                    p.need_full = True
                    changed = True
                    log(f"panel {ip} rebooted/returned; resending image")
                p.alive = True
                p.last_seen = now
            if changed:
                self._rendered_key = None
        if changed:
            emit("peers", peers=[p.info() for p in self.peers.values()])
        return True

    def _wants_discovery(self) -> bool:
        return self.capture_state != "stopped" or any(p.prev is not None for p in self.peers.values())

    def _probe(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_probe < PROBE_INTERVAL_S:
            return
        self._last_probe = now
        scoped = self.scope is not None
        cands = set(self.scope) if scoped else set(self._neighbour_ips())
        auto = (not self.target) or self.target == "auto" or self.target.endswith(".255")
        if not auto:
            cands.add(self.target)
        if self.send_localhost:
            cands.add("127.0.0.1")
        cands.update(ip for ip in self.peers if self._allowed(ip))
        for ip in cands:
            try:
                self.sock.sendto(b"BPING\n", (ip, self.port))
            except OSError:
                pass
        if (auto and not scoped and not any(p.alive and p.ip != "127.0.0.1" for p in self.peers.values())
                and now - self._last_sweep >= SWEEP_INTERVAL_S and self._sweep_iter is None
                and self.capture_state != "stopped"):
            self._last_sweep = now
            self._start_sweep(cands)

    def _start_sweep(self, skip: set[str]) -> None:
        local = _local_ipv4()
        parts = local.split(".")
        if len(parts) != 4 or local.startswith("127."):
            return
        prefix = ".".join(parts[:3]) + "."
        ips = [f"{prefix}{i}" for i in range(1, 255) if f"{prefix}{i}" not in skip and f"{prefix}{i}" != local]
        self._sweep_iter = iter([ips[i:i + 32] for i in range(0, len(ips), 32)])

        def _step():
            batch = next(self._sweep_iter, None) if self._sweep_iter is not None else None
            if batch is None:
                self._sweep_iter = None
                return False
            for ip in batch:
                try:
                    self.sock.sendto(b"BPING\n", (ip, self.port))
                except OSError:
                    pass
            return True

        self._schedule_sweep(_step)

    def _housekeeping(self) -> bool:
        now = time.monotonic()
        if self._wants_discovery():
            self._probe()
        pruned = False
        for p in self.peers.values():
            if p.alive and now - p.last_seen > PEER_TTL_S:
                p.alive = False
                pruned = True
                log(f"panel {p.ip} went quiet")
        if pruned:
            emit("peers", peers=[p.info() for p in self.peers.values()])
        dt = now - self._stats_t
        if dt >= 1.0:
            emit("stats", mode=self.mode, capture=self.capture_state, sampler=self.sampler, contrast=self.contrast,
                 fps=round((self.frames_sent - self._stats_frames) / dt, 1),
                 pps=round((self.pkts - self._stats_pkts) / dt, 1),
                 kbps=round((self.bytes - self._stats_bytes) * 8 / 1000 / dt, 1),
                 frame=[self._fw(), self._fh()], crop=self.last_crop, rect=self.rect)
            self._stats_t = now
            self._stats_pkts = self.pkts
            self._stats_bytes = self.bytes
            self._stats_frames = self.frames_sent
        return True


class ScreenWorker(MirrorCore):
    """Linux: xdg-desktop-portal ScreenCast -> PipeWire -> GStreamer appsink, on a GLib main loop."""

    def __init__(self, port: int, target: str, fps: int, send_localhost: bool, token_path: Path):
        super().__init__(port, target, fps, send_localhost, neighbour_ips=_arp_peers, token_path=token_path)
        self.loop = GLib.MainLoop()
        self.bus: Gio.DBusConnection | None = None
        self.session_handle: str | None = None
        self.pipeline: Gst.Pipeline | None = None
        self.appsink = None
        self.pw_fd: int | None = None
        self._req_counter = 0
        self._signal_ids: list[int] = []

    # ------------------------------------------------------------------ main loop
    def run(self) -> None:
        GLib.io_add_watch(GLib.IOChannel.unix_new(sys.stdin.fileno()), GLib.PRIORITY_DEFAULT,
                          GLib.IOCondition.IN | GLib.IOCondition.HUP, self._on_stdin)
        GLib.io_add_watch(GLib.IOChannel.unix_new(self.sock.fileno()), GLib.PRIORITY_DEFAULT,
                          GLib.IOCondition.IN, self._on_udp)
        GLib.timeout_add(max(5, int(1000 / self.fps)), self._tick)
        GLib.timeout_add(250, self._housekeeping)
        self._probe(force=True)
        self.loop.run()

    def _stop_loop(self) -> None:
        self.loop.quit()

    def _schedule_sweep(self, step) -> None:
        GLib.timeout_add(15, step)

    def _on_stdin(self, _ch, cond) -> bool:
        try:
            chunk = os.read(sys.stdin.fileno(), 65536)
        except OSError:
            chunk = b""
        if not chunk:
            self.quit()
            return False
        self._stdin_buf += chunk
        while b"\n" in self._stdin_buf:
            line, self._stdin_buf = self._stdin_buf.split(b"\n", 1)
            self._on_command_line(line)
        return True


    # ------------------------------------------------------------------ portal
    def _sender_path_part(self) -> str:
        return self.bus.get_unique_name().lstrip(":").replace(".", "_")

    def _portal_request(self, method: str, args_builder, on_response) -> None:
        """Call a Request-returning portal method and route its Response to on_response(code, results)."""
        self._req_counter += 1
        token = f"lgc6_{os.getpid()}_{self._req_counter}"
        req_path = f"/org/freedesktop/portal/desktop/request/{self._sender_path_part()}/{token}"
        sid_box = []

        def _on_signal(_conn, _sender, _path, _iface, _sig, params):
            for sid in sid_box:
                self.bus.signal_unsubscribe(sid)
            code, results = params.unpack()
            on_response(code, results)

        sid = self.bus.signal_subscribe(PORTAL_BUS, REQUEST_IFACE, "Response", req_path, None,
                                        Gio.DBusSignalFlags.NO_MATCH_RULE, _on_signal)
        sid_box.append(sid)

        def _on_called(conn, res):
            try:
                conn.call_finish(res)
            except GLib.Error as e:
                for s in sid_box:
                    self.bus.signal_unsubscribe(s)
                self._capture_failed(f"{method}: {e.message}")

        self.bus.call(PORTAL_BUS, PORTAL_PATH, SCREENCAST_IFACE, method, args_builder(token),
                      None, Gio.DBusCallFlags.NONE, -1, None, _on_called)

    def capture_start(self) -> None:
        if self.capture_state in ("starting", "started"):
            if self.capture_state == "started":
                emit("capture", state="started", width=self._fw(), height=self._fh())
            return
        self.capture_state = "starting"
        self._geometry_reported = False
        try:
            self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except GLib.Error as e:
            self._capture_failed(f"session bus: {e.message}")
            return

        def _create_args(token):
            return GLib.Variant("(a{sv})", ({
                "handle_token": GLib.Variant("s", token),
                "session_handle_token": GLib.Variant("s", f"lgc6s_{os.getpid()}_{self._req_counter}"),
            },))

        self._portal_request("CreateSession", _create_args, self._on_session_created)

    def _on_session_created(self, code, results) -> None:
        if code != 0:
            self._capture_failed("CreateSession denied")
            return
        self.session_handle = results["session_handle"]

        restore = ""
        try:
            restore = self.token_path.read_text(encoding="utf-8").strip()
        except OSError:
            pass

        def _select_args(token):
            opts = {
                "handle_token": GLib.Variant("s", token),
                "types": GLib.Variant("u", 1),          # MONITOR
                "multiple": GLib.Variant("b", False),
                "cursor_mode": GLib.Variant("u", 1),    # HIDDEN: never mirror the pointer
                "persist_mode": GLib.Variant("u", 2),   # persistent until revoked
            }
            if restore:
                opts["restore_token"] = GLib.Variant("s", restore)
            return GLib.Variant("(oa{sv})", (self.session_handle, opts))

        self._portal_request("SelectSources", _select_args, self._on_sources_selected)

    def _on_sources_selected(self, code, _results) -> None:
        if code != 0:
            self._capture_failed("SelectSources cancelled")
            return

        def _start_args(token):
            return GLib.Variant("(osa{sv})", (self.session_handle, "", {"handle_token": GLib.Variant("s", token)}))

        self._portal_request("Start", _start_args, self._on_started)

    def _on_started(self, code, results) -> None:
        if code != 0:
            self._capture_failed("Screen sharing was cancelled" if code == 1 else "Start failed")
            return
        streams = results.get("streams") or []
        if not streams:
            self._capture_failed("portal returned no streams")
            return
        token = results.get("restore_token")
        if token:
            try:
                self.token_path.parent.mkdir(parents=True, exist_ok=True)
                self.token_path.write_text(token, encoding="utf-8")
                os.chmod(self.token_path, 0o600)
            except OSError as e:
                log(f"could not save restore token: {e}")
        node_id, props = streams[0]
        try:
            ret, fd_list = self.bus.call_with_unix_fd_list_sync(
                PORTAL_BUS, PORTAL_PATH, SCREENCAST_IFACE, "OpenPipeWireRemote",
                GLib.Variant("(oa{sv})", (self.session_handle, {})),
                GLib.VariantType("(h)"), Gio.DBusCallFlags.NONE, -1, None, None)
            self.pw_fd = fd_list.get(ret.unpack()[0])
        except GLib.Error as e:
            self._capture_failed(f"OpenPipeWireRemote: {e.message}")
            return
        self._start_pipeline(node_id, props)

    def _start_pipeline(self, node_id: int, props: dict) -> None:
        fmts = "{ BGRx, BGRA, RGBx, RGBA, xRGB, ARGB, xBGR, ABGR }"
        variants = [
            f"video/x-raw,format={fmts},max-framerate={self.fps}/1",
            f"video/x-raw,format={fmts}",
            None,  # last resort: let videoconvert produce BGRx
        ]
        for caps in variants:
            if caps:
                desc = (f"pipewiresrc name=src fd={self.pw_fd} path={node_id} always-copy=false "
                        f"! {caps} ! appsink name=sink max-buffers=1 drop=true sync=false")
            else:
                desc = (f"pipewiresrc name=src fd={self.pw_fd} path={node_id} "
                        f"! videoconvert ! video/x-raw,format=BGRx "
                        f"! appsink name=sink max-buffers=1 drop=true sync=false")
            try:
                pipe = Gst.parse_launch(desc)
            except GLib.Error as e:
                log(f"pipeline parse failed: {e.message}")
                continue
            ret = pipe.set_state(Gst.State.PLAYING)
            if ret == Gst.StateChangeReturn.FAILURE:
                pipe.set_state(Gst.State.NULL)
                continue
            self.pipeline = pipe
            self.appsink = pipe.get_by_name("sink")
            bus = pipe.get_bus()
            bus.add_signal_watch()
            bus.connect("message::error", self._on_gst_error)
            bus.connect("message::eos", lambda *_: self._capture_failed("stream ended"))
            self.capture_state = "started"
            props = props if isinstance(props, dict) else {}
            size = props.get("size")
            pos = props.get("position")
            self.stream_size = (float(size[0]), float(size[1])) if size else None
            self.stream_pos = (float(pos[0]), float(pos[1])) if pos else None
            emit("capture", state="started", node=node_id, size=list(size) if size else None,
                 position=list(pos) if pos else None, source_type=props.get("source_type"))
            log(f"capturing node {node_id} via: {caps or 'videoconvert'}")
            return
        self._capture_failed("could not start a pipewiresrc pipeline")

    def _on_gst_error(self, _bus, msg) -> None:
        err, dbg = msg.parse_error()
        self._capture_failed(f"gstreamer: {err.message}")

    def _teardown_capture(self) -> None:
        if self.pipeline is not None:
            try:
                self.pipeline.set_state(Gst.State.NULL)
            except Exception:
                pass
            self.pipeline = None
            self.appsink = None
        if self.pw_fd is not None:
            try:
                os.close(self.pw_fd)
            except OSError:
                pass
            self.pw_fd = None
        if self.bus is not None and self.session_handle:
            try:
                self.bus.call_sync(PORTAL_BUS, self.session_handle, SESSION_IFACE, "Close",
                                   None, None, Gio.DBusCallFlags.NONE, 2000, None)
            except GLib.Error:
                pass
        self.session_handle = None
        self.capture_state = "stopped"
        self.frame = None


    # ------------------------------------------------------------------ frames
    def _pull_frame(self) -> bool:
        if self.appsink is None:
            return False
        sample = self.appsink.emit("try-pull-sample", 0)
        if sample is None:
            return False
        buf = sample.get_buffer()
        info = GstVideo.VideoInfo.new_from_caps(sample.get_caps())
        fmt = info.finfo.name
        idx = _FMT_RGB_IDX.get(fmt)
        if idx is None:
            log(f"unsupported frame format {fmt}")
            return False
        ok, mi = buf.map(Gst.MapFlags.READ)
        if not ok:
            return False
        try:
            data = mi.data  # bytes copy: ~1.3 ms for 4K, and frees the PipeWire buffer immediately
        finally:
            buf.unmap(mi)
        stride = info.stride[0]
        h = info.height
        w = info.width
        arr = np.frombuffer(data, dtype=np.uint8, count=stride * h).reshape(h, stride // 4, 4)[:, :w, :]
        first = self.frame is None
        self.frame = arr
        self.frame_rgb_idx = idx
        self.frame_ts = time.monotonic()
        self.frame_gen += 1
        if first:
            emit("capture", state="frame", width=w, height=h, format=fmt)
        return True


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Lumitron screen-mirror worker")
    ap.add_argument("--port", type=int, default=5006)
    ap.add_argument("--target", default="auto")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--no-localhost", action="store_true")
    ap.add_argument("--token", default=str(Path.home() / ".config" / "lumitron" / "screen_restore_token"))
    args = ap.parse_args()

    Gst.init(None)
    w = ScreenWorker(args.port, args.target, args.fps, not args.no_localhost, Path(args.token))
    emit("ready", pid=os.getpid())
    try:
        w.run()
    except KeyboardInterrupt:
        pass
    finally:
        w.capture_stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
