"""Deterministic consumer regressions; no models, API calls or real media required."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src' / 'subs'))
from tiro_subs import worker, paths


class WatermarkConsumer(unittest.TestCase):
    def test_fatal_from_live_child_reaches_runner_without_waiting_for_exit(self):
        # Removing the supervisor's fatal-event handling must fail this assertion.
        real_popen = subprocess.Popen
        children = []
        def start(*args, **kwargs):
            p = real_popen([sys.executable, '-u', '-c',
                'import json,time; print(json.dumps(dict(event="wm_error",code="cuda",detail="injected")),flush=True); time.sleep(2)'],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            children.append(p)
            return p
        start_time = time.monotonic()
        try:
            with_patch = patch.object(worker.subprocess, 'Popen', side_effect=start)
            with_patch.start()
            try:
                self.assertRaises(worker.WmError, worker.run_wm, 0, 'input.mp4', 'mask.pgm', 'out.mp4', 'balanced', lambda s: None)
            finally:
                with_patch.stop()
            self.assertLess(time.monotonic() - start_time, 1.5, 'fatal child output blocked consumer until child exit')
        finally:
            for p in children:
                if p.poll() is None:
                    p.kill()
                p.wait(timeout=3)


if __name__ == '__main__':
    unittest.main()
