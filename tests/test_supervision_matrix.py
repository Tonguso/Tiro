"""Real child/process regression matrix, no GPU models or paid calls."""
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src' / 'subs'))
from tiro_subs import supervision
from tiro_subs.gui import JobObject


class SupervisionMatrix(unittest.TestCase):
    def run_child(self, source, **kwargs):
        return supervision.run([sys.executable, '-u', '-c', source], stall=0.4, **kwargs)

    def test_crash_and_recovery(self):
        self.assertRaises(supervision.ChildError, self.run_child, 'raise RuntimeError("injected crash")')
        self.assertEqual(self.run_child('print("recovery")'), 0)

    def test_silent_stall(self):
        start = time.monotonic()
        self.assertRaises(supervision.ChildError, self.run_child, 'import time;time.sleep(30)')
        self.assertLess(time.monotonic() - start, 8)

    def test_alive_fatal(self):
        def fatal(line):
            if line == 'FATAL':
                return supervision.ChildError('injected', line)
        start = time.monotonic()
        self.assertRaises(supervision.ChildError, self.run_child,
                          'import time;print("FATAL",flush=True);time.sleep(30)', fatal=fatal)
        self.assertLess(time.monotonic() - start, 8)

    def test_cancel_and_recovery(self):
        start = time.monotonic()
        self.assertRaises(supervision.ChildError, self.run_child, 'import time;time.sleep(30)',
                          cancel=lambda: time.monotonic() - start > 0.15)
        self.assertLess(time.monotonic() - start, 8)
        self.assertEqual(self.run_child('print("recovered")'), 0)

    def test_existing_process_consumer(self):
        proc = subprocess.Popen([sys.executable, '-u', '-c', 'print("consumer")'],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        owner = JobObject()
        owner.add(proc)
        lines = []
        code = supervision.run(None, process=proc, ownership=owner,
                               on_line=lambda line, channel: lines.append(line), stall=2)
        self.assertEqual(code, 0)
        self.assertIn('consumer', lines)

    def test_gpu_wrapper_normal(self):
        env = dict(os.environ)
        env['PYTHONPATH'] = str(Path(__file__).resolve().parents[1] / 'src' / 'subs')
        # Standard library module exercises the exact module wrapper without a model.
        result = supervision.run([sys.executable, '-u', '-m', 'timeit', '-n', '1', '-r', '1', 'pass'],
                                 gpu=True, env=env, stall=10)
        self.assertEqual(result, 0)

    def test_gui_failure_cancel_and_recovery(self):
        from types import SimpleNamespace
        from tiro_subs.gui import App
        old = os.environ.get('TIRO_STALL_SECONDS')
        os.environ['TIRO_STALL_SECONDS'] = '0.35'
        try:
            for source, cancelled, expected in [
                ('raise RuntimeError("crash")', False, 'failed'),
                ("import time,json;print(json.dumps(dict(event='job_error',message='injected fatal')),flush=True);time.sleep(30)", False, 'failed'),
                ('import time;time.sleep(30)', False, 'failed'),
                ('import time;time.sleep(30)', True, 'cancelled')]:
                proc = subprocess.Popen([sys.executable, '-u', '-c', source], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                owner = JobObject(); owner.add(proc)
                row = SimpleNamespace(state='running', error='', output='')
                app = SimpleNamespace(worker=proc, job=owner, worker_errors=[], cancelling=cancelled,
                    running=[row], paused=False, job_finished=False, job_file='nonexistent-test-job',
                    stop_video=None, job_tasks=(True, False), videos=[])
                app.call = lambda f: f()
                app.on_event = lambda line: None
                app.remove_partials = lambda: None
                app.show_message = lambda f: None
                app.rows_enabled = app.refresh_list = app.refresh_lines = app.refresh_wm = lambda: None
                app.finish_job = lambda p, error: App.finish_job(app, p, error)
                began = time.monotonic()
                App.read_events(app, proc)
                self.assertLess(time.monotonic() - began, 10)
                self.assertEqual(row.state, expected)
                self.assertIsNone(app.worker)
                self.assertIsNone(app.job)
                self.assertEqual(self.run_child('print("subsequent job")'), 0)
        finally:
            if old is None: os.environ.pop('TIRO_STALL_SECONDS', None)
            else: os.environ['TIRO_STALL_SECONDS'] = old

    def test_gpu_lifetime_exclusivity(self):
        import tempfile
        root = Path(tempfile.mkdtemp(prefix='tiro-lease-test-'))
        module = root / 'lease_fixture.py'
        module.write_text('import pathlib,sys,time\np=pathlib.Path(sys.argv[1]);p.write_text("entered");time.sleep(float(sys.argv[2]))\n')
        env = dict(os.environ)
        env['PYTHONPATH'] = str(root) + os.pathsep + str(Path(__file__).resolve().parents[1] / 'src' / 'subs')
        first = root / 'first'; second = root / 'second'
        bootstrap = f'import sys,runpy;sys.path.insert(0,{str(root)!r});sys.argv=["gpu_child","-m","lease_fixture"]+sys.argv[1:];runpy.run_module("tiro_subs.gpu_child",run_name="__main__")'
        command = [sys.executable, '-u', '-c', bootstrap]
        a = subprocess.Popen(command + [str(first), '30'], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        b = None
        try:
            deadline = time.monotonic() + 5
            while not first.exists() and time.monotonic() < deadline: time.sleep(.02)
            self.assertTrue(first.exists())
            b = subprocess.Popen(command + [str(second), '0'], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            time.sleep(.4)
            self.assertFalse(second.exists(), 'competing model entered while first owner was alive')
            a.kill(); a.wait(timeout=5)
            self.assertEqual(b.wait(timeout=5), 0, b.stderr.read().decode('utf-8', 'replace'))
            self.assertTrue(second.exists(), 'device not released after owner process exited')
        finally:
            for child in (a, b):
                if child and child.poll() is None: child.kill(); child.wait(timeout=5)
                if child and child.stderr: child.stderr.close()


if __name__ == '__main__':
    unittest.main()
