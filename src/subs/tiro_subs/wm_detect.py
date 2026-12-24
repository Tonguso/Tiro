"""Watermark detection for Tiro, version 3: fixed overlays and overlays that move between places, each found as one
watermark with the places it is shown at and the time intervals in which it is shown there.

numpy only (no OpenCV); ffmpeg decodes. Two passes over the video, then a short third one:

1. Candidates, from sampled frames (exact times on a short video, keyframes on a long one). A pixel of an overlay
   keeps its edge, with the same gradient direction, in every sample in which the overlay is shown, while the
   picture behind it moves. Two kinds of candidates:
   - fixed: edges in at least PERSIST_FIXED of the samples, judged as before (8cd98b8: coherence over all samples,
     the same blobs and the same mask pixels), so a logo that is always there is found exactly as before;
   - part-time: edges in at least PERSIST_PART of the samples and coherent over the samples in which the pixel is
     an edge, which finds an overlay shown at one place for only part of the video (a watermark that rotates
     between corners shows at each for about a quarter of the time).
   Every candidate becomes a template: its still edge pixels with their gradient directions, and the mask to
   inpaint (the blob closed, holes filled, dilated a few pixels).
2. Identities. Candidates whose templates match (same glyphs, compared on edge directions, so brightness and the
   picture behind do not matter) are one watermark with several places. A part-time watermark seen at only one
   place must also show over a moving picture (the band around it must not be as still as the watermark itself),
   which keeps out scenery from a long static shot.
3. Presence: every keyframe of the video (every ~2 s) is scored for every watermark at each of its places; every
   SEARCH_EVERY-th keyframe the whole frame is searched at half resolution for places not seen in the samples.
   A place is shown where the score clears its watermark's threshold; short gaps are bridged; every start and end
   is then found to the frame by decoding the frames between the two keyframes around it, and padded by PAD
   seconds for fades.

The score is the mean agreement of edge directions over the template's pixels: 1 when every edge is there with
the template's direction, ~0 over unrelated picture (directions there are random), and it does not depend on the
brightness of the picture behind a semi-transparent overlay, which made grey-level correlation weak (0.3-0.4) on
bright frames.

The result is a plan: layers of (mask pixels, frame intervals). The inpainter (wm.py) inpaints a layer only in its
intervals, and checks the output with the same templates (recheck).
"""
import base64
import re
import subprocess
import threading
import time

import numpy as np

from . import wm_engine as E

FFMPEG = E.FFMPEG
NO_WINDOW = E.NO_WINDOW

SAMPLES_MIN, SAMPLES_MAX, SAMPLE_SPACING = 48, 160, 60.0   # pass 1: one sample a minute, 48 to 160
LONG_VIDEO = 600.0     # from this length on, pass 1 takes keyframes (a seek decodes one frame instead of a GOP)
PERSIST_FIXED = 0.4    # 8cd98b8's persistence threshold: such blobs keep 8cd98b8's mask exactly
PERSIST_PART = 0.08    # a part-time overlay needs edges in this share of the samples
MIN_SAMPLES_PART = 6   # ... and in at least this many samples
COHERENT = 0.9         # gradient coherence of a pixel that does not move
COHERENT_SHARE = 0.5   # share of a fixed blob's persistent edge pixels that must be coherent
MAX_AREA = 0.10        # blobs larger than this share of the frame are scenery, not a watermark
DILATE_PX = 6          # inpainting margin around the detected pixels
GRAD_MIN = 16.0        # gradient magnitude (Sobel) below which a pixel has no direction
SAME = 0.45            # template similarity from which two candidates are the same watermark
RING = 16              # band around a part-time candidate whose stillness is compared with its own
RING_STILL = 0.35      # a single-place part-time candidate whose band is stiller than this is scenery
SEARCH_EVERY = 15      # keyframes between two whole-frame searches (~30 s at a keyframe every 2 s)
BRIDGE = 20.0          # seconds: gaps this short within a place's presence are bridged
PAD = 0.5              # seconds added before every start and after every end (fades)
WORKERS = 4


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, creationflags=NO_WINDOW, **kw)


# ------------------------------------------------------------------ frames

def grab_gray(path, t, W, H, key=False):
    """One grey frame at t: the frame shown at t, or with key=True the first keyframe from t on (much cheaper on a
    long video: one frame decoded instead of a GOP). Returns (time or None, frame) or (None, None)."""
    cmd = [FFMPEG, '-v', 'error', '-nostdin']
    if key:
        cmd += ['-skip_frame', 'nokey']
    cmd += ['-ss', f'{t:.3f}', '-i', path, '-map', '0:v:0', '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'gray', '-']
    raw = run(cmd).stdout
    if len(raw) < W * H:
        return None
    return np.frombuffer(raw[:W * H], np.uint8).reshape(H, W)


def keyframe_reader(path, W, H, start=None, dur=None):
    """Decode keyframes only, from start for dur seconds. Yields (time in the video, grey frame). The times come
    from showinfo on an 8x8 copy of each frame (showinfo on the full frame costs more than the decoding); after an
    input seek ffmpeg counts them from the seek point, so start is added back."""
    offset = start or 0.0
    cmd = [FFMPEG, '-v', 'info', '-hide_banner', '-nostdin', '-skip_frame', 'nokey']
    if start is not None:
        cmd += ['-ss', f'{start:.6f}']
    if dur is not None:
        cmd += ['-t', f'{dur:.6f}']
    cmd += ['-i', path, '-filter_complex', '[0:v:0]split=2[a][b];[b]scale=8:8,showinfo[c]',
            '-map', '[a]', '-fps_mode', 'passthrough']
    cmd += ['-f', 'rawvideo', '-pix_fmt', 'gray', 'pipe:1', '-map', '[c]', '-fps_mode', 'passthrough',
            '-f', 'null', '-']
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    times = []
    cond = threading.Condition()
    ended = [False]

    def read_err():
        for raw in p.stderr:
            m = re.search(rb' n:\s*\d+ .*?pts_time:([-\d.e]+)', raw)
            if m:
                with_lock(cond, lambda: (times.append(offset + float(m[1])), cond.notify_all()))
        with_lock(cond, lambda: (ended.__setitem__(0, True), cond.notify_all()))
    threading.Thread(target=read_err, daemon=True).start()
    k = 0
    size = W * H
    while True:
        buf = p.stdout.read(size)
        if len(buf) < size:
            break
        cond.acquire()
        try:
            while len(times) <= k and not ended[0]:
                cond.wait(5)
            t = times[k] if len(times) > k else None
        finally:
            cond.release()
        if t is None:
            break
        yield t, np.frombuffer(buf, np.uint8).reshape(H, W)
        k += 1
    p.stdout.close()
    p.wait()


def with_lock(lock, fn):
    lock.acquire()
    try:
        return fn()
    finally:
        lock.release()


def frames_between(path, t0, t1, box, W, H):
    """Every frame from the keyframe at t0 up to t1, cropped to box (x, y, w, h): [(time in the video, crop)]. t0
    must be a keyframe time, so the decoder starts exactly there (times count from the seek point; added back)."""
    x, y, w, h = box
    # ffmpeg's crop moves an odd offset or size of a 4:2:0 frame to an even one, so crop an even-aligned window
    # that holds the box and cut the box out here
    ex, ey = x - x % 2, y - y % 2
    ew, eh = min(W - ex, (x + w - ex + 1) // 2 * 2), min(H - ey, (y + h - ey + 1) // 2 * 2)
    ss = max(0.0, t0 - 0.001)
    cmd = [FFMPEG, '-v', 'info', '-hide_banner', '-nostdin', '-ss', f'{ss:.6f}', '-i', path,
           '-t', f'{t1 - t0 + 0.002:.6f}', '-map', '0:v:0', '-fps_mode', 'passthrough',
           '-vf', f'crop={ew}:{eh}:{ex}:{ey},showinfo', '-f', 'rawvideo', '-pix_fmt', 'gray', '-']
    r = run(cmd)
    times = [ss + float(m) for m in re.findall(rb' n:\s*\d+ .*?pts_time:([-\d.e]+)', r.stderr)]
    n = min(len(times), len(r.stdout) // (ew * eh))
    return [(times[i], np.frombuffer(r.stdout[i * ew * eh:(i + 1) * ew * eh], np.uint8).reshape(eh, ew)
             [y - ey:y - ey + h, x - ex:x - ex + w]) for i in range(n)]


# ------------------------------------------------------------------ gradients and templates

def unit_gradients(g):
    """Sobel gradients of a grey image as unit vectors; (0, 0) where the gradient is weaker than GRAD_MIN."""
    gx, gy = E.sobel(g.astype(np.float32))
    mag = np.sqrt(gx * gx + gy * gy)
    ok = mag >= GRAD_MIN
    inv = np.where(ok, 1.0 / np.maximum(mag, 1e-6), 0).astype(np.float32)
    return gx * inv, gy * inv


class Template:
    """A watermark's appearance: on a w x h canvas, the still edge pixels with their unit gradient directions
    (dx, dy; zero elsewhere) and the mask to inpaint."""

    def __init__(self, dx, dy, mask):
        self.dx, self.dy = dx.astype(np.float32), dy.astype(np.float32)
        self.mask = mask.astype(bool)
        self.h, self.w = mask.shape
        self.n = max(1, int(((dx != 0) | (dy != 0)).sum()))
        self._small = None

    def score(self, nx, ny, x, y, jitter=2):
        """Best agreement of the template placed at (x, y) +- jitter with the unit gradients (nx, ny) of a frame
        or a crop (then x, y are relative to the crop). Pixels outside the image count as no edge."""
        H, W = nx.shape
        best = -1.0
        for sy in range(-jitter, jitter + 1):
            for sx in range(-jitter, jitter + 1):
                x0, y0 = x + sx, y + sy
                ax0, ay0 = max(0, x0), max(0, y0)
                ax1, ay1 = min(W, x0 + self.w), min(H, y0 + self.h)
                if ax1 <= ax0 or ay1 <= ay0:
                    continue
                tx0, ty0 = ax0 - x0, ay0 - y0
                tx1, ty1 = tx0 + ax1 - ax0, ty0 + ay1 - ay0
                s = float((nx[ay0:ay1, ax0:ax1] * self.dx[ty0:ty1, tx0:tx1]).sum() +
                          (ny[ay0:ay1, ax0:ax1] * self.dy[ty0:ty1, tx0:tx1]).sum()) / self.n
                if s > best:
                    best = s
        return best

    def small(self):
        """The template at half resolution for the whole-frame search."""
        if self._small is None:
            h2, w2 = self.h // 2, self.w // 2
            dx = self.dx[:h2 * 2, :w2 * 2].reshape(h2, 2, w2, 2).mean((1, 3))
            dy = self.dy[:h2 * 2, :w2 * 2].reshape(h2, 2, w2, 2).mean((1, 3))
            self._small = (dx, dy, max(1, int(((dx != 0) | (dy != 0)).sum())))
        return self._small

    def to_json(self):
        pack = lambda a: base64.b64encode(a.astype(np.float16).tobytes()).decode('ascii')
        return {'w': self.w, 'h': self.h, 'dx': pack(self.dx), 'dy': pack(self.dy),
                'mask': base64.b64encode(np.packbits(self.mask).tobytes()).decode('ascii')}

    @classmethod
    def from_json(cls, d):
        h, w = d['h'], d['w']
        unpack = lambda s: np.frombuffer(base64.b64decode(s), np.float16).astype(np.float32).reshape(h, w)
        m = np.unpackbits(np.frombuffer(base64.b64decode(d['mask']), np.uint8))[:h * w].reshape(h, w).astype(bool)
        return cls(unpack(d['dx']), unpack(d['dy']), m)


def similarity(a, b, reach=8):
    """How well two templates agree at their best relative shift (b's origin = a's origin + shift), normalised by
    the smaller template, so a template that is a part of the other (one place partly hidden behind a logo) still
    matches. Returns (similarity, (sx, sy))."""
    best, at = -1.0, (0, 0)
    na = (a.dx != 0) | (a.dy != 0)
    nb = (b.dx != 0) | (b.dy != 0)
    small = min(int(na.sum()), int(nb.sum()))
    if small < 20:
        return 0.0, at
    # search shifts that keep the canvases overlapping by most of the smaller one
    rx = abs(a.w - b.w) // 2 + reach
    ry = abs(a.h - b.h) // 2 + reach
    cx, cy = (a.w - b.w) // 2, (a.h - b.h) // 2
    for sy in range(cy - ry, cy + ry + 1):
        for sx in range(cx - rx, cx + rx + 1):
            ax0, ay0 = max(0, sx), max(0, sy)
            ax1, ay1 = min(a.w, sx + b.w), min(a.h, sy + b.h)
            if ax1 <= ax0 or ay1 <= ay0:
                continue
            bx0, by0 = ax0 - sx, ay0 - sy
            s = float((a.dx[ay0:ay1, ax0:ax1] * b.dx[by0:by0 + ay1 - ay0, bx0:bx0 + ax1 - ax0]).sum() +
                      (a.dy[ay0:ay1, ax0:ax1] * b.dy[by0:by0 + ay1 - ay0, bx0:bx0 + ax1 - ax0]).sum()) / small
            if s > best:
                best, at = s, (sx, sy)
    return best, at


# ------------------------------------------------------------------ pass 1: candidates

class Stats:
    """Per-pixel statistics over the sampled frames."""

    def __init__(self, H, W):
        self.H, self.W, self.n = H, W, 0
        z = lambda: np.zeros((H, W), np.float32)
        self.edge_cnt = z()
        self.sum_gx, self.sum_gy, self.sum_mag = z(), z(), z()      # over all samples (8cd98b8)
        self.egx, self.egy, self.emag = z(), z(), z()               # over the samples in which the pixel is an edge
        self.edges = []                                              # packed edge maps, one per sample

    def add(self, g):
        gx, gy = E.sobel(g.astype(np.float32))
        mag = np.sqrt(gx * gx + gy * gy)
        e = mag > max(40.0, float(np.percentile(mag, 90)))
        self.sum_gx += gx; self.sum_gy += gy; self.sum_mag += mag
        self.egx += gx * e; self.egy += gy * e; self.emag += mag * e
        self.edge_cnt += e
        self.edges.append(np.packbits(e))
        self.n += 1

    def edge(self, i):
        return np.unpackbits(self.edges[i])[:self.H * self.W].reshape(self.H, self.W).astype(bool)


def fill_holes(mask):
    """Fill every hole enclosed by the mask (glyph counters, logo slots); only the largest background part stays."""
    bg = E.components(~mask, 4)
    if len(bg) > 1:
        bruns, blabels = E.label_runs(~mask, 4)
        main = max(bg, key=lambda c: c['area'])['label']
        holes = {c['label'] for c in bg if c['label'] != main}
        mask = mask | E.paint_label(mask.shape, bruns, blabels, holes)
    return mask


def fixed_mask(st):
    """8cd98b8's detector on the same statistics, unchanged: persistent (>= PERSIST_FIXED) edge blobs whose edges
    keep their direction over all samples. Returns (mask, rejected)."""
    H, W = st.H, st.W
    persist = st.edge_cnt / st.n
    coherent = np.sqrt(st.sum_gx ** 2 + st.sum_gy ** 2) >= COHERENT * np.maximum(st.sum_mag, 1e-3)
    cand = persist >= PERSIST_FIXED
    rejected = []

    def still_blobs(pts, note):
        blob = E.erode(E.dilate(pts, 7), 7)           # close: glue the strokes of glyphs together
        runs, labels = E.label_runs(blob, 8)
        keep_labels = set()
        for c in E.components(blob, 8):
            line_like = (c['w'] > 0.5 * W and c['h'] < 12) or (c['h'] > 0.5 * H and c['w'] < 12)
            if c['area'] < 60 or line_like:
                continue
            sl = (slice(c['y'], c['y'] + c['h']), slice(c['x'], c['x'] + c['w']))
            own = pts[sl] & E.paint_label(blob.shape, runs, labels, {c['label']})[sl]
            if int(own.sum()) < 40:
                continue
            share = float(coherent[sl][own].mean())
            if share < COHERENT_SHARE or c['w'] * c['h'] > MAX_AREA * W * H:
                if note:
                    rejected.append([c['x'], c['y'], c['w'], c['h'], round(share, 2)])
                continue
            keep_labels.add(c['label'])
        return E.paint_label(blob.shape, runs, labels, keep_labels)

    keep = still_blobs(cand, True)
    extra = still_blobs(cand & coherent, False)
    if extra.any():
        eruns, elabels = E.label_runs(extra, 8)
        new = {c['label'] for c in E.components(extra, 8)
               if not keep[c['y']:c['y'] + c['h'], c['x']:c['x'] + c['w']].any()}
        keep |= E.paint_label(extra.shape, eruns, elabels, new)
    mask = fill_holes(E.dilate(keep, DILATE_PX))
    return mask, rejected, cand & coherent


def presence(st, ys, xs):
    """Edges of the pixels (ys, xs) in every sample: bool array (pixels, samples)."""
    M = np.zeros((len(ys), st.n), bool)
    for i in range(st.n):
        M[:, i] = st.edge(i)[ys, xs]
    return M


def split_by_time(M, min_px=40, depth=0):
    """Split the still pixels of one blob into groups that are shown at different times: two overlays next to each
    other (a watermark beside a caption that comes and goes, or one place of a moving watermark beside another
    overlay) glue into one blob. 2-means on the pixels' presence over the samples, started from the first principal
    direction; a split stands when both groups have min_px pixels and their mean presence over time is unlike
    (correlation < 0.5). Pixels of one overlay that drop out now and then (a semi-transparent glyph over a bright
    picture) are still shown in the same samples as the rest, so they stay together. Returns index arrays."""
    idx = np.arange(len(M))
    if len(M) < 2 * min_px or depth > 4:
        return [idx]
    X = M.astype(np.float32)
    X -= X.mean(0)
    vals, vecs = np.linalg.eigh(X.T @ X)
    lab = X @ vecs[:, -1] > 0
    F = M.astype(np.float32)
    for _ in range(20):
        if lab.all() or not lab.any():
            return [idx]
        ca, cb = F[lab].mean(0), F[~lab].mean(0)
        new = ((F - ca) ** 2).sum(1) < ((F - cb) ** 2).sum(1)
        if (new == lab).all():
            break
        lab = new
    if lab.sum() < min_px or (~lab).sum() < min_px:
        return [idx]
    ca, cb = F[lab].mean(0), F[~lab].mean(0)
    if ca.std() == 0 or cb.std() == 0 or not np.corrcoef(ca, cb)[0, 1] < 0.5:
        return [idx]
    ia, ib = idx[lab], idx[~lab]
    return ([ia[g] for g in split_by_time(M[lab], min_px, depth + 1)] +
            [ib[g] for g in split_by_time(M[~lab], min_px, depth + 1)])


def blob_of(pts):
    return E.erode(E.dilate(pts, 7), 7)           # close: glue the strokes of glyphs together


def part_groups(st, exclude):
    """Part-time overlays: still pixels with edges in at least PERSIST_PART of the samples (and MIN_SAMPLES_PART),
    coherent over the samples in which the pixel is an edge, outside the fixed mask; blobs of them, split by the
    times at which they are shown. Returns [(blob mask, still pixels)] as full-frame bool images."""
    H, W = st.H, st.W
    need = max(PERSIST_PART * st.n, MIN_SAMPLES_PART)
    own = np.sqrt(st.egx ** 2 + st.egy ** 2) >= COHERENT * np.maximum(st.emag, 1e-3)
    pts = (st.edge_cnt >= need) & own & ~E.dilate(exclude, 2)
    blob = blob_of(pts)
    runs, labels = E.label_runs(blob, 8)
    out = []
    for c in E.components(blob, 8):
        line_like = (c['w'] > 0.5 * W and c['h'] < 12) or (c['h'] > 0.5 * H and c['w'] < 12)
        if c['area'] < 60 or line_like:
            continue
        sl = (slice(c['y'], c['y'] + c['h']), slice(c['x'], c['x'] + c['w']))
        own_px = pts[sl] & E.paint_label(blob.shape, runs, labels, {c['label']})[sl]
        if int(own_px.sum()) < 40:
            continue
        ys, xs = np.nonzero(own_px)
        ys, xs = ys + c['y'], xs + c['x']
        for g in split_by_time(presence(st, ys, xs)):
            gp = np.zeros((H, W), bool)
            gp[ys[g], xs[g]] = True
            gb = blob_of(gp)
            gruns, glabels = E.label_runs(gb, 8)
            for d in E.components(gb, 8):
                dl = (d['w'] > 0.5 * W and d['h'] < 12) or (d['h'] > 0.5 * H and d['w'] < 12)
                if d['area'] < 60 or dl or d['w'] * d['h'] > MAX_AREA * W * H:
                    continue
                piece = E.paint_label(gb.shape, gruns, glabels, {d['label']})
                if int((gp & piece).sum()) < 40:
                    continue
                out.append((piece, gp & piece))
    return out


def make_candidate(st, kind, mask, still, gx, gy):
    """A candidate from one mask component: refine its still pixels to those shown in at least half of the samples
    in which the candidate shows (the template from frames where it is fully present), directions from gx, gy."""
    ys, xs = np.nonzero(mask)
    y, x = int(ys.min()), int(xs.min())
    h, w = int(ys.max()) + 1 - y, int(xs.max()) + 1 - x
    sl = (slice(y, y + h), slice(x, x + w))
    m = mask[sl]
    pys, pxs = np.nonzero(still[sl] & m)
    if len(pys) < 20:
        return None
    M = presence(st, pys + y, pxs + x)
    shown = M.mean(0)
    on = shown >= max(0.4, 0.5 * float(shown.max()))
    if on.sum() < 2:
        return None
    keep = M[:, on].mean(1) >= 0.5
    if keep.sum() < 20:
        return None
    pix = np.zeros((h, w), bool)
    pix[pys[keep], pxs[keep]] = True
    n = np.sqrt(gx[sl] ** 2 + gy[sl] ** 2) + 1e-6
    tpl = Template(np.where(pix, gx[sl] / n, 0), np.where(pix, gy[sl] / n, 0), m)
    return {'box': [x, y, w, h], 'kind': kind, 'tpl': tpl,
            'shown': M[keep].mean(0).astype(np.float32), 'samples_on': int(on.sum())}


def candidates(st):
    """Fixed candidates (8cd98b8's mask components, unchanged) and part-time candidates."""
    fmask, rejected, fstill = fixed_mask(st)
    out = []
    runs, labels = E.label_runs(fmask, 8)
    for c in E.components(fmask, 8):
        m = E.paint_label(fmask.shape, runs, labels, {c['label']})
        cand = make_candidate(st, 'fixed', m, fstill, st.sum_gx, st.sum_gy)
        if cand is None:   # too few still pixels for a template: kept as 8cd98b8 did, without one
            sl = (slice(c['y'], c['y'] + c['h']), slice(c['x'], c['x'] + c['w']))
            cand = {'box': [c['x'], c['y'], c['w'], c['h']], 'kind': 'fixed', 'tpl': None, 'mask_px': m[sl],
                    'shown': np.ones(st.n, np.float32), 'samples_on': st.n}
        out.append(cand)
    for piece, still in part_groups(st, fmask):
        m = fill_holes(E.dilate(piece, DILATE_PX)) & ~fmask
        cand = make_candidate(st, 'part', m, still, st.egx, st.egy)
        if cand:
            out.append(cand)
    return out, rejected


# ------------------------------------------------------------------ identities

def _corr_valid(a, b):
    """Cross-correlation of a over b for every shift (sx, sy) of a's origin in b's coordinates, sx in
    [-(aw-1), bw-1], sy in [-(ah-1), bh-1]; returns the array indexed [sy + ah - 1, sx + aw - 1]."""
    ah, aw = a.shape
    bh, bw = b.shape
    sh = (ah + bh - 1, aw + bw - 1)
    F = np.fft.rfft2(b, sh) * np.conj(np.fft.rfft2(a, sh))
    c = np.fft.irfft2(F, sh)
    return np.roll(np.roll(c, ah - 1, 0), aw - 1, 1)


STRIP = 12             # rows per strip when two templates are compared line by line
STRIP_REACH = 64       # pixels a strip may shift sideways (lines of a text aligned left in one place, right in another)


def strip_similarity(a, b):
    """Agreement of template a with template b when every STRIP-row strip of a may take its own shift (up to
    STRIP_REACH sideways, 8 up or down): the same text laid out right-aligned in one corner and left-aligned in another
    still matches line by line. Sum of the strips' best agreements over sqrt(n_a * n_b)."""
    total = 0.0
    cy, cx = (b.h - a.h) // 2, (b.w - a.w) // 2
    for r0 in range(0, a.h, STRIP):
        sdx, sdy = a.dx[r0:r0 + STRIP], a.dy[r0:r0 + STRIP]
        if not (sdx.any() or sdy.any()):
            continue
        c = _corr_valid(sdx, b.dx) + _corr_valid(sdy, b.dy)
        sh, sw = sdx.shape
        y0 = max(0, cy + r0 - 8 + sh - 1); y1 = min(c.shape[0], cy + r0 + 8 + sh)
        reach = abs(a.w - b.w) // 2 + STRIP_REACH
        x0 = max(0, cx - reach + sw - 1); x1 = min(c.shape[1], cx + reach + sw)
        if y1 > y0 and x1 > x0:
            total += max(0.0, float(c[y0:y1, x0:x1].max()))
    return total / np.sqrt(a.n * b.n)


def same_watermark(a, b):
    """Two candidates show the same watermark: similar size and the same glyphs (line by line, both ways)."""
    ta, tb = a['tpl'], b['tpl']
    if not (0.67 <= ta.w / tb.w <= 1.5 and 0.67 <= ta.h / tb.h <= 1.5):
        return 0.0
    return 0.5 * (strip_similarity(ta, tb) + strip_similarity(tb, ta))


TOGETHER = 0.7         # part-time pieces shown at the same times (correlation of their presence) are one overlay
NEAR = 64              # ... when their boxes are at most this far apart


def _gap(a, b):
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return max(bx - (ax + aw), ax - (bx + bw), by - (ay + ah), ay - (by + bh), 0)


def merge(cs):
    """One candidate from several pieces of one overlay: masks and templates united on the union box."""
    if len(cs) == 1:
        return cs[0]
    x0 = min(c['box'][0] for c in cs); y0 = min(c['box'][1] for c in cs)
    x1 = max(c['box'][0] + c['box'][2] for c in cs); y1 = max(c['box'][1] + c['box'][3] for c in cs)
    w, h = x1 - x0, y1 - y0
    dx, dy, m = np.zeros((h, w), np.float32), np.zeros((h, w), np.float32), np.zeros((h, w), bool)
    wsum = np.zeros(len(cs[0]['shown']), np.float32)
    for c in cs:
        x, y, cw, ch = c['box']
        t = c['tpl']
        sl = (slice(y - y0, y - y0 + ch), slice(x - x0, x - x0 + cw))
        free = (dx[sl] == 0) & (dy[sl] == 0)
        dx[sl] = np.where(free, t.dx, dx[sl]); dy[sl] = np.where(free, t.dy, dy[sl])
        m[sl] |= t.mask
        wsum += c['shown'] * t.n
    tpl = Template(dx, dy, m)
    return {'box': [x0, y0, w, h], 'kind': cs[0]['kind'], 'tpl': tpl, 'shown': wsum / sum(c['tpl'].n for c in cs),
            'samples_on': max(c['samples_on'] for c in cs), 'pieces': len(cs)}


def union_find(n, linked):
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(n):
        for j in range(i + 1, n):
            if linked(i, j):
                parent[find(j)] = find(i)
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


def group_pieces(cands):
    """Part-time pieces that are near each other and shown at the same times are one overlay (the glyph groups of
    a caption, which the blob step leaves apart)."""
    parts = [c for c in cands if c['kind'] == 'part']
    on = [c['shown'] >= 0.4 for c in parts]

    def together(i, j):
        if _gap(parts[i]['box'], parts[j]['box']) > NEAR:
            return False
        a, b = on[i].astype(np.float32), on[j].astype(np.float32)
        return a.std() > 0 and b.std() > 0 and float(np.corrcoef(a, b)[0, 1]) >= TOGETHER
    return [c for c in cands if c['kind'] != 'part'] + [merge([parts[i] for i in g])
                                                         for g in union_find(len(parts), together)]



MIN_TPL_PART = 200     # a part-time candidate needs this many template pixels (glyph specks of a caption do not)
APART = 0.2            # places of one moving watermark are shown at different times: samples showing both at most
                       # this share of the samples showing the less frequent one


def runs_of(on, min_len=2):
    """Runs of True at least min_len long: [(first, last)]."""
    out, i = [], 0
    while i < len(on):
        if on[i]:
            j = i
            while j + 1 < len(on) and on[j + 1]:
                j += 1
            if j - i + 1 >= min_len:
                out.append((i, j))
            i = j + 1
        else:
            i += 1
    return out


def apart(a, b):
    """a and b (candidates) are where the places of a mark that moves are: at different times and in different
    places (boxes that overlap are one thing drifting, such as scenery, not a mark put somewhere else)."""
    if _gap(a['box'], b['box']) == 0:
        return False
    oa, ob = a['shown'] >= 0.4, b['shown'] >= 0.4
    return int((oa & ob).sum()) <= APART * max(1, min(int(oa.sum()), int(ob.sum())))


def identities(cands):
    """Watermarks from candidates. Every fixed candidate is a watermark of its own, shown all the time (8cd98b8).
    Part-time candidates with the same glyphs, shown at different times, are one watermark with several places (a
    mark that moves between corners). A part-time candidate with no such partner is not taken: an overlay at one
    place for part of the video cannot be told from a caption of the programme or from scenery of a still shot, and
    8cd98b8 did not take it either. Returns (watermarks, rejected) where a watermark is
    {'kind': 'fixed'|'moving', 'places': [candidate, ...]}."""
    out, rejected = [], []
    groups = group_pieces(cands)
    for c in groups:
        if c['kind'] == 'fixed':
            out.append({'kind': 'fixed', 'places': [c]})
    parts = []
    for c in groups:
        if c['kind'] != 'part':
            continue
        if c['tpl'].n >= MIN_TPL_PART:
            parts.append(c)
    linked = lambda i, j: apart(parts[i], parts[j]) and same_watermark(parts[i], parts[j]) >= SAME
    for g in union_find(len(parts), linked):
        places = sorted((parts[i] for i in g), key=lambda c: (c['box'][1], c['box'][0]))
        if len(places) > 1:
            out.append({'kind': 'moving', 'places': places})
        else:
            rejected.append(places[0]['box'] + ['one place, part of the time'])
    return out, rejected


# ------------------------------------------------------------------ pass 2: every keyframe

THRESH = 0.3           # score from which a template is shown (scores are ~0 without it and 0.6-1.0 with it)
CROP = 4               # pixels around a place given to the score (it may sit +-2 off)
SEARCH_ACCEPT = 0.5    # score a place found by the whole-frame search needs (a new place is taken on one sighting)
PART_TIME = 0.9        # a fixed candidate shown in less of the video than this is time-windowed ('timed'), not a logo


def score_at(tpl, g, box):
    """Score of tpl at box (x, y, w, h) on the grey frame g."""
    H, W = g.shape
    x, y, w, h = box
    x0, y0 = max(0, x - CROP), max(0, y - CROP)
    crop = g[y0:min(H, y + h + CROP), x0:min(W, x + w + CROP)]
    nx, ny = unit_gradients(crop)
    return tpl.score(nx, ny, x - x0, y - y0)


def half_gradients(g):
    """Unit gradients pooled 2 x 2 (the whole-frame search runs at half resolution)."""
    nx, ny = unit_gradients(g)
    H, W = g.shape
    h2, w2 = H // 2, W // 2
    return (nx[:h2 * 2, :w2 * 2].reshape(h2, 2, w2, 2).mean((1, 3)),
            ny[:h2 * 2, :w2 * 2].reshape(h2, 2, w2, 2).mean((1, 3)))


def search(tpl, hx, hy, g):
    """Whole-frame search for tpl: places (x, y) in full-resolution pixels where it is shown, best first. Half
    resolution correlation proposes, the full-resolution score confirms."""
    dx, dy, n = tpl.small()
    c = (_corr_valid(dx, hx) + _corr_valid(dy, hy)) / n
    th, tw = dx.shape
    c = c[th - 1:, tw - 1:]                   # shifts that keep the template's origin inside the frame
    found = []
    for _ in range(4):
        k = int(np.argmax(c))
        sy, sx = divmod(k, c.shape[1])
        if c[sy, sx] < 0.5 * THRESH:
            break
        c[max(0, sy - th):sy + th, max(0, sx - tw):sx + tw] = -1
        x, y = 2 * sx, 2 * sy
        best, at = -1.0, (x, y)
        for yy in (y - 1, y, y + 1):
            for xx in (x - 1, x, x + 1):
                s = score_at(tpl, g, (xx, yy, tpl.w, tpl.h))
                if s > best:
                    best, at = s, (xx, yy)
        if best >= SEARCH_ACCEPT:
            found.append((at[0], at[1], best))
    return found


def scan_chunk(path, W, H, start, dur, places, searchers, first_index):
    """Keyframes in [start, start + dur): (times, scores (keyframes x places), search hits [(time, searcher index,
    x, y, score)]). Every SEARCH_EVERY-th keyframe (counted over the whole video) is also searched."""
    times, rows, hits = [], [], []
    k = first_index
    for t, g in keyframe_reader(path, W, H, start=start, dur=dur):
        times.append(t)
        rows.append([score_at(p['tpl'], g, p['box']) for p in places])
        if searchers and k % SEARCH_EVERY == 0:
            hx, hy = half_gradients(g)
            for j, tpl in enumerate(searchers):
                for x, y, s in search(tpl, hx, hy, g):
                    hits.append((t, j, x, y, s))
        k += 1
    return times, rows, hits


def parallel(fn, jobs, workers=WORKERS):
    """fn(*job) for every job on up to `workers` threads (ffmpeg and numpy release the GIL); results in order."""
    res = [None] * len(jobs)
    todo = list(range(len(jobs)))
    lock = threading.Lock()
    err = []

    def work():
        while True:
            i = with_lock(lock, lambda: todo.pop(0) if todo else None)
            if i is None or err:
                return
            try:
                res[i] = fn(*jobs[i])
            except Exception as e:
                err.append(e)
    ts = [threading.Thread(target=work, daemon=True) for _ in range(max(1, min(workers, len(jobs))))]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    if err:
        raise err[0]
    return res


def keyframe_spacing(times):
    d = np.diff(np.asarray(times, np.float64))
    return float(np.median(d)) if len(d) else 2.0


def rescan(path, W, H, place, t, spacing, dur):
    """Keyframe scores of a place found by the whole-frame search, around the time t it was found at: windows of
    2 x SEARCH_EVERY keyframes are scanned outwards while the place is still shown at their far edge."""
    span = 2 * SEARCH_EVERY * spacing
    got = {}

    def window(a, b):
        ts, rows, _ = scan_chunk(path, W, H, max(0.0, a), b - max(0.0, a), [place], [], 0)
        for tt, r in zip(ts, rows):
            got[round(tt, 3)] = r[0]
        return ts, [r[0] for r in rows]
    ts, sc = window(t - span, t + span)
    lo, hi = t - span, t + span
    while ts and sc[0] >= THRESH and lo > 0:
        ts, sc = window(lo - span, lo)
        lo -= span
    while hi < dur:
        ts, sc = window(hi, hi + span)
        hi += span
        if not ts or sc[-1] < THRESH:
            break
    keys = sorted(got)
    return np.array(keys), np.array([got[k] for k in keys], np.float32)


class CropStats(Stats):
    """Stats of a window (x0, y0, x1, y1) of full frames; edges decided on the full frame, as in pass 1."""

    def __init__(self, win):
        x0, y0, x1, y1 = win
        Stats.__init__(self, y1 - y0, x1 - x0)
        self.sl = (slice(y0, y1), slice(x0, x1))

    def add(self, g):
        gx, gy = E.sobel(g.astype(np.float32))
        mag = np.sqrt(gx * gx + gy * gy)
        e = (mag > max(40.0, float(np.percentile(mag, 90))))[self.sl]
        gx, gy, mag = gx[self.sl], gy[self.sl], mag[self.sl]
        self.sum_gx += gx; self.sum_gy += gy; self.sum_mag += mag
        self.egx += gx * e; self.egy += gy * e; self.emag += mag * e
        self.edge_cnt += e
        self.edges.append(np.packbits(e))
        self.n += 1


REBUILD_FRAMES = 24    # keyframes with (and as many without) a searched place that its own template is built from


def rebuild(path, W, H, place):
    """A place the whole-frame search found was matched with another place's template, whose layout (lines aligned
    left or right, a little offset) need not be this place's. Build its own template, as pass 1 does for a candidate,
    from keyframes in which it is shown, keeping only pixels that are not edges in keyframes without it (scenery or a
    logo under it). Returns the new place, or None when no template comes out."""
    on_t = [float(t) for t, sc in zip(place['times'], place['scores']) if sc >= THRESH]
    off_t = [float(t) for t, sc in zip(place['times'], place['scores']) if sc < THRESH * 0.5]
    if len(on_t) < 4:
        return None
    pick = lambda ts: [ts[int(i * len(ts) / min(len(ts), REBUILD_FRAMES))] for i in range(min(len(ts), REBUILD_FRAMES))]
    on_t, off_t = pick(on_t), pick(off_t) if off_t else []
    x, y, w, h = place['box']
    win = (max(0, x - STRIP_REACH), max(0, y - 16), min(W, x + w + STRIP_REACH), min(H, y + h + 16))
    frames = parallel(lambda t: grab_gray(path, t, W, H, key=True), [(t,) for t in on_t + off_t])
    st_on, st_off = CropStats(win), CropStats(win)
    for k, g in enumerate(frames):
        if g is not None:
            (st_on if k < len(on_t) else st_off).add(g)
    if st_on.n < 4:
        return None
    coherent = np.sqrt(st_on.egx ** 2 + st_on.egy ** 2) >= COHERENT * np.maximum(st_on.emag, 1e-3)
    pts = (st_on.edge_cnt >= 0.5 * st_on.n) & coherent
    if st_off.n:
        pts &= st_off.edge_cnt <= 0.2 * st_off.n
    blob = blob_of(pts)
    rx, ry = x - win[0], y - win[1]
    keep = np.zeros_like(blob)
    runs, labels = E.label_runs(blob, 8)
    near = {c['label'] for c in E.components(blob, 8)
            if c['area'] >= 60 and c['x'] < rx + w and c['x'] + c['w'] > rx and c['y'] < ry + h and c['y'] + c['h'] > ry}
    if not near:
        return None
    keep = E.paint_label(blob.shape, runs, labels, near)
    m = fill_holes(E.dilate(keep, DILATE_PX))
    c = make_candidate(st_on, 'found', m, pts & keep, st_on.sum_gx, st_on.sum_gy)
    if c is None or c['tpl'].n < MIN_TPL_PART:
        return None
    bx, by, bw, bh = c['box']
    return {'box': [bx + win[0], by + win[1], bw, bh], 'kind': 'found', 'tpl': c['tpl'],
            'found_at': place['found_at']}


def place_runs(times, scores, spacing):
    """(first, last) keyframe times of the runs in which a place is shown, gaps up to BRIDGE seconds bridged."""
    on = np.asarray(scores) >= THRESH
    out = []
    for i, j in runs_of(on, 1):
        a, b = float(times[i]), float(times[j])
        if out and a - out[-1][1] <= BRIDGE + spacing * 1.01:
            out[-1][1] = b
        else:
            out.append([a, b])
    return out


def refine(path, W, H, place, times, run, dur, fps):
    """Start and end of a run to the frame: the frames between the last keyframe without the place and the first
    with it (and likewise at the end) are scored one by one. Returns seconds (start, end) of the frames shown."""
    a, b = run
    ts = list(times)
    i, j = ts.index(a), ts.index(b)
    x, y, w, h = place['box']
    box = (max(0, x - CROP), max(0, y - CROP))
    crop = (box[0], box[1], min(W, x + w + CROP) - box[0], min(H, y + h + CROP) - box[1])
    tpl = place['tpl']

    def scores(t0, t1):
        fr = frames_between(path, t0, t1, crop, W, H)
        out = []
        for t, g in fr:
            nx, ny = unit_gradients(g)
            out.append((t, tpl.score(nx, ny, x - crop[0], y - crop[1])))
        return out
    start, end = a, b + 1.0 / fps
    if i > 0:
        sc = scores(ts[i - 1], a)
        shown = [t for t, s in sc if s >= THRESH]
        start = min(shown) if shown else a
    else:
        start = 0.0 if a <= 2 * keyframe_spacing(times) else a
    if j + 1 < len(ts):
        sc = scores(b, ts[j + 1])
        shown = [t for t, s in sc if s >= THRESH]
        end = (max(shown) if shown else b) + 1.0 / fps
    else:
        end = dur
    return start, end


def to_frames(start, end, fps, nframes):
    """Padded frame interval [f0, f1] (inclusive) of a run shown from start to end seconds."""
    f0 = max(0, int(np.floor((start - PAD) * fps)))
    f1 = min(nframes - 1, int(np.ceil((end + PAD) * fps)) - 1)
    return [f0, max(f0, f1)]


def union_intervals(iv):
    out = []
    for a, b in sorted(iv):
        if out and a <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def sample_frames(path, info, on_progress=None):
    """Pass 1 frames: 8cd98b8's 48 exact times on a short video; on a long one one keyframe a minute (48-160)."""
    W, H = info.width, info.height
    dur = info.duration or 1.0
    long_video = dur >= LONG_VIDEO
    n = int(min(SAMPLES_MAX, max(SAMPLES_MIN, dur / SAMPLE_SPACING))) if long_video else SAMPLES_MIN
    times = [dur * (i + 0.5) / n for i in range(n)]
    done = [0]
    lock = threading.Lock()

    def one(t):
        g = grab_gray(path, t, W, H, key=long_video)
        with_lock(lock, lambda: done.__setitem__(0, done[0] + 1))
        if on_progress:
            on_progress(done[0] / n)
        return g
    frames = parallel(one, [(t,) for t in times])
    keep = [(t, f) for t, f in zip(times, frames) if f is not None]
    if not keep:
        raise ValueError('could not read frames from ' + path)
    return [t for t, f in keep], [f for t, f in keep]


def detect(path, on_progress=None):
    """Watermarks of a video: see the module docstring. Returns the dict detect_cmd writes (boxes and mask as in
    8cd98b8, plus watermarks, per-box intervals in frames and seconds, and the templates for the recheck)."""
    t_begin = time.perf_counter()
    info = E.Info(path)
    W, H = info.width, info.height
    dur = info.duration or 1.0
    fps = float(info.rate)
    nframes = info.frames or int(round(dur * fps))
    prog = lambda lo, hi: (lambda x: on_progress(lo + (hi - lo) * x)) if on_progress else None
    s_times, frames = sample_frames(path, info, prog(0.0, 0.25))
    st = Stats(H, W)
    for g in frames:
        st.add(g)
    del frames
    cands, rejected = candidates(st)
    wms, rej2 = identities(cands)
    rejected += rej2
    t_pass1 = time.perf_counter() - t_begin

    places = [p for w in wms for p in w['places'] if p.get('tpl') is not None]
    searchers = [p['tpl'] for w in wms if w['kind'] == 'moving' for p in w['places']]
    owner = [w for w in wms if w['kind'] == 'moving' for p in w['places']]
    # pass 2: every keyframe, in WORKERS chunks of the video read side by side
    n_chunks = WORKERS if dur >= 120 else 1
    edges = [dur * i / n_chunks for i in range(n_chunks + 1)]
    done = [0]
    lock = threading.Lock()

    def chunk(a, b):
        r = scan_chunk(path, W, H, a, b - a + (1.0 if b < dur else 0.0), places, searchers, 0)
        with_lock(lock, lambda: done.__setitem__(0, done[0] + 1))
        if on_progress:
            on_progress(0.25 + 0.6 * done[0] / n_chunks)
        return r
    res = parallel(chunk, [(edges[i], edges[i + 1]) for i in range(n_chunks)]) if places else []
    seen, k_times, k_rows, hits = set(), [], [], []
    for ts, rows, hs in res:
        for t, r in zip(ts, rows):
            if round(t, 3) not in seen:
                seen.add(round(t, 3))
                k_times.append(t)
                k_rows.append(r)
        hits += hs
    order = np.argsort(k_times)
    k_times = np.array(k_times, np.float64)[order]
    k_scores = np.array(k_rows, np.float32).reshape(len(k_times), len(places))[order] if places else None
    spacing = keyframe_spacing(k_times)
    for i, p in enumerate(places):
        p['times'], p['scores'] = k_times, k_scores[:, i]
    # places the whole-frame search found that pass 1 did not
    added = []
    for t, j, x, y, s in sorted(hits):
        w = owner[j]
        box = [max(0, x), max(0, y), searchers[j].w, searchers[j].h]
        known = [p for p in added if p in w['places'] and E.iou(box, p['box']) >= 0.3]
        if known:   # a place added earlier, seen again: scan around this sighting too unless already scanned
            p = known[0]
            if not len(p['times']) or np.min(np.abs(p['times'] - t)) > 1.5 * spacing:
                ts, sc = rescan(path, W, H, p, t, spacing, dur)
                got = dict(zip(np.round(p['times'], 3), p['scores']))
                got.update(zip(np.round(ts, 3), sc))
                keys = sorted(got)
                p['times'], p['scores'] = np.array(keys), np.array([got[k] for k in keys], np.float32)
            continue
        if any(E.iou(box, p['box']) >= 0.3 for p in w['places']):
            continue
        p = {'box': box, 'kind': 'found', 'tpl': searchers[j], 'found_at': round(t, 2)}
        p['times'], p['scores'] = rescan(path, W, H, p, t, spacing, dur)
        own = rebuild(path, W, H, p)
        if own is not None:   # the place's own glyphs and box; scored again with them
            if any(E.iou(own['box'], q['box']) >= 0.3 for q in w['places']):
                continue
            p = own
            p['times'], p['scores'] = rescan(path, W, H, p, t, spacing, dur)
        w['places'].append(p)
        added.append(p)
    t_pass2 = time.perf_counter() - t_begin - t_pass1

    # a fixed candidate (8cd98b8's persistence test passes from 40% of the samples) that the keyframes show missing
    # for long spans is a mark at one place for part of the video, not a studio logo: inpainted only while shown
    for w in wms:
        p = w['places'][0]
        if w['kind'] == 'fixed' and p.get('tpl') is not None and len(k_times) >= 4:
            runs = place_runs(p['times'], p['scores'], spacing)
            if sum(b - a + spacing for a, b in runs) < PART_TIME * dur:
                w['kind'] = 'timed'

    # intervals: fixed watermarks all the time (as before); moving and timed ones refined to the frame
    jobs = []
    for w in wms:
        for p in w['places']:
            if w['kind'] == 'fixed':
                p['seconds'], p['frames'] = [[0.0, dur]], [[0, nframes - 1]]
            else:
                p['runs'] = place_runs(p['times'], p['scores'], spacing)
                jobs += [(p, r) for r in p['runs']]
    ref = parallel(lambda p, r: refine(path, W, H, p, p['times'], r, dur, fps), jobs)
    for (p, r), se in zip(jobs, ref):
        p.setdefault('seconds', []).append([round(se[0], 3), round(se[1], 3)])
        p.setdefault('frames', []).append(to_frames(se[0], se[1], fps, nframes))
    for w in wms:
        for p in w['places']:
            p['frames'] = union_intervals(p.get('frames', []))
            p.setdefault('seconds', [])
    if on_progress:
        on_progress(1.0)

    # boxes: fixed ones first in 8cd98b8's order, then the places of moving watermarks
    fixed = sorted([w for w in wms if w['kind'] == 'fixed'], key=lambda w: (w['places'][0]['box'][1],
                                                                            w['places'][0]['box'][0]))
    moving = [w for w in wms if w['kind'] != 'fixed' and any(p['frames'] for p in w['places'])]
    mask = np.zeros((H, W), bool)
    boxes, box_info, watermarks = [], [], []
    for n, w in enumerate(fixed + moving):
        ids = []
        for p in w['places']:
            if w['kind'] != 'fixed' and not p['frames']:
                continue
            x, y, bw, bh = p['box']
            pm = np.zeros((H, W), bool)
            if p.get('tpl') is not None:
                tm = p['tpl'].mask
                x0, y0 = max(0, x), max(0, y)
                x1, y1 = min(W, x + tm.shape[1]), min(H, y + tm.shape[0])
                pm[y0:y1, x0:x1] = tm[y0 - y:y1 - y, x0 - x:x1 - x]
            else:
                pm[y:y + bh, x:x + bw] = p['mask_px']
            mask |= pm
            sc = p.get('scores')
            if p.get('kind') == 'found':   # scored only around its sightings: share of all keyframes in its intervals
                sc = np.array([THRESH if any(a <= t <= b for a, b in p['seconds']) else 0.0 for t in k_times])
            ids.append(len(boxes))
            boxes.append([int(v) for v in p['box']])
            box_info.append({'wm': n, 'frames': p['frames'], 'seconds': p['seconds'],
                             'always': w['kind'] == 'fixed',
                             'share': None if sc is None or not len(sc) else round(float((sc >= THRESH).mean()), 4),
                             'found_by': 'search' if p.get('kind') == 'found' else 'samples',
                             'template': p['tpl'].to_json() if p.get('tpl') is not None else None})
        watermarks.append({'id': n, 'kind': w['kind'], 'boxes': ids})
    # the GUI's per-box visibility over time and the times at which it changes
    vis_times = [float(t) for t in k_times] if len(k_times) else s_times
    visible = []
    for t in vis_times:
        f = int(round(t * fps))
        visible.append([any(a <= f <= b for a, b in bi['frames']) for bi in box_info])
    changes = sorted({round(s, 3) for bi in box_info if not bi['always'] for se in bi['seconds'] for s in se
                      if 0 < s < dur})
    return {'video': path, 'size': [W, H], 'duration': dur, 'fps': fps, 'frames': nframes, 'boxes': boxes,
            'mask': mask, 'watermarks': watermarks, 'box_info': box_info, 'times': vis_times, 'visible': visible,
            'changes': changes, 'samples': len(s_times), 'keyframes': int(len(k_times)), 'rejected': rejected,
            'timing': {'pass1_s': round(t_pass1, 1), 'pass2_s': round(t_pass2, 1),
                       'total_s': round(time.perf_counter() - t_begin, 1)}}
