"""Offline regressions for shared selection and display-relative ASS styles."""
import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src' / 'subs'))
from tiro_subs import cli
from tiro_subs.ass import render_ass


class SubtitleDefaultsSizingTests(unittest.TestCase):
    def test_auto_boundary_and_manual_unchanged(self):
        for size in ('auto', 8, 36, 144):
            config = {'videos': [], 'tracks': [{'language': 'original', 'font': 'Arial', 'size': size}],
                      'default_language': 'original'}
            self.assertEqual(cli.validate_config(copy.deepcopy(config)), config)
        for size in (None, True, 36.5, '36', 'AUTO', 0, 145):
            with self.subTest(size=size), self.assertRaises(ValueError):
                cli.validate_config({'videos': [], 'tracks': [{'language': 'original', 'font': 'Arial', 'size': size}],
                                     'default_language': 'original'})

    def test_mux_rejects_ambiguous_selection_before_io(self):
        for defaults in ([], [False], [True, True], [False, False], [1]):
            with self.subTest(defaults=defaults), patch.object(cli, 'probe_streams') as probe:
                with self.assertRaises(ValueError):
                    cli.mux_tracks('missing.mkv', 'unused.mkv', [{'default': d} for d in defaults])
                probe.assert_not_called()

    def test_process_rejects_invalid_selection_before_pipeline(self):
        settings = dict(cli.DEFAULTS, subtitle_tracks=[{'language': 'ja', 'font': 'Arial', 'size': 36}],
                        default_subtitle='original')
        with patch.object(cli.pipeline, 'main') as pipeline:
            with self.assertRaises(ValueError):
                cli.process('missing.mp4', settings, 'unused.log')
            pipeline.assert_not_called()

    def test_auto_geometry_is_short_edge_relative(self):
        for width, height, sar, rotation, x, size in (
            (1280,720,1,0,1920,54), (1920,1080,1,0,1920,54), (3840,2160,1,0,1920,54),
            (1080,1920,1,0,608,30.38), (2560,1080,1,0,2560,54),
            (720,576,16/15,0,1440,54), (1920,1080,1,90,608,30.38)):
            with self.subTest(width=width,height=height,sar=sar,rotation=rotation):
                geometry = (width, height, sar, rotation)
                text = render_ass([], 'Arial', 'auto', geometry=geometry)
                self.assertIn(f'PlayResX: {x}\nPlayResY: 1080', text)
                self.assertIn(f'Style: Default,Arial,{size:g},', text)
                manual = render_ass([], 'Arial', 41, geometry=geometry)
                self.assertIn('Style: Default,Arial,41,', manual)
                self.assertIn(f'PlayResX: {x}\nPlayResY: 1080', manual)  # canvas follows the video in both modes

    def test_auto_requires_valid_geometry(self):
        for geometry in (None, (0,1080,1,0), (1920,1080,0,0), (1920,1080,1,45)):
            with self.subTest(geometry=geometry), self.assertRaises(ValueError):
                render_ass([], 'Arial', 'auto', geometry=geometry)

    def test_manual_canvas_requires_geometry(self):
        with self.assertRaises(ValueError):
            render_ass([], 'Arial', 41)

    def test_batch_resolves_auto_per_video_without_mutating_manual(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as temp:
            side = Path(temp) / 'side.json'
            side.write_text(json.dumps({'asr': {'language': 'en'}, 'segments': [], 'runs': [{}]}))
            settings = dict(cli.DEFAULTS, subtitle_tracks=[
                {'language': 'original', 'font': 'Arial', 'size': 'auto'},
                {'language': 'ja', 'font': 'Arial', 'size': 41}], default_subtitle='ja')
            before = copy.deepcopy(settings)
            rendered = []
            real_render = cli.render_ass
            def capture(*args, **kwargs):
                result = real_render(*args, **kwargs)
                rendered.append(result)
                return result
            from unittest.mock import mock_open
            with patch('tiro_subs.supervision.run', return_value=0), \
                 patch.object(cli.pipeline, 'Log', return_value=lambda *a: None), \
                 patch.object(cli, 'mux_tracks', return_value=(0, [])), \
                 patch.object(cli, 'render_ass', side_effect=capture), \
                 patch.object(cli, 'probe_geometry', side_effect=[(1920,1080,1,0), (1080,1920,1,0)]) as probe, \
                 patch('builtins.open', mock_open(read_data=side.read_text())):
                cli.process(str(Path(temp)/'wide.mp4'), settings, 'unused.log')
                cli.process(str(Path(temp)/'tall.mp4'), settings, 'unused.log')
            self.assertEqual(probe.call_count, 2)
            self.assertIn('Style: Default,Arial,54,', rendered[0])
            self.assertIn('Style: Default,Arial,30.38,', rendered[2])
            for index, x in ((1, 1920), (3, 608)):
                self.assertIn('Style: Default,Arial,41,', rendered[index])
                self.assertIn(f'PlayResX: {x}', rendered[index])
            self.assertEqual(settings, before)

    def test_manual_renderer_boundary(self):
        for size in (True, 7, 145, 36.0):
            with self.subTest(size=size), self.assertRaises(ValueError):
                render_ass([], 'Arial', size, geometry=(1920, 1080, 1, 0))

    def test_probe_display_geometry(self):
        for listing, expected in (
            ('Stream #0:0: Video: h264 (High) (avc1 / 0x31637661), yuv420p, 1920x1080 [SAR 1:1 DAR 16:9]', (1920,1080,1.,0.)),
            ('Stream #0:0: Video: h264, yuv420p, 720x576 [SAR 16:15 DAR 4:3]', (720,576,16/15,0.)),
            ('Stream #0:0: Video: h264, yuv420p, 1920x1080 [SAR 1:1 DAR 16:9]\n    displaymatrix: rotation of -90.00 degrees', (1920,1080,1.,270.))):
            with patch.object(cli.subprocess, 'run', return_value=type('Result', (), {'stderr': listing.encode()})()):
                self.assertEqual(cli.probe_geometry('fixture.mkv'), expected)


if __name__ == '__main__':
    unittest.main()
