"""Watermark removal for Tiro: fixed-position watermarks inpainted frame by frame with LaMa (ONNX).

numpy only. The ONNX session lives in wm.py, which runs in its own process with its own onnxruntime-gpu, so
nothing here imports onnxruntime and the window and the subtitle worker never load it.

Pipeline (the same as the 2026-10-27 demo, minus OpenCV):
  ffmpeg decodes raw yuv420p frames -> for every region around the mask, the region is converted to RGB, inpainted
  by LaMa, converted back and blended into the Y/U/V planes only where the mask is set -> raw yuv420p -> libx265.
  Pixels outside the mask reach the encoder exactly as decoded; that is asserted on every frame.

The colour conversions and the mask edge ramp reproduce OpenCV's cvtColor (I420 <-> RGB, BT.601 fixed point) and
distanceTransform (DIST_L2, 3x3 chamfer) bit for bit, so results match the demo without shipping OpenCV.

Checkpoints: the video is encoded in segments of about ten seconds. A finished segment is renamed into place and
recorded in progress.json; a rerun after a cancel or a crash starts at the first unfinished segment. The segments
are joined by stream copy at the end, so the picture is encoded once.
"""
import hashlib
import json
import os
import re
import struct
import subprocess
import threading
import time
import zlib
from fractions import Fraction

import numpy as np

from . import paths

FFMPEG = paths.FFMPEG
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
MARGIN = 96          # context pixels around the mask given to LaMa (demo 1)
SEGMENT_SECONDS = 10
QUALITY = {'lossless': 'crf16', 'size': 'match'}   # 接近无损 / 和原片差不多大


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, creationflags=NO_WINDOW, **kw)


# ------------------------------------------------------------------ probing

class Info:
    """What the engine needs to know about a video."""

    def __init__(self, path):
        self.path = path
        text = run([FFMPEG, '-hide_banner', '-nostdin', '-i', path, '-map', '0:v:0', '-frames:v', '1',
                    '-vf', 'showinfo', '-f', 'null', '-']).stderr.decode('utf-8', 'replace')
        d = re.search(r'Duration: (\d+):(\d+):([\d.]+)', text)
        self.duration = int(d[1]) * 3600 + int(d[2]) * 60 + float(d[3]) if d else 0.0
        tags = re.search(r'color_range:(\S+) color_space:(\S+) color_primaries:(\S+) color_trc:(\S+)', text)
        self.colour = dict(zip(('range', 'colorspace', 'color_primaries', 'color_trc'), tags.groups())) if tags else {}
        self.rate, self.frames, self.bitrate = None, 0, 0
        try:
            import av
            with av.open(path) as c:
                s = c.streams.video[0]
                self.rate = Fraction(s.base_rate or s.average_rate or s.guessed_rate)
                self.frames = int(s.frames or 0)
                self.bitrate = int(s.bit_rate or 0)
                self.width, self.height = s.codec_context.width, s.codec_context.height
                if not self.bitrate and c.bit_rate:
                    self.bitrate = int(c.bit_rate) - sum(int(a.bit_rate or 0) for a in c.streams.audio)
        except Exception:
            v = re.search(r'Video: .*?(\d{2,5})x(\d{2,5}).*?([\d.]+) fps', text)
            if not v:
                raise ValueError('not a readable video: ' + path)
            self.width, self.height = int(v[1]), int(v[2])
            self.rate = Fraction(v[3]).limit_denominator(1001)
        if not self.frames and self.duration:
            self.frames = int(round(self.duration * self.rate))
        if self.width % 2 or self.height % 2:
            raise ValueError('odd frame size is not supported: %dx%d' % (self.width, self.height))

    def colour_filter(self):
        """setparams with the colour tags of the first decoded frame (not the container header: in demo 1 the mp4
        box said bt470bg while the HEVC stream said bt709). Metadata only; pixels untouched."""
        parts = [f'{k}={v}' for k, v in self.colour.items() if v and v not in ('unknown', 'reserved')]
        return ['-vf', 'setparams=' + ':'.join(parts)] if parts else []


# ------------------------------------------------------------------ OpenCV-exact conversions (BT.601, shift 20)

SHIFT, HALF = 20, 1 << 19
CY, CUB, CUG, CVG, CVR = 1220542, 2116026, -409993, -852492, 1673527
CRY, CGY, CBY, CRU, CGU, CBU, CGV, CBV = 269484, 528482, 102760, -155188, -305135, 460324, -385875, -74448


def i420_to_rgb(y, u, v):
    """cv2.cvtColor(i420, COLOR_YUV2RGB_I420) for even-sized planes."""
    yy = np.maximum(y.astype(np.int32) - 16, 0) * CY
    uu = (u.astype(np.int32) - 128).repeat(2, 0).repeat(2, 1)
    vv = (v.astype(np.int32) - 128).repeat(2, 0).repeat(2, 1)
    r = (yy + (HALF + CVR * vv)) >> SHIFT
    g = (yy + (HALF + CVG * vv + CUG * uu)) >> SHIFT
    b = (yy + (HALF + CUB * uu)) >> SHIFT
    return np.clip(np.stack([r, g, b], -1), 0, 255).astype(np.uint8)


def rgb_to_i420(rgb):
    """cv2.cvtColor(rgb, COLOR_RGB2YUV_I420): luma per pixel, chroma from the top-left pixel of each 2x2 block."""
    r, g, b = (rgb[..., i].astype(np.int32) for i in range(3))
    y = (CRY * r + CGY * g + CBY * b + HALF + (16 << SHIFT)) >> SHIFT
    r0, g0, b0 = r[::2, ::2], g[::2, ::2], b[::2, ::2]
    u = (CRU * r0 + CGU * g0 + CBU * b0 + HALF + (128 << SHIFT)) >> SHIFT
    v = (CBU * r0 + CGV * g0 + CBV * b0 + HALF + (128 << SHIFT)) >> SHIFT
    return tuple(np.clip(p, 0, 255).astype(np.uint8) for p in (y, u, v))


def chamfer3(mask):
    """cv2.distanceTransform(mask, DIST_L2, 3): OpenCV's two-pass 3x3 chamfer in float32 (0.955, 1.3693), pixels
    outside the image counting as far away. Same order of float additions as OpenCV, so the values are identical.
    Runs once per region per video, so plain loops are fine."""
    f32 = np.float32
    hv, dg, far = f32(0.955), f32(1.3693), f32(1e30)
    H, W = mask.shape
    t = np.full((H + 2, W + 2), far, np.float32)
    rows = [np.flatnonzero(mask[y]) for y in range(H)]
    for y in range(H):
        t[y + 1, 1:W + 1][~mask[y]] = 0
        up, row = t[y], t[y + 1]
        for x in rows[y] + 1:
            t0 = up[x - 1] + dg
            v = up[x] + hv
            if t0 > v: t0 = v
            v = up[x + 1] + dg
            if t0 > v: t0 = v
            v = row[x - 1] + hv
            if t0 > v: t0 = v
            row[x] = t0
    for y in range(H - 1, -1, -1):
        down, row = t[y + 2], t[y + 1]
        for x in rows[y][::-1] + 1:
            t0 = row[x]
            if t0 > hv:
                v = down[x + 1] + dg
                if t0 > v: t0 = v
                v = down[x] + hv
                if t0 > v: t0 = v
                v = down[x - 1] + dg
                if t0 > v: t0 = v
                v = row[x + 1] + hv
                if t0 > v: t0 = v
                row[x] = t0
    return t[1:H + 1, 1:W + 1].copy()


# ------------------------------------------------------------------ images without OpenCV/PIL

def write_png(path, img):
    """8-bit gray (H, W) or RGB (H, W, 3) PNG."""
    img = np.ascontiguousarray(img, np.uint8)
    h, w = img.shape[:2]
    kind = 2 if img.ndim == 3 else 0
    raw = b''.join(b'\x00' + img[i].tobytes() for i in range(h))

    def chunk(t, data):
        return struct.pack('>I', len(data)) + t + data + struct.pack('>I', zlib.crc32(t + data) & 0xFFFFFFFF)
    with open(path, 'wb') as f:
        f.write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, kind, 0, 0, 0)) +
                chunk(b'IDAT', zlib.compress(raw, 6)) + chunk(b'IEND', b''))


def write_pgm(path, mask):
    m = np.where(mask, 255, 0).astype(np.uint8)
    tmp = path + '.tmp'
    with open(tmp, 'wb') as f:
        f.write(b'P5 %d %d 255\n' % (m.shape[1], m.shape[0]) + m.tobytes())
    os.replace(tmp, path)


def read_mask(path, width, height):
    """Any image ffmpeg can read (PNG from the demo, PGM from the window); > 127 is watermark."""
    if path.lower().endswith('.pgm'):
        with open(path, 'rb') as f:
            data = f.read()
        head = re.match(rb'P5\s+(\d+)\s+(\d+)\s+255\s', data)
        w, h = int(head[1]), int(head[2])
        m = np.frombuffer(data[head.end():head.end() + w * h], np.uint8).reshape(h, w)
    else:
        raw = run([FFMPEG, '-v', 'error', '-i', path, '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'gray', '-'],
                  check=True).stdout
        m = np.frombuffer(raw[:width * height], np.uint8)
        if m.size != width * height:
            raise ValueError('mask size does not match the video')
        m = m.reshape(height, width)
    if m.shape != (height, width):
        raise ValueError(f'mask is {m.shape[1]}x{m.shape[0]}, video is {width}x{height}')
    return m > 127


def mask_digest(mask):
    return hashlib.sha1(np.packbits(mask).tobytes() + str(mask.shape).encode()).hexdigest()[:12]


# ------------------------------------------------------------------ regions

TILE_MULTIPLE = 8    # LaMa downsamples three times by 2, so its input sides must be multiples of 8


def _round_up(n, k=TILE_MULTIPLE):
    return -(-n // k) * k


def _tile_span(a0, a1, n, size):
    """Start of an n-pixel window holding [a0, a1) inside [0, size): grown evenly on both sides, kept even (the
    chroma planes are half size), then shifted to lie inside the frame. Only a window larger than the frame starts
    before 0; its overhang is filled by reflection."""
    if n > size:
        return -((n - size) // 2)
    s = a0 - (n - (a1 - a0)) // 2
    s -= s % 2
    return min(max(s, 0), size - n)


class Region:
    """One rectangle blended back into the frame: the mask's bounding box plus MARGIN, even-aligned. The
    arithmetic is demo 1's, so a single-watermark mask gives exactly the demo's region.

    LaMa sees a tile around it, and every region of a video uses the same tile shape (see plan_regions): the region
    box grown with real frame content to that shape. onnxruntime prepares the model again for every new input shape
    (about 200 ms with the exhaustive cuDNN search), so two regions of different shapes, run alternately, made
    every call pay that preparation."""

    def __init__(self, mask, x0, y0, x1, y1):
        H, W = mask.shape
        self.rect = (x0, y0, x1, y1)   # the watermark rectangle before the margin (plans rebuild regions from it)
        x0 = max(0, x0 - MARGIN); x1 = min(W, x1 + MARGIN)
        y0 = max(0, y0 - MARGIN); y1 = min(H, y1 + MARGIN)
        x0 -= x0 % 2; y0 -= y0 % 2; x1 += x1 % 2; y1 += y1 % 2
        x1 = min(x1, W); y1 = min(y1, H)
        self.x0, self.y0, self.x1, self.y1 = x0, y0, x1, y1
        self.rw, self.rh = x1 - x0, y1 - y0
        self.mask = mask[y0:y1, x0:x1]
        dist = chamfer3(self.mask)
        self.alpha_y = np.clip(dist / 3.0, 0, 1).astype(np.float32)
        self.alpha_y[~self.mask] = 0
        self.alpha_c = self.alpha_y.reshape(self.rh // 2, 2, self.rw // 2, 2).max(axis=(1, 3))
        self.place(mask, _round_up(self.rh), _round_up(self.rw))

    def place(self, mask, th, tw):
        """Put the region in a th x tw tile. Sets the frame window to crop (cx0, cy0, cx1, cy1, all even), the
        reflection needed where the tile passes a frame edge (pad, numpy order), the region's offset in the tile
        (ox, oy) and the model's mask for the tile: the frame's own mask there, so pixels of any other watermark
        that fall inside the tile are holes, never context."""
        H, W = mask.shape
        self.th, self.tw = th, tw
        tx0, ty0 = _tile_span(self.x0, self.x1, tw, W), _tile_span(self.y0, self.y1, th, H)
        self.cx0, self.cy0 = max(tx0, 0), max(ty0, 0)
        self.cx1, self.cy1 = min(tx0 + tw, W), min(ty0 + th, H)
        self.pad = ((self.cy0 - ty0, ty0 + th - self.cy1), (self.cx0 - tx0, tx0 + tw - self.cx1))
        self.ox, self.oy = self.x0 - tx0, self.y0 - ty0
        m = mask[self.cy0:self.cy1, self.cx0:self.cx1]
        if any(self.pad[0] + self.pad[1]):
            m = np.pad(m, self.pad, mode='reflect')
        self.tile_mask = np.ascontiguousarray(m, np.float32)[None, None]

    def box(self):
        return [int(self.x0), int(self.y0), int(self.x1), int(self.y1)]


def plan_regions(mask):
    """Regions for every separate watermark; regions that would overlap are merged into one. All regions share
    one tile shape: the largest height and the largest width among them, each a multiple of 8."""
    regions = _merged_regions(mask)
    if regions:
        th, tw = max(r.th for r in regions), max(r.tw for r in regions)
        for r in regions:
            if (r.th, r.tw) != (th, tw):
                r.place(mask, th, tw)
    return regions


def _merged_regions(mask):
    rects = [(c['x'], c['y'], c['x'] + c['w'], c['y'] + c['h']) for c in components(mask, connectivity=8)]
    grown = lambda r: (r[0] - MARGIN, r[1] - MARGIN, r[2] + MARGIN, r[3] + MARGIN)
    merged = True
    while merged:
        merged = False
        for i in range(len(rects)):
            for j in range(i + 1, len(rects)):
                a, b = grown(rects[i]), grown(rects[j])
                if a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]:
                    r, s = rects[i], rects[j]
                    rects[i] = (min(r[0], s[0]), min(r[1], s[1]), max(r[2], s[2]), max(r[3], s[3]))
                    del rects[j]
                    merged = True
                    break
            if merged:
                break
    return [Region(mask, *r) for r in sorted(rects)]


# ------------------------------------------------------------------ connected components without scipy

def _runs(row):
    d = np.diff(np.concatenate(([0], row.view(np.int8), [0])))
    return list(zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)))  # [start, end)


def label_runs(mask, connectivity=8):
    """Union-find over horizontal runs. Returns (runs, labels): runs as (y, x0, x1) and a root label per run."""
    runs, parent = [], []

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    prev = []
    k = 1 if connectivity == 8 else 0
    for y in range(mask.shape[0]):
        cur = []
        for s, e in _runs(mask[y]):
            idx = len(runs)
            runs.append((y, int(s), int(e)))
            parent.append(idx)
            for pi, ps, pe in prev:
                if ps < e + k and s < pe + k:
                    a, b = find(idx), find(pi)
                    if a != b:
                        parent[max(a, b)] = min(a, b)
            cur.append((idx, s, e))
        prev = cur
    return runs, [find(i) for i in range(len(runs))]


def components(mask, connectivity=8):
    runs, labels = label_runs(mask, connectivity)
    comps = {}
    for (y, s, e), l in zip(runs, labels):
        c = comps.setdefault(l, [s, y, e, y + 1, 0])
        c[0], c[1], c[2], c[3] = min(c[0], s), min(c[1], y), max(c[2], e), max(c[3], y + 1)
        c[4] += e - s
    return [{'x': c[0], 'y': c[1], 'w': c[2] - c[0], 'h': c[3] - c[1], 'area': c[4], 'label': l}
            for l, c in comps.items()]


def paint_label(mask_shape, runs, labels, wanted):
    out = np.zeros(mask_shape, bool)
    for (y, s, e), l in zip(runs, labels):
        if l in wanted:
            out[y, s:e] = True
    return out


# ------------------------------------------------------------------ morphology on boolean images

def disk(r):
    yy, xx = np.mgrid[-r:r + 1, -r:r + 1]
    # cv2.getStructuringElement(MORPH_ELLIPSE, (2r+1, 2r+1)) is close to this disk; detection has no exactness need
    return [(dy, dx) for dy, dx in zip(yy.ravel(), xx.ravel()) if dx * dx + dy * dy <= r * r + r]


def dilate(m, r):
    p = np.pad(m, r)
    out = np.zeros_like(m)
    H, W = m.shape
    for dy, dx in disk(r):
        out |= p[r + dy:r + dy + H, r + dx:r + dx + W]
    return out


def erode(m, r):
    return ~dilate(~m, r)


# ------------------------------------------------------------------ detection

def grab_gray(path, t, width, height):
    raw = run([FFMPEG, '-v', 'error', '-nostdin', '-ss', f'{t:.3f}', '-i', path, '-map', '0:v:0', '-frames:v', '1',
               '-f', 'rawvideo', '-pix_fmt', 'gray', '-']).stdout
    if len(raw) < width * height:
        return None
    return np.frombuffer(raw[:width * height], np.uint8).reshape(height, width)


def sobel(g):
    p = np.pad(g, 1, mode='reflect')  # OpenCV's default border (reflect 101)
    gx = (p[:-2, 2:] + 2 * p[1:-1, 2:] + p[2:, 2:]) - (p[:-2, :-2] + 2 * p[1:-1, :-2] + p[2:, :-2])
    gy = (p[2:, :-2] + 2 * p[2:, 1:-1] + p[2:, 2:]) - (p[:-2, :-2] + 2 * p[:-2, 1:-1] + p[:-2, 2:])
    return gx, gy


COHERENT = 0.9         # gradient coherence of a pixel that does not move
COHERENT_SHARE = 0.5   # share of a blob's persistent edge pixels that must be coherent
MAX_AREA = 0.10        # blobs larger than this share of the frame are scenery, not a watermark


def detect(path, samples=48, persist_thr=0.4, dilate_px=6, workers=4, on_progress=None):
    """Fixed-watermark detection by temporal edge persistence (demo 1's detector, parameters of its final run),
    with a stillness test on top.

    A fixed overlay keeps the same edges in every frame while the picture moves: persistence = fraction of sampled
    frames in which a pixel is an edge. Persistent pixels are closed into blobs, frame-border lines and specks are
    dropped, holes are filled and the result dilated by a few pixels as the inpainting margin.

    Persistence alone also catches textured scenery in a short clip (on a 30 s sample clip: 11 boxes on the
    person, clothes and walls). What separates an overlay is that its edges do not move at all: summed over the
    samples, its gradient vectors keep their direction, so coherence = |sum of gradients| / sum of |gradient| stays
    near 1, while edges that drift by even a pixel or two cancel out (sample: logo 1.00, every scene blob <= 0.77
    median). A blob is kept when at least half of its persistent edge pixels are coherent and it covers at most a
    tenth of the frame. The pixels of a kept blob are unchanged, so its mask is the same as before.
    Limitation: in a shot from a locked-off camera the scenery does not move either and can still be proposed.
    Returns a dict with boxes (x, y, w, h), the mask, the sample times and the times at which the set of visible
    boxes changes (for 跳到下一处变化)."""
    info = Info(path)
    W, H = info.width, info.height
    dur = info.duration or 1.0
    times = [dur * (i + 0.5) / samples for i in range(samples)]
    frames = [None] * samples
    lock = threading.Lock()
    todo = list(range(samples))
    done = [0]

    def work():
        while True:
            with lock:
                if not todo:
                    return
                i = todo.pop(0)
            frames[i] = grab_gray(path, times[i], W, H)
            with lock:
                done[0] += 1
                if on_progress:
                    on_progress(done[0] / samples)
    threads = [threading.Thread(target=work, daemon=True) for _ in range(max(1, workers))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    keep_t = [t for t, f in zip(times, frames) if f is not None]
    frames = [f for f in frames if f is not None]
    if not frames:
        raise ValueError('could not read frames from ' + path)
    edge_cnt = np.zeros((H, W), np.float32)
    sum_gx, sum_gy, sum_mag = (np.zeros((H, W), np.float32) for _ in range(3))
    edges = []
    for g in frames:
        gx, gy = sobel(g.astype(np.float32))
        mag = np.sqrt(gx * gx + gy * gy)
        sum_gx += gx; sum_gy += gy; sum_mag += mag
        e = mag > max(40.0, float(np.percentile(mag, 90)))
        edge_cnt += e
        edges.append(np.packbits(e))
    persist = edge_cnt / len(frames)
    coherent = np.sqrt(sum_gx * sum_gx + sum_gy * sum_gy) >= COHERENT * np.maximum(sum_mag, 1e-3)
    del sum_gx, sum_gy, sum_mag
    cand = persist >= persist_thr
    rejected = []

    def still_blobs(pts, note):
        blob = erode(dilate(pts, 7), 7)           # close: glue the strokes of glyphs together
        runs, labels = label_runs(blob, 8)
        keep_labels = set()
        for c in components(blob, 8):
            line_like = (c['w'] > 0.5 * W and c['h'] < 12) or (c['h'] > 0.5 * H and c['w'] < 12)
            if c['area'] < 60 or line_like:
                continue
            sl = (slice(c['y'], c['y'] + c['h']), slice(c['x'], c['x'] + c['w']))
            own = pts[sl] & paint_label(blob.shape, runs, labels, {c['label']})[sl]
            if int(own.sum()) < 40:
                continue
            share = float(coherent[sl][own].mean())
            if share < COHERENT_SHARE or c['w'] * c['h'] > MAX_AREA * W * H:
                if note:
                    rejected.append([c['x'], c['y'], c['w'], c['h'], round(share, 2)])
                continue
            keep_labels.add(c['label'])
        return paint_label(blob.shape, runs, labels, keep_labels)

    # pass 1: demo 1's blobs, kept when still; a kept blob is exactly demo 1's, so its mask is unchanged
    keep = still_blobs(cand, True)
    # pass 2: blobs of the still edges alone, for an overlay whose blob pass 1 glued to moving scenery next to it
    # (an overlay drawn over the person on the sample was lost that way); only where pass 1 kept nothing
    extra = still_blobs(cand & coherent, False)
    if extra.any():
        eruns, elabels = label_runs(extra, 8)
        new = {c['label'] for c in components(extra, 8)
               if not keep[c['y']:c['y'] + c['h'], c['x']:c['x'] + c['w']].any()}
        keep |= paint_label(extra.shape, eruns, elabels, new)
    mask = dilate(keep, dilate_px)
    # fill every hole enclosed by the mask (glyph counters, logo slots); only the largest background part stays
    bg = components(~mask, 4)
    if len(bg) > 1:
        bruns, blabels = label_runs(~mask, 4)
        main = max(bg, key=lambda c: c['area'])['label']
        holes = {c['label'] for c in bg if c['label'] != main}
        mask |= paint_label(mask.shape, bruns, blabels, holes)
    boxes = [[c['x'], c['y'], c['w'], c['h']] for c in sorted(components(mask, 8), key=lambda c: (c['y'], c['x']))]
    # visibility of each box in each sample: share of its persistent edge pixels that are edges in that frame
    visible = []
    for e in edges:
        e = np.unpackbits(e)[:H * W].reshape(H, W).astype(bool)
        row = []
        for x, y, w, h in boxes:
            ref = cand[y:y + h, x:x + w]
            n = int(ref.sum())
            row.append(bool(n) and float(e[y:y + h, x:x + w][ref].sum()) / n >= 0.4)
        visible.append(row)
    changes = [keep_t[i] for i in range(1, len(visible)) if visible[i] != visible[i - 1]]
    return {'video': path, 'size': [W, H], 'duration': info.duration, 'boxes': boxes, 'mask': mask,
            'times': keep_t, 'visible': visible, 'changes': changes, 'samples': len(frames),
            'rejected': rejected}


def iou(p, q):
    """Intersection over union of two (x, y, w, h) boxes."""
    ix = max(0, min(p[0] + p[2], q[0] + q[2]) - max(p[0], q[0]))
    iy = max(0, min(p[1] + p[3], q[1] + q[3]) - max(p[1], q[1]))
    inter = ix * iy
    return inter / float(p[2] * p[3] + q[2] * q[3] - inter or 1)


def confirmed_found(confirmed, base_det, det, size_base, size, iou_min=0.5):
    """Batch rule: does video k show the watermarks confirmed on the first video?

    confirmed: the first video's boxes as (x, y, w, h); base_det: the first video's own detections; det: video k's
    detections. Each confirmed box is checked through the detection it came from (the best detection of the first
    video with IoU >= iou_min, which also covers a box the user only nudged); video k must have a detection with
    IoU >= iou_min to that same detection. A confirmed box no detection supports (drawn by hand where the detector
    found nothing) cannot be checked on video k and is reused as it is. Extra detections in video k are ignored:
    they are what the user deleted on the first video. Different frame sizes never match."""
    if list(size_base) != list(size):
        return False
    for c in confirmed:
        anchor = max(base_det, key=lambda d: iou(c, d), default=None)
        if anchor is None or iou(c, anchor) < iou_min:
            continue
        if not any(iou(anchor, d) >= iou_min for d in det):
            return False
    return True


def mask_from_boxes(size, boxes, detected=None):
    """The mask the window hands to the engine. boxes: dicts with x, y, w, h and 'auto' (True while the user has
    not moved, resized or drawn it). An auto box keeps the detected pixel shape inside it; any other box is filled."""
    W, H = size
    m = np.zeros((H, W), bool)
    for b in boxes:
        x0, y0 = max(0, int(b['x'])), max(0, int(b['y']))
        x1, y1 = min(W, int(b['x'] + b['w'])), min(H, int(b['y'] + b['h']))
        if x1 <= x0 or y1 <= y0:
            continue
        if b.get('auto') and detected is not None:
            m[y0:y1, x0:x1] |= detected[y0:y1, x0:x1]
        else:
            m[y0:y1, x0:x1] = True
    return m
