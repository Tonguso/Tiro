"""The Tiro window as an HTML page in pywebview (Edge WebView2). Started by Tiro.exe through app\\boot\\sitecustomize.py.

This module is the adapter between the page (app\\subs\\tiro_subs\\web) and the unchanged Tiro modules. It holds no
processing logic of its own: the batch logic of the Tk window (which videos a run takes, watermark boxes and masks,
the worker's event protocol, settings) is gui.App's own code, borrowed method by method onto WebApp below. Only the
methods that drew Tk widgets are replaced: here they mark the state as changed, and the page is sent a fresh
snapshot (WebApp.snapshot) to draw.

Threads. Every call that touches the batch state runs on one controller thread (WebApp.loop), as on the Tk window's
own thread before: the page's calls (Api) and the worker threads all queue their work with WebApp.call. Calls that
only wait for the network or a dialog (model list, key test, file dialogs) run on pywebview's call threads.

User files are where they always were: settings.json, provider.json, cache and log in paths.home().
"""
import base64
import ctypes
import datetime
import json
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
import webbrowser

from . import gui, paths, providers
from .gui import (CODES, NO_WINDOW, SIZE_CHOICES, VIDEO_EXT, FONT_FOR, JobObject, Strings, T, Video, append_log,
                  fmt_eta, fmt_time, load_settings, residual_times, save_settings)

WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'web')


class Var:
    """Stands in for a tk variable, so gui.App's methods read and set the same values as before."""

    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class SizeVar(Var):
    """A track's size as the old combobox showed it: the word for Auto in the current language, or the number."""

    def get(self):
        return T('subs.auto') if self.value == 'auto' else str(self.value)

    def focus_set(self):
        pass


class StartButton:
    """gui.App.start checks `self.start_btn['state']`; the answer is the same rule update_buttons used."""

    def __init__(self, app):
        self.app = app

    def __getitem__(self, key):
        return 'normal' if self.app.can_start() else 'disabled'


# gui.App methods used as they are: the batch, watermark and job logic. Each was read for Tk use; those it calls that
# drew widgets (refresh_list, refresh_wm, update_buttons, show_message, select, show_video, ...) are WebApp's own.
# Those WebApp extends (output_for, finish_job, ask_boxes) are its own methods calling gui.App's.
BORROWED = ['output_for', 'status_text', 'add_files', 'probe', 'probed', 'clear', 'forget_removed', 'queue_detection',
            'detect_progress', 'detected', 'redetect', 'batch_changed', 'base_video', 'refresh_box_status',
            'shown_boxes', 'own_boxes', 'boxes_edited', 'logo_changed', 'removed_boxes', 'plan_layers', 'mask_for',
            'visible_at', 'next_change', 'can_trial', 'trial', 'trial_progress', 'trial_done', 'wm_note',
            'check_gpu', 'gpu_checked', 'plan_boxes', 'ask_boxes', 'read_events', 'pause',
            'retry', 'start_retries', 'cancel', 'finish_job', 'summary', 'remove_partials', 'open_log', 'save', 'size_value']


class WebApp:
    def __init__(self, args, families):
        self.settings = load_settings()
        ui = self.settings.get('ui_language')
        if ui not in ('en', 'zh-Hans'):
            ui = 'en'
        Strings.load(ui)
        self.families = families
        self.q = queue.Queue()
        self.window = None
        self.page_ready = False
        self.dirty = True
        self.events = []               # one-off notices for the page: open the editor, a warning dialog
        self.videos, self.running = [], []
        self.retries = []
        self.worker = self.job = self.job_file = None
        self.cancelling = self.job_finished = self.paused = False
        self.current = -1
        self.last_output = None
        self.gpu_state, self.gpu_name = 'checking', ''
        self.worker_errors = []
        self.message_fn = None
        self.selected = -1
        self.job_started = 0.0
        self.job_tasks = (False, False)
        saved = self.settings.get('tasks') if isinstance(self.settings.get('tasks'), dict) else {}
        self.session_tasks = bool(args)
        self.do_subs = Var(True if args else bool(saved.get('subtitles', True)))
        self.do_wm = Var(False if args else bool(saved.get('watermark', False)))
        self.batch_mode = Var('each' if self.settings.get('wm_batch') == 'each' else 'reuse')
        self.out_mode = Var('folder' if self.settings.get('output_mode') == 'folder' else 'beside')
        self.folder_var = Var(self.settings.get('output_folder', ''))
        self.wm_quality = Var('size' if self.settings.get('wm_quality') == 'size' else 'lossless')
        self.wm_logo = Var(self.settings.get('wm_logo', True) is not False)
        self.subs_fresh = Var(False)
        self.start_btn = StartButton(self)
        # subtitle tracks, read the way build_subtitles read them
        tracks = self.settings.get('tracks') if isinstance(self.settings.get('tracks'), dict) else {}
        self.rows = []
        for code in CODES:
            s = tracks.get(code) if isinstance(tracks.get(code), dict) else None
            font = (s or {}).get('font') or FONT_FOR.get(code, 'Arial')
            if families and font not in families:
                font = FONT_FOR.get(code, 'Arial') if FONT_FOR.get(code, 'Arial') in families else families[0]
            size = str((s or {}).get('size', 'auto'))
            self.rows.append({'code': code, 'var': Var(bool(s.get('checked')) if s else code in ('original', 'en')),
                              'font': Var(font), 'size': SizeVar(size)})
        self.default_lang = None
        self.refresh_defaults(self.settings.get('default_language', 'en'))
        # watermark editor state, as in gui.App
        self.preview = None
        self.ref = None
        self.t = 0.0
        self.frame_req = 0
        self.sel_box = -1
        self.detect_busy = False
        self.pending_start = False
        self.stop_video = None
        self.trial_job = None
        self.trial_state = None
        self.compare = None
        self.wm_info_fn = None
        self.plan_note = None
        self.editor_open = False
        self.pass_no = {}              # video -> subtitle passes finished (one per target language)
        self.file_t0 = {}
        self.args = args
        self.style_frame = None        # (video, data URL) behind the subtitle preview

    # ---------------------------------------------------------------- the controller thread

    def call(self, fn):
        """Run fn on the controller thread (from any thread)."""
        self.q.put(fn)

    def invoke(self, fn, timeout=600):
        """Run fn on the controller thread and wait for its result (pywebview's call threads use this)."""
        box, done = {}, threading.Event()

        def run():
            try:
                box['value'] = fn()
            except Exception as e:
                append_log('window call failed:\n' + traceback.format_exc())
                box['error'] = repr(e)
            finally:
                done.set()
        self.q.put(run)
        done.wait(timeout)
        return box.get('value')

    def loop(self):
        last_push, last_tick = 0.0, 0.0
        while True:
            try:
                fn = self.q.get(timeout=0.1)
                try:
                    fn()
                except Exception:
                    append_log('window event failed:\n' + traceback.format_exc())
                continue_draining = True
                while continue_draining:
                    try:
                        fn = self.q.get_nowait()
                    except queue.Empty:
                        break
                    try:
                        fn()
                    except Exception:
                        append_log('window event failed:\n' + traceback.format_exc())
            except queue.Empty:
                pass
            now = time.monotonic()
            if self.worker is not None and now - last_tick > 1.0:   # elapsed time and estimates move every second
                self.dirty, last_tick = True, now
            if self.dirty and self.page_ready and now - last_push > 0.08:
                self.dirty, last_push = False, now
                self.push('render', self.snapshot())

    def push(self, kind, data):
        if self.window is None:
            return
        try:
            self.window.run_js(f'window.tiro && tiro.receive({json.dumps(kind)}, {json.dumps(data, ensure_ascii=False)})')
        except Exception as e:
            append_log(f'page update failed: {e!r}')

    def changed(self, *a, **k):
        self.dirty = True

    # the Tk drawing methods gui.App's logic calls: the page draws from the snapshot instead
    refresh_list = refresh_wm_widgets = update_buttons = update_wm_buttons = rows_enabled = changed
    refresh_lines = refresh_output_card = show_gpu = show_provider = draw_preview = draw_timeline = changed

    def refresh_wm(self, keep_note=False):
        if not keep_note:
            self.wm_info_fn = None
        self.dirty = True

    def show_message(self, make):
        self.message_fn = make
        self.dirty = True

    def select(self, v):
        if v in self.videos:
            self.selected = self.videos.index(v)
        self.dirty = True

    def selected_video(self):
        return self.videos[self.selected] if 0 <= self.selected < len(self.videos) else None

    def editable(self):
        return self.worker is None and self.trial_job is None and self.preview is not None and \
            self.preview.det_state != 'running' and not self.compare

    def can_start(self):
        return self.worker is None and (self.do_subs.get() or self.do_wm.get()) and bool(self.videos) and \
            os.path.isfile(paths.PYTHON) and self.gpu_state != 'none' and self.trial_job is None

    # ---------------------------------------------------------------- subtitle tracks

    def default_code(self):
        return self.default_lang

    def refresh_defaults(self, want):
        """The default track: the wanted one if ticked, else English, else the first ticked."""
        want = want or self.default_lang
        ticked = [r['code'] for r in self.rows if r['var'].get()]
        self.default_lang = want if want in ticked else ('en' if 'en' in ticked else
                                                         (ticked[0] if ticked else None))
        self.dirty = True

    def set_track(self, code, field, value):
        if self.worker:
            return
        row = next((r for r in self.rows if r['code'] == code), None)
        if row is None:
            return
        if field == 'checked':
            row['var'].set(bool(value))
        elif field == 'font' and value in self.families:
            row['font'].set(value)
        elif field == 'size':
            text = str(value).strip()
            row['size'].set('auto' if text in ('', 'auto', T('subs.auto')) else text)
        elif field == 'default':
            if not row['var'].get():
                row['var'].set(True)
            self.refresh_defaults(code)
        self.refresh_defaults(None)
        self.save()

    # ---------------------------------------------------------------- videos and the preview

    def remove(self, indices):
        if self.worker:
            return
        drop = {int(i) for i in indices}
        self.videos = [v for i, v in enumerate(self.videos) if i not in drop]
        self.selected = -1
        self.forget_removed()
        self.refresh_list()

    def show_video(self, v):
        self.stop_compare()
        self.preview = v
        self.sel_box = -1
        if v is not None and v.duration:
            self.t = min(self.t, max(0.0, v.duration - 0.1))
        else:
            self.t = 0.0
        self.refresh_wm()
        self.fetch_frame()

    def open_editor(self, index):
        if not (0 <= index < len(self.videos)):
            return
        v = self.videos[index]
        self.selected = index
        if v is not self.preview:
            self.show_video(v)
        if v.det_state is None:
            self.queue_detection()
        self.editor_open = True
        self.events.append({'open': 'wm'})
        self.dirty = True

    def frame_size(self, v):
        if v is None:
            return None
        if v.det:
            return v.det['size']
        return (v.width, v.height) if v.width else None

    def fetch_frame(self):
        """One frame of the preview video at self.t, as a JPEG for the page (fetch_frame drew a PPM on a canvas)."""
        v = self.preview
        if v is None or v.state == 'probing' or not self.frame_size(v):
            self.push('frame', {'req': 0, 'src': None})
            return
        self.frame_req += 1
        req, t = self.frame_req, self.t
        W, H = self.frame_size(v)
        w = min(1280, W) // 2 * 2
        h = max(2, int(H * w / W) // 2 * 2)

        def work():
            data = None
            try:
                data = subprocess.run([paths.FFMPEG, '-v', 'error', '-nostdin', '-ss', f'{t:.3f}', '-i', v.source,
                                       '-map', '0:v:0', '-frames:v', '1', '-vf', f'scale={w}:{h}', '-f', 'image2pipe',
                                       '-vcodec', 'mjpeg', '-q:v', '3', '-'], capture_output=True,
                                      creationflags=NO_WINDOW, timeout=60).stdout
            except Exception as e:
                append_log(f'preview frame failed: {e!r}')
            self.call(lambda: self.frame_ready(req, v, data))

        threading.Thread(target=work, daemon=True).start()

    def frame_ready(self, req, v, data):
        if req != self.frame_req or v is not self.preview:
            return
        src = 'data:image/jpeg;base64,' + base64.b64encode(data).decode('ascii') if data else None
        self.push('frame', {'req': req, 'src': src, 't': self.t})

    def seek(self, t):
        v = self.preview
        if v is None or not v.duration or self.compare:
            return
        self.t = min(max(0.0, float(t)), max(0.0, v.duration - 0.05))
        self.dirty = True
        self.fetch_frame()

    def style_preview(self):
        """A frame of the selected (or first) video for the big preview on the main screen."""
        v = self.selected_video() or next((x for x in self.videos if x.width), None)
        if v is None or not v.width or v.state == 'probing':
            return
        if self.style_frame and self.style_frame[0] is v:
            self.push('style_frame', {'src': self.style_frame[1]})
            return
        t = min(60.0, max(0.0, (v.duration or 0) * 0.3))

        def work():
            data = None
            try:
                data = subprocess.run([paths.FFMPEG, '-v', 'error', '-nostdin', '-ss', f'{t:.3f}', '-i', v.source,
                                       '-map', '0:v:0', '-frames:v', '1', '-vf', 'scale=1280:-2', '-f', 'image2pipe',
                                       '-vcodec', 'mjpeg', '-q:v', '4', '-'], capture_output=True,
                                      creationflags=NO_WINDOW, timeout=60).stdout
            except Exception as e:
                append_log(f'style preview frame failed: {e!r}')
            if data:
                src = 'data:image/jpeg;base64,' + base64.b64encode(data).decode('ascii')
                self.call(lambda: (setattr(self, 'style_frame', (v, src)), self.push('style_frame', {'src': src})))

        threading.Thread(target=work, daemon=True).start()

    # ---------------------------------------------------------------- watermark boxes from the page

    def box_set(self, i, x, y, w, h):
        """A box moved or resized on the page (motion + release of the Tk canvas, in one call)."""
        v = self.preview
        if not self.editable() or not (0 <= i < len(self.shown_boxes(v))):
            return
        W, H = self.frame_size(v)
        boxes = self.own_boxes(v)
        b = boxes[i]
        x, y = int(round(min(max(0, x), W - 8))), int(round(min(max(0, y), H - 8)))
        w, h = int(round(max(8, min(w, W - x)))), int(round(max(8, min(h, H - y))))
        if (b['x'], b['y'], b['w'], b['h']) == (x, y, w, h):
            return
        b.update(x=x, y=y, w=w, h=h, auto=False)
        self.sel_box = i
        self.boxes_edited(v)
        if v is self.base_video():
            self.refresh_box_status()
        self.refresh_wm()

    def box_add(self, x, y, w, h):
        v = self.preview
        if not self.editable() or w < 8 or h < 8:
            return
        boxes = self.own_boxes(v)
        boxes.append({'x': int(round(x)), 'y': int(round(y)), 'w': int(round(w)), 'h': int(round(h)), 'auto': False})
        self.sel_box = len(boxes) - 1
        self.boxes_edited(v)
        self.refresh_wm()

    def box_delete(self, i):
        v = self.preview
        if not self.editable() or not (0 <= i < len(self.shown_boxes(v))):
            return
        boxes = self.own_boxes(v)
        del boxes[i]
        self.sel_box = -1
        self.boxes_edited(v)
        self.refresh_wm()

    # ---------------------------------------------------------------- 5-second trial: the comparison

    def start_compare(self):
        v = self.preview
        if v is None or not v.trial or not os.path.isfile(v.trial[1]):
            return
        start, out = v.trial
        self.compare = {'loading': True, 'start': start}
        token = self.compare
        self.dirty = True

        def grab(path, seek):
            cmd = [paths.FFMPEG, '-v', 'error', '-nostdin'] + (['-ss', f'{seek:.3f}'] if seek is not None else []) + \
                  ['-i', path, '-map', '0:v:0', '-t', '5', '-vf', 'fps=8,scale=640:-2', '-f', 'image2pipe',
                   '-vcodec', 'mjpeg', '-q:v', '4', '-']
            raw = subprocess.run(cmd, capture_output=True, creationflags=NO_WINDOW, timeout=120).stdout
            return split_jpeg(raw)

        def work():
            try:
                before, after = grab(v.source, start), grab(out, None)
            except Exception as e:
                append_log(f'comparison frames failed: {e!r}')
                before, after = [], []
            self.call(lambda: self.compare_ready(token, before, after))

        threading.Thread(target=work, daemon=True).start()

    def compare_ready(self, token, before, after):
        if self.compare is not token:
            return
        n = min(len(before), len(after))
        enc = lambda d: 'data:image/jpeg;base64,' + base64.b64encode(d).decode('ascii')
        token['loading'] = False
        self.push('compare', {'start': token['start'], 'before': [enc(d) for d in before[:n]],
                              'after': [enc(d) for d in after[:n]]})
        self.dirty = True

    def stop_compare(self):
        was = self.compare is not None
        self.compare = None
        if was:
            self.push('compare', None)
            self.dirty = True

    def toggle_compare(self):
        if self.compare:
            self.stop_compare()
            self.fetch_frame()
        else:
            self.start_compare()

    # ---------------------------------------------------------------- the job

    def start_from(self, editor):
        """Start, from the main screen or from the watermark editor.

        A finished video confirmed in the editor is run again with its corrected boxes: the residual warning sends the
        user there to fix the boxes, so the editor's button redoes that video instead of finding nothing to do. A
        refusal is shown on the editor's info line, the screen the user is on."""
        self.start_editor = editor
        v = self.preview if editor and self.preview is not _NOBODY else None
        redo = v is not None and v.state == 'done'
        if redo and not self.do_wm.get():
            return self.wm_note(lambda: T('wm.redo_needs_wm'))
        if redo:
            residual, v.state, v.residual = getattr(v, 'residual', None), 'ready', None
        before = self.message_fn
        self.redo_video = v if redo else None
        try:
            self.start()
        finally:
            self.redo_video = None
        if self.worker is None:
            self.settle_redo()
        if redo and self.worker is None and not self.pending_start and v.state == 'ready' and not v.asked:
            v.state, v.residual = 'done', residual     # refused: the video stays as it was
        if editor and self.worker is None and self.editor_open and self.message_fn is not before \
                and self.message_fn is not None:
            self.wm_note(self.message_fn)

    def output_for(self, v):
        """gui.App.output_for. A redo replaces the video's earlier output, and the worker never overwrites a file, so
        that output is moved aside as the run is built (gui.App.start has passed its checks by then). settle_redo
        deletes it once the new output is written, or puts it back if the redo did not finish."""
        out = gui.App.output_for(self, v)
        if v is getattr(self, 'redo_video', None) and v.output and os.path.isfile(out) and \
                os.path.normcase(os.path.abspath(out)) == os.path.normcase(os.path.abspath(v.output)):
            keep = out + '.before-redo'
            try:
                if os.path.lexists(keep):
                    os.remove(keep)
                os.replace(out, keep)
                v.before_redo = (out, keep)
                append_log(f'redo: earlier output moved aside to {keep}')
            except OSError as e:
                append_log(f'redo: could not move the earlier output {out}: {e!r}')
        return out

    def settle_redo(self):
        for v in self.videos:
            pair = getattr(v, 'before_redo', None)
            if not pair:
                continue
            out, keep = pair
            v.before_redo = None
            try:
                if v.state == 'done' and v.output and os.path.isfile(v.output):
                    os.remove(keep)
                    append_log(f'redo: replaced {out}')
                elif not os.path.lexists(out):
                    os.replace(keep, out)
                    append_log(f'redo did not finish: earlier output put back at {out}')
            except OSError as e:
                append_log(f'redo: could not settle {keep}: {e!r}')

    def finish_job(self, proc, supervision_error=None):
        mine = self.worker is proc
        gui.App.finish_job(self, proc, supervision_error)
        if mine:
            self.settle_redo()

    def box_key(self, v):
        """The boxes a video's watermark removal used, comparable with the boxes it shows now."""
        return [(b['x'], b['y'], b['w'], b['h'], bool(b.get('logo'))) for b in self.shown_boxes(v)]

    def start(self, queued=None):
        """gui.App.start, as the Start button ran it. A video's watermark boxes count as seen only in the editor: from
        the main screen, a video that needs confirming opens the editor (gui.App.plan_boxes' "on screen" rule). The
        automatic start after detection (gui.App.detected) keeps the screen the user pressed Start on."""
        if not getattr(self, 'start_editor', False):
            keep, self.preview = self.preview, _NOBODY
            try:
                gui.App.start(self, queued)
            finally:
                if self.preview is _NOBODY:
                    self.preview = keep
        else:
            gui.App.start(self, queued)
        if self.worker is not None:
            self.editor_open = False
            self.events.append({'open': 'main'})
            self.pass_no, self.file_t0 = {}, {}
            if self.job_tasks[1]:
                for r in self.running:
                    r.run_boxes = self.box_key(r)
        self.dirty = True

    def open_dialog(self, first):
        """gui.App.start asks for a provider when a translation is ticked and none is saved: Settings > Translation."""
        if self.worker:
            return
        self.events.append({'open': 'settings', 'page': 'translation', 'first': bool(first)})
        self.dirty = True

    def ask_boxes(self, v):
        gui.App.ask_boxes(self, v)
        self.editor_open = True
        self.events.append({'open': 'wm'})

    def on_event(self, line):
        try:
            ev = json.loads(line)
        except ValueError:
            return
        kind, i = ev.get('event'), ev.get('index', -1)
        v = self.running[i] if isinstance(i, int) and 0 <= i < len(self.running) else None
        if kind == 'file_start' and v:
            self.pass_no[v] = 0
            self.file_t0[v] = time.time()
        elif kind == 'progress' and v and ev.get('line', 'subs') == 'subs' and ev.get('stage') == 'ready':
            self.pass_no[v] = self.pass_no.get(v, 0) + 1
        if kind == 'job_done':
            # gui.App.on_event shows the residual warning with a Tk message box; here the page shows it
            self.job_finished = True
            left = [r for r in self.running if getattr(r, 'residual', None)]
            if left:
                text = '\n'.join(T('wm.residual_file', os.path.basename(r.source), residual_times(r.residual))
                                  for r in left)
                # the warning offers the fix: open the editor on the first such video at its first leftover second,
                # where the editor's button redoes that video with the corrected boxes (start_from)
                first = left[0]
                runs = sorted(r for L in first.residual for r in (L.get('inside') or []) + (L.get('outside') or []))
                ev = {'alert': T('wm.residual', text)}
                if first in self.videos:
                    ev['fix'] = self.videos.index(first)
                    ev['t'] = float(runs[0][0]) if runs else 0.0
                self.events.append(ev)
            self.dirty = True
            return
        gui.App.on_event(self, line)

    def open_output(self, index=-1):
        v = self.videos[index] if 0 <= index < len(self.videos) else None
        target = v.output if v and v.state == 'done' and v.output and os.path.isfile(v.output) else None
        if target is None and self.last_output and os.path.isfile(self.last_output):
            target = self.last_output
        if target:
            subprocess.Popen(['explorer.exe', '/select,', target])
        elif self.out_mode.get() == 'folder' and os.path.isdir(self.folder_var.get().strip()):
            os.startfile(self.folder_var.get().strip())
        elif v is not None:
            os.startfile(os.path.dirname(v.source))

    def output_target(self):
        if self.last_output and os.path.isfile(self.last_output):
            return self.last_output
        return None

    def set_ui_language(self, code):
        if code not in ('en', 'zh-Hans') or code == Strings.code:
            return
        Strings.load(code)
        self.save()
        self.push('strings', {'code': Strings.code, 'table': Strings.table})
        self.dirty = True

    def set_tasks(self, subs, wm):
        if self.worker:
            return
        self.do_subs.set(bool(subs))
        self.do_wm.set(bool(wm))
        # gui.App.tasks_changed
        self.session_tasks = False
        self.save()
        if self.do_wm.get():
            self.queue_detection()
            if self.preview is None and self.videos:
                self.show_video(self.selected_video() or self.videos[0])
        self.refresh_list()

    def set_output(self, mode, folder):
        if self.worker:
            return
        if folder is not None:
            self.folder_var.set(os.path.normpath(folder) if folder.strip() else '')
        if mode in ('beside', 'folder'):
            self.out_mode.set(mode)
        self.save()
        self.refresh_list()

    def set_wm_option(self, name, value):
        if self.worker and name != 'logo':
            return
        if name == 'batch' and value in ('reuse', 'each'):
            self.batch_mode.set(value)
            self.batch_changed()
        elif name == 'quality' and value in ('lossless', 'size'):
            self.wm_quality.set(value)
            self.save()
        elif name == 'logo':
            self.wm_logo.set(bool(value))
            self.logo_changed()
        self.dirty = True

    def on_close(self):
        """True to let the window close. Mid-run: the same question as before, as a system dialog."""
        if self.worker:
            hwnd = self.hwnd()
            if ctypes.windll.user32.MessageBoxW(hwnd, T('msg.close_running'), T('app.title'), 0x4 | 0x20 | 0x40000) != 6:
                return False
            self.cancelling = True
            try:
                if self.paused:
                    self.job.suspend(False)
                self.job.terminate()
                self.worker.wait(5)
            except Exception:
                pass
            self.remove_partials()
        if self.trial_job:
            self.trial_job.terminate()
        self.save()
        return True

    def hwnd(self):
        try:
            return int(self.window.native.Handle.ToInt64())
        except Exception:
            return 0

    # ---------------------------------------------------------------- what the page draws

    def track_state(self, v, lines):
        """Per-language status of the current file: the original once recognised, each translation in turn."""
        subs = lines.get('subs') or {}
        stage = subs.get('stage')
        done_all = stage in ('done', 'subs_ready')
        passes = self.pass_no.get(v, 0)
        targets = [r['code'] for r in self.rows if r['var'].get() and r['code'] != 'original']
        out = []
        recognised = done_all or passes > 0 or stage in ('speakers', 'context', 'translating', 'muxing')
        for r in self.rows:
            if not r['var'].get():
                continue
            code = r['code']
            if code == 'original':
                if recognised:
                    st, pct = 'done', None
                elif stage in ('loading', 'transcribing'):
                    st, pct = 'transcribing', subs.get('pct') if stage == 'transcribing' else 0
                else:
                    st, pct = 'queued', None
            else:
                k = targets.index(code)
                if done_all or k < passes:
                    st, pct = 'done', None
                elif k == passes and stage == 'translating':
                    st, pct = 'translating', subs.get('pct', 0)
                elif k == passes and stage in ('loading', 'transcribing', 'speakers', 'context'):
                    st, pct = ('recognising' if not recognised else 'preparing'), None
                else:
                    st, pct = 'queued', None
            out.append({'code': code, 'state': st, 'pct': pct})
        return out

    def run_state(self):
        if not self.running:
            return None
        cur = self.running[self.current] if 0 <= self.current < len(self.running) else None
        now = time.time()
        elapsed = now - self.job_started if self.job_started else 0
        info = {'count': len(self.running), 'index': (self.running.index(cur) + 1) if cur else 0,
                'elapsed': fmt_time(elapsed) if self.worker else '', 'active': self.worker is not None}
        if cur is None:
            return info
        lines = cur.lines or {}
        info.update(name=os.path.basename(cur.source), progress=round(cur.progress, 3),
                    tracks=self.track_state(cur, lines) if 'subs' in lines else [])
        # the pipeline chips: recognise, translate, watermark, mux
        subs, wm, mux = lines.get('subs'), lines.get('wm'), lines.get('mux')
        steps = []
        if subs is not None:
            st = subs.get('stage')
            rec_done = st in ('speakers', 'context', 'translating', 'subs_ready', 'done', 'muxing') or \
                self.pass_no.get(cur, 0) > 0
            if st in ('loading', 'transcribing'):
                steps.append({'key': 'recognise', 'state': 'now', 'pct': subs.get('pct') if st == 'transcribing' else 0})
            else:
                steps.append({'key': 'recognise', 'state': 'done' if rec_done else 'wait'})
            has_targets = any(r['var'].get() and r['code'] != 'original' for r in self.rows)
            if has_targets:
                tr_done = st in ('subs_ready', 'done', 'muxing')
                steps.append({'key': 'translate', 'state': 'now' if st in ('translating', 'speakers', 'context') else
                              ('done' if tr_done else 'wait'), 'pct': subs.get('pct') if st == 'translating' else None})
        if wm is not None:
            st = wm.get('stage')
            steps.append({'key': 'wm', 'state': 'done' if st == 'done' else ('now' if st in ('inpainting', 'resuming',
                          'joining') else 'wait'), 'pct': int(round(100 * wm.get('progress', 0)))})
        mux_now = (mux or {}).get('stage') == 'muxing' or (subs or {}).get('stage') == 'muxing'
        mux_done = cur.state == 'done'
        steps.append({'key': 'mux', 'state': 'done' if mux_done else ('now' if mux_now else 'wait')})
        info['steps'] = steps
        if wm is not None:
            info['wm'] = {'pct': int(round(100 * wm.get('progress', 0))), 'boxes': len(self.removed_boxes(cur)),
                          'stage': wm.get('stage'), 'frame': wm.get('frame', 0), 'total': wm.get('total', 0),
                          'fps': round(wm.get('fps') or 0, 1)}
        # estimates: this file from its own pace, the rest from this pace per second of video
        t0 = self.file_t0.get(cur)
        p = cur.progress
        file_eta = None
        if t0 and 0.03 < p < 1.0 and now - t0 > 5:
            file_eta = (now - t0) * (1 - p) / p
            if wm and wm.get('fps') and wm.get('total'):
                file_eta = max(file_eta, (wm['total'] - wm.get('frame', 0)) / wm['fps'])
        info['file_eta'] = fmt_eta(file_eta) if file_eta is not None else ''
        if file_eta is not None and cur.duration:
            pace = (now - t0) / max(0.001, p * cur.duration)
            later = sum(v.duration for v in self.running if v.state == 'waiting')
            info['all_eta'] = fmt_eta(file_eta + pace * later)
        else:
            info['all_eta'] = ''
        info['activity'] = self.status_text(cur)
        info['plan_note'] = T('line.' + self.plan_note) if self.plan_note and wm is not None and \
            wm.get('stage') in ('waiting', None) else ''
        return info

    def video_row(self, i, v):
        error = T('err.' + (v.error or 'unexpected')) if v.state == 'failed' else ''
        wm_on = self.do_wm.get()
        return {'i': i, 'name': os.path.basename(v.source), 'source': v.source, 'w': v.width, 'h': v.height,
                'auto_px': v.auto_px, 'duration': fmt_time(v.duration) if v.duration else '',
                'seconds': v.duration, 'state': v.state, 'status': self.status_text(v),
                'output': os.path.basename(v.output) if v.output else '', 'output_full': v.output or '',
                'error': error, 'detail': v.detail or '', 'box_status': v.box_status if wm_on else None,
                'det_pct': v.det_pct,
                'held': v is self.stop_video or (v.asked and self.worker is None and v.state != 'done'),
                'boxes': len(self.removed_boxes(v)) if wm_on and v.det_state == 'done' else None,
                'progress': round(v.progress, 3), 'can_open': v.state == 'done' and bool(v.output) and
                os.path.isfile(v.output or '')}

    def wm_state(self):
        v = self.preview
        error = False
        if self.wm_info_fn:
            text = self.wm_info_fn()
        elif self.trial_state and self.trial_state[0] == 'running':
            s = self.trial_state[2]
            text = T('wm.trial_running', fmt_time(s), fmt_time(s + 5), self.trial_state[1])
        elif self.trial_state and self.trial_state[0] == 'failed':
            text, error = T('wm.trial_failed', self.trial_state[1]), True
        elif self.compare:
            text = T('wm.trial_done')
        elif v is None:
            text = T('wm.pick')
        elif v.det_state in (None, 'running'):
            text = T('wm.detecting', v.det_pct) if v.det_state == 'running' else T('wm.waiting_detect')
        elif v.det_state == 'failed':
            text, error = T('wm.detect_failed'), True
        else:
            n = len(self.shown_boxes(v))
            if v.box_status == 'match' and not v.edited:
                text = T('wm.reused', n)
            elif v.box_status == 'mismatch':
                text, error = T('wm.mismatch', n), True
            elif n:
                text = T('wm.found', n)
            else:
                text = T('wm.found_none')
        size = self.frame_size(v)
        boxes = self.shown_boxes(v) if v is not None else []
        visible = self.visible_at(v, self.t) if v is not None else None
        keep_logo = not self.wm_logo.get()
        out = []
        for i, b in enumerate(boxes):
            kept = bool(b.get('logo')) and keep_logo
            dim = kept or (visible is not None and i < len(visible) and not visible[i] and b.get('auto'))
            out.append({'x': b['x'], 'y': b['y'], 'w': b['w'], 'h': b['h'], 'logo': bool(b.get('logo')),
                        'kept': kept, 'dim': bool(dim)})
        idx = self.videos.index(v) if v in self.videos else -1
        redo = v is not None and v.state == 'done'
        return {'index': idx, 'name': os.path.basename(v.source) if v else '', 'size': list(size) if size else None,
                'duration': v.duration if v else 0, 't': self.t, 'info': text, 'error': error, 'boxes': out,
                'changes': (v.det or {}).get('changes', []) if v else [], 'editable': self.editable(),
                'can_redetect': self.worker is None and v is not None and v.det_state not in (None, 'running'),
                'can_next': v is not None and bool(v.det) and not self.compare, 'can_trial': self.can_trial(),
                'has_trial': v is not None and bool(v.trial) and self.trial_job is None,
                'comparing': bool(self.compare), 'trial_running': bool(self.trial_state and
                                                                        self.trial_state[0] == 'running'),
                'box_status': v.box_status if v else None, 'det_state': v.det_state if v else None,
                'note': bool(self.wm_info_fn), 'redo': redo,
                'redo_changed': redo and self.box_key(v) != getattr(v, 'run_boxes', None)}

    def snapshot(self):
        idle = self.worker is None
        tracks = [{'code': r['code'], 'checked': bool(r['var'].get()), 'font': r['font'].get(), 'size': r['size'].value}
                  for r in self.rows]
        s = providers.summary()
        prov = {'provider': s['provider'], 'name': T('provider.' + s['provider']), 'model': s['model'],
                'mask': providers.mask(s['key_last4'])} if s else None
        sample = self.selected_video() or next((v for v in self.videos if v.width), None)
        todo = [v for v in self.videos if v.state != 'done']
        n_tracks = len([r for r in self.rows if r['var'].get()])
        subs, wm = self.do_subs.get(), self.do_wm.get()
        key = 'output.contents_both' if subs and wm else ('output.contents_wm' if wm else 'output.contents_subs')
        name = os.path.basename(self.output_for(sample or Video('<' + T('output.video_name') + '>.mp4')))
        return {
            'lang': Strings.code, 'idle': idle, 'paused': self.paused, 'cancelling': self.cancelling,
            'tasks': {'subs': subs, 'wm': wm}, 'gpu': self.gpu_state, 'gpu_name': self.gpu_name,
            'python_ok': os.path.isfile(paths.PYTHON),
            'videos': [self.video_row(i, v) for i, v in enumerate(self.videos)], 'selected': self.selected,
            'todo': {'count': len(todo), 'seconds': sum(v.duration for v in todo)},
            'tracks': tracks, 'default': self.default_lang, 'fresh': bool(self.subs_fresh.get()),
            'sample': {'w': sample.width, 'h': sample.height, 'auto_px': sample.auto_px} if sample else None,
            'output': {'mode': self.out_mode.get(), 'folder': self.folder_var.get(), 'this': T('output.this', name),
                       'contents': T(key, n_tracks)},
            'wm_opts': {'batch': self.batch_mode.get(), 'quality': self.wm_quality.get(), 'logo': bool(self.wm_logo.get())},
            'provider': prov, 'message': T('msg.idle') if self.message_fn is None else self.message_fn(),
            'message_is_idle': self.message_fn is None,
            'can': {'start': self.can_start(), 'pause': not idle and not self.cancelling,
                    'cancel': not idle and not self.cancelling, 'log': os.path.isfile(paths.log_file()),
                    'open_output': self.output_target() is not None or bool(self.videos)},
            'run': self.run_state(), 'wm': self.wm_state(), 'editor_open': self.editor_open,
            'pv': self.pv_state(sample), 'events': self.take_events(),
        }

    def pv_state(self, v):
        """The big preview on the main screen: the video it shows and, with 去水印 on, the boxes the run will use."""
        if v is None or not v.width:
            return None
        wm_on = self.do_wm.get()
        size = self.frame_size(v) or (v.width, v.height)
        boxes = []
        if wm_on and v.det_state == 'done':
            keep_logo = not self.wm_logo.get()
            boxes = [{'x': b['x'], 'y': b['y'], 'w': b['w'], 'h': b['h'], 'kept': bool(b.get('logo')) and keep_logo}
                     for b in self.shown_boxes(v)]
        return {'index': self.videos.index(v) if v in self.videos else -1, 'name': os.path.basename(v.source),
                'source': v.source, 'w': v.width, 'h': v.height, 'auto_px': v.auto_px, 'fw': size[0], 'fh': size[1],
                'boxes': boxes, 'box_status': v.box_status if wm_on else None, 'det_pct': v.det_pct}

    def take_events(self):
        ev, self.events = self.events, []
        return ev


_NOBODY = object()   # no video counts as "on screen" (the editor is closed)

for _name in BORROWED:
    # a method WebApp defines itself extends gui.App's (and calls it); borrowing must never replace it
    if _name not in WebApp.__dict__:
        setattr(WebApp, _name, getattr(gui.App, _name))


def split_jpeg(raw):
    """Frames of an ffmpeg image2pipe MJPEG stream: each from its start marker FFD8 to its end marker FFD9."""
    frames, i = [], 0
    while True:
        a = raw.find(b'\xff\xd8', i)
        if a < 0:
            break
        b = raw.find(b'\xff\xd9', a + 2)
        if b < 0:
            break
        frames.append(raw[a:b + 2])
        i = b + 2
    return frames


# ------------------------------------------------------------------ the page's calls

class Api:
    """Everything the page can ask for. Names are the page's; each forwards to WebApp on its controller thread."""

    def __init__(self, app):
        self._app = app

    # start-up
    def ready(self):
        a = self._app

        def first():
            a.page_ready = True
            a.dirty = True
            return {'strings': {'code': Strings.code, 'table': Strings.table}, 'fonts': a.families,
                    'sizes': SIZE_CHOICES, 'codes': CODES, 'providers': provider_info(),
                    'first_run': not providers.summary() and a.do_subs.get(), 'home': paths.home(),
                    'state': a.snapshot()}
        return self._app.invoke(first)

    def _do(self, fn):
        return self._app.invoke(fn)

    # main screen
    def set_tasks(self, subs, wm):
        return self._do(lambda: self._app.set_tasks(subs, wm))

    def add_paths(self, items):
        return self._do(lambda: self._app.add_files(list(items)))

    def browse(self):
        a = self._app
        if a.worker:
            return
        import webview
        exts = ';'.join('*' + x for x in VIDEO_EXT)
        files = a.window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True, file_types=(
            f'{T("videos.filter_video")} ({exts})', f'{T("videos.filter_all")} (*.*)'))
        if files:
            self._do(lambda: a.add_files(list(files)))

    def remove(self, indices):
        return self._do(lambda: self._app.remove(indices))

    def clear(self):
        return self._do(lambda: self._app.clear())

    def select(self, index):
        def go():
            a = self._app
            a.selected = index if 0 <= index < len(a.videos) else -1
            a.dirty = True
            a.style_preview()
        return self._do(go)

    def set_track(self, code, field, value):
        return self._do(lambda: self._app.set_track(code, field, value))

    def set_fresh(self, on):
        return self._do(lambda: (self._app.subs_fresh.set(bool(on)), self._app.changed()))

    def retry(self, index):
        return self._do(lambda: self._app.retry(int(index)))

    def start(self, from_editor=False):
        return self._do(lambda: self._app.start_from(bool(from_editor)))

    def pause(self):
        return self._do(lambda: self._app.pause())

    def cancel(self):
        return self._do(lambda: self._app.cancel())

    def open_output(self, index=-1):
        return self._do(lambda: self._app.open_output(int(index)))

    def open_log(self):
        return self._do(lambda: self._app.open_log())

    def style_frame(self):
        return self._do(lambda: self._app.style_preview())

    # settings
    def set_ui_language(self, code):
        return self._do(lambda: self._app.set_ui_language(code))

    def set_output(self, mode, folder=None):
        return self._do(lambda: self._app.set_output(mode, folder))

    def pick_folder(self):
        a = self._app
        if a.worker:
            return
        import webview
        got = a.window.create_file_dialog(webview.FileDialog.FOLDER, directory=a.folder_var.get() or '')
        if got:
            folder = got[0] if isinstance(got, (list, tuple)) else got
            self._do(lambda: a.set_output('folder', folder))

    def set_wm_option(self, name, value):
        return self._do(lambda: self._app.set_wm_option(name, value))

    def list_models(self, provider, base_url, key):
        return list_models(provider, base_url, key)

    def test_save(self, provider, model, base_url, key):
        result = test_and_save(provider, model, base_url, key)
        if result.get('ok'):
            self._do(lambda: (self._app.show_message(lambda: T('msg.provider_saved')), self._app.changed()))
        return result

    def open_url(self, url):
        if isinstance(url, str) and url.startswith('https://'):
            webbrowser.open(url)

    # watermark editor
    def open_editor(self, index):
        return self._do(lambda: self._app.open_editor(int(index)))

    def close_editor(self):
        def go():
            a = self._app
            a.editor_open = False
            a.stop_compare()
            a.dirty = True
        return self._do(go)

    def seek(self, t):
        return self._do(lambda: self._app.seek(t))

    def refetch(self):
        return self._do(lambda: self._app.fetch_frame())

    def box_set(self, i, x, y, w, h):
        return self._do(lambda: self._app.box_set(int(i), x, y, w, h))

    def box_add(self, x, y, w, h):
        return self._do(lambda: self._app.box_add(x, y, w, h))

    def box_delete(self, i):
        return self._do(lambda: self._app.box_delete(int(i)))

    def redetect(self):
        return self._do(lambda: self._app.redetect())

    def next_change(self):
        return self._do(lambda: self._app.next_change())

    def trial(self):
        return self._do(lambda: self._app.trial())

    def toggle_compare(self):
        return self._do(lambda: self._app.toggle_compare())


def provider_info():
    saved = providers.summary()
    out = {'order': providers.ORDER, 'saved': None, 'list': {}}
    if saved:
        out['saved'] = {'provider': saved['provider'], 'model': saved['model'], 'mask': providers.mask(saved['key_last4']),
                        'base_url': saved.get('base_url', '')}
    for p in providers.ORDER:
        info = providers.PROVIDERS[p]
        out['list'][p] = {'name': T('provider.' + p), 'model': info['model'], 'keys_page': info['keys_page']}
    return out


def _key_for(p, key):
    """The typed key, or the saved one when the box is empty and the provider is the saved one (ProviderDialog)."""
    key = (key or '').strip()
    saved = providers.summary()
    if not key and saved and saved['provider'] == p:
        loaded = providers.load()
        key = loaded['key'] if loaded and loaded['provider'] == p else ''
    return key


def list_models(provider, base_url, key):
    if provider not in providers.PROVIDERS:
        return None
    base_url = (base_url or '').strip().rstrip('/') if provider == 'compatible' else ''
    key = _key_for(provider, key)
    if not key or (provider == 'compatible' and not base_url):
        return None
    try:
        return providers.list_models({'provider': provider, 'base_url': base_url, 'key': key})
    except Exception:   # any failure only means "type the name": the test call has the last word
        return None


def test_and_save(provider, model, base_url, key):
    """ProviderDialog.gather + test + tested: the same checks, the same tiny call, the same save."""
    if provider not in providers.PROVIDERS:
        return {'ok': False, 'message': T('setup.err_config', provider)}
    key = _key_for(provider, key)
    cfg = {'provider': provider, 'model': (model or '').strip(), 'base_url': (base_url or '').strip(), 'key': key}
    if not key:
        return {'ok': False, 'message': T('setup.err_no_key')}
    if provider == 'compatible' and not cfg['base_url']:
        return {'ok': False, 'message': T('setup.err_no_url')}
    if not cfg['model'] and not providers.PROVIDERS[provider]['model']:
        return {'ok': False, 'message': T('setup.err_no_model')}
    started = time.perf_counter()
    try:
        providers.test_call(cfg)
        error = None
    except providers.ApiError as e:
        error = e
    except Exception as e:
        error = providers.ApiError('server', providers.redact(str(e), cfg['key']))
    if error is None:
        try:
            providers.save(cfg)
        except OSError as e:
            return {'ok': False, 'message': T('setup.err_save', e)}
        append_log(f'translation provider saved: {cfg["provider"]} {cfg["model"] or "(default model)"}')
        return {'ok': True, 'seconds': round(time.perf_counter() - started, 1), 'providers': provider_info()}
    name = T('provider.' + provider)
    text = {'auth': T('setup.err_auth', name, error.status or 401),
            'not_found': T('setup.err_not_found', error.status or 404),
            'rate': T('setup.err_rate', error.status or 429),
            'network': T('setup.err_network'),
            'config': T('setup.err_config', error)}.get(error.kind) or T('setup.err_other', error)
    return {'ok': False, 'message': text}


# ------------------------------------------------------------------ start-up

def font_families():
    """The installed font families, as the Tk window listed them (a hidden Tk root, asked once, then closed)."""
    try:
        import tkinter as tk
        import tkinter.font as tkfont
        root = tk.Tk()
        root.withdraw()
        names = sorted({n for n in tkfont.families(root) if not n.startswith('@')}, key=str.casefold)
        root.destroy()
        return names
    except Exception as e:
        append_log(f'font list unavailable: {e!r}')
        return sorted(set(FONT_FOR.values()) | {'Arial'})


def gpu_name():
    try:
        p = subprocess.run(['nvidia-smi', '--query-gpu=name', '--format=csv,noheader'], capture_output=True,
                           creationflags=NO_WINDOW, timeout=20)
        names = [x.strip() for x in p.stdout.decode('utf-8', 'replace').splitlines() if x.strip()]
        return names[0] if names else ''
    except Exception:
        return ''


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    gui.enable_crash_log()
    gui._dpi_aware()
    import webview
    from webview.dom import DOMEventHandler

    app = WebApp([a for a in argv if not a.startswith('--')], font_families())
    api = Api(app)
    threading.Thread(target=app.loop, daemon=True, name='tiro-controller').start()
    if not os.path.isfile(paths.PYTHON):
        app.call(lambda: app.show_message(lambda: T('msg.incomplete', 'app\\python\\python.exe')))
    else:
        app.call(app.check_gpu)
        threading.Thread(target=lambda: setattr(app, 'gpu_name', gpu_name()) or app.changed(), daemon=True).start()
    if app.args:
        app.call(lambda: app.add_files(app.args))

    w = min(1360, 1600)
    window = webview.create_window(T('app.title'), url=os.path.join(WEB, 'index.html'), js_api=api, width=w,
                                   height=860, min_size=(1100, 700), background_color='#000000', text_select=False)
    app.window = window

    def closing():
        return app.invoke(app.on_close, timeout=30) is not False

    window.events.closing += closing
    window.events.shown += lambda: (dark_caption(app.hwnd()), pin_identity(app.hwnd()))

    def on_drop(e):
        files = [f.get('pywebviewFullPath') for f in (e.get('dataTransfer') or {}).get('files', [])]
        files = [f for f in files if f]
        if files:
            app.call(lambda: app.add_files(files))

    def bound(win):
        def noop(e):  # dragenter/dragover must cancel the default so WebView2 delivers the drop
            pass
        win.dom.document.events.dragenter += DOMEventHandler(noop, True, True)
        win.dom.document.events.dragover += DOMEventHandler(noop, True, True, debounce=500)
        win.dom.document.events.drop += DOMEventHandler(on_drop, True, True)
        dark_caption(app.hwnd())
        pin_identity(app.hwnd())

    storage = os.path.join(paths.home(), 'webview')
    webview.start(bound, window, gui='edgechromium', private_mode=True, storage_path=storage,
                  debug=bool(os.environ.get('TIRO_WEB_DEBUG')), icon=os.path.join(paths.APP, 'tiro.ico'))
    return 0


class _GUID(ctypes.Structure):
    _fields_ = [
        ('Data1', ctypes.c_uint32),
        ('Data2', ctypes.c_uint16),
        ('Data3', ctypes.c_uint16),
        ('Data4', ctypes.c_ubyte * 8),
    ]


class _PROPERTYKEY(ctypes.Structure):
    _pack_ = 4
    _fields_ = [('fmtid', _GUID), ('pid', ctypes.c_uint32)]


class _PROPVARIANT(ctypes.Structure):
    _fields_ = [
        ('vt', ctypes.c_ushort),
        ('r1', ctypes.c_ushort),
        ('r2', ctypes.c_ushort),
        ('r3', ctypes.c_ushort),
        ('val', ctypes.c_void_p),
        ('pad', ctypes.c_void_p),
    ]


_PKEY_APPUSERMODEL = _GUID(0x9F4C2855, 0x9F79, 0x4B39, (ctypes.c_ubyte * 8)(0xA8, 0xD0, 0xE1, 0xD4, 0x2D, 0xE1, 0xD5, 0xF3))
_IID_PROPERTYSTORE = _GUID(0x886D8EEB, 0x8CF2, 0x4446, (ctypes.c_ubyte * 8)(0x8D, 0x02, 0xCD, 0xBA, 0x1D, 0xBD, 0xCF, 0x99))


def pin_identity(hwnd):
    """Stamp AppUserModel relaunch icon, title and command on hwnd so pinning Tiro.exe (signed pythonw.exe) keeps Tiro's icon."""
    if not hwnd or os.name != 'nt':
        return
    try:
        from ctypes import wintypes
        ole32 = ctypes.windll.ole32
        shell32 = ctypes.windll.shell32
        uninit = ole32.CoInitializeEx(None, 2) in (0, 1)
        store = ctypes.c_void_p()
        try:
            if shell32.SHGetPropertyStoreForWindow(wintypes.HWND(hwnd), ctypes.byref(_IID_PROPERTYSTORE), ctypes.byref(store)) != 0 or not store.value:
                return
            vtbl = ctypes.cast(ctypes.cast(store, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
            set_val = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_PROPERTYKEY), ctypes.POINTER(_PROPVARIANT))(vtbl[6])
            commit = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtbl[7])
            release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])
            exe = os.path.abspath(sys.executable)
            cmd = f'"{exe}"' if os.path.basename(exe).lower() == 'tiro.exe' else f'"{exe}" -m tiro_subs'
            ico = os.path.abspath(os.path.join(paths.APP, 'tiro.ico'))
            props = [(5, 'Tiro.Subtitles'), (2, cmd), (4, 'Tiro')]
            if os.path.isfile(ico):
                props.append((3, f'{ico},0'))
            ole32.CoTaskMemAlloc.restype = ctypes.c_void_p
            try:
                for pid, text in props:
                    buf = (text + '\0').encode('utf-16-le')
                    ptr = ole32.CoTaskMemAlloc(len(buf))
                    if not ptr:
                        continue
                    ctypes.memmove(ptr, buf, len(buf))
                    pv = _PROPVARIANT(vt=31, val=ptr)
                    key = _PROPERTYKEY(_PKEY_APPUSERMODEL, pid)
                    try:
                        set_val(store, ctypes.byref(key), ctypes.byref(pv))
                    finally:
                        ole32.PropVariantClear(ctypes.byref(pv))
                commit(store)
            finally:
                release(store)
        finally:
            if uninit:
                ole32.CoUninitialize()
    except Exception:
        pass


def dark_caption(hwnd):
    """Black caption and white title text (Windows 11), so the frame matches the page. Cosmetic only."""
    if not hwnd:
        return
    try:
        dwm = ctypes.windll.dwmapi
        for attr, value in ((20, 1), (35, 0x000000), (36, 0xFFFFFF)):
            v = ctypes.c_int(value)
            dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), attr, ctypes.byref(v), ctypes.sizeof(v))
    except Exception:
        pass


if __name__ == '__main__':
    sys.exit(main())
