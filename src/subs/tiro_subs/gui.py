"""The Tiro window (tkinter). Started by Tiro.exe, which is Python's own signed pythonw.exe under another name.

Windows Smart App Control blocks unsigned programs and scripts from a downloaded folder; a signed interpreter
running this file is allowed. Every visible string comes from app\\lang\\<code>.txt; every user file (settings,
key, cache, log) lives in the user's home (paths.home()), never in the program folder.

The heavy work runs in `python -m tiro_subs.worker` processes inside a Windows job object, so Cancel or closing
the window ends Python, ffmpeg and speaker detection together.

Testing hook: when TIRO_TEST_STATE names a file, the window writes its widgets' state (enabled, text, window
handle) there twice a second; if a file named <that file>.press exists, it holds one widget name from that list, and
the window invokes that widget exactly as a click would (a disabled widget ignores it) and deletes the file;
<that file>.do holds pointer actions for the watermark preview (App.test_actions). This lets checks run the window on
a desktop nobody is looking at. Nothing else reads or sets them.
"""
import ctypes
import ctypes.wintypes as wt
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

import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox, ttk

from . import paths, providers

CODES = ['original', 'zh-Hans', 'en', 'ja', 'ko', 'fr', 'de', 'es', 'pt', 'it', 'ru']
VIDEO_EXT = ('.mp4', '.mkv', '.avi', '.ts', '.m2ts', '.mts', '.webm', '.mov', '.wmv', '.flv', '.m4v', '.mpg', '.mpeg',
             '.vob', '.ogv', '.3gp')
SIZE_CHOICES = [24, 32, 36, 41, 48, 54, 64, 72]
FONT_FOR = {'zh-Hans': 'Microsoft YaHei', 'original': 'Segoe UI', 'ja': 'Yu Gothic', 'ko': 'Malgun Gothic'}
# The one palette: scheme C "Stone + Vermilion", dark only (fixed; Tiro does not follow the Windows light/dark setting).
# Every colour in the window and the dialog comes from here.
PALETTE = {
    'bg': '#1C1C1C',           # window
    'panel': '#282828',        # grouped panels: video list, subtitle table
    'sidebar': '#232323',      # dropped lists
    'text': '#F3F3F1',
    'muted': '#A1A19C',        # secondary text
    'disabled': '#6B6B67',     # unavailable text
    'line': '#333333',         # separators, panel edges (about 8% white on bg)
    'field': '#181818',        # entries, comboboxes
    'field_line': '#3A3A3A',   # their edge (about 14% white)
    'field_off': '#202020',    # a disabled field
    'box_line': '#5C5C58',     # edge of an empty check box or radio button
    'button': '#2E2E2E',
    'button_hover': '#383838',
    'button_line': '#3A3A3A',
    'accent': '#F0643A',       # primary button, progress fill, selection, focus
    'accent_hover': '#F47A55',
    'accent_off': '#5A2C1E',   # primary button while unavailable
    'accent_soft': '#4A2A20',  # selected rows
    'on_accent': '#FFFFFF',
    'link': '#FF8A63',
    'track': '#333333',        # progress track
    'ok': '#5CC46A',
    'error': '#FF7A6B',
    'warn_bg': '#3A2A1E',
}
ACCENT, BORDER, MUTED, ERROR, OK_GREEN, WARN_BG = (PALETTE[k] for k in ('accent', 'line', 'muted', 'error', 'ok',
                                                                         'warn_bg'))
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
DETECT_CACHE = 'detect3'   # watermark detections cached per video; bump when the detector changes (2: stillness test,
                           # 3: watermarks that move between places, with time intervals)


# ------------------------------------------------------------------ strings

class Strings:
    table, code = {}, 'en'

    @classmethod
    def load(cls, code):
        t = {}
        try:
            with open(os.path.join(paths.LANG, code + '.txt'), encoding='utf-8-sig') as f:
                for raw in f:
                    line = raw.strip()
                    if not line or line.startswith('#') or ' = ' not in line:
                        continue
                    k, v = line.split(' = ', 1)
                    t[k.strip()] = v.replace('\\n', '\n')
        except OSError:
            pass
        cls.table, cls.code = t, code

    @classmethod
    def t(cls, key, *args):
        v = cls.table.get(key, '[' + key + ']')
        v = v.format(*args) if args else v
        # Tk wraps only at spaces. Chinese has no spaces between words, so a single space (as in "短边的 5%")
        # became the only break point and left a half-empty line. With no-break spaces Tk wraps Chinese at
        # the character that reaches the width, which is how Chinese text is meant to wrap.
        return v.replace(' ', ' ') if cls.code == 'zh-Hans' else v


T = Strings.t


# ------------------------------------------------------------------ Windows helpers

class JobObject:
    """Processes assigned here, and their children, end when terminate() is called or this process ends."""

    class _Basic(ctypes.Structure):
        _fields_ = [('a', ctypes.c_int64), ('b', ctypes.c_int64), ('LimitFlags', wt.DWORD), ('c', ctypes.c_size_t),
                    ('d', ctypes.c_size_t), ('e', wt.DWORD), ('f', ctypes.c_size_t), ('g', wt.DWORD), ('h', wt.DWORD)]

    class _Ext(ctypes.Structure):
        pass

    _Ext._fields_ = [('Basic', _Basic), ('Io', ctypes.c_uint64 * 6), ('m', ctypes.c_size_t * 4)]

    def __init__(self):
        k32 = ctypes.windll.kernel32
        k32.CreateJobObjectW.restype = wt.HANDLE
        k32.OpenProcess.restype = wt.HANDLE
        self.k32, self.handle = k32, k32.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError()
        info = self._Ext()
        info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        k32.SetInformationJobObject(wt.HANDLE(self.handle), 9, ctypes.byref(info), ctypes.sizeof(info))

    def add(self, proc):
        h = self.k32.OpenProcess(0x0101, False, proc.pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        if h:
            self.k32.AssignProcessToJobObject(wt.HANDLE(self.handle), wt.HANDLE(h))
            self.k32.CloseHandle(wt.HANDLE(h))

    def terminate(self):
        self.k32.TerminateJobObject(wt.HANDLE(self.handle), 1)

    def pids(self):
        class Ids(ctypes.Structure):
            _fields_ = [('assigned', wt.DWORD), ('listed', wt.DWORD), ('ids', ctypes.c_size_t * 512)]
        info = Ids()
        # JobObjectBasicProcessIdList: every process in the job, children included
        if not self.k32.QueryInformationJobObject(wt.HANDLE(self.handle), 3, ctypes.byref(info), ctypes.sizeof(info),
                                                  None):
            return []
        return [info.ids[i] for i in range(info.listed)]

    def suspend(self, on):
        """Pause (on=True) or continue every process of the job: Python, ffmpeg, the inpainting process."""
        nt = ctypes.windll.ntdll
        call = nt.NtSuspendProcess if on else nt.NtResumeProcess
        for pid in self.pids():
            h = self.k32.OpenProcess(0x0800, False, pid)  # PROCESS_SUSPEND_RESUME
            if h:
                call(wt.HANDLE(h))
                self.k32.CloseHandle(wt.HANDLE(h))

    def close(self):
        if self.handle:
            self.k32.CloseHandle(wt.HANDLE(self.handle))
            self.handle = None


class FileDrop:
    """Accept files dropped from Explorer onto the window (WM_DROPFILES on the top-level frame).

    The window procedure below runs inside Tcl_DoOneEvent, behind tkinter's back. It must never call tkinter: with
    a threaded Tcl, any Tcl call from here (root.after, a widget method) resets tkinter's saved thread state to NULL
    and the next Tk callback ends Python with "PyEval_RestoreThread ... the current Python thread state is NULL".
    So FileDrop gets no Tk object at all, only the frame's window handle and `deliver`, which must be safe to call
    from anywhere (App.call: a queue the window drains on its own timer)."""
    WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

    def __init__(self, hwnd, deliver):
        u32, sh = ctypes.windll.user32, ctypes.windll.shell32
        u32.CallWindowProcW.argtypes = [ctypes.c_void_p, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        u32.CallWindowProcW.restype = ctypes.c_ssize_t
        u32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
        u32.SetWindowLongPtrW.restype = ctypes.c_void_p
        sh.DragQueryFileW.argtypes = [ctypes.c_void_p, wt.UINT, ctypes.c_wchar_p, wt.UINT]
        sh.DragFinish.argtypes = [ctypes.c_void_p]
        self.hwnd = hwnd

        def proc(hwnd, msg, wparam, lparam):
            if msg == 0x0233:  # WM_DROPFILES
                n = sh.DragQueryFileW(wparam, 0xFFFFFFFF, None, 0)
                files = []
                for i in range(n):
                    size = sh.DragQueryFileW(wparam, i, None, 0) + 1
                    buf = ctypes.create_unicode_buffer(size)
                    sh.DragQueryFileW(wparam, i, buf, size)
                    files.append(buf.value)
                sh.DragFinish(wparam)
                deliver(files)
                return 0
            return u32.CallWindowProcW(self.old, hwnd, msg, wparam, lparam)

        self.proc = self.WNDPROC(proc)  # kept alive as long as the window
        self.old = u32.SetWindowLongPtrW(self.hwnd, -4, ctypes.cast(self.proc, ctypes.c_void_p))  # GWLP_WNDPROC
        sh.DragAcceptFiles(wt.HWND(self.hwnd), True)


def dark_title_bar(window):
    """Ask Windows for the dark title bar (DWMWA_USE_IMMERSIVE_DARK_MODE) and, on Windows 11, the window's own
    background as caption colour. Purely cosmetic: older Windows ignores it and any failure is harmless."""
    try:
        window.update_idletasks()
        hwnd = wt.HWND(int(window.wm_frame(), 16))
        dwm = ctypes.windll.dwmapi
        bgr = lambda c: ctypes.c_int(int(c[5:7] + c[3:5] + c[1:3], 16))  # COLORREF is 0x00BBGGRR
        for attr, value in ((20, ctypes.c_int(1)), (35, bgr(PALETTE['bg'])), (36, bgr(PALETTE['text']))):
            dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(value), ctypes.sizeof(value))
    except Exception:
        pass


def _dpi_aware():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('Tiro.Subtitles')
    except Exception:
        pass


# ------------------------------------------------------------------ settings in the user's home

def load_settings():
    try:
        with open(paths.settings_file(), encoding='utf-8-sig') as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(settings):
    path = paths.settings_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(settings, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def append_log(text):
    try:
        os.makedirs(os.path.dirname(paths.log_file()), exist_ok=True)
        with open(paths.log_file(), 'a', encoding='utf-8') as f:
            f.write(f'{datetime.datetime.now():%Y-%m-%d %H:%M:%S} window: {text}\n')
    except OSError:
        pass


def worker_cmd(*args):
    return [paths.PYTHON, '-X', 'utf8', '-m', 'tiro_subs.worker'] + list(args)


def worker_env():
    env = dict(os.environ, PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1')
    return env


# ------------------------------------------------------------------ small widgets

class Bar(tk.Canvas):
    """A flat bar in the window's accent colour."""

    def __init__(self, master, bg=None, **kw):
        super().__init__(master, height=10, highlightthickness=0, bg=bg or PALETTE['bg'], **kw)
        self.value = 0.0
        self.bind('<Configure>', lambda e: self.draw())

    def set(self, value):
        value = max(0.0, min(1.0, value))
        if value != self.value:
            self.value = value
            self.draw()

    def draw(self):
        # A thin rounded track with the fill on top, centred in the bar's height.
        self.delete('all')
        width, height = self.winfo_width(), self.winfo_height()
        thick = max(4, height * 6 // 10)
        r, y = thick / 2, height / 2
        if width > thick:
            self.create_line(r, y, width - r, y, width=thick, capstyle='round', fill=PALETTE['track'])
        w = int(width * self.value)
        if w > 0:
            self.create_line(r, y, max(r + 0.5, w - r), y, width=thick, capstyle='round', fill=ACCENT)


def _mix(fg, bg, a):
    """fg over bg at coverage a (0..1), as #RRGGBB."""
    f, b = (int(fg[i:i + 2], 16) for i in (1, 3, 5)), (int(bg[i:i + 2], 16) for i in (1, 3, 5))
    return '#%02X%02X%02X' % tuple(round(x * a + y * (1 - a)) for x, y in zip(f, b))


def indicator_image(kind, on, enabled, size, bg):
    """A check box ('check'), radio button ('radio') or drop-down chevron ('arrow') drawn anti-aliased in pure
    Python, so the dark theme needs no image files. Shapes are distance fields sampled at each pixel centre."""
    c = PALETTE
    if kind == 'arrow':
        fill = edge = None
        mark = c['muted'] if enabled else c['disabled']
    elif on:
        fill = edge = c['accent'] if enabled else c['accent_off']
        mark = c['on_accent'] if enabled else c['muted']
    else:
        fill, edge, mark = (c['field'], c['box_line'], None) if enabled else (c['field_off'], c['line'], None)
    s = float(size)

    def seg(px, py, ax, ay, bx, by):
        dx, dy = bx - ax, by - ay
        t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
        return ((px - ax - t * dx) ** 2 + (py - ay - t * dy) ** 2) ** 0.5

    rows = []
    for j in range(size):
        row = []
        for i in range(size):
            x, y = i + 0.5, j + 0.5
            colour = bg
            if kind == 'arrow':
                w = s * 0.09
                d = min(seg(x, y, s * 0.3, s * 0.4, s * 0.5, s * 0.6), seg(x, y, s * 0.5, s * 0.6, s * 0.7, s * 0.4))
                colour = _mix(mark, bg, max(0.0, min(1.0, w - d + 0.5)))
            else:
                h, r = s / 2 - 0.5, (s * 0.22 if kind == 'check' else s / 2 - 0.5)
                qx, qy = abs(x - s / 2) - (h - r), abs(y - s / 2) - (h - r)
                outside = (max(qx, 0) ** 2 + max(qy, 0) ** 2) ** 0.5 + min(max(qx, qy), 0) - r  # <0 inside
                cover = max(0.0, min(1.0, 0.5 - outside))
                ring = max(0.0, min(1.0, 0.5 - outside)) - max(0.0, min(1.0, 0.5 - (outside + 1.0)))
                colour = _mix(fill, colour, cover)
                colour = _mix(edge, colour, max(0.0, ring))
                if mark and kind == 'check':
                    w = s * 0.075
                    d = min(seg(x, y, s * 0.27, s * 0.52, s * 0.43, s * 0.68),
                            seg(x, y, s * 0.43, s * 0.68, s * 0.74, s * 0.34))
                    colour = _mix(mark, colour, max(0.0, min(1.0, w - d + 0.5)))
                elif mark:  # radio: white dot in the middle
                    d = ((x - s / 2) ** 2 + (y - s / 2) ** 2) ** 0.5 - s * 0.2
                    colour = _mix(mark, colour, max(0.0, min(1.0, 0.5 - d)))
            row.append(colour)
        rows.append('{' + ' '.join(row) + '}')
    img = tk.PhotoImage(width=size, height=size)
    img.put(' '.join(rows))
    return img


class Video:
    def __init__(self, source):
        self.source, self.output = source, None
        self.state, self.stage, self.progress, self.stage_pct = 'probing', None, 0.0, 0
        self.error = self.detail = None
        self.width = self.height = self.auto_px = 0
        self.auto_ass = 0.0
        self.duration = 0.0
        self.lines = {}            # this run's per-line progress: subs, wm, mux
        # watermark removal
        self.det = None            # detection result: size, boxes, changes, times, visible, mask_file
        self.det_state = None      # None, 'running', 'done', 'failed'
        self.det_pct = 0
        self.boxes = None          # this video's own boxes: dicts x, y, w, h, auto (untouched detection)
        self.edited = False        # the user moved, resized, drew or deleted a box of this video
        self.box_status = None     # 'detecting', 'pending', 'confirmed', 'match', 'mismatch'
        self.asked = False         # a run stopped here to ask for these boxes
        self.mask = None           # mask file of the confirmed boxes
        self.trial = None          # (start, file) of the last 5-second trial


# ------------------------------------------------------------------ the provider dialog

class ProviderDialog(tk.Toplevel):
    """First-launch setup and Settings: provider, model, base URL, key; a tiny test call before saving."""

    def __init__(self, app, first):
        super().__init__(app.root)
        self.app, self.first, self.result = app, first, False
        self.title(T('setup.title'))
        self.transient(app.root)
        self.resizable(False, False)
        self.configure(padx=app.px(24), pady=app.px(20), bg=PALETTE['bg'])
        self.saved = providers.summary()
        choice = (self.saved or {}).get('provider') or 'anthropic'
        self.var = tk.StringVar(value=choice)
        self.models = {p: (self.saved['model'] if self.saved and self.saved['provider'] == p else providers.PROVIDERS[p]['model'])
                       for p in providers.ORDER}
        wrap = app.px(470)

        ttk.Label(self, text=T('setup.heading_first' if first else 'setup.heading'), style='Display.TLabel').grid(
            row=0, column=0, columnspan=2, sticky='w')
        ttk.Label(self, text=T('setup.intro', paths.home()), wraplength=wrap, foreground=MUTED).grid(
            row=1, column=0, columnspan=2, sticky='w', pady=(app.px(4), app.px(12)))

        ttk.Label(self, text=T('setup.provider')).grid(row=2, column=0, sticky='nw', padx=(0, app.px(14)))
        radios = ttk.Frame(self)
        radios.grid(row=2, column=1, sticky='w')
        self.radio = {}
        for i, p in enumerate(providers.ORDER):
            r = ttk.Radiobutton(radios, text=T('provider.' + p), value=p, variable=self.var, command=self.on_provider)
            r.grid(row=i, column=0, sticky='w', pady=1)
            self.radio[p] = r

        ttk.Label(self, text=T('setup.model')).grid(row=3, column=0, sticky='w', pady=(app.px(12), 0))
        # Editable: the list comes from the service once a key is known, and any other name can still be typed.
        self.model = ttk.Combobox(self, width=38, postcommand=self.fetch_models)
        self.model.grid(row=3, column=1, sticky='we', pady=(app.px(12), 0))
        self.model_hint = ttk.Label(self, foreground=MUTED, wraplength=wrap)
        self.model_hint.grid(row=4, column=1, sticky='w')

        self.url_label = ttk.Label(self, text=T('setup.base_url'))
        self.url_label.grid(row=5, column=0, sticky='w', pady=(app.px(8), 0))
        self.url = ttk.Entry(self, width=40)
        self.url.grid(row=5, column=1, sticky='we', pady=(app.px(8), 0))
        self.url_hint = ttk.Label(self, text=T('setup.base_url_hint'), foreground=MUTED, wraplength=wrap)
        self.url_hint.grid(row=6, column=1, sticky='w')
        if self.saved and self.saved['provider'] == 'compatible':
            self.url.insert(0, self.saved.get('base_url', ''))

        ttk.Label(self, text=T('setup.key')).grid(row=7, column=0, sticky='w', pady=(app.px(10), 0))
        self.key_text = tk.StringVar(self)
        # A message about the previous attempt is stale once the key changes.
        self.key_text.trace_add('write', lambda *a: self.busy or self.status.configure(text=''))
        self.key = ttk.Entry(self, width=40, show='•', textvariable=self.key_text)
        self.key.grid(row=7, column=1, sticky='we', pady=(app.px(10), 0))
        self.key_hint = ttk.Label(self, foreground=MUTED, wraplength=wrap)
        self.key_hint.grid(row=8, column=1, sticky='w')
        self.link = ttk.Label(self, foreground=PALETTE['link'], cursor='hand2')
        self.link.grid(row=9, column=1, sticky='w')
        self.link.bind('<Button-1>', lambda e: self.open_keys_page())

        self.status = ttk.Label(self, wraplength=wrap, text='')
        self.status.grid(row=10, column=0, columnspan=2, sticky='w', pady=(app.px(12), 0))

        buttons = ttk.Frame(self)
        buttons.grid(row=11, column=0, columnspan=2, sticky='e', pady=(app.px(14), 0))
        self.cancel = ttk.Button(buttons, text=T('setup.later' if first else 'setup.cancel'), command=self.close)
        self.cancel.pack(side='right')
        self.save = ttk.Button(buttons, text=T('setup.test_save'), style='Accent.TButton', command=self.test)
        self.save.pack(side='right', padx=(0, app.px(8)))
        self.columnconfigure(1, weight=1)
        self.bind('<Return>', lambda e: self.test())
        self.bind('<Escape>', lambda e: self.close())
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.key.bind('<FocusOut>', lambda e: self.fetch_models())
        self.url.bind('<FocusOut>', lambda e: self.fetch_models())
        self.lists = {}  # (provider, base URL) -> model ids, for the dialog's life
        self.list_state = {}  # (provider, base URL) -> 'loading' | 'failed'
        self.list_tried = set()  # (provider, base URL, key) that failed: not asked again with the same key
        self.current = None
        self.on_provider()
        self.busy = False
        app.widgets_for_test.update(setup_save=self.save, setup_cancel=self.cancel, setup_key=self.key,
                                    setup_model=self.model, setup_url=self.url, setup_status=self.status,
                                    **{'setup_' + p: r for p, r in self.radio.items()})
        self.update_idletasks()
        x = app.root.winfo_rootx() + (app.root.winfo_width() - self.winfo_reqwidth()) // 2
        y = app.root.winfo_rooty() + max(0, (app.root.winfo_height() - self.winfo_reqheight()) // 3)
        self.geometry(f'+{max(0, x)}+{max(0, y)}')
        dark_title_bar(self)
        self.grab_set()
        self.key.focus_set()

    def on_provider(self):
        if self.current:
            self.models[self.current] = self.model.get().strip()
        p = self.current = self.var.get()
        self.model.delete(0, 'end')
        self.model.insert(0, self.models[p])
        compatible = p == 'compatible'
        for w in (self.url, self.url_label):
            w.state(['!disabled'] if compatible else ['disabled'])
        self.url_hint.configure(foreground=MUTED if compatible else PALETTE['disabled'])
        same = self.saved and self.saved['provider'] == p
        self.key_hint.configure(text=T('setup.key_saved', providers.mask(self.saved['key_last4'])) if same
                                else T('setup.key_hint'))
        page = providers.PROVIDERS[p]['keys_page']
        self.link.configure(text=T('setup.get_key', page) if page else '')
        self.status.configure(text='')
        self.show_models()
        self.fetch_models()

    def list_slot(self):
        p = self.var.get()
        return p, (self.url.get().strip().rstrip('/') if p == 'compatible' else '')

    def show_models(self):
        """Dropdown values and the muted hint for the provider on screen."""
        slot = self.list_slot()
        default = providers.PROVIDERS[slot[0]]['model']
        ids = self.lists.get(slot)
        self.model.configure(values=ids or ([default] if default else []))
        hint = T('setup.model_default', default) if default else T('setup.model_required')
        note = {'loading': T('setup.models_loading'), 'failed': T('setup.models_failed')}.get(self.list_state.get(slot))
        if ids:
            note = T('setup.models_found', len(ids))
        self.model_hint.configure(text=hint + ('\n' + note if note else ''))

    def fetch_models(self):
        """Ask the service for its models in the background; never blocks the window or saving."""
        slot = self.list_slot()
        key = self.key_for(slot[0])
        if not key or slot == ('compatible', '') or slot in self.lists or self.list_state.get(slot) == 'loading' or slot + (key,) in self.list_tried:
            return
        cfg = {'provider': slot[0], 'base_url': slot[1], 'key': key}
        self.list_state[slot] = 'loading'
        self.show_models()

        def work():
            try:
                ids, failed = providers.list_models(cfg), False
            except Exception:  # any failure only means "type the name": the test call has the last word
                ids, failed = [], True
            self.app.call(lambda: self.models_listed(slot, key, ids if not failed else None))

        threading.Thread(target=work, daemon=True).start()

    def models_listed(self, slot, key, ids):
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        if ids:
            self.lists[slot] = ids
            self.list_state.pop(slot, None)
        else:
            self.list_state[slot] = 'failed'
            self.list_tried.add(slot + (key,))
        if slot == self.list_slot():
            self.show_models()

    def open_keys_page(self):
        page = providers.PROVIDERS[self.var.get()]['keys_page']
        if page:
            webbrowser.open(page)

    def key_for(self, p):
        """The typed key, or the saved one when the box is empty and the provider is the saved one."""
        key = self.key.get().strip()
        if not key and self.saved and self.saved['provider'] == p:
            loaded = providers.load()
            key = loaded['key'] if loaded and loaded['provider'] == p else ''
        return key

    def gather(self):
        p = self.var.get()
        key = self.key_for(p)
        cfg = {'provider': p, 'model': self.model.get().strip(), 'base_url': self.url.get().strip(), 'key': key}
        if not key:
            return cfg, T('setup.err_no_key')
        if p == 'compatible' and not cfg['base_url']:
            return cfg, T('setup.err_no_url')
        if not cfg['model'] and not providers.PROVIDERS[p]['model']:
            return cfg, T('setup.err_no_model')
        return cfg, None

    def test(self):
        if self.busy:
            return
        cfg, problem = self.gather()
        if problem:
            self.show(problem, ERROR)
            return
        self.busy = True
        self.save.state(['disabled'])
        self.show(T('setup.testing'), MUTED)

        def work():
            try:
                providers.test_call(cfg)
                result = None
            except providers.ApiError as e:
                result = e
            except Exception as e:  # never let a surprise freeze the dialog
                result = providers.ApiError('server', providers.redact(str(e), cfg['key']))
            self.app.call(lambda: self.tested(cfg, result))

        threading.Thread(target=work, daemon=True).start()

    def tested(self, cfg, error):
        self.busy = False
        if not self.winfo_exists():
            return
        self.save.state(['!disabled'])
        if error is None:
            try:
                providers.save(cfg)
            except OSError as e:
                self.show(T('setup.err_save', e), ERROR)
                return
            self.result = True
            append_log(f'translation provider saved: {cfg["provider"]} {cfg["model"] or "(default model)"}')
            self.close()
            return
        name = T('provider.' + cfg['provider'])
        text = {'auth': T('setup.err_auth', name, error.status or 401),
                'not_found': T('setup.err_not_found', error.status or 404),
                'rate': T('setup.err_rate', error.status or 429),
                'network': T('setup.err_network'),
                'config': T('setup.err_config', error)}.get(error.kind) or T('setup.err_other', error)
        self.show(text, ERROR)

    def show(self, text, colour):
        self.status.configure(text=text, foreground=colour)

    def close(self):
        if self.busy:
            return
        self.grab_release()
        for k in [k for k in self.app.widgets_for_test if k.startswith('setup_')]:
            del self.app.widgets_for_test[k]
        self.destroy()
        self.app.dialog_closed(self.result)


# ------------------------------------------------------------------ the main window

class App:
    def __init__(self, args):
        _dpi_aware()
        self.settings = load_settings()
        ui = self.settings.get('ui_language')
        if ui not in ('en', 'zh-Hans'):
            ui = 'en'
        Strings.load(ui)
        self.root = tk.Tk(className='Tiro')
        self.root.withdraw()
        self.scale = self.root.winfo_fpixels('1i') / 96.0
        self.q = queue.Queue()
        self.videos, self.running, self.rows = [], [], []
        self.retries = []
        self.worker = self.job = self.job_file = None
        self.cancelling = self.job_finished = self.paused = False
        self.current = -1
        self.last_output = None
        self.gpu_state = 'checking'
        self.worker_errors = []
        self.message_fn = None
        self.dialog = None
        self.widgets_for_test = {}
        self.texts = []  # (widget, key, option)
        # What to do. Launched with files (drag onto Tiro.exe or its shortcut, the right-click menu): subtitles only,
        # for this session; the saved ticks are left as they were unless the user changes them.
        saved = self.settings.get('tasks') if isinstance(self.settings.get('tasks'), dict) else {}
        self.session_tasks = bool(args)
        subs_on = True if args else bool(saved.get('subtitles', True))
        wm_on = False if args else bool(saved.get('watermark', False))
        self.do_subs, self.do_wm = tk.BooleanVar(value=subs_on), tk.BooleanVar(value=wm_on)
        # watermark state
        self.preview = None            # the Video shown in the preview
        self.ref = None                # batch: the first video whose boxes were confirmed
        self.t = 0.0                   # preview time, seconds
        self.frame_img = None
        self.frame_req = 0
        self.sel_box = -1
        self.drag = None
        self.draw_mode = False
        self.detect_busy = False
        self.pending_start = False
        self.stop_video = None         # the video a batch stopped at, to be confirmed by the user
        self.trial_job = None
        self.trial_state = None        # None, ('running', pct), ('failed', text)
        self.compare = None            # {'before': [...], 'after': [...], 'i': 0} while comparing
        self.wm_info_fn = None
        self.plan_note = None
        self.style()
        self.build()
        self.apply_language()
        try:
            self.root.iconbitmap(default=os.path.join(paths.APP, 'tiro.ico'))
        except tk.TclError:
            pass
        self.root.protocol('WM_DELETE_WINDOW', self.on_close)
        self.root.minsize(self.px(1100), self.px(700))
        self.root.update_idletasks()
        w = min(self.px(1480), self.root.winfo_screenwidth() - self.px(40))
        h = min(self.px(1000), self.root.winfo_screenheight() - self.px(80))
        self.root.geometry(f'{w}x{h}')
        self.root.deiconify()
        self.root.update_idletasks()
        self.fit_work_area(w, h)
        dark_title_bar(self.root)
        try:
            self.drop = FileDrop(int(self.root.wm_frame(), 16), lambda files: self.call(lambda: self.add_files(files)))
        except Exception as e:
            append_log(f'drag and drop unavailable: {e!r}')
        self.root.after(50, self.pump)
        threading.Thread(target=self.watch_stalls, daemon=True).start()
        if not os.path.isfile(paths.PYTHON):
            self.show_message(lambda: T('msg.incomplete', 'app\\python\\python.exe'))
        else:
            self.check_gpu()
        self.add_files(args)
        self.show_provider()
        if not providers.summary() and self.do_subs.get():
            self.root.after(300, lambda: self.open_dialog(first=True))
        if os.environ.get('TIRO_TEST_STATE'):
            self.root.after(500, self.dump_state)

    def fit_work_area(self, w, h):
        """Size and place the window so its outer frame lies inside the primary monitor's work area (the screen
        minus the taskbar): at 1920x1080 with a 48 px taskbar the old 1480x1000 window reached under the taskbar
        and hid the bottom rows. The frame's own size (title bar, borders) is measured, not assumed."""
        u32 = ctypes.windll.user32
        area, frame = wt.RECT(), wt.RECT()
        if not u32.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0):   # SPI_GETWORKAREA
            return
        u32.GetWindowRect(wt.HWND(int(self.root.wm_frame(), 16)), ctypes.byref(frame))
        extra_w = max(0, (frame.right - frame.left) - self.root.winfo_width())
        extra_h = max(0, (frame.bottom - frame.top) - self.root.winfo_height())
        aw, ah = area.right - area.left, area.bottom - area.top
        w, h = min(w, aw - extra_w), min(h, ah - extra_h)
        x = area.left + max(0, (aw - w - extra_w) // 2)
        y = area.top + max(0, (ah - h - extra_h) // 2)
        self.root.geometry(f'{w}x{h}+{x}+{y}')
        self.root.update_idletasks()

    def px(self, n):
        return int(round(n * self.scale))

    def call(self, fn):
        """Run fn on the window's thread (from any thread)."""
        self.q.put(fn)

    def pump(self):
        self.beat = time.monotonic()
        try:
            while True:
                fn = self.q.get_nowait()
                try:
                    fn()
                except Exception:   # one bad event must not stop every later one from being shown
                    append_log('window event failed:\n' + traceback.format_exc())
        except queue.Empty:
            pass
        self.root.after(60, self.pump)

    def watch_stalls(self):
        """If the window's own thread stops for more than 5 s, write every thread's Python stack to crash.log once
        per stall, so a frozen window can be diagnosed afterwards."""
        dumped = False
        while True:
            time.sleep(1)
            stalled = time.monotonic() - getattr(self, 'beat', time.monotonic()) > 5
            if stalled and not dumped and _crash_log:
                import faulthandler
                _crash_log.write(f'--- window stalled {datetime.datetime.now():%Y-%m-%d %H:%M:%S}, stacks:\n')
                _crash_log.flush()
                faulthandler.dump_traceback(file=_crash_log, all_threads=True)
                _crash_log.flush()
            dumped = stalled

    # -------------------------------------------------------------- look

    def style(self):
        """The whole look: fonts and the dark palette on ttk's 'clam' theme (the native 'vista' theme draws its
        widgets with Windows' light images and cannot be recoloured)."""
        available = set(tkfont.families(self.root))
        latin = 'Segoe UI Variable Text' if 'Segoe UI Variable Text' in available else 'Segoe UI'
        display = next((f for f in ('Segoe UI Variable Display Semib', 'Segoe UI Semibold') if f in available), latin)
        # Chinese text needs a CJK face; YaHei UI also carries Latin letters that sit well with it.
        family = 'Microsoft YaHei UI' if Strings.code == 'zh-Hans' else latin
        for name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont', 'TkCaptionFont'):
            tkfont.nametofont(name).configure(family=family, size=10)
        c, px = PALETTE, self.px
        s = ttk.Style(self.root)
        s.theme_use('clam')
        s.configure('.', background=c['bg'], foreground=c['text'], fieldbackground=c['field'],
                    bordercolor=c['line'], lightcolor=c['bg'], darkcolor=c['bg'], troughcolor=c['panel'],
                    selectbackground=c['accent'], selectforeground=c['on_accent'], insertcolor=c['text'],
                    focuscolor=c['accent'], arrowcolor=c['muted'], font=(family, 10))
        s.map('.', foreground=[('disabled', c['disabled'])])
        for w in ('TFrame', 'TLabel', 'TCheckbutton', 'TRadiobutton'):
            s.configure(w, background=c['bg'])
        s.configure('Card.TFrame', background=c['panel'])
        s.configure('Card.TLabel', background=c['panel'])
        s.configure('CardMuted.TLabel', background=c['panel'], foreground=c['muted'])
        s.configure('CardStrong.TLabel', background=c['panel'], font=(family, 10, 'bold'))
        s.configure('CardHeading.TLabel', background=c['panel'], font=(family, 11, 'bold'))
        s.configure('CardError.TLabel', background=c['panel'], foreground=c['error'])
        # The title is the Latin word "Tiro" in both languages: the semibold display face, or bold as a fallback.
        s.configure('Title.TLabel', font=(display, 20, 'normal') if display != latin else (latin, 20, 'bold'))
        s.configure('Heading.TLabel', font=(family, 10, 'bold'))
        s.configure('Display.TLabel', font=(family, 15, 'bold'))  # the dialog's heading
        s.configure('Muted.TLabel', foreground=c['muted'])

        # clam greys out disabled and hovered widgets; here they keep their own background
        s.map('.', background=[('disabled', c['bg']), ('active', c['bg'])])
        self.make_elements()
        # check boxes and radio buttons: drawn indicators (dark box, vermilion when on)
        for w, cls, bg, elem in (('TCheckbutton', 'Checkbutton', 'bg', 'check'),
                                 ('Card.TCheckbutton', 'Checkbutton', 'panel', 'check'),
                                 ('Task.TCheckbutton', 'Checkbutton', 'panel', 'check'),
                                 ('TRadiobutton', 'Radiobutton', 'bg', 'radio'),
                                 ('Card.TRadiobutton', 'Radiobutton', 'panel', 'radio')):
            s.layout(w, [(cls + '.padding', {'sticky': 'nswe', 'children': [
                ('Tiro.%s.%s' % (bg, elem), {'side': 'left', 'sticky': ''}),
                (cls + '.focus', {'side': 'left', 'sticky': 'w', 'children': [(cls + '.label', {'sticky': 'nswe'})]})]})])
            s.configure(w, background=c[bg], focuscolor=c['accent'], padding=(0, px(1)))
            s.map(w, background=[('disabled', c[bg]), ('active', c[bg])], foreground=[('disabled', c['disabled'])])
        s.configure('Task.TCheckbutton', font=(family, 11, 'bold'), padding=(0, px(2), px(18), px(2)))

        # buttons: quiet grey, primary in vermilion
        button = dict(background=c['button'], foreground=c['text'], bordercolor=c['button_line'],
                      lightcolor=c['button'], darkcolor=c['button'], relief='flat', focusthickness=1,
                      padding=(px(14), px(5)))
        s.configure('TButton', **button)
        s.map('TButton', background=[('disabled', c['sidebar']), ('pressed', c['line']), ('active', c['button_hover'])],
              lightcolor=[('disabled', c['sidebar']), ('active', c['button_hover'])],
              darkcolor=[('disabled', c['sidebar']), ('active', c['button_hover'])],
              bordercolor=[('disabled', c['line']), ('focus', c['accent'])],
              foreground=[('disabled', c['disabled'])])
        s.configure('Small.TButton', padding=(px(10), px(3)))
        s.configure('Accent.TButton', background=c['accent'], foreground=c['on_accent'], bordercolor=c['accent'],
                    lightcolor=c['accent'], darkcolor=c['accent'], font=(family, 10, 'bold'),
                    padding=(px(18), px(5)))
        # Start must look unavailable mid-run.
        s.map('Accent.TButton',
              background=[('disabled', c['accent_off']), ('pressed', c['accent']), ('active', c['accent_hover'])],
              lightcolor=[('disabled', c['accent_off']), ('active', c['accent_hover'])],
              darkcolor=[('disabled', c['accent_off']), ('active', c['accent_hover'])],
              bordercolor=[('disabled', c['accent_off']), ('focus', c['text'])],
              foreground=[('disabled', c['muted'])])
        # a pressed-in toggle (the before/after comparison, drawing mode)
        s.configure('Toggle.TButton', padding=(px(10), px(3)))
        s.map('Toggle.TButton',
              background=[('disabled', c['sidebar']), ('selected', c['accent_soft']), ('active', c['button_hover'])],
              bordercolor=[('selected', c['accent']), ('disabled', c['line']), ('focus', c['accent'])],
              lightcolor=[('selected', c['accent_soft']), ('active', c['button_hover'])],
              darkcolor=[('selected', c['accent_soft']), ('active', c['button_hover'])],
              foreground=[('disabled', c['disabled'])])
        # the English / 简体中文 switch: a segmented control
        s.configure('Toolbutton', background=c['panel'], foreground=c['muted'], bordercolor=c['line'],
                    lightcolor=c['panel'], darkcolor=c['panel'], padding=(px(12), px(4)), relief='flat')
        s.map('Toolbutton', background=[('selected', c['button_hover']), ('active', c['button'])],
              foreground=[('selected', c['text']), ('active', c['text'])],
              lightcolor=[('selected', c['button_hover'])], darkcolor=[('selected', c['button_hover'])],
              font=[('selected', (family, 10, 'bold'))])

        # text fields and drop-downs
        field = dict(fieldbackground=c['field'], foreground=c['text'], bordercolor=c['field_line'],
                     lightcolor=c['field'], darkcolor=c['field'], insertcolor=c['text'], padding=(px(6), px(1)))
        s.configure('TEntry', **field)
        s.configure('TCombobox', background=c['field'], **field)
        s.layout('TCombobox', [('Combobox.field', {'sticky': 'nswe', 'children': [
            ('Tiro.arrow', {'side': 'right', 'sticky': 'ns'}),
            ('Combobox.padding', {'sticky': 'nswe', 'children': [('Combobox.textarea', {'sticky': 'nswe'})]})]})])
        for w in ('TEntry', 'TCombobox'):
            s.map(w, fieldbackground=[('disabled', c['field_off']), ('readonly', c['field'])],
                  foreground=[('disabled', c['disabled'])],
                  bordercolor=[('disabled', c['line']), ('focus', c['accent'])],
                  lightcolor=[('focus', c['field'])], darkcolor=[('focus', c['field'])],
                  background=[('disabled', c['field_off']), ('active', c['field'])],
                  arrowcolor=[('disabled', c['disabled'])],
                  selectbackground=[('!focus', c['field'])], selectforeground=[('!focus', c['text'])])
        # the dropped list of a combobox is a classic Tk listbox
        for opt, value in (('background', c['sidebar']), ('foreground', c['text']), ('selectBackground', c['accent']),
                           ('selectForeground', c['on_accent']), ('font', (family, 10)), ('borderWidth', 0)):
            self.root.option_add('*TCombobox*Listbox.' + opt, value)
        s.configure('Vertical.TScrollbar', background=c['button'], troughcolor=c['sidebar'], bordercolor=c['sidebar'],
                    lightcolor=c['button'], darkcolor=c['button'], arrowcolor=c['muted'])
        s.configure('Horizontal.TScrollbar', background=c['button'], troughcolor=c['panel'], bordercolor=c['panel'],
                    lightcolor=c['button'], darkcolor=c['button'], arrowcolor=c['muted'])
        for w in ('Vertical.TScrollbar', 'Horizontal.TScrollbar'):
            s.map(w, background=[('active', c['button_hover'])])

        # the video list
        s.configure('Treeview', background=c['panel'], fieldbackground=c['panel'], foreground=c['text'],
                    bordercolor=c['panel'], lightcolor=c['panel'], darkcolor=c['panel'],
                    rowheight=int(tkfont.nametofont('TkDefaultFont').metrics('linespace') * 1.8))
        s.map('Treeview', background=[('selected', c['accent_soft'])], foreground=[('selected', c['text'])])
        s.configure('Treeview.Heading', font=(family, 10), background=c['panel'], foreground=c['muted'],
                    bordercolor=c['line'], lightcolor=c['panel'], darkcolor=c['line'], relief='flat',
                    padding=(px(6), px(5)), anchor='w')
        s.map('Treeview.Heading', background=[('active', c['panel'])])
        s.configure('Gpu.TLabel', background=WARN_BG, foreground=ERROR, font=(family, 10, 'bold'),
                    padding=(self.px(10), self.px(8)))
        self.family = family

    def make_elements(self):
        """Image elements for check boxes, radio buttons and the drop-down chevron, made once per window."""
        if getattr(self, 'images', None):
            return
        s, c, size = ttk.Style(self.root), PALETTE, self.px(16)
        self.images = []

        def img(*a):
            self.images.append(indicator_image(*a))
            return self.images[-1]
        for bg in ('bg', 'panel'):
            for kind in ('check', 'radio'):
                s.element_create('Tiro.%s.%s' % (bg, kind), 'image', img(kind, False, True, size, c[bg]),
                                 ('disabled', 'selected', img(kind, True, False, size, c[bg])),
                                 ('disabled', img(kind, False, False, size, c[bg])),
                                 ('selected', img(kind, True, True, size, c[bg])),
                                 width=size + self.px(8), sticky='w')
        s.element_create('Tiro.arrow', 'image', img('arrow', False, True, size, c['field']),
                         ('disabled', img('arrow', False, False, size, c['field_off'])),
                         padding=(self.px(4), 0, self.px(6), 0), sticky='')

    def text(self, widget, key, option='text'):
        self.texts.append((widget, key, option))
        return widget

    def card(self, parent, key=None, accent=False):
        """A panel with a one-pixel edge; returns (outer, inner). The task row gets a vermilion strip on the left."""
        outer = tk.Frame(parent, bg=BORDER, padx=1, pady=1)
        holder = tk.Frame(outer, bg=PALETTE['panel'])
        holder.pack(fill='both', expand=True)
        if accent:
            tk.Frame(holder, bg=ACCENT, width=self.px(3)).pack(side='left', fill='y')
        inner = ttk.Frame(holder, style='Card.TFrame', padding=(self.px(14), self.px(10), self.px(14), self.px(12)))
        inner.pack(fill='both', expand=True)
        if key:
            self.text(ttk.Label(inner, style='CardHeading.TLabel'), key).pack(anchor='w', pady=(0, self.px(6)))
        return outer, inner

    def build(self):
        r, px = self.root, self.px
        r.configure(bg=PALETTE['bg'])  # frame and label colours are set once, in style()
        outer = ttk.Frame(r, padding=(px(24), px(14), px(24), px(12)))
        outer.pack(fill='both', expand=True)

        head = ttk.Frame(outer)
        head.pack(fill='x')
        self.text(ttk.Label(head, style='Title.TLabel'), 'app.title').grid(row=0, column=0, sticky='w')
        self.text(ttk.Label(head, style='Muted.TLabel'), 'app.tagline').grid(row=1, column=0, sticky='w')
        langs = ttk.Frame(head)
        langs.grid(row=0, column=1, sticky='ne')
        self.text(ttk.Label(langs), 'ui.language').pack(side='left', padx=(0, px(8)))
        self.ui_var = tk.StringVar(value=Strings.code)
        self.lang_en = ttk.Radiobutton(langs, text='English', value='en', variable=self.ui_var,
                                       style='Toolbutton', command=self.switch_language)
        self.lang_zh = ttk.Radiobutton(langs, text='简体中文', value='zh-Hans', variable=self.ui_var,
                                       style='Toolbutton', command=self.switch_language)
        self.lang_en.pack(side='left')
        self.lang_zh.pack(side='left')
        head.columnconfigure(0, weight=1)

        # 要做什么: the two ticks decide everything below
        task_outer, task = self.card(outer, accent=True)
        task_outer.pack(fill='x', pady=(px(10), 0))
        task.configure(padding=(px(14), px(8)))
        self.text(ttk.Label(task, style='CardStrong.TLabel'), 'task.heading').pack(side='left', padx=(0, px(24)))
        self.task_subs = self.text(ttk.Checkbutton(task, variable=self.do_subs, style='Task.TCheckbutton',
                                                   command=self.tasks_changed), 'task.subs')
        self.task_subs.pack(side='left')
        self.task_wm = self.text(ttk.Checkbutton(task, variable=self.do_wm, style='Task.TCheckbutton',
                                                 command=self.tasks_changed), 'task.wm')
        self.task_wm.pack(side='left')
        self.task_hint = self.text(ttk.Label(task, style='CardMuted.TLabel'), 'task.hint')
        self.task_hint.pack(side='right')

        self.gpu_banner = ttk.Label(outer, style='Gpu.TLabel', wraplength=px(1000), justify='left')

        # The footer is packed first, from the bottom up, so a short window shrinks the preview and never cuts off
        # the buttons.
        foot = ttk.Frame(outer)
        foot.pack(side='bottom', fill='x', pady=(px(8), 0))
        self.open_out_btn = self.text(ttk.Button(foot, command=self.open_output), 'btn.open_output')
        self.open_out_btn.pack(side='right')
        self.open_log_btn = self.text(ttk.Button(foot, command=self.open_log), 'btn.open_log')
        self.open_log_btn.pack(side='right', padx=(0, px(8)))
        self.message = ttk.Label(foot, justify='left', anchor='w', wraplength=px(900))
        self.message.pack(side='left', fill='x', expand=True, padx=(0, px(12)))
        self.message.bind('<Configure>', lambda e: self.message.configure(wraplength=max(200, e.width - 4)))

        body = ttk.Frame(outer)
        body.pack(fill='both', expand=True, pady=(px(12), 0))
        self.body = body
        body.columnconfigure(0, weight=0, minsize=px(420))
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        left = ttk.Frame(body, width=px(420))
        left.grid(row=0, column=0, sticky='nsew', padx=(0, px(14)))
        right = ttk.Frame(body)
        right.grid(row=0, column=1, sticky='nsew')
        self.left, self.right = left, right

        # left column, bottom up: progress, output, batch; the video list takes what is left
        self.progress_card = self.build_progress(left)
        self.progress_card.pack(side='bottom', fill='x')
        self.output_card = self.build_output(left)
        self.output_card.pack(side='bottom', fill='x', pady=(0, px(12)))
        self.batch_card = self.build_batch(left)
        self.videos_card = self.build_videos(left)
        self.videos_card.pack(side='top', fill='both', expand=True, pady=(0, px(12)))

        self.subs_card = self.build_subtitles(right)
        self.wm_card = self.build_watermark(right)
        self.none_card = ttk.Frame(right)
        self.text(ttk.Label(self.none_card, style='Muted.TLabel'), 'task.none').pack(pady=px(40))
        self.layout_tasks()

    def build_videos(self, parent):
        outer, f = self.card(parent, 'section.videos')
        buttons = ttk.Frame(f, style='Card.TFrame')   # packed first, at the bottom: the list shrinks, not the buttons
        buttons.pack(side='bottom', fill='x', pady=(self.px(8), 0))
        frame = tk.Frame(f, bg=BORDER, padx=1, pady=1)
        frame.pack(fill='both', expand=True)
        self.list_frame = frame
        self.tree = ttk.Treeview(frame, columns=('file', 'duration', 'status'), show='headings', selectmode='extended',
                                 height=4)
        for c in self.tree['columns']:
            self.tree.column(c, stretch=(c == 'file'), anchor='w', minwidth=self.px(40))
        self.tree.pack(fill='both', expand=True)
        self.tree.bind('<<TreeviewSelect>>', lambda e: self.selection_changed())
        self.tree.bind('<Delete>', lambda e: self.remove_selected())
        self.tree.tag_configure('mismatch', foreground=ERROR)
        self.drop_hint = tk.Label(frame, bg=PALETTE['panel'], fg=MUTED, disabledforeground=PALETTE['disabled'],
                                  cursor='hand2', wraplength=self.px(300))
        self.text(self.drop_hint, 'videos.drop')
        self.drop_hint.bind('<Button-1>', lambda e: self.browse())
        self.add_btn = self.text(ttk.Button(buttons, command=self.browse, style='Small.TButton'), 'videos.add')
        self.remove_btn = self.text(ttk.Button(buttons, command=self.remove_selected, style='Small.TButton'),
                                    'videos.remove')
        self.clear_btn = self.text(ttk.Button(buttons, command=self.clear, style='Small.TButton'), 'videos.clear')
        for b in (self.add_btn, self.remove_btn, self.clear_btn):
            b.pack(side='left', padx=(0, self.px(8)))
        return outer

    def build_batch(self, parent):
        outer, f = self.card(parent, 'section.batch')
        mode = self.settings.get('wm_batch')
        self.batch_mode = tk.StringVar(value='each' if mode == 'each' else 'reuse')
        self.batch_reuse = self.text(ttk.Radiobutton(f, variable=self.batch_mode, value='reuse',
                                                     style='Card.TRadiobutton', command=self.batch_changed),
                                     'batch.reuse')
        self.batch_reuse.pack(anchor='w')
        hint = self.text(ttk.Label(f, style='CardMuted.TLabel'), 'batch.reuse_hint')
        hint.pack(anchor='w', padx=(self.px(24), 0))
        self.batch_each = self.text(ttk.Radiobutton(f, variable=self.batch_mode, value='each',
                                                    style='Card.TRadiobutton', command=self.batch_changed),
                                    'batch.each')
        self.batch_each.pack(anchor='w', pady=(self.px(4), 0))
        return outer

    def build_output(self, parent):
        outer, f = self.card(parent, 'section.output')
        self.out_mode = tk.StringVar(value='folder' if self.settings.get('output_mode') == 'folder' else 'beside')
        self.out_beside = self.text(ttk.Radiobutton(f, variable=self.out_mode, value='beside', style='Card.TRadiobutton',
                                                    command=self.refresh_list), 'output.beside')
        self.out_beside.pack(anchor='w')
        row = ttk.Frame(f, style='Card.TFrame')
        row.pack(fill='x', pady=(self.px(2), 0))
        self.out_folder = self.text(ttk.Radiobutton(row, variable=self.out_mode, value='folder',
                                                    style='Card.TRadiobutton', command=self.refresh_list),
                                    'output.folder')
        self.out_folder.pack(side='left')
        self.browse_btn = self.text(ttk.Button(row, command=self.pick_folder, style='Small.TButton'), 'output.browse')
        self.browse_btn.pack(side='right')
        self.folder_var = tk.StringVar(value=self.settings.get('output_folder', ''))
        self.folder_box = ttk.Entry(f, textvariable=self.folder_var)
        self.folder_box.pack(fill='x', pady=(self.px(4), 0))
        self.folder_var.trace_add('write', lambda *a: self.folder_typed())
        self.out_name = ttk.Label(f, style='CardStrong.TLabel', justify='left')
        self.out_name.pack(fill='x', pady=(self.px(8), 0))
        self.out_contents = ttk.Label(f, style='CardMuted.TLabel', justify='left')
        self.out_contents.pack(fill='x')
        self.naming = self.text(ttk.Label(f, style='CardMuted.TLabel', justify='left'), 'output.naming')
        self.naming.pack(fill='x')
        for lbl in (self.out_name, self.out_contents, self.naming):
            lbl.configure(wraplength=self.px(380))
        return outer

    def build_progress(self, parent):
        outer, f = self.card(parent)
        head = ttk.Frame(f, style='Card.TFrame')
        head.pack(fill='x', pady=(0, self.px(6)))
        self.text(ttk.Label(head, style='CardHeading.TLabel'), 'section.progress').pack(side='left')
        self.prog_head = ttk.Label(head, style='CardMuted.TLabel')
        self.prog_head.pack(side='left', padx=(self.px(8), 0))
        self.line_rows = {}
        for name in ('subs', 'wm', 'mux'):
            row = ttk.Frame(f, style='Card.TFrame')
            top = ttk.Frame(row, style='Card.TFrame')
            top.pack(fill='x')
            label = self.text(ttk.Label(top, style='CardStrong.TLabel', width=7), 'line.' + name)
            label.pack(side='left')
            status = ttk.Label(top, style='CardMuted.TLabel')
            status.pack(side='left')
            eta = ttk.Label(top, style='CardMuted.TLabel')
            eta.pack(side='right')
            bar = Bar(row, bg=PALETTE['panel']) if name != 'mux' else None
            if bar:
                bar.pack(fill='x', pady=(self.px(2), self.px(4)))
            self.line_rows[name] = {'frame': row, 'status': status, 'eta': eta, 'bar': bar}
        self.lines_holder = f
        buttons = ttk.Frame(f, style='Card.TFrame')
        buttons.pack(fill='x', pady=(self.px(8), 0))   # the line rows are packed before it (layout_tasks)
        self.buttons_row = buttons
        self.start_btn = self.text(ttk.Button(buttons, style='Accent.TButton', command=self.start), 'btn.start')
        self.start_btn.pack(side='left')
        self.pause_btn = self.text(ttk.Button(buttons, command=self.pause, style='Small.TButton'), 'btn.pause')
        self.pause_btn.pack(side='left', padx=(self.px(8), 0))
        self.cancel_btn = self.text(ttk.Button(buttons, command=self.cancel, style='Small.TButton'), 'btn.cancel')
        self.cancel_btn.pack(side='left', padx=(self.px(8), 0))
        self.resume_hint = self.text(ttk.Label(f, style='CardMuted.TLabel', justify='left'), 'progress.resume_hint')
        self.resume_hint.configure(wraplength=self.px(380))
        return outer

    def build_subtitles(self, parent):
        outer, f = self.card(parent)
        self.text(ttk.Label(f, style='CardHeading.TLabel'), 'task.subs').pack(anchor='w', pady=(0, self.px(4)))
        grid = ttk.Frame(f, style='Card.TFrame')
        grid.pack(fill='x')
        half = (len(CODES) + 1) // 2  # the table as before, wrapped into two halves side by side
        for h in range(2):
            for i, key in enumerate(('subs.language', 'subs.font', 'subs.size')):
                self.text(ttk.Label(grid, style='CardMuted.TLabel'), key).grid(row=0, column=h * 4 + i, sticky='w',
                                                                                pady=(0, 2))
        families = sorted({n for n in tkfont.families(self.root) if not n.startswith('@')}, key=str.casefold)
        saved = self.settings.get('tracks') if isinstance(self.settings.get('tracks'), dict) else {}
        for i, code in enumerate(CODES):
            s = saved.get(code) if isinstance(saved.get(code), dict) else None
            row = {'code': code}
            row['var'] = tk.BooleanVar(value=bool(s.get('checked')) if s else code in ('original', 'en'))
            row['check'] = self.text(ttk.Checkbutton(grid, variable=row['var'], command=self.rows_changed,
                                                     style='Card.TCheckbutton'),
                                     'lang.' + code)
            font = (s or {}).get('font') or FONT_FOR.get(code, 'Arial')
            if font not in families:
                font = FONT_FOR.get(code, 'Arial') if FONT_FOR.get(code, 'Arial') in families else families[0]
            row['font'] = ttk.Combobox(grid, values=families, state='readonly', width=18, height=16)
            row['font'].set(font)
            row['size'] = ttk.Combobox(grid, width=6)
            row['size_value'] = str((s or {}).get('size', 'auto'))
            r, base = i % half + 1, (i // half) * 4
            row['check'].grid(row=r, column=base, sticky='w', padx=(0, self.px(8)), pady=1)
            row['font'].grid(row=r, column=base + 1, sticky='we', padx=(0, self.px(6)), pady=1)
            row['size'].grid(row=r, column=base + 2, sticky='we', pady=1)
            self.rows.append(row)
        grid.columnconfigure(1, weight=1)
        grid.columnconfigure(5, weight=1)
        grid.columnconfigure(3, minsize=self.px(24))

        d = ttk.Frame(f, style='Card.TFrame')
        d.pack(fill='x', pady=(self.px(8), 0))
        self.text(ttk.Label(d, style='Card.TLabel'), 'subs.default').pack(side='left', padx=(0, self.px(8)))
        self.default_box = ttk.Combobox(d, state='readonly', width=22)
        self.default_box.pack(side='left')
        self.default_codes = []
        self.default_box.bind('<<ComboboxSelected>>', lambda e: (self.save(), self.refresh_output_card()))
        self.settings_btn = self.text(ttk.Button(d, command=lambda: self.open_dialog(first=False),
                                                 style='Small.TButton'), 'btn.settings')
        self.settings_btn.pack(side='right')
        self.provider_label = ttk.Label(d, style='CardMuted.TLabel', justify='left')
        self.provider_label.pack(side='right', padx=(self.px(16), self.px(8)))
        # one job at a time, never saved: re-recognising costs a new translation
        self.subs_fresh = tk.BooleanVar(value=False)
        self.fresh_check = self.text(ttk.Checkbutton(f, variable=self.subs_fresh, style='Card.TCheckbutton'),
                                     'subs.fresh')
        self.fresh_check.pack(anchor='w', pady=(self.px(6), 0))
        self.subs_hint = self.text(ttk.Label(f, style='CardMuted.TLabel', justify='left'), 'subs.hint')
        self.subs_hint.pack(fill='x', pady=(self.px(4), 0))
        for lbl in (self.subs_hint, self.provider_label):
            lbl.configure(wraplength=self.px(440))
        self.subs_hint.bind('<Configure>', lambda e: self.subs_hint.configure(wraplength=max(150, e.width - 4)))
        return outer

    def build_watermark(self, parent):
        px = self.px
        outer, f = self.card(parent)
        head = ttk.Frame(f, style='Card.TFrame')
        head.pack(fill='x')
        self.text(ttk.Label(head, style='CardHeading.TLabel'), 'task.wm').pack(side='left')
        self.wm_info = ttk.Label(f, style='CardMuted.TLabel', justify='left')
        self.wm_info.pack(fill='x', pady=(px(2), px(6)))

        # bottom rows first (packed bottom-up) so the preview takes whatever height is left
        q = ttk.Frame(f, style='Card.TFrame')
        q.pack(side='bottom', fill='x', pady=(px(8), 0))
        self.text(ttk.Label(q, style='Card.TLabel'), 'wm.quality').pack(side='left', padx=(0, px(10)))
        quality = self.settings.get('wm_quality')
        self.wm_quality = tk.StringVar(value='size' if quality == 'size' else 'lossless')
        self.q_lossless = self.text(ttk.Radiobutton(q, variable=self.wm_quality, value='lossless',
                                                    style='Card.TRadiobutton', command=self.save), 'wm.q_lossless')
        self.q_lossless.pack(side='left', padx=(0, px(20)))
        self.q_size = self.text(ttk.Radiobutton(q, variable=self.wm_quality, value='size',
                                                style='Card.TRadiobutton', command=self.save), 'wm.q_size')
        self.q_size.pack(side='left')
        self.wm_logo = tk.BooleanVar(value=self.settings.get('wm_logo', True) is not False)
        self.logo_check = self.text(ttk.Checkbutton(q, variable=self.wm_logo, style='Card.TCheckbutton',
                                                    command=self.logo_changed), 'wm.logo')
        self.logo_check.pack(side='right')

        tools = ttk.Frame(f, style='Card.TFrame')
        tools.pack(side='bottom', fill='x', pady=(px(6), 0))
        self.add_box_btn = self.text(ttk.Button(tools, style='Toggle.TButton', command=self.toggle_draw), 'wm.add_box')
        self.del_box_btn = self.text(ttk.Button(tools, style='Small.TButton', command=self.delete_box), 'wm.delete_box')
        self.redetect_btn = self.text(ttk.Button(tools, style='Small.TButton', command=self.redetect), 'wm.redetect')
        self.next_btn = self.text(ttk.Button(tools, style='Small.TButton', command=self.next_change), 'wm.next_change')
        for b in (self.add_box_btn, self.del_box_btn, self.redetect_btn, self.next_btn):
            b.pack(side='left', padx=(0, px(6)))
        self.compare_btn = self.text(ttk.Button(tools, style='Toggle.TButton', command=self.toggle_compare),
                                     'wm.compare')
        self.compare_btn.pack(side='right')
        self.trial_btn = self.text(ttk.Button(tools, style='Accent.TButton', command=self.trial), 'wm.trial')
        self.trial_btn.pack(side='right', padx=(0, px(8)))

        times = ttk.Frame(f, style='Card.TFrame')
        times.pack(side='bottom', fill='x')
        self.t_start = ttk.Label(times, style='CardMuted.TLabel', text='0:00:00')
        self.t_start.pack(side='left')
        self.t_end = ttk.Label(times, style='CardMuted.TLabel')
        self.t_end.pack(side='right')
        self.t_now = ttk.Label(times, style='CardMuted.TLabel')
        self.t_now.pack()
        self.timeline = tk.Canvas(f, height=px(24), bg=PALETTE['panel'], highlightthickness=0, takefocus=1,
                                  cursor='hand2')
        self.timeline.pack(side='bottom', fill='x', pady=(px(6), 0))
        self.timeline.bind('<Configure>', lambda e: self.draw_timeline())
        self.timeline.bind('<Button-1>', self.timeline_press)
        self.timeline.bind('<B1-Motion>', self.timeline_press)
        self.timeline.bind('<ButtonRelease-1>', lambda e: self.fetch_frame())
        for key, step in (('<Left>', -1), ('<Right>', 1), ('<Shift-Left>', -10), ('<Shift-Right>', 10)):
            self.timeline.bind(key, lambda e, s=step: self.seek(self.t + s))
        self.timeline.bind('<FocusIn>', lambda e: self.draw_timeline())
        self.timeline.bind('<FocusOut>', lambda e: self.draw_timeline())

        self.canvas = tk.Canvas(f, bg='#111111', highlightthickness=1, highlightbackground=BORDER,
                                highlightcolor=ACCENT, takefocus=1)
        self.canvas.pack(fill='both', expand=True)
        self.canvas.bind('<Configure>', lambda e: self.canvas_resized())
        self.canvas.bind('<ButtonPress-1>', self.press)
        self.canvas.bind('<B1-Motion>', self.motion)
        self.canvas.bind('<ButtonRelease-1>', self.release)
        self.canvas.bind('<Motion>', self.hover)
        self.canvas.bind('<Delete>', lambda e: self.delete_box())
        self.canvas.bind('<BackSpace>', lambda e: self.delete_box())
        self.canvas.bind('<Escape>', lambda e: self.cancel_draw())
        self.widgets_for_test.update({'task_subs': self.task_subs, 'task_wm': self.task_wm,
                                      'add_box': self.add_box_btn, 'delete_box': self.del_box_btn,
                                      'redetect': self.redetect_btn, 'next_change': self.next_btn,
                                      'trial': self.trial_btn, 'compare': self.compare_btn,
                                      'q_lossless': self.q_lossless, 'q_size': self.q_size,
                                      'batch_reuse': self.batch_reuse, 'batch_each': self.batch_each,
                                      'pause': self.pause_btn, 'logo': self.logo_check})
        return outer

    # -------------------------------------------------------------- which sections show

    def tasks_changed(self):
        self.session_tasks = False  # the user chose: remember it
        self.layout_tasks()
        self.save()
        if self.do_wm.get():
            self.queue_detection()
            if self.preview is None and self.videos:
                self.show_video(self.selected_video() or self.videos[0])
        if self.do_subs.get() and not providers.summary():
            self.show_provider()

    def layout_tasks(self):
        subs, wm, px = self.do_subs.get(), self.do_wm.get(), self.px
        for w in (self.subs_card, self.wm_card, self.none_card):
            w.pack_forget()
        if subs:
            self.subs_card.pack(fill='x', pady=(0, px(12)) if wm else 0)
        if wm:
            self.wm_card.pack(fill='both', expand=True)
        if not (subs or wm):
            self.none_card.pack(fill='both', expand=True)
        if wm:
            self.batch_card.pack(side='bottom', fill='x', pady=(0, px(12)), before=self.output_card)
        else:
            self.batch_card.pack_forget()
        for name, row in self.line_rows.items():
            row['frame'].pack_forget()
        for name, on in (('subs', subs), ('wm', wm), ('mux', subs and wm)):
            if on:
                self.line_rows[name]['frame'].pack(fill='x', before=self.buttons_row)
        if wm:
            self.resume_hint.pack(fill='x', pady=(self.px(6), 0), after=self.buttons_row)
        else:
            self.resume_hint.pack_forget()
        self.refresh_list()
        self.refresh_lines()

    # -------------------------------------------------------------- language

    def switch_language(self):
        code = self.ui_var.get()
        if code == Strings.code:
            return
        for row in self.rows:  # read sizes with the old table, which still knows the old word for Auto
            row['size_value'] = self.size_value(row) or row['size'].get().strip()
        Strings.load(code)
        self.style()
        self.apply_language()
        self.save()

    def apply_language(self):
        self.root.title(T('app.title'))
        for widget, key, option in self.texts:
            widget.configure(**{option: T(key)})
        for c, k in (('file', 'col.file'), ('duration', 'col.duration'), ('status', 'col.status')):
            self.tree.heading(c, text=T(k))
        self.ui_var.set(Strings.code)
        for row in self.rows:
            value = row['size_value']
            row['size'].configure(values=[T('subs.auto')] + [str(n) for n in SIZE_CHOICES])
            row['size'].set(T('subs.auto') if value == 'auto' else value)
        self.refresh_defaults(self.default_code() or self.settings.get('default_language', 'en'))
        self.rows_enabled()
        self.show_gpu()
        self.show_provider()
        self.show_message(self.message_fn)
        self.refresh_list()
        self.refresh_wm()
        self.refresh_lines()

    # -------------------------------------------------------------- subtitle rows

    def size_value(self, row):
        text = row['size'].get().strip()
        if not text or text == T('subs.auto'):
            return 'auto'
        if text.isdigit() and 8 <= int(text) <= 144:
            return str(int(text))
        return None

    def rows_changed(self):
        self.rows_enabled()
        self.refresh_defaults(None)
        self.save()
        self.refresh_output_card()

    def rows_enabled(self):
        idle = self.worker is None
        for row in self.rows:
            row['check'].state(['!disabled'] if idle else ['disabled'])
            on = idle and row['var'].get()
            row['font'].state(['!disabled', 'readonly'] if on else ['disabled'])
            row['size'].state(['!disabled'] if on else ['disabled'])
        self.default_box.state(['!disabled', 'readonly'] if idle and self.default_codes else ['disabled'])

    def default_code(self):
        i = self.default_box.current()
        return self.default_codes[i] if 0 <= i < len(self.default_codes) else None

    def refresh_defaults(self, want):
        want = want or self.default_code()
        self.default_codes = [r['code'] for r in self.rows if r['var'].get()]
        self.default_box.configure(values=[T('lang.' + c) for c in self.default_codes])
        pick = want if want in self.default_codes else ('en' if 'en' in self.default_codes else
                                                        (self.default_codes[0] if self.default_codes else None))
        if pick:
            self.default_box.current(self.default_codes.index(pick))
        else:
            self.default_box.set('')

    # -------------------------------------------------------------- videos

    def browse(self):
        if self.worker:
            return
        files = filedialog.askopenfilenames(parent=self.root, title=T('videos.dialog_title'), filetypes=[
            (T('videos.filter_video'), ' '.join('*' + x for x in VIDEO_EXT)), (T('videos.filter_all'), '*.*')])
        if files:
            self.add_files(files)

    def add_files(self, items):
        if self.worker:
            return
        added = []
        for raw in items:
            try:
                full = os.path.abspath(raw)
            except (TypeError, ValueError):
                continue
            if os.path.isdir(full):
                candidates = sorted(os.path.join(full, n) for n in os.listdir(full)
                                    if n.lower().endswith(VIDEO_EXT))
            else:
                candidates = [full]
            for path in candidates:
                low = path.lower()
                if not os.path.isfile(path) or low.endswith('.tiro.mkv') or low.endswith('.clean.mp4'):
                    continue
                if any(os.path.normcase(v.source) == os.path.normcase(path) for v in self.videos):
                    continue
                v = Video(path)
                self.videos.append(v)
                added.append(v)
        self.refresh_list()
        if added and os.path.isfile(paths.PYTHON):
            self.probe(added)

    def probe(self, batch):
        def work():
            results = {}
            try:
                p = subprocess.run(worker_cmd('probe', *[v.source for v in batch]), capture_output=True,
                                   cwd=paths.APP, env=worker_env(), creationflags=NO_WINDOW, timeout=300)
                for line in p.stdout.decode('utf-8', 'replace').splitlines():
                    if line.startswith('{'):
                        ev = json.loads(line)
                        results[os.path.normcase(ev.get('video', ''))] = ev
            except Exception as e:
                append_log(f'probe failed: {e!r}')
            self.call(lambda: self.probed(batch, results))

        threading.Thread(target=work, daemon=True).start()

    def probed(self, batch, results):
        for v in batch:
            ev = results.get(os.path.normcase(v.source))
            if ev and ev.get('ok'):
                v.width, v.height = ev['width'], ev['height']
                v.auto_ass, v.auto_px = ev['ass_size'], ev['pixels']
                v.duration = float(ev.get('duration') or 0)
                if v.state == 'probing':
                    v.state = 'ready'
            elif v.state == 'probing':
                # the worker's own code (ffmpeg blocked or missing, or the video unreadable); no answer at all
                # means the check itself did not run, which says nothing about the video
                v.state, v.error = 'failed', (ev.get('code') or 'unreadable') if ev else 'unexpected'
                v.detail = ev.get('detail') if ev else None
                append_log(f'probe {v.source}: {v.error}' + (f': {v.detail}' if v.detail else ''))
        self.refresh_list()
        if self.do_wm.get():
            self.queue_detection()
            if self.preview is None:
                first = next((v for v in self.videos if v.state != 'failed'), None)
                if first:
                    self.show_video(first)
            elif self.preview in batch:
                self.show_video(self.preview)

    def remove_selected(self):
        if self.worker:
            return
        chosen = set(self.tree.selection())
        self.videos = [v for i, v in enumerate(self.videos) if str(i) not in chosen]
        self.forget_removed()
        self.refresh_list()

    def clear(self):
        if self.worker:
            return
        self.videos = []
        self.forget_removed()
        self.refresh_list()

    def forget_removed(self):
        if self.ref not in self.videos:
            self.ref = None
        if self.stop_video not in self.videos:
            self.stop_video = None
        if self.preview not in self.videos:
            self.show_video(self.videos[0] if self.videos else None)
        self.refresh_box_status()

    def selected_video(self):
        sel = self.tree.selection()
        if sel and int(sel[0]) < len(self.videos):
            return self.videos[int(sel[0])]
        return None

    def selection_changed(self):
        v = self.selected_video()
        if v is not None and v is not self.preview and self.do_wm.get():
            self.show_video(v)
        self.update_buttons()
        self.refresh_output_card()

    def output_for(self, v):
        stem = os.path.splitext(os.path.basename(v.source))[0]
        name = stem + ('.tiro.mkv' if self.do_subs.get() or not self.do_wm.get() else '.clean.mp4')
        folder = self.folder_var.get().strip()
        if self.out_mode.get() == 'folder' and folder:
            return os.path.join(folder, name)
        return os.path.join(os.path.dirname(v.source), name)

    def status_text(self, v):
        if v.state == 'running':
            if self.paused:
                return T('status.paused')
            subs, wm = v.lines.get('subs'), v.lines.get('wm')
            if subs is not None and wm is not None:
                return T('status.both', int(round(50 * (subs.get('progress', 0) + wm.get('progress', 0)))))
            if wm is not None:
                return T('status.inpainting', int(round(100 * wm.get('progress', 0))))
            if v.stage in ('transcribing', 'translating'):
                return T('status.' + v.stage, v.stage_pct)
            return T('status.' + (v.stage or 'waiting'))
        if v.state == 'ready' and self.do_wm.get() and v.box_status:
            if v.box_status == 'detecting':
                return T('wmstatus.detecting', v.det_pct)
            return T('wmstatus.' + v.box_status)
        return T('status.' + v.state)

    def refresh_list(self):
        selected = set(self.tree.selection())
        self.tree.delete(*self.tree.get_children())
        rows = []
        for i, v in enumerate(self.videos):
            if v.state not in ('done', 'running') and not self.worker:
                v.output = self.output_for(v)
            values = (os.path.basename(v.source), fmt_time(v.duration) if v.duration else T('auto.none'),
                      self.status_text(v))
            rows.append(values)
            tags = ('mismatch',) if v.state == 'ready' and self.do_wm.get() and v.box_status == 'mismatch' else ()
            self.tree.insert('', 'end', iid=str(i), values=values, tags=tags)
        keep = [i for i in selected if self.tree.exists(i)]
        if keep:
            self.tree.selection_set(keep)
        self.fit_columns(rows)
        if self.videos:
            self.drop_hint.place_forget()
        else:
            self.drop_hint.place(relx=0, rely=0, relwidth=1, relheight=1)
        self.update_buttons()
        self.refresh_output_card()

    def fit_columns(self, rows):
        """Duration and Status are as wide as their widest text, in the current language; File takes the rest."""
        body = tkfont.nametofont('TkDefaultFont')
        head = tkfont.Font(family=self.family, size=10)
        pad = self.px(18)
        statuses = [T('status.' + s) for s in ('waiting', 'probing', 'ready', 'muxing', 'done', 'failed',
                                                'cancelled', 'skipped', 'paused')]
        statuses += [T('status.transcribing', 100), T('status.translating', 100), T('status.inpainting', 100)]
        statuses += [T('wmstatus.' + s) for s in ('confirmed', 'match', 'mismatch', 'pending')]
        widths = {'duration': max([head.measure(T('col.duration')), body.measure('10:00:00')] +
                                  [body.measure(r[1]) for r in rows]) + pad,
                  'status': max([head.measure(T('col.status'))] + [body.measure(t) for t in statuses]) + pad}
        for c, w in widths.items():
            self.tree.column(c, width=w, minwidth=w, stretch=False)
        self.tree.column('file', width=self.px(160), minwidth=self.px(100), stretch=True)

    def refresh_output_card(self):
        """Bottom left: the file this run makes for the selected (or first) video, and what goes into it."""
        if not hasattr(self, 'out_name'):
            return
        v = self.selected_video() or (self.videos[0] if self.videos else None)
        subs, wm = self.do_subs.get(), self.do_wm.get()
        n = len([r for r in self.rows if r['var'].get()])
        if v is None:
            name = os.path.basename(self.output_for(Video('<' + T('output.video_name') + '>.mp4')))
        else:
            name = os.path.basename(v.output or self.output_for(v))
        self.out_name.configure(text=T('output.this', name) if (subs or wm) else '')
        key = 'output.contents_both' if subs and wm else ('output.contents_wm' if wm else 'output.contents_subs')
        self.out_contents.configure(text=T(key, n) if (subs or wm) else '')

    def update_buttons(self):
        idle = self.worker is None

        def st(b, on):
            b.state(['!disabled'] if on else ['disabled'])
            # Tk draws its own buttons; mirror the state to the widget's window so Windows (UI Automation,
            # screen readers) also sees it disabled and the OS stops delivering clicks to it.
            ctypes.windll.user32.EnableWindow(wt.HWND(b.winfo_id()), bool(on))
        tasks = self.do_subs.get() or self.do_wm.get()
        st(self.add_btn, idle)
        st(self.remove_btn, idle and bool(self.tree.selection()))
        st(self.clear_btn, idle and bool(self.videos))
        st(self.start_btn, idle and tasks and bool(self.videos) and os.path.isfile(paths.PYTHON) and
           self.gpu_state != 'none' and self.trial_job is None)
        st(self.pause_btn, not idle and not self.cancelling)
        st(self.cancel_btn, not idle and not self.cancelling)
        st(self.open_out_btn, self.output_target() is not None)
        st(self.open_log_btn, os.path.isfile(paths.log_file()))
        st(self.settings_btn, idle)
        for w in (self.task_subs, self.task_wm, self.out_beside, self.out_folder, self.folder_box, self.browse_btn,
                  self.batch_reuse, self.batch_each, self.q_lossless, self.q_size):
            st(w, idle)
        self.pause_btn.configure(text=T('btn.resume') if self.paused else T('btn.pause'))
        self.drop_hint.configure(state='normal' if idle else 'disabled')
        self.update_wm_buttons()

    def pick_folder(self):
        folder = filedialog.askdirectory(parent=self.root, title=T('output.pick_title'),
                                         initialdir=self.folder_var.get() or None)
        if folder:
            self.folder_var.set(os.path.normpath(folder))
            self.out_mode.set('folder')
            self.refresh_list()

    def folder_typed(self):
        if self.root.focus_get() is self.folder_box:
            self.out_mode.set('folder')
        self.refresh_list()

    # -------------------------------------------------------------- watermark: detection and batch status

    def queue_detection(self):
        """Detect watermarks on every listed video, one at a time, in list order (needs the probe's frame size)."""
        if self.detect_busy or not self.do_wm.get():
            return
        v = next((v for v in self.videos if v.det_state is None and v.state in ('ready', 'done') and v.width), None)
        if v is None:
            return
        self.detect_busy = True
        v.det_state, v.det_pct = 'running', 0
        self.refresh_box_status()
        prefix = os.path.join(paths.cache_dir(), 'wm', DETECT_CACHE, video_tag(v.source))
        os.makedirs(os.path.dirname(prefix), exist_ok=True)

        def work():
            result, error = None, None
            try:
                fresh = os.path.isfile(prefix + '.json') and os.path.isfile(prefix + '.pgm') and \
                    os.path.getmtime(prefix + '.json') >= os.path.getmtime(v.source)
                if not fresh:
                    for p in (prefix + '.json', prefix + '.pgm'):
                        if os.path.exists(p):
                            os.remove(p)
                    p = subprocess.Popen([paths.PYTHON, '-X', 'utf8', '-m', 'tiro_subs.wm', 'detect', '--video',
                                          v.source, '--out', prefix], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                         cwd=paths.APP, env=worker_env(), creationflags=NO_WINDOW)
                    for raw in p.stdout:
                        line = raw.decode('utf-8', 'replace').strip()
                        if line.startswith('{'):
                            ev = json.loads(line)
                            if ev.get('event') == 'detect_progress':
                                pct = int(ev['progress'] * 100)
                                self.call(lambda pct=pct: self.detect_progress(v, pct))
                    p.wait()
                with open(prefix + '.json', encoding='utf-8') as f:
                    result = json.load(f)
            except Exception as e:
                error = repr(e)
            self.call(lambda: self.detected(v, result, error))

        threading.Thread(target=work, daemon=True).start()

    def detect_progress(self, v, pct):
        v.det_pct = pct
        if v.box_status == 'detecting':
            self.refresh_list()
        if v is self.preview:
            self.refresh_wm()

    def detected(self, v, result, error):
        self.detect_busy = False
        if result is None:
            v.det_state = 'failed'
            append_log(f'watermark detection failed for {v.source}: {error}')
        else:
            v.det_state, v.det = 'done', result
            if v.boxes is None:
                kinds = {w['id']: w['kind'] for w in result.get('watermarks', [])}
                info = result.get('box_info') or [{}] * len(result['boxes'])
                v.boxes = [{'x': b[0], 'y': b[1], 'w': b[2], 'h': b[3], 'auto': True,
                            'logo': kinds.get(bi.get('wm')) == 'fixed'} for b, bi in zip(result['boxes'], info)]
        self.refresh_box_status()
        if v is self.preview:
            self.sel_box = -1
            self.show_video(v)
        self.queue_detection()
        if self.pending_start and not self.detect_busy and self.worker is None:
            self.pending_start = False
            self.start()

    def redetect(self):
        v = self.preview
        if v is None or self.worker or v.det_state == 'running':
            return
        prefix = os.path.join(paths.cache_dir(), 'wm', DETECT_CACHE, video_tag(v.source))
        for p in (prefix + '.json', prefix + '.pgm'):
            try:
                os.remove(p)
            except OSError:
                pass
        v.det_state, v.det, v.boxes, v.edited = None, None, None, False
        if v.box_status == 'confirmed':
            v.box_status = None
        if v is self.ref:
            self.ref = None
        self.sel_box = -1
        self.queue_detection()
        self.refresh_wm()

    def batch_changed(self):
        self.save()
        self.refresh_box_status()

    def base_video(self):
        """The video whose boxes the rest of a batch reuses: the confirmed first one, else the first in the list."""
        if self.ref in self.videos:
            return self.ref
        return next((v for v in self.videos if v.state != 'failed'), None)

    def refresh_box_status(self):
        base = self.base_video()
        reuse = self.batch_mode.get() == 'reuse'
        for v in self.videos:
            if v.box_status == 'confirmed':
                continue
            if v.det_state in (None, 'running'):
                v.box_status = 'detecting' if v.det_state == 'running' else None
            elif v.det_state == 'failed':
                v.box_status = 'pending'
            elif v.edited or not reuse or v is base or base is None or base.det is None or base.boxes is None:
                v.box_status = 'pending'
            else:
                # the first video's boxes as the user left them must all be found in v; v's extra detections are
                # what the user deleted on the first video and do not stop the batch
                from . import wm_engine
                confirmed = [(b['x'], b['y'], b['w'], b['h']) for b in base.boxes]
                same = bool(confirmed) and wm_engine.confirmed_found(
                    confirmed, base.det['boxes'], v.det['boxes'], base.det['size'], v.det['size'])
                v.box_status = 'match' if same else 'mismatch'
        self.refresh_list()
        self.refresh_wm()

    def shown_boxes(self, v):
        """The boxes the run will use for v: its own, or the confirmed first video's when they match."""
        if v is None:
            return []
        if v.box_status == 'match' and not v.edited and self.batch_mode.get() == 'reuse':
            base = self.base_video()
            if base is not None and base is not v and base.boxes is not None:
                return base.boxes
        return v.boxes or []

    def own_boxes(self, v):
        """Before an edit: a video showing the first video's boxes gets its own copy."""
        if v.boxes is None or (v.box_status == 'match' and not v.edited):
            v.boxes = [dict(b) for b in self.shown_boxes(v)]
        return v.boxes

    def boxes_edited(self, v):
        v.edited = True
        if v.box_status in ('match', 'mismatch'):
            v.box_status = 'pending'
        if v is self.ref:   # the reference changed: its mask is written again at the next start
            v.mask = None
        if v is self.base_video():
            self.refresh_box_status()   # the others are checked against the first video's boxes as they are now
        else:
            self.refresh_list()

    def logo_changed(self):
        self.save()
        for v in self.videos:
            v.mask = None
        self.refresh_wm()

    def removed_boxes(self, v):
        """The shown boxes the run removes: all of them, less the fixed logos when their tick is off."""
        keep_logo = hasattr(self, 'wm_logo') and not self.wm_logo.get()
        return [b for b in self.shown_boxes(v) if not (keep_logo and b.get('logo'))]

    def plan_layers(self, v, boxes):
        """For each box, v's own detection of it (the detected box with most overlap, at least half): a moving
        watermark's place is inpainted only in the frames it is shown in; a fixed one in every frame. Both carry the
        template the output is checked with afterwards. Boxes the detection does not know are inpainted always."""
        det = v.det or {}
        dboxes, info = det.get('boxes') or [], det.get('box_info') or []
        kinds = {w['id']: w['kind'] for w in det.get('watermarks', [])}
        layers = []
        for b in boxes:
            r = (b['x'], b['y'], b['w'], b['h'])
            best, at = 0.0, -1
            for j, d in enumerate(dboxes[:len(info)]):
                ix = max(0, min(r[0] + r[2], d[0] + d[2]) - max(r[0], d[0]))
                iy = max(0, min(r[1] + r[3], d[1] + d[3]) - max(r[1], d[1]))
                o = ix * iy / float(min(r[2] * r[3], d[2] * d[3]) or 1)
                if o > best:
                    best, at = o, j
            layer = {'box': list(r), 'frames': None}
            if at >= 0 and best >= 0.5:
                bi = info[at]
                layer.update(at=list(dboxes[at]), template=bi.get('template'))
                if kinds.get(bi.get('wm')) in ('moving', 'timed'):   # shown part of the time
                    layer['frames'] = bi.get('frames')
            layers.append(layer)
        return layers

    def mask_for(self, v):
        """Write the mask of v's removed boxes (untouched auto boxes keep the detected pixel shape) and, next to it,
        its plan (when each box is inpainted; see wm.py). Mask and plan are named after v itself, since the
        intervals are v's own even when the boxes are the first video's. Returns the mask's path."""
        from . import wm_engine
        boxes = self.removed_boxes(v)
        source = v
        if v.box_status == 'match' and not v.edited and boxes is not v.boxes:
            source = self.base_video()   # the first video's boxes, with its detected shapes
        W, H = source.det['size'] if source.det else (v.width, v.height)
        detected = None
        if source.det and os.path.isfile(source.det.get('mask_file', '')):
            detected = wm_engine.read_mask(source.det['mask_file'], W, H)
        mask = wm_engine.mask_from_boxes((W, H), boxes, detected)
        if not mask.any():
            return None
        folder = os.path.join(paths.cache_dir(), 'wm', 'masks')
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f'{video_tag(v.source)}-{wm_engine.mask_digest(mask)}.pgm')
        if not os.path.isfile(path):
            wm_engine.write_pgm(path + '.tmp', mask)
            os.replace(path + '.tmp', path)
        plan = os.path.splitext(path)[0] + '.plan.json'
        f = open(plan + '.tmp', 'w', encoding='utf-8')
        try:
            json.dump({'video': v.source, 'layers': self.plan_layers(v, boxes)}, f)
        finally:
            f.close()
        os.replace(plan + '.tmp', plan)
        return path

    # -------------------------------------------------------------- watermark: the preview

    def show_video(self, v):
        self.stop_compare()
        self.preview = v
        self.sel_box = -1
        self.drag = None
        self.frame_img = None
        if v is not None and v.duration:
            self.t = min(self.t, max(0.0, v.duration - 0.1))
            if v.det and v.det.get('times') and self.t == 0.0:
                self.t = 0.0
        else:
            self.t = 0.0
        self.refresh_wm()
        self.fetch_frame()

    def frame_size(self, v):
        if v is None:
            return None
        if v.det:
            return v.det['size']
        return (v.width, v.height) if v.width else None

    def view_rect(self):
        size = self.frame_size(self.preview)
        cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
        if not size or cw < 20 or ch < 20:
            return None
        W, H = size
        s = min((cw - 4) / W, (ch - 4) / H)
        w, h = max(1, int(W * s)), max(1, int(H * s))
        return (cw - w) // 2, (ch - h) // 2, w, h, s

    def canvas_resized(self):
        if getattr(self, '_resize_after', None):
            self.root.after_cancel(self._resize_after)
        self._resize_after = self.root.after(200, lambda: self.fetch_frame() if not self.compare else
                                             self.start_compare())
        self.draw_preview()

    def fetch_frame(self):
        v, r = self.preview, self.view_rect()
        self.draw_timeline()
        if v is None or r is None or v.state == 'probing':
            self.draw_preview()
            return
        self.frame_req += 1
        req, t, (x0, y0, w, h, s) = self.frame_req, self.t, r

        def work():
            data = None
            try:
                data = subprocess.run([paths.FFMPEG, '-v', 'error', '-nostdin', '-ss', f'{t:.3f}', '-i', v.source,
                                       '-map', '0:v:0', '-frames:v', '1', '-vf', f'scale={w}:{h}', '-f', 'image2pipe',
                                       '-vcodec', 'ppm', '-'], capture_output=True, creationflags=NO_WINDOW,
                                      timeout=60).stdout
            except Exception as e:
                append_log(f'preview frame failed: {e!r}')
            self.call(lambda: self.frame_ready(req, v, data, (w, h)))

        threading.Thread(target=work, daemon=True).start()

    def frame_ready(self, req, v, data, size):
        if req != self.frame_req or v is not self.preview:
            return
        try:
            self.frame_img = tk.PhotoImage(data=data) if data else None
        except tk.TclError:
            self.frame_img = None
        self.draw_preview()

    def draw_preview(self):
        c, px = self.canvas, self.px
        c.delete('all')
        cw, ch = c.winfo_width(), c.winfo_height()
        if self.compare:
            return self.draw_compare()
        v, r = self.preview, self.view_rect()
        if v is None or r is None:
            c.create_text(cw // 2, ch // 2, text=T('wm.pick'), fill=MUTED, font=(self.family, 10))
            return
        x0, y0, w, h, s = r
        if self.frame_img is not None and abs(self.frame_img.width() - w) <= 2:
            c.create_image(x0, y0, anchor='nw', image=self.frame_img)
        else:
            c.create_rectangle(x0, y0, x0 + w, y0 + h, fill='#161616', outline='')
        visible = self.visible_at(v, self.t)
        font = (self.family, 9)
        for i, b in enumerate(self.shown_boxes(v)):
            bx0, by0 = x0 + b['x'] * s, y0 + b['y'] * s
            bx1, by1 = bx0 + b['w'] * s, by0 + b['h'] * s
            sel = i == self.sel_box
            colour = ACCENT if sel else BOX_COLOUR
            kept = b.get('logo') and not self.wm_logo.get()
            dim = kept or (visible is not None and i < len(visible) and not visible[i] and b.get('auto'))
            c.create_rectangle(bx0, by0, bx1, by1, outline=colour, width=2, dash=() if sel else (5, 3),
                               stipple='gray50' if dim else '')
            label = T('wm.logo_box', i + 1) if b.get('logo') else T('wm.box', i + 1)
            label += (' · ' + T('wm.logo_kept') if kept else '') + (' · ' + T('wm.selected') if sel else '')
            ty = by0 - px(2) if by0 - px(18) >= y0 else by1 + px(16)
            tid = c.create_text(bx0 + px(5), ty, text=label, anchor='sw', fill='#111111' if not sel else '#FFFFFF',
                                font=font)
            bb = c.bbox(tid)
            rid = c.create_rectangle(bb[0] - px(4), bb[1] - px(1), bb[2] + px(4), bb[3] + px(1), fill=colour,
                                     outline='')
            c.tag_lower(rid, tid)
            for hx, hy in handles(bx0, by0, bx1, by1):
                k = px(4)
                c.create_rectangle(hx - k, hy - k, hx + k, hy + k, fill='#FFFFFF' if sel else colour,
                                   outline=colour if sel else '#111111')
        if self.drag and self.drag['mode'] == 'draw' and self.drag.get('rect'):
            a, b2 = self.drag['rect']
            c.create_rectangle(x0 + a[0] * s, y0 + a[1] * s, x0 + b2[0] * s, y0 + b2[1] * s, outline=ACCENT,
                               width=2, dash=(3, 2))
        if self.draw_mode:
            c.create_text(x0 + px(8), y0 + h - px(8), text=T('wm.draw_hint'), anchor='sw', fill='#FFFFFF',
                          font=font)

    def visible_at(self, v, t):
        det = v.det if v is not None else None
        if not det or not det.get('times') or v.edited or self.shown_boxes(v) is not v.boxes:
            return None
        times = det['times']
        i = min(range(len(times)), key=lambda k: abs(times[k] - t))
        return det['visible'][i]

    def to_video(self, ex, ey):
        r = self.view_rect()
        if r is None:
            return None
        x0, y0, w, h, s = r
        W, H = self.frame_size(self.preview)
        return min(max((ex - x0) / s, 0), W), min(max((ey - y0) / s, 0), H)

    def hit(self, ex, ey):
        """(box index, handle) under the pointer: handle is (hx, hy) in -1/0/1 for an edge or corner, None inside."""
        r = self.view_rect()
        if r is None:
            return None
        x0, y0, w, h, s = r
        boxes = self.shown_boxes(self.preview)
        order = ([self.sel_box] if 0 <= self.sel_box < len(boxes) else []) + \
            [i for i in range(len(boxes) - 1, -1, -1) if i != self.sel_box]
        k = self.px(7)
        for i in order:
            b = boxes[i]
            bx0, by0 = x0 + b['x'] * s, y0 + b['y'] * s
            bx1, by1 = bx0 + b['w'] * s, by0 + b['h'] * s
            for (hx, hy), (cx, cy) in zip(HANDLE_DIRS, handles(bx0, by0, bx1, by1)):
                if abs(ex - cx) <= k and abs(ey - cy) <= k:
                    return i, (hx, hy)
        for i in order:
            b = boxes[i]
            bx0, by0 = x0 + b['x'] * s, y0 + b['y'] * s
            if bx0 <= ex <= bx0 + b['w'] * s and by0 <= ey <= by0 + b['h'] * s:
                return i, None
        return None

    def editable(self):
        return self.worker is None and self.trial_job is None and self.preview is not None and \
            self.preview.det_state != 'running' and not self.compare and self.view_rect() is not None

    def hover(self, e):
        if not self.editable():
            self.canvas.configure(cursor='')
            return
        if self.draw_mode:
            self.canvas.configure(cursor='crosshair')
            return
        h = self.hit(e.x, e.y)
        cursor = ''
        if h is not None:
            cursor = 'fleur' if h[1] is None else CURSORS.get(h[1], 'sizing')
        self.canvas.configure(cursor=cursor)

    def press(self, e):
        self.canvas.focus_set()
        if not self.editable():
            return
        p = self.to_video(e.x, e.y)
        h = None if self.draw_mode else self.hit(e.x, e.y)
        if h is None:
            if self.draw_mode:
                self.drag = {'mode': 'draw', 'start': p, 'rect': None}
            else:
                self.sel_box = -1
                self.drag = None
            self.draw_preview()
            self.update_wm_buttons()
            return
        i, handle = h
        self.sel_box = i
        b = self.shown_boxes(self.preview)[i]
        self.drag = {'mode': 'move' if handle is None else 'resize', 'handle': handle, 'start': p, 'orig': dict(b),
                     'moved': False}
        self.draw_preview()
        self.update_wm_buttons()

    def motion(self, e):
        d = self.drag
        if not d or not self.editable():
            return
        p = self.to_video(e.x, e.y)
        W, H = self.frame_size(self.preview)
        dx, dy = p[0] - d['start'][0], p[1] - d['start'][1]
        if d['mode'] == 'draw':
            a = d['start']
            d['rect'] = ((min(a[0], p[0]), min(a[1], p[1])), (max(a[0], p[0]), max(a[1], p[1])))
            self.draw_preview()
            return
        if not d['moved'] and abs(dx) < 1 and abs(dy) < 1:
            return
        boxes = self.own_boxes(self.preview)
        b, o = boxes[self.sel_box], d['orig']
        if not d['moved']:
            d['moved'] = True
            b['auto'] = False
            self.boxes_edited(self.preview)
        minimum = 8
        if d['mode'] == 'move':
            b['x'] = int(round(min(max(o['x'] + dx, 0), W - o['w'])))
            b['y'] = int(round(min(max(o['y'] + dy, 0), H - o['h'])))
        else:
            hx, hy = d['handle']
            x0, y0, x1, y1 = o['x'], o['y'], o['x'] + o['w'], o['y'] + o['h']
            if hx < 0:
                x0 = min(max(0, o['x'] + dx), x1 - minimum)
            elif hx > 0:
                x1 = max(min(W, x1 + dx), x0 + minimum)
            if hy < 0:
                y0 = min(max(0, o['y'] + dy), y1 - minimum)
            elif hy > 0:
                y1 = max(min(H, y1 + dy), y0 + minimum)
            b.update(x=int(round(x0)), y=int(round(y0)), w=int(round(x1 - x0)), h=int(round(y1 - y0)))
        self.draw_preview()

    def release(self, e):
        d, self.drag = self.drag, None
        if d and d['mode'] == 'draw' and d.get('rect'):
            (x0, y0), (x1, y1) = d['rect']
            if x1 - x0 >= 8 and y1 - y0 >= 8:
                boxes = self.own_boxes(self.preview)
                boxes.append({'x': int(round(x0)), 'y': int(round(y0)), 'w': int(round(x1 - x0)),
                              'h': int(round(y1 - y0)), 'auto': False})
                self.sel_box = len(boxes) - 1
                self.boxes_edited(self.preview)
            self.draw_mode = False
        elif d and d.get('moved') and self.preview is self.base_video():
            self.refresh_box_status()   # a moved or resized box of the first video: check the others again
        self.draw_preview()
        self.refresh_wm()

    def toggle_draw(self):
        if not self.editable() and not self.draw_mode:
            return
        self.draw_mode = not self.draw_mode
        self.drag = None
        self.canvas.focus_set()
        self.update_wm_buttons()
        self.draw_preview()

    def cancel_draw(self):
        if self.draw_mode:
            self.toggle_draw()

    def delete_box(self):
        v = self.preview
        if not self.editable() or not (0 <= self.sel_box < len(self.shown_boxes(v))):
            return
        boxes = self.own_boxes(v)
        del boxes[self.sel_box]
        self.sel_box = -1
        self.boxes_edited(v)
        self.draw_preview()
        self.refresh_wm()

    # -------------------------------------------------------------- watermark: the timeline

    def draw_timeline(self):
        c, px = self.timeline, self.px
        c.delete('all')
        w, h = c.winfo_width(), c.winfo_height()
        v = self.preview
        dur = v.duration if v is not None else 0
        left, right, y = px(9), w - px(9), h // 2 + px(3)
        c.create_line(left, y, right, y, width=px(4), capstyle='round', fill=PALETTE['track'])
        if v is not None and v.det:
            for t in v.det.get('changes', []):   # where a watermark appears, disappears or moves
                x = left + (right - left) * t / max(dur, 0.001)
                c.create_line(x, y - px(9), x, y - px(4), width=px(2), fill=BOX_COLOUR)
        if dur:
            x = left + (right - left) * min(1.0, self.t / dur)
            c.create_line(left, y, x, y, width=px(4), capstyle='round', fill=ACCENT)
            try:
                focused = self.root.focus_get() is c
            except (KeyError, tk.TclError):   # focus inside a combobox's dropped list
                focused = False
            ring = PALETTE['text'] if focused else ACCENT
            c.create_oval(x - px(7), y - px(7), x + px(7), y + px(7), fill=ACCENT, outline=ring, width=2)
        self.t_now.configure(text=T('wm.now', fmt_time(self.t)) if dur else '')
        self.t_end.configure(text=fmt_time(dur) if dur else '')

    def timeline_press(self, e):
        v = self.preview
        if v is None or not v.duration or self.compare:
            return
        self.timeline.focus_set()
        left, right = self.px(9), self.timeline.winfo_width() - self.px(9)
        self.t = min(max((e.x - left) / max(1, right - left), 0.0), 1.0) * v.duration
        self.t = min(self.t, max(0.0, v.duration - 0.05))
        self.draw_timeline()

    def seek(self, t):
        v = self.preview
        if v is None or not v.duration or self.compare:
            return
        self.t = min(max(0.0, t), max(0.0, v.duration - 0.05))
        self.draw_timeline()
        if getattr(self, '_seek_after', None):
            self.root.after_cancel(self._seek_after)
        self._seek_after = self.root.after(150, self.fetch_frame)

    def next_change(self):
        v = self.preview
        if v is None or not v.det:
            return
        later = [t for t in v.det.get('changes', []) if t > self.t + 0.05]
        if not later:
            self.wm_note(lambda: T('wm.no_change'))
            return
        self.wm_note(None)
        self.seek(later[0])

    # -------------------------------------------------------------- watermark: 5-second trial and comparison

    def can_trial(self):
        v = self.preview
        return self.worker is None and self.trial_job is None and v is not None and v.duration > 0 and \
            v.det_state != 'running' and bool(self.shown_boxes(v)) and self.gpu_state != 'none'

    def trial(self):
        v = self.preview
        if not self.can_trial():
            return
        try:
            mask = self.mask_for(v)
        except Exception as e:
            append_log(f'trial mask failed: {e!r}')
            mask = None
        if not mask:
            return self.wm_note(lambda: T('msg.no_boxes', os.path.basename(v.source)))
        start = max(0.0, min(self.t, v.duration - 5.0))
        folder = os.path.join(paths.cache_dir(), 'wm', 'trial')
        os.makedirs(folder, exist_ok=True)
        for n in os.listdir(folder):
            if n.startswith('trial-') and n.endswith('.mp4'):
                try:
                    os.remove(os.path.join(folder, n))
                except OSError:
                    pass
        out = os.path.join(folder, f'trial-{datetime.datetime.now():%H%M%S%f}.mp4')
        cmd = [paths.PYTHON, '-X', 'utf8', '-m', 'tiro_subs.wm', 'inpaint', '--video', v.source, '--mask', mask,
               '--out', out, '--start', f'{start:.3f}', '--duration', '5', '--quality', self.wm_quality.get(),
               '--work', folder]
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=paths.APP,
                                    env=worker_env(), creationflags=NO_WINDOW)
            job = JobObject()
            job.add(proc)
        except Exception as e:
            return self.wm_note(lambda: T('wm.trial_failed', str(e)))
        self.trial_job = job
        self.trial_state = ('running', 0, start)
        self.stop_compare()
        self.update_buttons()
        self.refresh_wm()

        def work():
            result = None
            for raw in proc.stdout:
                line = raw.decode('utf-8', 'replace').strip()
                if not line.startswith('{'):
                    continue
                ev = json.loads(line)
                if ev.get('event') == 'wm_progress' and ev.get('total'):
                    pct = int(100 * ev['frame'] / ev['total'])
                    self.call(lambda pct=pct: self.trial_progress(pct))
                elif ev.get('event') in ('wm_done', 'wm_error'):
                    result = ev
            proc.wait()
            self.call(lambda: self.trial_done(v, start, out, result))

        threading.Thread(target=work, daemon=True).start()

    def trial_progress(self, pct):
        if self.trial_state and self.trial_state[0] == 'running':
            self.trial_state = ('running', pct, self.trial_state[2])
            self.refresh_wm()

    def trial_done(self, v, start, out, result):
        if self.trial_job:
            self.trial_job.close()
        self.trial_job = None
        ok = result is not None and result.get('event') == 'wm_done' and os.path.isfile(out)
        if not ok:
            detail = (result or {}).get('detail') or (result or {}).get('code') or T('err.unexpected')
            self.trial_state = ('failed', detail)
            append_log(f'trial failed: {detail}')
        else:
            self.trial_state = None
            v.trial = (start, out)
            if v is self.preview:
                self.start_compare()
            if result.get('residual'):
                append_log(f'trial: watermark still seen at {residual_times(result["residual"])}')
                self.update_buttons()
                return self.wm_note(lambda: T('wm.residual_trial', residual_times(result['residual'])))
        self.update_buttons()
        self.refresh_wm()

    def toggle_compare(self):
        if self.compare:
            self.stop_compare()
            self.fetch_frame()
        else:
            self.start_compare()
        self.update_wm_buttons()

    def start_compare(self):
        v = self.preview
        if v is None or not v.trial or not os.path.isfile(v.trial[1]):
            return
        start, out = v.trial
        cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
        W, H = self.frame_size(v)
        gap, top = self.px(8), self.px(24)
        s = min((cw - gap - 8) / 2 / W, (ch - top - 8) / H)
        w, h = max(2, int(W * s) // 2 * 2), max(2, int(H * s) // 2 * 2)
        self.compare = {'before': [], 'after': [], 'i': 0, 'size': (w, h), 'loading': True, 'start': start}
        token = self.compare
        self.draw_preview()

        def grab(path, seek):
            cmd = [paths.FFMPEG, '-v', 'error', '-nostdin'] + (['-ss', f'{seek:.3f}'] if seek is not None else []) + \
                  ['-i', path, '-map', '0:v:0', '-t', '5', '-vf', f'fps=8,scale={w}:{h}', '-f', 'image2pipe',
                   '-vcodec', 'ppm', '-']
            raw = subprocess.run(cmd, capture_output=True, creationflags=NO_WINDOW, timeout=120).stdout
            return split_ppm(raw)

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
        try:
            token['before'] = [tk.PhotoImage(data=d) for d in before[:n]]
            token['after'] = [tk.PhotoImage(data=d) for d in after[:n]]
        except tk.TclError:
            token['before'], token['after'] = [], []
        token['loading'] = False
        self.update_wm_buttons()
        self.play_compare(token)

    def play_compare(self, token):
        if self.compare is not token:
            return
        if token['before']:
            token['i'] = (token['i'] + 1) % len(token['before'])
        self.draw_preview()
        token['after_id'] = self.root.after(125, lambda: self.play_compare(token))

    def stop_compare(self):
        if self.compare and self.compare.get('after_id'):
            self.root.after_cancel(self.compare['after_id'])
        was = self.compare is not None
        self.compare = None
        if was:
            self.update_wm_buttons()

    def draw_compare(self):
        c, px = self.canvas, self.px
        cw, ch = c.winfo_width(), c.winfo_height()
        comp = self.compare
        w, h = comp['size']
        gap, top = px(8), px(24)
        x0 = (cw - 2 * w - gap) // 2
        y0 = top + max(0, (ch - top - h) // 2)
        for k, (key, label) in enumerate((('before', 'wm.before'), ('after', 'wm.after'))):
            x = x0 + k * (w + gap)
            frames = comp[key]
            if frames:
                c.create_image(x, y0, anchor='nw', image=frames[comp['i'] % len(frames)])
            else:
                c.create_rectangle(x, y0, x + w, y0 + h, fill='#161616', outline='')
            c.create_text(x, y0 - px(6), text=T(label), anchor='sw', fill=PALETTE['text'],
                          font=(self.family, 10, 'bold'))
        if comp['loading']:
            c.create_text(cw // 2, y0 + h // 2, text=T('wm.compare_loading'), fill=MUTED, font=(self.family, 10))
        else:
            t = comp['start'] + comp['i'] / 8.0
            c.create_text(x0 + 2 * w + gap, y0 - px(6), text=fmt_time(t), anchor='se', fill=MUTED,
                          font=(self.family, 9))

    def wm_note(self, make):
        """A one-off line under the 去水印 heading (replaces the box count until the next refresh_wm)."""
        self.wm_info_fn = make
        self.refresh_wm(keep_note=True)

    def refresh_wm(self, keep_note=False):
        if not hasattr(self, 'wm_info'):
            return
        if not keep_note:
            self.wm_info_fn = None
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
        self.wm_info.configure(text=text, style='CardError.TLabel' if error else 'CardMuted.TLabel')
        self.update_wm_buttons()
        self.draw_preview()
        self.draw_timeline()

    def update_wm_buttons(self):
        if not hasattr(self, 'trial_btn'):
            return
        v = self.preview
        edit = self.editable()

        def st(b, on):
            b.state(['!disabled'] if on else ['disabled'])
            ctypes.windll.user32.EnableWindow(wt.HWND(b.winfo_id()), bool(on))
        st(self.add_box_btn, edit)
        self.add_box_btn.state(['selected'] if self.draw_mode else ['!selected'])
        st(self.del_box_btn, edit and 0 <= self.sel_box < len(self.shown_boxes(v)))
        st(self.redetect_btn, self.worker is None and v is not None and v.det_state not in (None, 'running'))
        st(self.next_btn, v is not None and bool(v.det) and not self.compare)
        st(self.trial_btn, self.can_trial())
        has_trial = v is not None and bool(v.trial) and self.trial_job is None
        st(self.compare_btn, has_trial)
        self.compare_btn.state(['selected'] if self.compare else ['!selected'])

    # -------------------------------------------------------------- messages, GPU, provider

    def show_message(self, make):
        self.message_fn = make
        self.message.configure(text=T('msg.idle') if make is None else make())

    def check_gpu(self):
        def work():
            devices = None
            try:
                p = subprocess.run(worker_cmd('gpu'), capture_output=True, cwd=paths.APP, env=worker_env(),
                                   creationflags=NO_WINDOW, timeout=120)
                for line in p.stdout.decode('utf-8', 'replace').splitlines():
                    if line.startswith('{'):
                        devices = json.loads(line).get('devices')
            except Exception as e:
                append_log(f'GPU check failed: {e!r}')
            self.call(lambda: self.gpu_checked(devices))

        threading.Thread(target=work, daemon=True).start()

    def gpu_checked(self, devices):
        self.gpu_state = 'none' if not devices else 'ok'
        if self.gpu_state == 'none':
            append_log(f'no usable NVIDIA GPU (CUDA devices: {devices})')
        self.show_gpu()
        self.update_buttons()

    def show_gpu(self):
        if self.gpu_state == 'none':
            self.gpu_banner.configure(text=T('gpu.none'))
            if not self.gpu_banner.winfo_ismapped():
                self.gpu_banner.pack(fill='x', pady=(self.px(8), 0), before=self.body)
        elif self.gpu_banner.winfo_ismapped():
            self.gpu_banner.pack_forget()

    def show_provider(self):
        s = providers.summary()
        if s:
            self.provider_label.configure(text=T('key.found', T('provider.' + s['provider']), s['model'],
                                                 providers.mask(s['key_last4'])), style='CardMuted.TLabel')
        else:
            self.provider_label.configure(text=T('key.missing'), style='CardError.TLabel')

    def open_dialog(self, first):
        if self.dialog is not None or self.worker:
            return
        self.dialog = ProviderDialog(self, first)

    def dialog_closed(self, saved):
        self.dialog = None
        self.show_provider()
        if saved:
            self.show_message(lambda: T('msg.provider_saved'))

    # -------------------------------------------------------------- a job

    def retry(self, index):
        if self.cancelling or not 0 <= index < len(self.videos):
            return
        v = self.videos[index]
        if v.state != 'failed':
            return
        v.state = 'waiting'
        self.retries.append(v)
        self.refresh_list()
        if self.worker is None:
            self.start_retries()

    def start_retries(self):
        queued, self.retries = self.retries, []
        try:
            self.start(queued)
        finally:
            # Validation or launch may refuse Start. Don't strand a waiting row.
            for v in queued:
                if self.worker is None or v not in self.running:
                    v.state = 'failed'
            self.refresh_list()

    def start(self, queued=None):
        if self.worker or str(self.start_btn['state']) == 'disabled':
            return
        subs, wm = self.do_subs.get(), self.do_wm.get()
        if not (subs or wm):
            return self.show_message(lambda: T('msg.need_task'))
        if not self.videos:
            return self.show_message(lambda: T('msg.no_videos'))
        tracks = []
        if subs:
            for row in self.rows:
                if not row['var'].get():
                    continue
                size = self.size_value(row)
                if size is None:
                    name = T('lang.' + row['code'])
                    row['size'].focus_set()
                    return self.show_message(lambda: T('msg.bad_size', name))
                tracks.append({'language': row['code'], 'font': row['font'].get(),
                               'size': 'auto' if size == 'auto' else int(size)})
            if not tracks or not self.default_code():
                return self.show_message(lambda: T('msg.no_tracks'))
        if self.out_mode.get() == 'folder' and not os.path.isdir(self.folder_var.get().strip()):
            return self.show_message(lambda: T('msg.no_folder'))
        if subs and any(t['language'] != 'original' for t in tracks) and not providers.summary():
            self.show_message(lambda: T('msg.need_provider'))
            return self.open_dialog(first=False)
        self.save()
        todo = queued if queued is not None else [v for v in self.videos if v.state not in ('done', 'probing')]
        if not todo:
            return self.show_message(lambda: T('msg.nothing_to_do'))
        masks, stop = [], None
        if wm:
            self.queue_detection()
            if any(v.det_state in (None, 'running') for v in todo):
                self.pending_start = True
                return self.show_message(lambda: T('msg.wait_detect'))
            todo, masks, stop = self.plan_boxes(todo)
            if stop is not None and not todo:
                return self.ask_boxes(stop)
            if todo is None:
                return
        self.stop_video = stop
        self.stop_compare()
        self.draw_mode = False
        for v in todo:
            v.output = self.output_for(v)
            v.state, v.stage, v.progress, v.error, v.detail = 'waiting', None, 0.0, None, None
            v.lines = {}
        job = {'videos': [v.source for v in todo], 'outputs': [v.output for v in todo],
               'tasks': {'subtitles': subs, 'watermark': wm}}
        if subs:
            job.update({'tracks': tracks, 'default_language': self.default_code(),
                        'source_language': self.settings.get('source_language', 'auto'),
                        'workers': self.settings.get('workers', 6), 'fresh': bool(self.subs_fresh.get())})
        if wm:
            job['watermark'] = {'masks': masks, 'quality': self.wm_quality.get()}
        jobs = os.path.join(paths.cache_dir(), 'jobs')
        os.makedirs(jobs, exist_ok=True)
        self.job_file = os.path.join(jobs, f'job-{datetime.datetime.now():%Y%m%d-%H%M%S-%f}.json')
        with open(self.job_file, 'w', encoding='utf-8') as f:
            json.dump(job, f, ensure_ascii=False)
        self.running, self.current = todo, -1
        self.cancelling = self.job_finished = self.paused = False
        self.plan_note = None
        self.worker_errors = []
        self.job_started = datetime.datetime.now().timestamp()
        self.job_tasks = (subs, wm)
        try:
            self.worker = subprocess.Popen(worker_cmd('run', self.job_file), cwd=paths.APP, env=worker_env(),
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
            self.job = JobObject()
            self.job.add(self.worker)
            self.subs_fresh.set(False)  # this job re-recognises; the next one uses what it saved
        except Exception as e:
            self.worker = None
            reason = str(e)
            return self.show_message(lambda: T('err.unexpected') + ' ' + reason)
        proc = self.worker
        threading.Thread(target=self.read_events, args=(proc,), daemon=True).start()
        self.show_message(lambda: T('msg.running'))
        self.rows_enabled()
        self.refresh_list()
        self.refresh_wm()
        self.refresh_lines()

    def plan_boxes(self, todo):
        """Which videos this run takes, with their masks, and the video it stops at for the user to confirm.

        A video runs when its boxes are confirmed (or the user edited them), or, batch mode 'reuse', when its own
        detection matches the confirmed first video's. Otherwise it needs the user's eyes: if it is the video on
        screen and either the first of the run or one Tiro already stopped at, pressing Start confirms it; if not,
        the run takes the videos before it and stops there."""
        reuse = self.batch_mode.get() == 'reuse'
        take, masks = [], []
        for v in todo:
            ok = v.box_status == 'confirmed' or v.edited
            if not ok and reuse and v.box_status == 'match' and self.ref is not None and self.ref.mask:
                take.append(v)
                masks.append(self.ref.mask)
                continue
            if not ok:
                on_screen = v is self.preview
                ok = on_screen and (v is todo[0] and not take or v.asked)
            if not ok:
                return take, masks, v
            try:
                mask = self.mask_for(v)
            except Exception as e:
                append_log(f'mask failed for {v.source}: {e!r}')
                mask = None
            if not mask:
                self.show_video(v)
                self.select(v)
                self.show_message(lambda: T('msg.no_boxes', os.path.basename(v.source)))
                return None, None, None
            v.mask, v.box_status, v.asked = mask, 'confirmed', False
            if reuse and self.ref is None:
                self.ref = v
            take.append(v)
            masks.append(mask)
        return take, masks, None

    def ask_boxes(self, v):
        """Stop at v: show it, mark it, and ask the user to confirm its boxes."""
        self.stop_video = None
        v.asked = True
        self.select(v)
        if self.preview is not v:
            self.show_video(v)
        name = os.path.basename(v.source)
        if v.box_status == 'mismatch':
            self.show_message(lambda: T('msg.mismatch', name))
        else:
            self.show_message(lambda: T('msg.confirm_boxes', name))
        self.refresh_list()
        self.refresh_wm()

    def select(self, v):
        if v in self.videos:
            iid = str(self.videos.index(v))
            if self.tree.exists(iid):
                self.tree.selection_set(iid)
                self.tree.see(iid)

    def read_events(self, proc):
        from . import supervision
        failure = [None]
        def line_received(line, channel):
            if channel == 'stdout' and line.startswith('{'):
                self.call(lambda line=line: self.on_event(line))
            elif channel == 'stderr':
                self.worker_errors.append(line)
                del self.worker_errors[:-40]
        def fatal(line):
            try:
                ev = json.loads(line)
            except ValueError:
                return None
            if ev.get('event') == 'job_error':
                return supervision.ChildError('worker_error', str(ev.get('message', ev)))
            return None
        def progress(line):
            try:
                ev = json.loads(line)
            except ValueError:
                return supervision.network_progress(line)
            # Repeated identical status/log chatter is not work progress.
            if ev.get('event'):
                return (ev.get('event'), ev.get('index'), ev.get('stage'),
                        ev.get('current'), ev.get('frame'), ev.get('percent'),
                        ev.get('done'), ev.get('total'))
            return None
        try:
            supervision.run(None, on_line=line_received, fatal=fatal, progress=progress,
                            cancel=lambda: self.cancelling, process=proc, ownership=self.job)
        except Exception as exc:
            failure[0] = str(exc)
            self.worker_errors.append(str(exc))
        self.call(lambda: self.finish_job(proc, failure[0]))


    def on_event(self, line):
        try:
            ev = json.loads(line)
        except ValueError:
            return
        kind = ev.get('event')
        i = ev.get('index', -1)
        v = self.running[i] if isinstance(i, int) and 0 <= i < len(self.running) else None
        now = datetime.datetime.now().timestamp()
        if kind == 'file_start':
            self.current = i
            if v:
                v.state, v.stage, v.progress = 'running', 'waiting', 0.0
                subs, wm = self.job_tasks
                v.lines = {}
                if subs:
                    v.lines['subs'] = {'stage': 'waiting', 'progress': 0.0, 't0': now}
                if wm:
                    v.lines['wm'] = {'stage': 'waiting', 'progress': 0.0, 't0': now}
                if subs and wm:
                    v.lines['mux'] = {'stage': 'waiting'}
        elif kind == 'progress' and v:
            line_name = ev.get('line', 'subs')
            stage = ev.get('stage')
            v.state = 'running'
            ln = v.lines.setdefault(line_name, {'t0': now})
            if line_name == 'subs':
                v.stage = 'queue' if stage == 'waiting' else ('muxing' if stage == 'ready' else stage)
                v.stage_pct = int(round(float(ev.get('stage_progress') or 0) * 100))
                ln.update(stage=v.stage, pct=v.stage_pct, progress=float(ev.get('progress') or 0))
                if stage == 'muxing' and 'mux' in v.lines:
                    v.lines['mux']['stage'] = 'muxing'
            elif line_name == 'wm':
                ln['stage'] = stage
                if stage == 'inpainting':
                    ln.update(frame=ev.get('frame', 0), total=ev.get('total', 0), fps=ev.get('fps') or 0,
                              progress=float(ev.get('progress') or 0))
                elif stage == 'resuming':
                    ln['resumed'] = ev.get('frame', 0)
                elif stage == 'joining':
                    ln['progress'] = 1.0
            elif line_name == 'mux':
                ln['stage'] = stage
                if stage == 'waiting' and 'subs' in v.lines:
                    v.lines['subs'].update(stage='subs_ready', progress=1.0)
            parts = [v.lines[k].get('progress', 0.0) for k in ('subs', 'wm') if k in v.lines]
            v.progress = sum(parts) / len(parts) if parts else 0.0
        elif kind == 'plan' and v:
            self.plan_note = 'fallback' if ev.get('fallback') else ('sequential' if not ev.get('parallel') and
                                                                   not ev.get('picture_ready') else None)
        elif kind == 'file_done' and v:
            v.state, v.progress, v.output = 'done', 1.0, ev.get('output')
            for ln in v.lines.values():
                ln.update(stage='done', progress=1.0)
            self.last_output = v.output
        elif kind == 'file_error' and v:
            v.state, v.error, v.detail = 'failed', ev.get('code'), ev.get('detail')
        elif kind == 'job_error':
            for r in self.running:
                if r.state == 'waiting' and r not in self.retries:
                    r.state, r.error = 'failed', ev.get('code')
        elif kind == 'wm_residual' and v:
            v.residual = ev.get('layers') or []
            append_log(f'watermark still seen after removal in {v.source}: {residual_times(v.residual)}')
        elif kind == 'job_done':
            self.job_finished = True
            left = [r for r in self.running if getattr(r, 'residual', None)]
            if left:
                text = '\n'.join(T('wm.residual_file', os.path.basename(r.source), residual_times(r.residual))
                                  for r in left)
                self.root.after(50, lambda: messagebox.showwarning(T('app.title'), T('wm.residual', text),
                                                                  parent=self.root))
        self.refresh_list()
        self.refresh_lines()

    def refresh_lines(self):
        """The per-line rows of the progress card, for the current (or last) file of the run."""
        if not hasattr(self, 'line_rows'):
            return
        cur = self.running[self.current] if 0 <= self.current < len(self.running) else None
        n = len(self.running)
        if cur is not None:
            shown = self.running.index(cur) + 1
            self.prog_head.configure(text='· ' + T('progress.header', os.path.basename(cur.source), shown, n))
        else:
            self.prog_head.configure(text='')
        lines = cur.lines if cur is not None else {}
        now = datetime.datetime.now().timestamp()
        for name, row in self.line_rows.items():
            ln = lines.get(name)
            status, eta, value = T('line.idle'), '', 0.0
            if ln is not None:
                stage = ln.get('stage')
                value = ln.get('progress', 0.0)
                if stage == 'done':
                    status = T('status.done')
                elif name == 'subs':
                    if stage == 'subs_ready':
                        status = T('line.subs_ready')
                    elif stage in ('transcribing', 'translating'):
                        status = T('status.' + stage, ln.get('pct', 0))
                    else:
                        status = T('status.' + (stage or 'waiting'))
                    elapsed = now - ln.get('t0', now)
                    if 0.05 < value < 1.0 and elapsed > 5:
                        eta = T('line.eta', fmt_eta(elapsed * (1 - value) / value))
                elif name == 'wm':
                    if stage == 'inpainting':
                        status = T('line.wm_frames', f"{ln.get('frame', 0):,}", f"{ln.get('total', 0):,}",
                                   f"{ln.get('fps', 0):.1f}")
                        if ln.get('fps') and ln.get('total'):
                            eta = T('line.eta', fmt_eta((ln['total'] - ln['frame']) / ln['fps']))
                    elif stage == 'resuming':
                        status = T('line.wm_resume', f"{ln.get('resumed', 0):,}")
                    elif stage == 'joining':
                        status = T('line.wm_join')
                    else:
                        status = T('status.waiting')
                else:
                    status = T('line.mux_run') if stage == 'muxing' else T('line.mux_wait')
                if self.paused and stage != 'done':
                    status = T('status.paused') + ' · ' + status
            if name == 'wm' and self.plan_note and ln is not None and ln.get('stage') in ('waiting', None):
                status = T('line.' + self.plan_note)
            row['status'].configure(text=status)
            row['eta'].configure(text=eta)
            if row['bar']:
                row['bar'].set(value)

    def pause(self):
        if not self.worker or self.cancelling:
            return
        try:
            self.job.suspend(not self.paused)
        except Exception as e:
            append_log(f'pause failed: {e!r}')
            return
        self.paused = not self.paused
        self.show_message(lambda: T('msg.paused') if self.paused else T('msg.running'))
        self.update_buttons()
        self.refresh_list()
        self.refresh_lines()

    def cancel(self):
        if not self.worker or self.cancelling:
            return
        self.cancelling = True
        for v in self.retries:
            v.state = 'failed'
        self.retries.clear()
        self.update_buttons()
        try:
            self.job.terminate()
        except Exception:
            pass

    def finish_job(self, proc, supervision_error=None):
        if self.worker is not proc:
            return
        code = proc.returncode
        self.worker = None
        self.paused = False
        if self.job:
            self.job.close()
            self.job = None
        self.remove_partials()
        try:
            os.remove(self.job_file)
        except OSError:
            pass
        retries = getattr(self, 'retries', ())
        batch = [v for v in self.running if v not in retries]
        stop = self.stop_video
        if self.cancelling:
            for r in batch:
                if r.state == 'running':
                    r.state = 'cancelled'
                elif r.state == 'waiting':
                    r.state = 'skipped'
            wm = self.job_tasks[1]
            self.show_message(lambda: T('msg.cancelled') + (' ' + T('msg.cancelled_wm') if wm else ''))
        else:
            crashed = not self.job_finished
            if crashed:
                for r in batch:
                    if r.state in ('running', 'waiting'):
                        r.state, r.error = 'failed', supervision_error or 'unexpected'
                append_log(f'worker exited with {code} before finishing; last stderr lines:\n' +
                           '\n'.join(self.worker_errors))
            self.show_message(lambda: self.summary(batch, crashed))
        cancelled, self.cancelling = self.cancelling, False
        self.rows_enabled()
        self.refresh_list()
        self.refresh_lines()
        self.refresh_wm()
        if retries and not cancelled:
            self.start_retries()
            if self.worker and stop is not None:
                self.stop_video = stop
                return
        if stop is not None and not cancelled and stop in self.videos:
            self.ask_boxes(stop)

    def summary(self, batch, crashed):
        ok = sum(v.state == 'done' for v in batch)
        failed = sum(v.state == 'failed' for v in batch)
        parts = [T('msg.worker_stopped')] if crashed else []
        parts.append(T('msg.done_all', ok) if not failed else T('msg.done_some', ok, failed))
        text = ' '.join(parts)
        for v in batch:
            if v.state == 'failed':
                text += '\n' + T('err.line', os.path.basename(v.source), T('err.' + (v.error or 'unexpected')))
        if failed or crashed:
            text += '\n' + T('msg.log', paths.log_file())
        return text

    def remove_partials(self):
        """A cancelled mux or join leaves ffmpeg's temporary .tiro-*.mkv / .tiro-*.part beside the output; Tiro made
        it, Tiro removes it. Inpainted segments in the cache are kept: the next run continues from them."""
        for folder in {os.path.dirname(r.output) for r in self.running if r.output}:
            try:
                for n in os.listdir(folder):
                    p = os.path.join(folder, n)
                    if n.startswith('.tiro-') and (n.endswith('.mkv') or n.endswith('.part')) and \
                            os.path.getctime(p) >= self.job_started - 2:
                        os.remove(p)
            except OSError:
                pass

    # -------------------------------------------------------------- misc

    def output_target(self):
        v = self.selected_video()
        if v and v.state == 'done' and v.output and os.path.isfile(v.output):
            return v.output
        if self.last_output and os.path.isfile(self.last_output):
            return self.last_output
        return None

    def open_output(self):
        target = self.output_target()
        if target:
            subprocess.Popen(['explorer.exe', '/select,', target])

    def open_log(self):
        if os.path.isfile(paths.log_file()):
            os.startfile(paths.log_file())

    def save(self):
        s = self.settings
        s['ui_language'] = Strings.code
        if self.rows:
            s['tracks'] = {r['code']: {'checked': bool(r['var'].get()), 'font': r['font'].get(),
                                       'size': (lambda v: 'auto' if v in (None, 'auto') else int(v))(self.size_value(r))}
                           for r in self.rows}
            if self.default_code():
                s['default_language'] = self.default_code()
            s['output_mode'] = self.out_mode.get()
            s['output_folder'] = self.folder_var.get().strip()
        if not self.session_tasks:
            s['tasks'] = {'subtitles': bool(self.do_subs.get()), 'watermark': bool(self.do_wm.get())}
        if hasattr(self, 'wm_quality'):
            s['wm_quality'] = self.wm_quality.get()
            s['wm_logo'] = bool(self.wm_logo.get())
            s['wm_batch'] = self.batch_mode.get()
        s.setdefault('source_language', 'auto')
        s.setdefault('workers', 6)
        try:
            save_settings(s)
        except OSError as e:
            append_log(f'could not save settings: {e}')

    def on_close(self):
        if self.worker:
            if not messagebox.askyesno(T('app.title'), T('msg.close_running'), parent=self.root):
                return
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
        self.root.destroy()

    def dump_state(self):
        """TIRO_TEST_STATE: widget states for automated checks (see the module docstring)."""
        widgets = {'add': self.add_btn, 'remove': self.remove_btn, 'clear': self.clear_btn, 'start': self.start_btn,
                   'cancel': self.cancel_btn, 'settings': self.settings_btn, 'lang_en': self.lang_en,
                   'lang_zh': self.lang_zh, 'open_log': self.open_log_btn, 'open_output': self.open_out_btn,
                   'browse': self.browse_btn}
        widgets.update(self.widgets_for_test)
        v = self.preview
        out = {'ts': round(datetime.datetime.now().timestamp(), 2), 'language': Strings.code, 'gpu': self.gpu_state, 'message': str(self.message['text']),
               'provider_label': str(self.provider_label['text']), 'dialog_open': self.dialog is not None,
               'rows': [self.tree.item(i, 'values') for i in self.tree.get_children()],
               'columns': {c: self.tree.column(c, 'width') for c in self.tree['columns']},
               'tree_hwnd': self.tree.winfo_id(), 'frame_hwnd': int(self.root.wm_frame(), 16), 'widgets': {},
               'tasks': {'subtitles': self.do_subs.get(), 'watermark': self.do_wm.get()},
               'sections': {'subtitles': bool(self.subs_card.winfo_ismapped()),
                            'watermark': bool(self.wm_card.winfo_ismapped()),
                            'batch': bool(self.batch_card.winfo_ismapped()),
                            'lines': [n for n, r in self.line_rows.items() if r['frame'].winfo_ismapped()]},
               'running': self.worker is not None, 'paused': self.paused,
               'wm': {'preview': v.source if v else None, 'time': round(self.t, 2), 'info': str(self.wm_info['text']),
                      'boxes': self.shown_boxes(v), 'selected': self.sel_box, 'view': self.view_rect(),
                      'canvas': [self.canvas.winfo_rootx(), self.canvas.winfo_rooty()],
                      'frame_shown': self.frame_img is not None, 'compare': bool(self.compare) and
                      not self.compare.get('loading') and bool(self.compare.get('before')),
                      'trial': (list(self.trial_state[:2]) if self.trial_state else None),
                      'det': [(os.path.basename(x.source), x.det_state, x.box_status) for x in self.videos]},
               'lines': {n: (str(r['status']['text']), str(r['eta']['text']),
                             round(r['bar'].value, 3) if r['bar'] else None) for n, r in self.line_rows.items()},
               'progress_head': str(self.prog_head['text']), 'output_card': [str(self.out_name['text']),
                                                                              str(self.out_contents['text'])]}
        for name, w in widgets.items():
            try:
                if not w.winfo_exists():
                    continue
                state = w.state() if hasattr(w, 'state') and callable(w.state) else ()
                out['widgets'][name] = {
                    'hwnd': w.winfo_id(), 'enabled': 'disabled' not in [str(x) for x in state],
                    'text': str(w.cget('text')) if 'text' in w.keys() else None, 'mapped': bool(w.winfo_ismapped()),
                    'x': w.winfo_rootx(), 'y': w.winfo_rooty(), 'w': w.winfo_width(), 'h': w.winfo_height()}
            except tk.TclError:
                pass
        path = os.environ['TIRO_TEST_STATE']
        try:
            with open(path + '.press', encoding='utf-8') as f:
                name = f.read().strip()
            os.remove(path + '.press')
            if name in widgets:
                widgets[name].invoke()
        except (OSError, tk.TclError):
            pass
        self.test_actions(path + '.do')
        try:
            with open(path + '.tmp', 'w', encoding='utf-8') as f:
                json.dump(out, f, ensure_ascii=False, indent=1)
            os.replace(path + '.tmp', path)
        except OSError:
            pass
        self.root.after(500, self.dump_state)

    def test_actions(self, path):
        """TIRO_TEST_STATE: <state>.do holds JSON lines of pointer and list actions, delivered as the same Tk events a
        mouse or keyboard makes: {"drag": [x0, y0, x1, y1]} on the preview (canvas pixels), {"key": "Delete"},
        {"select": index}, {"seek": seconds}."""
        try:
            with open(path, encoding='utf-8') as f:
                lines = [json.loads(x) for x in f if x.strip()]
            os.remove(path)
        except (OSError, ValueError):
            return
        c = self.canvas
        for a in lines:
            try:
                if 'drag' in a:
                    x0, y0, x1, y1 = a['drag']
                    c.event_generate('<Motion>', x=x0, y=y0)
                    c.event_generate('<ButtonPress-1>', x=x0, y=y0)
                    for k in range(1, 9):
                        c.event_generate('<B1-Motion>', x=int(x0 + (x1 - x0) * k / 8), y=int(y0 + (y1 - y0) * k / 8))
                    c.event_generate('<ButtonRelease-1>', x=x1, y=y1)
                elif 'tkclick' in a:
                    # a mouse click through the widget's own Tk bindings (pointer enters, presses, releases);
                    # on a private desktop Windows does not deliver posted clicks to ttk widgets
                    w = self.widgets_for_test[a['tkclick']]
                    x, y = w.winfo_width() // 2, w.winfo_height() // 2
                    w.event_generate('<Enter>', x=x, y=y)
                    w.event_generate('<ButtonPress-1>', x=x, y=y)
                    w.event_generate('<ButtonRelease-1>', x=x, y=y)
                    w.event_generate('<Leave>', x=x, y=y)
                elif 'click' in a:
                    x, y = a['click']
                    c.event_generate('<ButtonPress-1>', x=x, y=y)
                    c.event_generate('<ButtonRelease-1>', x=x, y=y)
                elif 'key' in a:
                    c.focus_force()
                    c.event_generate('<' + a['key'] + '>')
                elif 'select' in a:
                    self.tree.selection_set(str(a['select']))
                elif 'seek' in a:
                    self.seek(float(a['seek']))
                elif 'snap' in a:
                    self.test_snap(a['snap'])
                append_log(f'test action {a}')
            except tk.TclError as e:
                append_log(f'test action {a} failed: {e}')

    def test_snap(self, path):
        """{"snap": path}: the window as drawn, captured from its own thread after pending redraws have run, written
        as path.bgra (top-down BGRX) and path.json ([width, height]). An outside capture can catch Tk mid-redraw."""
        u32, g32 = ctypes.windll.user32, ctypes.windll.gdi32
        h = wt.HWND(int(self.root.wm_frame(), 16))
        # On a desktop nobody looks at, parts of the window surface go stale; repaint everything first (this is
        # Tk's own thread, so the WM_PAINTs are handled synchronously and Tk's redraws run in update()).
        pos = self.root.winfo_x(), self.root.winfo_y()   # a window reaching past the screen edge is clipped there
        self.root.geometry(f'+{pos[0]}+0')
        for _ in range(3):
            u32.RedrawWindow(h, None, None, 0x1 | 0x4 | 0x80 | 0x100)   # INVALIDATE | ERASE | ALLCHILDREN | UPDATENOW
            self.root.update()
        r = wt.RECT()
        u32.GetWindowRect(h, ctypes.byref(r))
        w, hh = r.right - r.left, r.bottom - r.top
        dc = u32.GetWindowDC(h)
        mdc = g32.CreateCompatibleDC(dc)
        bmp = g32.CreateCompatibleBitmap(dc, w, hh)
        old = g32.SelectObject(mdc, bmp)
        u32.PrintWindow(h, mdc, 0)
        hdr = (ctypes.c_uint32 * 10)(40, w, (-hh) & 0xFFFFFFFF, 1 | (32 << 16), 0, 0, 0, 0, 0, 0)
        buf = ctypes.create_string_buffer(w * hh * 4)
        g32.GetDIBits(mdc, bmp, 0, hh, buf, hdr, 0)
        g32.SelectObject(mdc, old)
        g32.DeleteObject(bmp)
        g32.DeleteDC(mdc)
        u32.ReleaseDC(h, dc)
        self.root.geometry(f'+{pos[0]}+{pos[1]}')
        with open(path + '.bgra', 'wb') as f:
            f.write(buf.raw)
        with open(path + '.json', 'w') as f:
            json.dump([w, hh], f)


def fmt_time(seconds):
    s = int(max(0, seconds))
    return f'{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}'


def fmt_eta(seconds):
    s = int(seconds + 0.5)
    if s < 60:
        return T('eta.sec', max(1, s))
    if s < 3600:
        return T('eta.min', (s + 59) // 60)
    return T('eta.hour', s // 3600, (s % 3600 + 59) // 60)


def residual_times(layers):
    """'0:10:00-0:10:30, 0:20:02' from the recheck's runs of seconds where a watermark is still shown."""
    runs = sorted(r for L in layers for r in (L.get('inside') or []) + (L.get('outside') or []))
    parts = [fmt_time(a) if b - a < 1 else f'{fmt_time(a)}-{fmt_time(b)}' for a, b in runs[:8]]
    return ', '.join(parts) + (' …' if len(runs) > 8 else '')


def video_tag(path):
    import hashlib
    stem = os.path.splitext(os.path.basename(path))[0]
    st = os.stat(path)
    key = f'{os.path.abspath(path).lower()}|{st.st_size}|{int(st.st_mtime)}'
    return f'{stem[:40].rstrip(" .")}-{hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]}'


def split_ppm(raw):
    """Frames of an ffmpeg image2pipe PPM stream, each as its own P6 file."""
    frames, i = [], 0
    while i < len(raw):
        parts, j = [], i
        while len(parts) < 4:   # magic, width, height, maxval, separated by whitespace
            while j < len(raw) and raw[j:j + 1].isspace():
                j += 1
            k = j
            while k < len(raw) and not raw[k:k + 1].isspace():
                k += 1
            parts.append(raw[j:k])
            j = k
        j += 1
        if parts[0] != b'P6':
            break
        size = int(parts[1]) * int(parts[2]) * 3
        if j + size > len(raw):
            break
        frames.append(raw[i:j + size])
        i = j + size
    return frames


BOX_COLOUR = '#F2C94C'   # a watermark box that is not selected
HANDLE_DIRS = [(-1, -1), (0, -1), (1, -1), (1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0)]
CURSORS = {(-1, -1): 'size_nw_se', (1, 1): 'size_nw_se', (1, -1): 'size_ne_sw', (-1, 1): 'size_ne_sw',
           (0, -1): 'sb_v_double_arrow', (0, 1): 'sb_v_double_arrow', (-1, 0): 'sb_h_double_arrow',
           (1, 0): 'sb_h_double_arrow'}


def handles(x0, y0, x1, y1):
    xm, ym = (x0 + x1) / 2, (y0 + y1) / 2
    return [(x0, y0), (xm, y0), (x1, y0), (x1, ym), (x1, y1), (xm, y1), (x0, y1), (x0, ym)]


def _windows_ui_is_chinese():
    try:
        return (ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF) == 0x04
    except Exception:
        return False


_crash_log = None  # kept open for the life of the process: faulthandler writes to its file descriptor


def enable_crash_log():
    """A native crash or Python fatal error dies before any logging, and Tiro.exe (pythonw) has no visible stderr.
    faulthandler writes the Python stacks of every thread to logs\\crash.log instead. Each start adds one line, so a
    trace can be matched to its run; past 1 MB the file is moved to crash.old.log."""
    global _crash_log
    import faulthandler
    path = os.path.join(os.path.dirname(paths.log_file()), 'crash.log')
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.isfile(path) and os.path.getsize(path) > 1 << 20:
            os.replace(path, path[:-4] + '.old.log')
        _crash_log = open(path, 'a', encoding='utf-8')
        _crash_log.write(f'{datetime.datetime.now():%Y-%m-%d %H:%M:%S} Tiro started (pid {os.getpid()})\n')
        _crash_log.flush()
        faulthandler.enable(file=_crash_log, all_threads=True)
    except OSError as e:
        append_log(f'crash log unavailable: {e!r}')


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    enable_crash_log()
    try:
        app = App([a for a in argv if not a.startswith('--')])
    except Exception:
        import traceback
        append_log('window failed to start:\n' + traceback.format_exc())
        raise
    app.root.mainloop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
