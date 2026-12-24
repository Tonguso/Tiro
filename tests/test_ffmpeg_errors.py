"""When ffmpeg cannot start, Tiro says why (blocked by Windows, missing), never that the video is unreadable.
Run: python -m unittest discover -s tests -p test_ffmpeg_errors.py -v
"""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src' / 'subs'))
from tiro_subs import worker

# what CreateProcess raises when Smart App Control (an Application Control policy) blocks the program
BLOCKED = OSError(22, 'An Application Control policy has blocked this file', None, 4551)
MISSING = FileNotFoundError(2, 'The system cannot find the file specified', None, 2)


def texts(lang):
    out = {}
    for line in (ROOT / 'share' / 'lang' / f'{lang}.txt').read_text(encoding='utf-8-sig').splitlines():
        if ' = ' in line and not line.startswith('#'):
            key, value = line.split(' = ', 1)
            out[key.strip()] = value
    return out


def probe_events(raise_on_launch, ffmpeg=sys.executable):
    """worker.probe on one video with ffmpeg's launch replaced by the given error."""
    out = io.StringIO()
    with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {'TIRO_HOME': home}), \
            patch.object(worker, 'OUT', out), patch.object(worker.cli, 'FFMPEG', ffmpeg), \
            patch.object(worker.subprocess, 'run', side_effect=raise_on_launch):
        worker.probe(['C:\\videos\\sample.mp4'])
    return [json.loads(line) for line in out.getvalue().splitlines()]


class LaunchFailures(unittest.TestCase):
    def test_smart_app_control_block_is_reported_as_a_block(self):
        events = probe_events(BLOCKED)
        self.assertEqual(len(events), 1)
        self.assertFalse(events[0]['ok'])
        self.assertEqual(events[0]['code'], 'ffmpeg_blocked')
        self.assertIn('4551', events[0]['detail'])
        zh = texts('zh-Hans')['err.' + events[0]['code']]
        self.assertIn('ffmpeg 被 Windows 智能应用控制拦截', zh)
        self.assertNotIn('无法把这个文件当作视频读取', zh)

    def test_group_policy_block_is_a_block_too(self):
        events = probe_events(OSError(1260, 'blocked by group policy', None, 1260))
        self.assertEqual(events[0]['code'], 'ffmpeg_blocked')

    def test_ffmpeg_that_will_not_start_is_reported_as_missing(self):
        events = probe_events(MISSING)
        self.assertEqual(events[0]['code'], 'ffmpeg_missing')
        self.assertIn('找不到 ffmpeg', texts('zh-Hans')['err.ffmpeg_missing'])

    def test_absent_ffmpeg_file_is_missing_without_launching(self):
        def launched(*a, **k):
            raise AssertionError('must not launch a file that does not exist')
        events = probe_events(launched, ffmpeg=str(ROOT / 'no-such-ffmpeg.exe'))
        self.assertEqual(events[0]['code'], 'ffmpeg_missing')

    def test_other_launch_error_is_cannot_start(self):
        events = probe_events(OSError(13, 'Access is denied', None, 5))
        self.assertEqual(events[0]['code'], 'ffmpeg_cannot_start')

    def test_ffmpeg_crashing_on_version_is_cannot_start(self):
        crashed = subprocess.CompletedProcess([], 0xC0000135, b'', b'')
        events = probe_events(lambda *a, **k: crashed)
        self.assertEqual(events[0]['code'], 'ffmpeg_cannot_start')

    def test_block_during_a_job_is_classified_as_a_block(self):
        self.assertEqual(worker.classify(BLOCKED, ''), 'ffmpeg_blocked')

    def test_job_refused_with_the_real_reason(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as home:
            video = Path(home) / 'a.mp4'
            video.write_bytes(b'x')
            job = Path(home) / 'job.json'
            mask = Path(home) / 'm.pgm'
            mask.write_bytes(b'P5 2 2 255 ' + bytes(4))
            job.write_text(json.dumps({'videos': [str(video)], 'outputs': [str(Path(home) / 'a.tiro.mp4')],
                                       'tasks': {'subtitles': False, 'watermark': True},
                                       'watermark': {'masks': [str(mask)]}}), encoding='utf-8')
            with patch.dict(os.environ, {'TIRO_HOME': home}), patch.object(worker, 'OUT', out), \
                    patch.object(worker.cli, 'FFMPEG', sys.executable), \
                    patch.object(worker.subprocess, 'run', side_effect=BLOCKED):
                self.assertEqual(worker.run(str(job)), 1)
        events = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([e['event'] for e in events], ['job_error'])
        self.assertEqual(events[0]['code'], 'ffmpeg_blocked')

    def test_every_new_code_has_a_sentence_in_both_languages(self):
        for lang in ('zh-Hans', 'en'):
            for root in ('share',):
                text = (ROOT / root / 'lang' / f'{lang}.txt').read_text(encoding='utf-8-sig')
                for code in ('ffmpeg_blocked', 'ffmpeg_missing', 'ffmpeg_cannot_start'):
                    self.assertIn(f'err.{code} = ', text, f'{root}/{lang}')


class RealFfmpeg(unittest.TestCase):
    def test_bundled_ffmpeg_of_the_install_passes_the_check(self):
        import shutil
        ffmpeg = os.environ.get('TIRO_TEST_FFMPEG') or shutil.which('ffmpeg') or ''
        if not os.path.isfile(ffmpeg):
            self.skipTest('no installed Tiro')
        with patch.object(worker.cli, 'FFMPEG', ffmpeg):
            self.assertIsNone(worker.ffmpeg_problem())


if __name__ == '__main__':
    unittest.main()
