"""Regression for installed WebApp supervision completion signature and state cleanup."""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from tiro_subs import gui, webui


class WebFinishJob(unittest.TestCase):
    def test_supervision_error_reaches_base_and_settles_redo(self):
        proc = SimpleNamespace(returncode=3221226505)
        calls = []
        app = SimpleNamespace(worker=proc, settle_redo=lambda: calls.append('settled'))
        p = patch.object(gui.App, 'finish_job', side_effect=lambda *args: calls.append(args))
        p.start()
        try:
            webui.WebApp.finish_job(app, proc, 'native fail-fast')
        finally:
            p.stop()
        self.assertEqual(calls, [(app, proc, 'native fail-fast'), 'settled'])

    def test_native_crash_clears_running_and_marks_failure(self):
        proc = SimpleNamespace(returncode=3221226505)
        row = SimpleNamespace(state='running', error=None)
        waiting = SimpleNamespace(state='waiting', error=None)
        handle, job_file = tempfile.mkstemp(prefix='tiro-finish-regression-')
        os.close(handle)
        calls = []
        app = SimpleNamespace(worker=proc, paused=True, job=None,
            job_file=job_file, running=[row, waiting], stop_video=None,
            cancelling=False, job_finished=False, worker_errors=['native child fail-fast'],
            remove_partials=lambda: calls.append('partials'),
            show_message=lambda fn: calls.append('message'),
            rows_enabled=lambda: calls.append('enabled'),
            refresh_list=lambda: calls.append('list'),
            refresh_lines=lambda: calls.append('lines'),
            refresh_wm=lambda: calls.append('wm'),
            settle_redo=lambda: calls.append('settled'))
        p = patch.object(gui, 'append_log', side_effect=lambda s: calls.append(s))
        p.start()
        try:
            webui.WebApp.finish_job(app, proc, 'native fail-fast')
        finally:
            p.stop()
            if os.path.exists(job_file):
                os.remove(job_file)
        self.assertIsNone(app.worker)
        self.assertFalse(app.paused)
        self.assertEqual((row.state, waiting.state), ('failed', 'failed'))
        self.assertEqual(row.error, 'native fail-fast')
        self.assertIn('enabled', calls)
        self.assertEqual(calls[-1], 'settled')


if __name__ == '__main__':
    unittest.main(verbosity=2)
