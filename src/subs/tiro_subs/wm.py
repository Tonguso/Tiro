"""Tiro's watermark remover, run as its own process:

    python -m tiro_subs.wm inpaint --video V --mask M [--plan P] [--out O] [--quality lossless|size] [--work DIR]
                                   [--video-only] [--start S --duration D] [--save-frames 0,450 --frames-dir DIR]
                                   [--no-inpaint] [--stop-after N]
    python -m tiro_subs.wm detect --video V --out PREFIX        (writes PREFIX.json and PREFIX.pgm)

It speaks JSON lines on stdout ({"event": "wm_..."}) and appends to Tiro's log.

--plan P (JSON, written by the window from the detection; default: the mask's NAME.plan.json if there is one): the mask's layers, each a box with the frame intervals in
which it is inpainted (null: every frame) and the detected template. A layer is inpainted only in its intervals;
outside them its pixels pass through as decoded. After the run the templates are scored again on the output's
keyframes (recheck); places still shown are reported in the wm_recheck event and the log.

Why a separate process: LaMa needs the CUDA 12 build of onnxruntime-gpu 1.29, which lives in app\\wm\\ort and is put
first on sys.path here, before anything imports onnxruntime. The window and the subtitle worker keep Tiro's own
onnxruntime 1.31 (CPU, used by faster_whisper's voice detection) and never load this one. CUDA libraries come from
Tiro's own nvidia folder plus app\\wm\\cuda\\cudart64_12.dll; other CUDA folders on PATH are ignored.
"""
import argparse
import ctypes
import datetime
import json
import os
import queue
import subprocess
import sys
import threading
import time
from ctypes import wintypes

import numpy as np

from . import paths
from . import wm_engine as E

WM_DIR = os.path.join(paths.APP, 'wm')
ORT_DIR = os.path.join(WM_DIR, 'ort')
CUDA_DIR = os.path.join(WM_DIR, 'cuda')
NVIDIA = os.path.join(paths.APP, 'python', 'Lib', 'site-packages', 'nvidia')
MODEL = os.path.join(paths.MODELS, 'lama', 'lama_mmdft2_op17.onnx')
CHECKPOINT_VERSION = 1


def emit(**event):
    sys.stdout.write(json.dumps(event, ensure_ascii=False) + '\n')
    sys.stdout.flush()


def log(text):
    try:
        os.makedirs(os.path.dirname(paths.log_file()), exist_ok=True)
        with open(paths.log_file(), 'a', encoding='utf-8') as f:
            f.write(f'{datetime.datetime.now():%Y-%m-%d %H:%M:%S} wm[{os.getpid()}]: {text}\n')
    except OSError:
        pass


# ------------------------------------------------------------------ GPU runtime

def loaded_modules(words=('onnxruntime', 'cudart', 'cublas', 'cudnn', 'nvrtc')):
    """Full paths of the DLLs this process actually loaded (EnumProcessModules), for the log."""
    psapi, k32 = ctypes.WinDLL('psapi'), ctypes.WinDLL('kernel32')
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.EnumProcessModules.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.HMODULE), wintypes.DWORD,
                                         ctypes.POINTER(wintypes.DWORD)]
    psapi.GetModuleFileNameExW.argtypes = [wintypes.HANDLE, wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
    h = k32.GetCurrentProcess()
    arr, needed = (wintypes.HMODULE * 4096)(), wintypes.DWORD()
    psapi.EnumProcessModules(h, arr, ctypes.sizeof(arr), ctypes.byref(needed))
    out = []
    for i in range(needed.value // ctypes.sizeof(wintypes.HMODULE)):
        buf = ctypes.create_unicode_buffer(1024)
        psapi.GetModuleFileNameExW(h, arr[i], buf, 1024)
        if any(w in os.path.basename(buf.value).lower() for w in words):
            out.append(buf.value)
    return sorted(out)


class NoGpu(RuntimeError):
    pass


class Lama:
    """The ONNX model on the CUDA execution provider (TF32 on, as in the feasibility measurements)."""

    def __init__(self):
        dirs = [os.path.join(NVIDIA, d, 'bin') for d in ('cublas', 'cudnn', 'cuda_nvrtc')] + [CUDA_DIR]
        dirs = [d for d in dirs if os.path.isdir(d)]
        for d in dirs:
            os.add_dll_directory(d)
        rest = [p for p in os.environ.get('PATH', '').split(os.pathsep)
                if p and 'cuda' not in p.lower() and 'nvidia' not in p.lower()]
        os.environ['PATH'] = os.pathsep.join(dirs + rest)
        if 'onnxruntime' in sys.modules:
            raise RuntimeError('onnxruntime was imported before the watermark runtime was set up')
        sys.path.insert(0, ORT_DIR)
        import onnxruntime as ort
        if not os.path.normcase(ort.__file__).startswith(os.path.normcase(ORT_DIR)):
            raise RuntimeError('wrong onnxruntime: ' + ort.__file__)
        so = ort.SessionOptions()
        so.log_severity_level = 3
        self.sess = ort.InferenceSession(MODEL, so, providers=[
            ('CUDAExecutionProvider', {'cudnn_conv_algo_search': 'EXHAUSTIVE', 'use_tf32': '1'}),
            'CPUExecutionProvider'])
        self.providers = self.sess.get_providers()
        if self.providers[0] != 'CUDAExecutionProvider':
            raise NoGpu('CUDA execution provider unavailable: ' + ', '.join(self.providers))
        self.version, self.module = ort.__version__, ort.__file__

    def __call__(self, rgb, mask_f):
        x = np.ascontiguousarray(rgb.transpose(2, 0, 1)[None], dtype=np.float32) / 255.0
        o = self.sess.run(None, {'image': x, 'mask': mask_f})[0][0]
        return np.round(np.clip(o, 0, 1).transpose(1, 2, 0) * 255).astype(np.uint8)


# ------------------------------------------------------------------ plan: layers inpainted in their intervals

class Plan:
    """Which part of the mask is inpainted in which frame. Layers are boxes of the mask with frame intervals (or
    None: every frame); mask pixels in no layer's box are inpainted in every frame. The regions of a frame are the
    full mask's regions (E.plan_regions: one tile shape for the video, so onnxruntime is never prepared again),
    rebuilt for the layers shown in that frame: same windows, the mask of those layers only, regions without any
    of it skipped. Without a plan, or when every layer is always on, the regions are exactly E.plan_regions(mask)."""

    def __init__(self, mask, layers, nframes):
        self.mask = mask
        self.base = E.plan_regions(mask)
        self.th, self.tw = (self.base[0].th, self.base[0].tw) if self.base else (0, 0)
        H, W = mask.shape
        always = np.zeros_like(mask)
        covered = np.zeros_like(mask)
        self.timed = []
        for L in layers or []:
            x, y, w, h = (int(v) for v in L['box'])
            m = np.zeros_like(mask)
            m[max(0, y):min(H, y + h), max(0, x):min(W, x + w)] = True
            m &= mask
            covered |= m
            if L.get('frames') is None:
                always |= m
            else:
                self.timed.append((m, [(int(a), int(b)) for a, b in L['frames']]))
        always |= mask & ~covered
        self.always = always
        if len(self.timed) > 62:
            raise ValueError('too many timed layers in the plan')
        self.codes = np.zeros(max(1, nframes), np.int64)
        for k, (m, iv) in enumerate(self.timed):
            for a, b in iv:
                self.codes[max(0, a):max(0, min(nframes, b + 1))] |= 1 << k
        self.cache = {}

    def regions(self, n):
        code = int(self.codes[n]) if 0 <= n < len(self.codes) else 0
        r = self.cache.get(code)
        if r is None:
            m = self.always.copy()
            for k, (lm, _) in enumerate(self.timed):
                if code >> k & 1:
                    m |= lm
            if np.array_equal(m, self.mask):
                r = self.base
            else:
                r = []
                for b in self.base:
                    if not m[b.y0:b.y1, b.x0:b.x1].any():
                        continue
                    reg = E.Region(m, *b.rect)
                    reg.place(m, self.th, self.tw)
                    r.append(reg)
            self.cache[code] = r
        return r


def plan_beside(mask):
    """The window writes a mask's plan next to it (NAME.pgm, NAME.plan.json), so every caller of inpaint that is
    given the mask also gets its intervals without another argument."""
    p = os.path.splitext(mask)[0] + '.plan.json'
    return p if os.path.isfile(p) else None


def read_plan(path):
    if not path:
        return []
    f = open(path, encoding='utf-8')
    try:
        return json.load(f).get('layers', [])
    finally:
        f.close()


def recheck(out, layers, offset=0.0):
    """Score the detected templates on the output's keyframes. Returns one entry per layer with a template:
    box, keyframes scored and the runs of keyframes (in the source's seconds) where it is still shown, split into
    inside its intervals (inpainting left it) and outside them (shown where the detection did not see it)."""
    from . import wm_detect as D
    todo = [(L, D.Template.from_json(L['template'])) for L in layers if L.get('template')]
    if not todo:
        return []
    info = E.Info(out)
    rate = float(info.rate) if info.rate else 30.0
    res = [{'box': L.get('at') or L['box'], 'keyframes': 0, 'max_score': 0.0, 'inside': [], 'outside': []} for L, _ in todo]
    for t, g in D.keyframe_reader(out, info.width, info.height):
        ts = t + offset
        f = int(round(ts * rate))
        for (L, tpl), r in zip(todo, res):
            s = D.score_at(tpl, g, L.get('at') or L['box'])   # at: the detected box the template belongs to
            r['keyframes'] += 1
            r['max_score'] = max(r['max_score'], round(float(s), 3))
            if s >= D.THRESH:
                inside = L.get('frames') is None or any(a <= f <= b for a, b in L['frames'])
                runs = r['inside' if inside else 'outside']
                if runs and ts - runs[-1][1] <= 12.0:
                    runs[-1][1] = round(ts, 2)
                else:
                    runs.append([round(ts, 2), round(ts, 2)])
    return res


# ------------------------------------------------------------------ one frame

def inpaint_frame(f, W, H, regions, model, keep=None):
    """In place on the raw yuv420p frame f. keep: dict filled with the region images for --save-frames.
    LaMa runs on each region's tile (one shape for all regions, see wm_engine.Region); only the region box of its
    output is blended back."""
    ysz, csz = W * H, (W // 2) * (H // 2)
    Y = f[:ysz].reshape(H, W)
    U = f[ysz:ysz + csz].reshape(H // 2, W // 2)
    V = f[ysz + csz:].reshape(H // 2, W // 2)
    for k, r in enumerate(regions):
        x0, y0, x1, y1 = r.x0, r.y0, r.x1, r.y1
        yr = Y[y0:y1, x0:x1]; ur = U[y0 // 2:y1 // 2, x0 // 2:x1 // 2]; vr = V[y0 // 2:y1 // 2, x0 // 2:x1 // 2]
        src = (yr.copy(), ur.copy(), vr.copy())
        cx0, cy0, cx1, cy1 = r.cx0, r.cy0, r.cx1, r.cy1
        rgb = E.i420_to_rgb(Y[cy0:cy1, cx0:cx1], U[cy0 // 2:cy1 // 2, cx0 // 2:cx1 // 2],
                            V[cy0 // 2:cy1 // 2, cx0 // 2:cx1 // 2])
        if any(r.pad[0] + r.pad[1]):
            rgb = np.pad(rgb, r.pad + ((0, 0),), mode='reflect')
        o = model(rgb, r.tile_mask)[r.oy:r.oy + r.rh, r.ox:r.ox + r.rw]
        oy, ou, ov = (p.astype(np.float32) for p in E.rgb_to_i420(np.ascontiguousarray(o)))
        Y[y0:y1, x0:x1] = np.round(r.alpha_y * oy + (1 - r.alpha_y) * yr).astype(np.uint8)
        U[y0 // 2:y1 // 2, x0 // 2:x1 // 2] = np.round(r.alpha_c * ou + (1 - r.alpha_c) * ur).astype(np.uint8)
        V[y0 // 2:y1 // 2, x0 // 2:x1 // 2] = np.round(r.alpha_c * ov + (1 - r.alpha_c) * vr).astype(np.uint8)
        # invariant: inside the region nothing outside the mask ramp changed (outside the regions nothing is written)
        out_y, out_c = r.alpha_y == 0, r.alpha_c == 0
        if not (np.array_equal(Y[y0:y1, x0:x1][out_y], src[0][out_y]) and
                np.array_equal(U[y0 // 2:y1 // 2, x0 // 2:x1 // 2][out_c], src[1][out_c]) and
                np.array_equal(V[y0 // 2:y1 // 2, x0 // 2:x1 // 2][out_c], src[2][out_c])):
            raise AssertionError('pixels outside the mask changed')
        if keep is not None:
            keep[k] = (o, E.i420_to_rgb(Y[y0:y1, x0:x1], U[y0 // 2:y1 // 2, x0 // 2:x1 // 2],
                                        V[y0 // 2:y1 // 2, x0 // 2:x1 // 2]))


# ------------------------------------------------------------------ checkpointed encode

class Segments:
    """progress.json in the work folder: which ~10 s segments are finished. A finished segment is complete on disk
    (encoder exited 0, file renamed from .part). Anything else in the folder is discarded on the next run."""

    def __init__(self, work, key):
        self.work, self.key = work, key
        self.path = os.path.join(work, 'progress.json')
        os.makedirs(work, exist_ok=True)
        state = None
        try:
            with open(self.path, encoding='utf-8') as f:
                state = json.load(f)
        except (OSError, ValueError):
            pass
        if not state or state.get('key') != key or not all(
                os.path.isfile(os.path.join(work, s['file'])) for s in state.get('segments', [])):
            for n in os.listdir(work):
                if n.startswith('seg_') or n in ('progress.json', 'list.txt'):
                    os.remove(os.path.join(work, n))
            state = {'key': key, 'segments': [], 'complete': False}
        for n in os.listdir(work):  # unfinished leftovers of a killed run
            if n.endswith('.part'):
                os.remove(os.path.join(work, n))
        self.state = state
        self.lock = threading.Lock()
        self.save()

    @property
    def frames_done(self):
        return sum(s['frames'] for s in self.state['segments'])

    def add(self, name, frames):
        with self.lock:
            self.state['segments'].append({'file': name, 'frames': frames})
            self.save()

    def finish(self):
        with self.lock:
            self.state['complete'] = True
            self.save()

    def save(self):
        tmp = self.path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(self.state, f, indent=1)
        os.replace(tmp, self.path)


def encoder_args(info, quality):
    if quality == 'size' and info.bitrate > 0:
        rc = ['-b:v', str(int(info.bitrate))]   # 和原片差不多大: average bitrate of the source video stream
    else:
        rc = ['-crf', '16']                      # 接近无损 (demo 1)
    return ['-c:v', 'libx265', '-preset', 'medium', *rc, '-pix_fmt', 'yuv420p', *info.colour_filter(),
            '-tag:v', 'hvc1', '-x265-params', 'log-level=error']


class Finisher(threading.Thread):
    """Closes segment encoders in order while the next segment is already being inpainted."""

    def __init__(self, segments):
        super().__init__(daemon=True)
        self.q, self.segments, self.error = queue.Queue(), segments, None

    def run(self):
        while True:
            item = self.q.get()
            if item is None:
                return
            proc, part, final, frames = item
            proc.stdin.close()
            rc = proc.wait()
            if rc or not os.path.getsize(part):
                self.error = f'encoder failed (exit {rc})'
                continue
            os.replace(part, final)
            self.segments.add(os.path.basename(final), frames)


def start_encoder(info, quality, part):
    cmd = [E.FFMPEG, '-v', 'error', '-nostdin', '-y', '-f', 'rawvideo', '-pix_fmt', 'yuv420p',
           '-s', f'{info.width}x{info.height}', '-r', str(info.rate), '-i', '-', *encoder_args(info, quality),
           '-f', 'mp4', part]
    return subprocess.Popen(cmd, stdin=subprocess.PIPE, creationflags=E.NO_WINDOW)


def decoder(video, first=0, start=None, count=None):
    cmd = [E.FFMPEG, '-v', 'error', '-nostdin']
    if start is not None:
        cmd += ['-ss', f'{start:.6f}']
    cmd += ['-i', video, '-map', '0:v:0']
    if count is not None:
        cmd += ['-frames:v', str(count)]
    if first:
        cmd += ['-vf', f'select=gte(n\\,{first})']   # frame-exact: decodes from the start, passes frames >= first
    cmd += ['-fps_mode', 'passthrough', '-f', 'rawvideo', '-pix_fmt', 'yuv420p', '-']
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, creationflags=E.NO_WINDOW)


def frames_of(proc, size, depth=6):
    """Read raw frames on a thread so decoding overlaps inference."""
    q = queue.Queue(depth)

    def read():
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                q.put(None)
                return
            q.put(buf)
    threading.Thread(target=read, daemon=True).start()
    while True:
        buf = q.get()
        if buf is None:
            return
        yield np.frombuffer(buf, np.uint8).copy()


def work_folder(video, mask_digest, quality):
    import hashlib
    stem = os.path.splitext(os.path.basename(video))[0]
    tag = hashlib.sha1(os.path.abspath(video).lower().encode('utf-8')).hexdigest()[:10]
    return os.path.join(paths.cache_dir(), 'wm', f'{stem[:60].rstrip(" .")}-{tag}-{mask_digest}-{quality}')


def assemble(work, segments, video, out, video_only):
    names = [s['file'] for s in segments.state['segments']]
    lst = os.path.join(work, 'list.txt')
    with open(lst, 'w', encoding='utf-8') as f:
        f.writelines(f"file '{n}'\n" for n in names)
    part = os.path.join(os.path.dirname(os.path.abspath(out)), '.tiro-' + os.path.basename(out) + '.part')
    cmd = [E.FFMPEG, '-v', 'error', '-nostdin', '-y', '-f', 'concat', '-safe', '0', '-i', lst]
    if video_only:
        cmd += ['-map', '0:v:0']
    else:
        cmd += ['-i', video, '-map', '0:v:0', '-map', '1:a?']
    cmd += ['-c', 'copy', '-tag:v', 'hvc1', '-movflags', '+faststart', '-f', 'mp4', part]
    r = subprocess.run(cmd, capture_output=True, creationflags=E.NO_WINDOW)
    try:
        if r.returncode or not os.path.getsize(part):
            raise RuntimeError('joining the segments failed: ' + r.stderr.decode('utf-8', 'replace')[-400:])
        os.rename(part, out)   # refuses an existing file, like Tiro's MKV output
    finally:
        if os.path.exists(part):
            os.remove(part)


def inpaint(a):
    t_start = time.perf_counter()
    info = E.Info(a.video)
    mask = E.read_mask(a.mask, info.width, info.height)
    layers = read_plan(a.plan or plan_beside(a.mask))
    plan = Plan(mask, layers, info.frames or 0)
    regions = plan.base
    if not regions:
        raise ValueError('the mask is empty')
    W, H = info.width, info.height
    fsz = W * H * 3 // 2
    trial = a.start is not None
    out = a.out or os.path.splitext(a.video)[0] + '.clean.mp4'
    if os.path.lexists(out):
        raise FileExistsError('output exists: ' + out)
    model, gpu = None, {}
    if not a.no_inpaint:
        model = Lama()
        gpu = {'onnxruntime': model.version, 'module': model.module, 'providers': model.providers}
    save = {int(s) for s in (a.save_frames or '').split(',') if s.strip()}
    if save:
        os.makedirs(a.frames_dir, exist_ok=True)
    digest = E.mask_digest(mask)
    if plan.timed:   # the same mask with other intervals is another output
        import hashlib
        digest = hashlib.sha1((digest + json.dumps([iv for _, iv in plan.timed])).encode()).hexdigest()[:12]
    emit(event='wm_start', video=a.video, out=out, size=[W, H], rate=str(info.rate), frames=info.frames,
         regions=[r.box() for r in regions], tile=[regions[0].tw, regions[0].th], mask_pixels=int(mask.sum()),
         trial=trial, timed_layers=len(plan.timed), **gpu)
    log(f'start {a.video} -> {out}; regions {[r.box() for r in regions]}; '
        f'tile {regions[0].tw}x{regions[0].th} for all; timed layers {len(plan.timed)}; quality {a.quality}; '
        f'{"no inpaint" if a.no_inpaint else "onnxruntime " + gpu["onnxruntime"] + " " + gpu["module"]}; '
        f'providers {gpu.get("providers")}')

    first = 0
    if trial:
        first = int(round(a.start * float(info.rate)))
        count = max(1, min(int(round(a.duration * float(info.rate))), max(1, info.frames - first)))
        work = a.work or os.path.join(paths.cache_dir(), 'wm', 'trial')
        os.makedirs(work, exist_ok=True)
        segs = None
        total = count
        done0 = 0
        dec = decoder(a.video, start=a.start, count=count)
    else:
        key = {'version': CHECKPOINT_VERSION, 'video': os.path.abspath(a.video).lower(),
               'size': os.path.getsize(a.video), 'mtime': int(os.path.getmtime(a.video)), 'mask': digest,
               'quality': a.quality, 'no_inpaint': bool(a.no_inpaint),
               'segment_frames': int(round(E.SEGMENT_SECONDS * float(info.rate)))}
        work = a.work or work_folder(a.video, digest + ('-plain' if a.no_inpaint else ''), a.quality)
        segs = Segments(work, key)
        done0 = segs.frames_done
        total = info.frames
        if done0:
            emit(event='wm_resume', frames_done=done0, segments=len(segs.state['segments']))
            log(f'resuming at frame {done0} ({len(segs.state["segments"])} segments already encoded)')
        dec = None if segs.state['complete'] else decoder(a.video, first=done0)

    seg_len = int(round(E.SEGMENT_SECONDS * float(info.rate)))
    finisher = None if trial else Finisher(segs)
    if finisher:
        finisher.start()
    n = done0
    enc = part = None
    seg_frames = 0
    t_inf, t0, last_emit, last_n = 0.0, time.perf_counter(), 0.0, done0
    stop_after = a.stop_after
    first_frame_logged = False
    if dec is not None:
        for f in frames_of(dec, fsz):
            if enc is None:
                if trial:
                    part = os.path.join(work, 'trial.part')
                    final = out
                else:
                    name = f'seg_{n // seg_len:05d}.mp4'
                    part, final = os.path.join(work, name + '.part'), os.path.join(work, name)
                enc = start_encoder(info, a.quality, part)
                seg_frames = 0
            if model is not None:
                ti = time.perf_counter()
                keep = {} if n in save else None
                inpaint_frame(f, W, H, plan.regions(first + n), model, keep)
                t_inf += time.perf_counter() - ti
                if keep:
                    for k, (o, comp) in keep.items():
                        sfx = '' if k == 0 else f'_r{k}'
                        E.write_png(os.path.join(a.frames_dir, f'f{n:04d}_composited_roi{sfx}.png'), comp)
                        E.write_png(os.path.join(a.frames_dir, f'f{n:04d}_model_out_roi{sfx}.png'), o)
                if not first_frame_logged:
                    first_frame_logged = True
                    mods = loaded_modules()
                    emit(event='wm_gpu', providers=model.providers, dlls=mods)
                    log('loaded GPU libraries: ' + '; '.join(mods))
            enc.stdin.write(f.tobytes())
            n += 1
            seg_frames += 1
            if not trial and seg_frames == seg_len:
                finisher.q.put((enc, part, final, seg_frames))
                enc = None
            now = time.perf_counter()
            if now - last_emit >= 0.5:
                fps = (n - last_n) / (now - last_emit) if last_emit else 0.0
                emit(event='wm_progress', frame=n, total=total, fps=round(fps, 2))
                last_emit, last_n = now, n
            if stop_after and n - done0 >= stop_after:   # test hook: behave like a kill mid-run
                emit(event='wm_stopped', frame=n)
                os._exit(3)
            if finisher and finisher.error:
                raise RuntimeError(finisher.error)
        dec.wait()
        if dec.returncode:
            raise RuntimeError(f'decoder failed (exit {dec.returncode})')
    if enc is not None:
        if trial:
            enc.stdin.close()
            if enc.wait():
                raise RuntimeError('encoder failed')
            os.replace(part, out)
        else:
            finisher.q.put((enc, part, final, seg_frames))
    if finisher:
        finisher.q.put(None)
        finisher.join()
        if finisher.error:
            raise RuntimeError(finisher.error)
        segs.finish()
        emit(event='wm_progress', frame=n, total=n, fps=0)
        emit(event='wm_assemble', segments=len(segs.state['segments']))
        assemble(work, segs, a.video, out, a.video_only)
    wall = time.perf_counter() - t_start
    left = []
    if layers and not a.no_recheck:
        emit(event='wm_recheck_start')
        rc = recheck(out, layers, a.start if trial else 0.0)
        left = [r for r in rc if r['inside'] or r['outside']]
        emit(event='wm_recheck', threshold=0.3, layers=rc, residual=bool(left))
        for r in rc:
            log(f'recheck {r["box"]}: {r["keyframes"]} keyframes, max score {r["max_score"]}, '
                f'still shown inside its intervals {r["inside"] or "never"}, outside {r["outside"] or "never"}')
    stats = {'event': 'wm_done', 'out': out, 'frames': n, 'frames_this_run': n - done0, 'resumed_from': done0,
             'wall_s': round(wall, 2), 'fps_this_run': round((n - done0) / wall, 2) if wall else None,
             'inpaint_s': round(t_inf, 2), 'regions': [r.box() for r in regions], 'quality': a.quality,
             'work': work, 'residual': left, **gpu}
    emit(**stats)
    log(f'done {out}: {n} frames, {n - done0} this run in {wall:.1f} s')
    if segs and not a.keep_work:
        for name in os.listdir(work):
            try:
                os.remove(os.path.join(work, name))
            except OSError:
                pass
        try:
            os.rmdir(work)
        except OSError:
            pass
    return 0


def detect_cmd(a):
    def progress(x):
        emit(event='detect_progress', progress=round(x, 3))
    from . import wm_detect as D
    res = D.detect(a.video, on_progress=progress)
    E.write_pgm(a.out + '.pgm', res.pop('mask'))
    res['mask_file'] = a.out + '.pgm'
    f = open(a.out + '.json', 'w', encoding='utf-8')
    try:
        json.dump(res, f, ensure_ascii=False)
    finally:
        f.close()
    emit(event='detect_done', **{k: res[k] for k in ('video', 'size', 'duration', 'boxes', 'changes', 'mask_file',
                                                      'watermarks')})
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python -m tiro_subs.wm')
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('inpaint')
    p.add_argument('--video', required=True)
    p.add_argument('--mask', required=True)
    p.add_argument('--plan')
    p.add_argument('--no-recheck', action='store_true')
    p.add_argument('--out')
    p.add_argument('--quality', choices=['lossless', 'size'], default='lossless')
    p.add_argument('--work')
    p.add_argument('--video-only', action='store_true')
    p.add_argument('--start', type=float)
    p.add_argument('--duration', type=float, default=5.0)
    p.add_argument('--save-frames', default='')
    p.add_argument('--frames-dir')
    p.add_argument('--no-inpaint', action='store_true')
    p.add_argument('--keep-work', action='store_true')
    p.add_argument('--stop-after', type=int, default=0)
    d = sub.add_parser('detect')
    d.add_argument('--video', required=True)
    d.add_argument('--out', required=True)
    a = ap.parse_args(argv)
    try:
        return inpaint(a) if a.cmd == 'inpaint' else detect_cmd(a)
    except Exception as e:
        import traceback
        code = ('no_gpu' if isinstance(e, NoGpu) else 'output_exists' if isinstance(e, FileExistsError) else
                'out_of_memory' if 'out of memory' in str(e).lower() or 'BFCArena' in str(e) else 'wm_failed')
        log('failed: ' + traceback.format_exc())
        emit(event='wm_error', code=code, detail=str(e)[:400])
        return 1


if __name__ == '__main__':
    sys.exit(main())
