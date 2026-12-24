"""Bounded child supervision and cross-window device ownership. No model imports."""
import collections
import json
import os
import queue
import re
import subprocess
import tempfile
import threading
import time


class ChildError(RuntimeError):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code


def setting(name, default):
    value = float(os.environ.get(name, default))
    if value <= 0:
        raise ValueError(f'{name} must be positive')
    return value


class DeviceLease:
    # ponytail: one physical device (Tiro uses cuda:0); split by UUID when device selection is supported.
    def __init__(self):
        self.path = os.path.join(tempfile.gettempdir(), 'tiro-gpu-0.lock')
        self.file = None

    def acquire(self, cancel=None, waiting=None):
        import msvcrt
        self.file = open(self.path, 'a+b')
        # Windows denies reads of another process's locked byte.
        if os.fstat(self.file.fileno()).st_size == 0:
            self.file.write(b'0')
            self.file.flush()
        began = time.monotonic()
        try:
            while True:
                if os.path.exists(self.path + '.blocked'):
                    raise ChildError('gpu_cleanup_failed', 'GPU ownership is blocked after incomplete process cleanup. Close Tiro and resolve the recorded process/driver state before removing ' + self.path + '.blocked')
                if cancel and cancel():
                    raise ChildError('cancelled', 'Cancelled while waiting for GPU ownership')
                try:
                    self.file.seek(0)
                    msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
                    return
                except OSError:
                    if time.monotonic() - began > setting('TIRO_GPU_QUEUE_SECONDS', 21600):
                        raise ChildError('gpu_busy', 'Timed out waiting for the GPU owner; no GPU work was started')
                    if waiting:
                        waiting()
                    time.sleep(0.1)
        except BaseException:
            self.close()
            raise

    def block(self, detail):
        f = open(self.path + '.blocked', 'w', encoding='utf-8')
        try:
            f.write(detail)
        finally:
            f.close()

    def close(self):
        if self.file:
            self.file.close()
            self.file = None


def run(command, on_line=None, fatal=None, progress=None, cancel=None, gpu=False,
        cwd=None, env=None, stall=None, process=None, ownership=None):
    """Drain pipes off-thread; deadlines are measured from real stage/progress changes, not log chatter."""
    from .gui import JobObject
    lease = DeviceLease() if gpu else None
    owned = ownership
    proc = process
    messages = queue.Queue()
    tail = collections.deque(maxlen=20)
    last = time.monotonic()
    timeout = stall or setting('TIRO_STALL_SECONDS', 1800)
    result = None
    previous = None
    def read(stream, channel):
        try:
            for raw in stream:
                messages.put((channel, raw.decode('utf-8', 'replace').rstrip()))
        finally:
            stream.close()
            messages.put((channel, None))
    try:
        if lease:
            # The model process owns the lease, including when its parent exits.
            command = [command[0], '-u', '-m', 'tiro_subs.gpu_child'] + list(command[1:])
        if proc is None:
            owned = JobObject()
            proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            owned.add(proc)
        # Fail closed if the OS refused assignment: never run an unowned GPU workload.
        if proc.poll() is None and proc.pid not in owned.pids():
            raise ChildError('process_ownership_failed', f'Cannot supervise owned process {proc.pid}')
        for stream, channel in ((proc.stdout, 'stdout'), (proc.stderr, 'stderr')):
            threading.Thread(target=read, args=(stream, channel), daemon=True).start()
        ended = set()
        exited = None
        while True:
            if cancel and cancel():
                raise ChildError('cancelled', 'Job cancelled')
            try:
                channel, line = messages.get(timeout=0.05)
                if line is None:
                    ended.add(channel)
                else:
                    tail.append(line)
                    if fatal:
                        error = fatal(line)
                        if error:
                            raise error
                    if on_line:
                        on_line(line, channel)
                    signal = progress(line) if progress else None
                    if signal is not None and signal != previous:
                        previous, last = signal, time.monotonic()
            except queue.Empty:
                pass
            now = time.monotonic()
            if now - last > timeout:
                raise ChildError('stalled', f'No genuine work progress for {timeout:g}s; owned PID {proc.pid}; ' + ' | '.join(tail)[-1000:])
            rc = proc.poll()
            if rc is not None:
                exited = exited or now
                if len(ended) == 2 or now - exited > 1:
                    if rc:
                        raise ChildError('child_exit', f'Child exited {rc}: ' + ' | '.join(tail)[-1000:])
                    result = rc
                    break
    finally:
        # Never wait on pipe readers or model destructors. Only the assigned tree is touched.
        if owned:
            owned.terminate()
        if proc and proc.poll() is None:
            proc.kill()
        deadline = time.monotonic() + setting('TIRO_CLEANUP_SECONDS', 8)
        while owned and owned.pids() and time.monotonic() < deadline:
            time.sleep(0.05)
        survivors = owned.pids() if owned else []
        if owned:
            owned.close()
        if survivors:
            detail = f'Owned GPU/process tree did not exit: {survivors}. Resolve OS/driver state; automatic GPU scheduling is blocked.'
            if lease:
                lease.block(detail)
            if lease:
                lease.close()
            raise ChildError('gpu_cleanup_failed', detail)
        if lease:
            lease.close()
    return result


def network_progress(line):
    # Only a completed network attempt counts, not arbitrary stderr traffic.
    match = re.fullmatch(r'\d{4}-\d\d-\d\d \d\d:\d\d:\d\d api: network error \(\w+\), retry in \d+ s; attempt_ns=(\d+)', line)
    return ('network', match[1]) if match else None


def json_progress(line):
    try:
        event = json.loads(line)
    except (ValueError, TypeError):
        return network_progress(line) if isinstance(line, str) else None
    kind = event.get('event')
    if kind in ('wm_progress', 'wm_resume', 'wm_assemble', 'wm_done'):
        return (kind, event.get('frame'), event.get('frames_done'), event.get('frames'))
    return None
