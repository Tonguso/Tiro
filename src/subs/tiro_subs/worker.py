"""Back end of the Tiro window. Speaks JSON lines on stdout; no console of its own.

    python -m tiro_subs.worker probe <video> [...]   one {"event": "probe", ...} line per video
    python -m tiro_subs.worker gpu                   {"event": "gpu", "devices": n}
    python -m tiro_subs.worker run <job.json>        process a job, streaming progress events

The subtitle work itself is cli.process: speaker-split lines, adaptive ASS size, exact manual sizes, one default
track. This module only turns its console lines into events and its errors into plain codes. The translation
provider and key come from the user's home (providers.py), never from the job file or the command line.
"""
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback

from . import cli, paths, pipeline, providers
from .ass import render_ass

OUT = sys.stdout
_emit_lock = threading.Lock()


def emit(**event):
    with _emit_lock:  # the watermark line reports from its own thread
        OUT.write(json.dumps(event, ensure_ascii=False) + '\n')
        OUT.flush()


# ------------------------------------------------------------------ can ffmpeg run at all

# Windows refuses to start a program under these errors: 4551, an Application Control policy (Smart App Control,
# WDAC) blocked the file; 1260, a group policy blocked it. The video is not the problem then.
BLOCKED_BY_POLICY = {4551, 1260}


def launch_code(error):
    """The plain code for an OSError raised while Windows was starting ffmpeg."""
    if getattr(error, 'winerror', None) in BLOCKED_BY_POLICY:
        return 'ffmpeg_blocked'
    if isinstance(error, FileNotFoundError):
        return 'ffmpeg_missing'
    return 'ffmpeg_cannot_start'


def ffmpeg_problem():
    """None when Tiro's ffmpeg starts; otherwise (code, detail) with the reason Windows gave for not starting it.

    Only after this passes can a failure of ffmpeg on a video say anything about the video."""
    if not os.path.isfile(cli.FFMPEG):
        return 'ffmpeg_missing', f'{cli.FFMPEG} does not exist'
    try:
        r = subprocess.run([cli.FFMPEG, '-hide_banner', '-version'], capture_output=True, timeout=60,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except OSError as e:
        return launch_code(e), f'{cli.FFMPEG}: {e}'
    except subprocess.TimeoutExpired:
        return 'ffmpeg_cannot_start', f'{cli.FFMPEG}: no answer to -version within 60 s'
    if r.returncode:
        return 'ffmpeg_cannot_start', (f'{cli.FFMPEG} exited with {r.returncode:#x}: ' +
                                       r.stderr.decode('utf-8', 'replace')[-300:])
    return None


# ------------------------------------------------------------------ geometry and the automatic size

def auto_size(media):
    """What render_ass will write for size 'auto', read back from render_ass itself so the two cannot drift."""
    geometry = cli.probe_geometry(media)
    head = render_ass([], 'Arial', 'auto', geometry=geometry)
    play_x = int(re.search(r'PlayResX: (\d+)', head)[1])
    size = float(re.search(r'Style: Default,Arial,([0-9.]+),', head)[1])
    width, height, sar, rotation = geometry
    display_w, display_h = round(width * sar), height
    if rotation % 180:
        display_w, display_h = display_h, display_w
    return {'width': display_w, 'height': display_h, 'play_res': [play_x, 1080], 'ass_size': size,
            # PlayResY 1080 is stretched to the display height, so this is the size on the video itself
            'pixels': round(size * display_h / 1080)}


def duration(media):
    text = subprocess.run([cli.FFMPEG, '-hide_banner', '-nostdin', '-i', media], capture_output=True,
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).stderr.decode('utf-8', 'replace')
    d = re.search(r'Duration: (\d+):(\d+):([\d.]+)', text)
    return round(int(d[1]) * 3600 + int(d[2]) * 60 + float(d[3]), 2) if d else 0.0


def probe(videos):
    problem = ffmpeg_problem()
    if problem:
        pipeline.Log(paths.log_file())(f'ffmpeg cannot run: {problem[1]}')
    for media in videos:
        if problem:
            emit(event='probe', video=media, ok=False, code=problem[0], detail=problem[1][:300])
            continue
        try:
            emit(event='probe', video=media, ok=True, duration=duration(media), **auto_size(media))
        except Exception as e:
            emit(event='probe', video=media, ok=False, code='unreadable', detail=str(e)[:300])
    return 0


def gpu():
    from . import asr
    emit(event='gpu', devices=asr.cuda_devices())
    return 0


# ------------------------------------------------------------------ progress from cli/pipeline console lines

STAGES = {  # console text -> (stage code, start, end) of the per-target share of one file
    'Loading speech model': ('loading', 0.0, 0.05),
    'Transcribing': ('transcribing', 0.05, 0.55),
    'Separating speakers': ('speakers', 0.55, 0.6),
    'Reading the whole transcript': ('context', 0.6, 0.65),
    'Translating': ('translating', 0.65, 1.0),
    'Subtitles ready': ('ready', 1.0, 1.0),
    'Original subtitles ready': ('ready', 1.0, 1.0),
}
LINE = re.compile(r'^\s+(?P<text>.+?)(?: (?P<pct>\d+)%)?(?:  \(\$[0-9.]+\))?$')


class Progress(io.TextIOBase):
    """Stands in for stdout while cli.process runs; turns its status lines into events."""

    def __init__(self, index, targets):
        self.index, self.targets, self.pass_no, self.buf = index, max(1, targets), 0, ''

    def writable(self):
        return True

    def write(self, text):
        self.buf += text
        while '\n' in self.buf:
            line, self.buf = self.buf.split('\n', 1)
            self.line(line)
        return len(text)

    def line(self, line):
        m = LINE.match(line)
        if not m:
            return
        text = m['text']
        if text.startswith('Writing '):
            self.send('muxing', 0.97)
            return
        if text.startswith('waiting for the Tiro job'):
            self.send('waiting', 0.0)
            return
        stage = STAGES.get(text)
        if not stage:
            return
        code, a, b = stage
        fraction = int(m['pct']) / 100 if m['pct'] else 0.0
        if code == 'ready':
            self.pass_no += 1
            share = self.pass_no / self.targets
        else:
            share = (self.pass_no + a + (b - a) * fraction) / self.targets
        self.send(code, min(0.95, share), fraction)

    def send(self, stage, share, fraction=0.0):
        emit(event='progress', index=self.index, stage=stage, progress=round(share, 3),
             stage_progress=round(fraction, 3), line='subs')


# ------------------------------------------------------------------ plain error codes

STEP_CODES = {'2': 'not_a_file', '3': 'no_key', '4': 'translation_failed', '5': 'no_gpu', '6': 'bad_key',
              '7': 'quota', '8': 'network', '9': 'model_not_found'}


def classify(error, log_path):
    """Map an exception from cli/pipeline to a code the window turns into a sentence in its own language."""
    text = str(error)
    if getattr(error, 'code', None) == 'child_exit':
        exit_code = re.match(r'Child exited (\d+):', text)
        if exit_code and exit_code[1] in STEP_CODES:
            return STEP_CODES[exit_code[1]]
    m = re.search(r'Subtitle step failed \((\d+)\)', text)
    if isinstance(error, FileExistsError):
        return 'output_exists'
    if getattr(error, 'winerror', None) in BLOCKED_BY_POLICY:   # ffmpeg was blocked after the job started
        return 'ffmpeg_blocked'
    if m:
        return STEP_CODES.get(m[1], 'subtitle_failed')
    if 'could not decode audio' in text:
        return 'no_audio'
    if 'display dimensions' in text or 'geometry' in text:
        return 'unreadable'
    if 'ffmpeg mux failed' in text or 'found no streams' in text:
        return 'mux_failed'
    if isinstance(error, PermissionError):
        return 'no_permission'
    if isinstance(error, ValueError):
        return 'invalid_settings'
    return 'unexpected'


# ------------------------------------------------------------------ the job

def run(job_path):
    """A job: subtitles (cli.process, unchanged), watermark removal (the wm process) or both for each video.

    Both: the subtitle line (audio only) and the inpainting line (picture only) run at the same time when the GPU
    has room for Whisper and LaMa together; otherwise, with no question asked, subtitles first and then inpainting
    at full speed. One final mux joins the inpainted picture, the original audio and the subtitle tracks."""
    with open(job_path, encoding='utf-8-sig') as f:
        job = json.load(f)
    log_path = paths.log_file()
    log = pipeline.Log(log_path)
    sys.excepthook = lambda t, v, tb: (log('worker crashed:\n' + ''.join(traceback.format_exception(t, v, tb))),
                                      emit(event='crashed', log=log_path))
    videos, outputs = job['videos'], job['outputs']
    tasks = job.get('tasks') or {'subtitles': True, 'watermark': False}
    subs, wm = bool(tasks.get('subtitles')), bool(tasks.get('watermark'))
    if not (subs or wm):
        emit(event='job_error', code='invalid_settings', log=log_path)
        return 1
    if subs:
        cli.validate_config({'videos': videos, 'tracks': job['tracks'], 'default_language': job['default_language']})
    wjob = job.get('watermark') or {}
    masks = wjob.get('masks') or []
    if wm and (len(masks) != len(videos) or not all(isinstance(m, str) and os.path.isfile(m) for m in masks)):
        emit(event='job_error', code='invalid_settings', log=log_path)
        return 1
    quality = 'size' if wjob.get('quality') == 'size' else 'lossless'
    keys = [os.path.normcase(os.path.abspath(o)) for o in outputs]
    if len(set(keys)) != len(keys):
        emit(event='job_error', code='duplicate_outputs', log=log_path)
        return 1
    problem = ffmpeg_problem()
    if problem:
        log(f'job refused: ffmpeg cannot run: {problem[1]}')
        emit(event='job_error', code=problem[0], detail=problem[1][:400], log=log_path)
        return 1
    from . import asr
    if not asr.cuda_devices():
        log('job refused: no usable NVIDIA GPU')
        emit(event='job_error', code='no_gpu', log=log_path)
        return 1
    chosen = providers.summary()
    settings = dict(cli.DEFAULTS)
    targets = 1
    if subs:
        settings.update({k: job[k] for k in ('source_language', 'workers') if job.get(k)})
        settings['subtitle_tracks'] = job['tracks']
        settings['default_subtitle'] = job['default_language']
        settings['fresh'] = bool(job.get('fresh'))  # 重新识别: ignore saved transcripts and translations
        targets = len([t for t in job['tracks'] if t['language'] != 'original']) or 1
    what = ' + '.join(n for n, on in (('subtitles', subs), ('watermark removal', wm)) if on)
    log(f'job: {len(videos)} file(s); {what}' +
        (f'; tracks {[t["language"] for t in job["tracks"]]}; default {job["default_language"]}; provider '
         f'{chosen["provider"] + " " + chosen["model"] if chosen else "none"}' if subs else '') +
        (f'; watermark quality {quality}' if wm else ''))
    emit(event='job_start', count=len(videos), log=log_path, provider=bool(chosen), subtitles=subs, watermark=wm)
    lock = None
    failed = 0
    for i, (media, out) in enumerate(zip(videos, outputs)):
        emit(event='file_start', index=i, video=media, output=out)
        progress = Progress(i, targets)
        try:
            if lock is None:
                lock = cli.queue_lock()
            if not os.path.isfile(media):
                raise RuntimeError('Subtitle step failed (2)')
            cli.validate_output_paths([media], [out], suffix='.mkv' if subs else '.mp4')
            started = time.perf_counter()
            if subs and not wm:
                sys.stdout = progress
                cli.process(os.path.abspath(media), settings, log_path, output=out)
            elif wm and not subs:
                run_wm(i, media, masks[i], out, quality, log)
            else:
                run_both(i, media, masks[i], out, quality, settings, progress, log, log_path)
            sys.stdout = OUT
            emit(event='file_done', index=i, output=out, seconds=round(time.perf_counter() - started, 1))
        except Exception as e:
            sys.stdout = OUT
            failed += 1
            code = e.code if isinstance(e, WmError) else classify(e, log_path)
            log(f'failed: {media}: {e!r}')
            emit(event='file_error', index=i, code=code, detail=str(e)[:400], log=log_path)
        finally:
            sys.stdout = OUT
    if lock:
        lock.close()
    emit(event='job_done', ok=len(videos) - failed, failed=failed, log=log_path)
    return 1 if failed else 0


# ------------------------------------------------------------------ the watermark line

class WmError(RuntimeError):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code


NEED_WHISPER_MIB = 3500   # measured peak for large-v3-turbo plus margin (README of the 2026-10-28 integration)
NEED_LAMA_MIB = 1500      # measured peak of one 440x320 region is about 650 MiB; more regions need more


def gpu_free_mib():
    """Free memory of GPU 0 from NVML (installed with the NVIDIA driver); None if it cannot be read."""
    import ctypes

    class Memory(ctypes.Structure):
        _fields_ = [('total', ctypes.c_ulonglong), ('free', ctypes.c_ulonglong), ('used', ctypes.c_ulonglong)]
    try:
        nv = ctypes.WinDLL('nvml.dll')
        if nv.nvmlInit_v2():
            return None
        try:
            handle, mem = ctypes.c_void_p(), Memory()
            if nv.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(handle)) or \
                    nv.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(mem)):
                return None
            return int(mem.free // (1 << 20))
        finally:
            nv.nvmlShutdown()
    except Exception:
        return None


def run_wm(index, media, mask, out, quality, log, video_only=False):
    """Run the watermark process for one video and relay its progress. Raises WmError on failure."""
    cmd = [paths.PYTHON, '-X', 'utf8', '-m', 'tiro_subs.wm', 'inpaint', '--video', os.path.abspath(media),
           '--mask', mask, '--out', out, '--quality', quality] + (['--video-only'] if video_only else [])
    env = dict(os.environ, PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1')
    from . import supervision
    state = {'result': None}
    def receive(line, channel):
        if not line.startswith('{'):
            return
        try:
            ev = json.loads(line)
        except ValueError:
            return
        kind = ev.get('event')
        if kind == 'wm_progress':
            total = ev.get('total') or 0
            emit(event='progress', index=index, line='wm', stage='inpainting', frame=ev['frame'], total=total,
                 fps=ev.get('fps'), progress=round(min(1.0, ev['frame'] / total), 4) if total else 0.0)
        elif kind == 'wm_resume':
            emit(event='progress', index=index, line='wm', stage='resuming', frame=ev['frames_done'])
        elif kind == 'wm_assemble':
            emit(event='progress', index=index, line='wm', stage='joining')
        elif kind == 'wm_error':
            state['result'] = ev
        elif kind == 'wm_done':
            state['result'] = ev
            if ev.get('residual'):   # the recheck still sees a watermark in the output: the window warns
                emit(event='wm_residual', index=index, layers=ev['residual'])
    def fatal(line):
        try:
            ev = json.loads(line)
        except ValueError:
            if 'CUDNN_STATUS_' in line or line.startswith('Traceback (most recent call last)'):
                return WmError('wm_failed', line)
            return None
        if ev.get('event') == 'wm_error':
            return WmError(ev.get('code', 'wm_failed'), ev.get('detail', line))
        return None
    try:
        supervision.run(cmd, on_line=receive, fatal=fatal,
                        progress=supervision.json_progress, gpu=True, cwd=paths.APP, env=env)
    except supervision.ChildError as e:
        raise WmError(e.code, str(e)) from e
    result = state['result']
    if not result or not os.path.isfile(out):
        raise WmError('wm_failed', 'Child exited without complete watermark result/output')
    log(f'watermark removed: {out}: {result.get("frames")} frames, {result.get("wall_s")} s'
        f' (resumed from frame {result.get("resumed_from")})')
    return result


def run_both(index, media, mask, out, quality, settings, progress, log, log_path):
    from . import wm_engine
    digest = wm_engine.mask_digest(wm_engine.read_mask(mask, *wm_size(mask)))
    stem = os.path.splitext(os.path.basename(media))[0]
    tag = __import__('hashlib').sha1(os.path.abspath(media).lower().encode('utf-8')).hexdigest()[:10]
    picture = os.path.join(paths.cache_dir(), 'wm', f'{stem[:60].rstrip(" .")}-{tag}-{digest}-{quality}.video.mp4')
    os.makedirs(os.path.dirname(picture), exist_ok=True)
    ready = os.path.isfile(picture) and os.path.isfile(picture + '.ok')
    if not ready and os.path.exists(picture):
        os.remove(picture)   # a join that did not finish; the segments themselves are kept and reused
    free = gpu_free_mib()
    if os.environ.get('TIRO_TEST_GPU_FREE_MIB'):   # test hook: pretend the GPU has this much free memory
        free = int(os.environ['TIRO_TEST_GPU_FREE_MIB'])
    parallel = False  # GPU model lifetimes cannot overlap
    state = {'error': None, 'fallback': False}
    emit(event='plan', index=index, parallel=parallel, free_mib=free, picture_ready=ready)
    log(f'both lines for {media}: ' + ('picture already inpainted' if ready else
        f'{"parallel" if parallel else "sequential (subtitles first)"}; free GPU memory {free} MiB'))

    def inpaint():
        try:
            run_wm(index, media, mask, picture, quality, log, video_only=True)
            open(picture + '.ok', 'w').close()
        except Exception as e:
            state['error'] = e

    worker = threading.Thread(target=inpaint, daemon=True) if parallel else None
    if worker:
        worker.start()

    def finish_picture():
        """Called by cli.process once the subtitles are ready: the picture must be ready too."""
        if ready:
            return picture
        if worker:
            emit(event='progress', index=index, line='mux', stage='waiting')
            worker.join()
            e = state['error']
            if isinstance(e, WmError) and e.code in ('out_of_memory', 'wm_failed') and not os.path.isfile(picture):
                # not enough GPU memory next to Whisper (or a GPU failure while sharing it): Whisper is done now,
                # so inpaint again at full speed; the run resumes from its checkpointed segments
                state['fallback'] = True
                log(f'inpainting failed while running next to subtitles ({e.code}: {e}); retrying alone')
                emit(event='plan', index=index, parallel=False, fallback=True)
                state['error'] = None
                inpaint()
                e = state['error']
            if e:
                raise e
        else:
            inpaint()
            if state['error']:
                raise state['error']
        emit(event='progress', index=index, line='mux', stage='muxing')
        return picture

    sys.stdout = progress
    try:
        cli.process(os.path.abspath(media), settings, log_path, output=out, video=finish_picture)
    finally:
        sys.stdout = OUT
    for p in (picture, picture + '.ok'):
        try:
            os.remove(p)
        except OSError:
            pass


def wm_size(mask_path):
    """Width and height of a PGM mask written by the window (P5 header)."""
    with open(mask_path, 'rb') as f:
        head = f.read(64)
    m = re.match(rb'P5\s+(\d+)\s+(\d+)', head)
    if not m:
        raise ValueError('mask must be a PGM file')
    return int(m[1]), int(m[2])


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        return 2
    command, rest = argv[0], argv[1:]
    if command == 'probe':
        return probe(rest)
    if command == 'gpu':
        return gpu()
    if command == 'run':
        return run(rest[0])
    return 2


if __name__ == '__main__':
    sys.exit(main())
