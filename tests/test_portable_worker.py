"""The portable window's back end: events, error codes, key location, automatic size.
Run: python -m unittest discover -s tests -p test_portable_worker.py -v
"""
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src' / 'subs'))
from tiro_subs import cli, pipeline, worker
from tiro_subs.ass import render_ass

from tiro_subs import paths
FFMPEG = shutil.which('ffmpeg') or paths.FFMPEG


def capture(fn, *args):
    out = io.StringIO()
    with patch.object(worker, 'OUT', out):
        fn(*args)
    return [json.loads(line) for line in out.getvalue().splitlines()]


class ProgressEvents(unittest.TestCase):
    def feed(self, lines, targets=1):
        out = io.StringIO()
        with patch.object(worker, 'OUT', out):
            p = worker.Progress(3, targets)
            for line in lines:
                p.write(line + '\n')
        return [json.loads(x) for x in out.getvalue().splitlines()]

    def test_stage_lines_become_monotonic_events(self):
        events = self.feed(['  Loading speech model 0%', '  Transcribing 0%', '  Transcribing 50%', '  Separating speakers 100%',
                            '  Reading the whole transcript 0%', '  Translating 40%  ($0.012)', '  Subtitles ready 100%',
                            '  Writing clip.tiro.mkv', 'unrelated line', '  done: x'])
        stages = [e['stage'] for e in events]
        self.assertEqual(stages, ['loading', 'transcribing', 'transcribing', 'speakers', 'context', 'translating', 'ready', 'muxing'])
        shares = [e['progress'] for e in events]
        self.assertEqual(shares, sorted(shares))
        self.assertEqual(events[2]['stage_progress'], 0.5)
        self.assertEqual(events[5]['stage_progress'], 0.4)
        self.assertTrue(all(e['index'] == 3 for e in events))
        self.assertLessEqual(max(shares), 0.97)

    def test_two_targets_split_the_file(self):
        events = self.feed(['  Subtitles ready 100%', '  Translating 50%', '  Subtitles ready 100%'], targets=2)
        shares = [e['progress'] for e in events]
        self.assertEqual(shares[0], 0.5)
        self.assertAlmostEqual(shares[1], (1 + 0.65 + 0.35 * 0.5) / 2, places=2)
        self.assertEqual(shares[2], 0.95)


class ErrorCodes(unittest.TestCase):
    def test_codes(self):
        cases = [(FileExistsError('Output exists; x'), 'output_exists'),
                 (RuntimeError('Subtitle step failed (3); see log'), 'no_key'),
                 (RuntimeError('Subtitle step failed (4); see log'), 'translation_failed'),
                 (RuntimeError('Subtitle step failed (2); see log'), 'not_a_file'),
                 (RuntimeError('Subtitle step failed (99); see log'), 'subtitle_failed'),
                 (RuntimeError('Subtitle step failed (5); see log'), 'no_gpu'),
                 (RuntimeError('Subtitle step failed (6); see log'), 'bad_key'),
                 (RuntimeError('Subtitle step failed (7); see log'), 'quota'),
                 (RuntimeError('Subtitle step failed (8); see log'), 'network'),
                 (RuntimeError('Subtitle step failed (9); see log'), 'model_not_found'),
                 (RuntimeError('ffmpeg could not decode audio: x'), 'no_audio'),
                 (ValueError('Could not determine video display dimensions'), 'unreadable'),
                 (RuntimeError('ffmpeg mux failed (exit 1)'), 'mux_failed'),
                 (PermissionError('denied'), 'no_permission'),
                 (ValueError('Invalid font name'), 'invalid_settings'),
                 (KeyError('x'), 'unexpected')]
        for error, code in cases:
            self.assertEqual(worker.classify(error, 'log'), code, error)


class OldKeyFile(unittest.TestCase):
    def test_pipeline_reads_named_key_file_and_falls_back_to_data_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp, 'data'); data.mkdir()
            (data / 'api_keys.json').write_text('{"anthropic": "from-data"}', encoding='utf-8')
            named = Path(tmp, 'named.json'); named.write_text('{"anthropic": "from-named"}', encoding='utf-8')
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop('TIRO_API_KEY_FILE', None)
                self.assertEqual(pipeline.load_key(str(data)), 'from-data')
                os.environ['TIRO_API_KEY_FILE'] = str(named)
                self.assertEqual(pipeline.load_key(str(data)), 'from-named')
                os.environ['TIRO_API_KEY_FILE'] = str(Path(tmp, 'missing.json'))
                self.assertIsNone(pipeline.load_key(str(data)))

class AutoSize(unittest.TestCase):
    def test_reported_auto_size_matches_render_ass_for_landscape_portrait_and_rotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            cases = {'land': (1920, 1080, 0, (1920, 1080, 54.0, 54)),
                     'port': (1080, 1920, 0, (1080, 1920, 30.375, 54)),
                     'rot': (1280, 720, 90, (720, 1280, 30.375, 36))}
            cli.FFMPEG = FFMPEG
            for name, (w, h, rot, expected) in cases.items():
                path = Path(tmp, name + '.mp4')
                base = Path(tmp, name + '-base.mp4')
                subprocess.run([FFMPEG, '-v', 'error', '-f', 'lavfi', '-i', f'color=c=black:s={w}x{h}:r=2:d=1',
                                '-c:v', 'libx264', '-preset', 'ultrafast', '-y', str(base)], check=True)
                if rot:
                    subprocess.run([FFMPEG, '-v', 'error', '-display_rotation', str(rot), '-i', str(base), '-c', 'copy',
                                    '-y', str(path)], check=True)
                else:
                    base.rename(path)
                info = worker.auto_size(str(path))
                self.assertEqual((info['width'], info['height'], info['pixels']), (expected[0], expected[1], expected[3]), name)
                self.assertAlmostEqual(info['ass_size'], expected[2], delta=0.006)
                # independent: 5% of the shorter display edge, in display pixels
                self.assertEqual(info['pixels'], round(0.05 * min(info['width'], info['height'])))
                head = render_ass([], 'Arial', 'auto', geometry=cli.probe_geometry(str(path)))
                self.assertIn(f"PlayResX: {info['play_res'][0]}", head)
                self.assertIn(f",{info['ass_size']:g},", head)

    def test_probe_reports_unreadable_files_without_raising(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp, 'not-a-video.mp4'); bad.write_bytes(b'hello')
            cli.FFMPEG = FFMPEG
            events = capture(worker.probe, [str(bad)])
            self.assertEqual(events, [{'event': 'probe', 'video': str(bad), 'ok': False, 'code': 'unreadable',
                                       'detail': events[0]['detail']}])


if __name__ == '__main__':
    unittest.main()
