"""Offline output selection contract; no API or private video requests."""
import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src' / 'subs'))
from tiro_subs import cli


class OutputTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.media = self.root / 'input.mp4'
        self.media.write_bytes(b'original')
        self.out = self.root / 'chosen 名称.mkv'
        self.config = {'videos': [str(self.media)], 'outputs': [str(self.out)],
                       'tracks': [{'language': 'original', 'font': 'Arial', 'size': 30}],
                       'default_language': 'original'}

    def test_single_and_batch_output_selection_preserved(self):
        self.assertEqual(cli.validate_config(self.config)['outputs'], [str(self.out)])
        batch = copy.deepcopy(self.config)
        second = self.root / 'second.mp4'
        second.write_bytes(b'second')
        batch['videos'].append(str(second))
        batch['outputs'].append(str(self.root / 'second chosen.mkv'))
        self.assertEqual(cli.validate_output_paths(batch['videos'], batch['outputs']), batch['outputs'])
        self.assertFalse(self.out.exists())

    def test_reject_invalid_paths_before_settings_queue_or_api(self):
        existing = self.root / 'existing.mkv'
        existing.write_bytes(b'keep')
        for output in (str(existing), str(self.media), str(self.root / 'missing' / 'out.mkv'),
                       str(self.root / 'CON.mkv'), str(self.root / 'bad?.mkv'),
                       str(self.root / 'trailing .mkv '), str(self.root / 'wrong.mp4'), 'relative.mkv'):
            with self.subTest(output=output):
                config = dict(self.config, outputs=[output])
                with patch.object(cli, 'show_config', return_value=config), \
                     patch.object(cli, 'load_settings') as settings, \
                     patch.object(cli, 'queue_lock') as queue, patch.object(cli.pipeline, 'main') as api:
                    with self.assertRaises((ValueError, OSError)):
                        cli.main(['--configure', str(self.media)])
                    settings.assert_not_called(); queue.assert_not_called(); api.assert_not_called()
        self.assertEqual(existing.read_bytes(), b'keep')
        self.assertEqual(self.media.read_bytes(), b'original')

    def test_duplicate_and_count_and_unwritable(self):
        with self.assertRaises(ValueError):
            cli.validate_output_paths([str(self.media)] * 2, [str(self.out), str(self.out).upper()])
        with self.assertRaises(ValueError):
            cli.validate_output_paths([str(self.media)], [])
        with patch('tempfile.TemporaryFile', side_effect=PermissionError('denied')):
            with self.assertRaises(PermissionError):
                cli.validate_output_paths([str(self.media)], [str(self.out)])
        self.assertFalse(self.out.exists())

    def test_confirm_routes_selected_output_and_cancel_writes_nothing(self):
        with patch.object(cli, 'show_config', return_value=self.config), \
             patch.object(cli, 'load_settings', return_value=dict(cli.DEFAULTS)), \
             patch.object(cli, 'queue_lock', return_value=Mock()), patch.object(cli, 'process') as process:
            self.assertEqual(cli.main(['--configure', str(self.media)]), 0)
            self.assertEqual(process.call_args.kwargs['output'], str(self.out))
        before = sorted(p.name for p in self.root.iterdir())
        with patch.object(cli, 'show_config', return_value=None), \
             patch.object(cli, 'load_settings') as settings, patch.object(cli.pipeline, 'main') as api:
            self.assertEqual(cli.main(['--configure', str(self.media)]), 0)
            settings.assert_not_called(); api.assert_not_called()
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), before)

    def test_translation_failure_is_not_successful_output(self):
        from tiro_subs.supervision import ChildError
        with patch('tiro_subs.supervision.run', side_effect=ChildError('child_exit', 'Subtitle step failed: injected translation error')) as pipeline, \
             patch.object(cli, 'mux_tracks') as mux:
            with self.assertRaisesRegex(RuntimeError, 'Subtitle step failed'):
                cli.process(str(self.media), dict(cli.DEFAULTS), str(self.root / 'log'), output=str(self.out))
            self.assertEqual(pipeline.call_count, 1)
            mux.assert_not_called()
        self.assertFalse(self.out.exists())
        self.assertEqual(self.media.read_bytes(), b'original')

    def test_output_exists_race_rejected_before_subtitle_processing(self):
        self.out.write_bytes(b'existing')
        with patch.object(cli.pipeline, 'main') as api:
            with self.assertRaises(FileExistsError):
                cli.process(str(self.media), dict(cli.DEFAULTS), str(self.root / 'log'), output=str(self.out))
            api.assert_not_called()
        self.assertEqual(self.out.read_bytes(), b'existing')


if __name__ == '__main__':
    unittest.main()
