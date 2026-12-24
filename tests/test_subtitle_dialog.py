"""Offline confirmation boundary and configuration tests; no subtitle API calls."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src' / 'subs'))
from tiro_subs import cli

CONFIG = {'videos': ['C:\\sample.mp4'], 'tracks': [
    {'language': 'original', 'font': 'Arial', 'size': 30},
    {'language': 'zh-Hans', 'font': 'Microsoft YaHei', 'size': 42},
    {'language': 'ja', 'font': 'Yu Gothic', 'size': 36}], 'default_language': 'zh-Hans'}


class DialogTests(unittest.TestCase):
    def test_configuration_validates_and_preserves_independent_styles(self):
        self.assertTrue(hasattr(cli, 'validate_config'), 'configuration validation not implemented')
        self.assertEqual(cli.validate_config(CONFIG), CONFIG)

    def test_invalid_configuration_rejected(self):
        self.assertTrue(hasattr(cli, 'validate_config'), 'configuration validation not implemented')
        import copy
        for edit in ('empty', 'font', 'size', 'duplicate', 'default', 'tag'):
            c = copy.deepcopy(CONFIG)
            if edit == 'empty': c['tracks'] = []
            if edit == 'font': c['tracks'][0]['font'] = 'Arial\nStyle: injected'
            if edit == 'size': c['tracks'][0]['size'] = 0
            if edit == 'duplicate': c['tracks'][1]['language'] = 'original'
            if edit == 'default': c['default_language'] = 'fr'
            if edit == 'tag': c['tracks'][1]['language'] = '../../ja'
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                cli.validate_config(c)

    def test_cancel_has_no_api_queue_log_cache_or_output(self):
        self.assertTrue(hasattr(cli, 'show_config'), 'configuration dialog not implemented')
        with tempfile.TemporaryDirectory() as d:
            before = list(Path(d).rglob('*'))
            with patch.dict(os.environ, {'TIRO_HOME': str(d)}), \
                 patch.object(cli, 'show_config', return_value=None), \
                 patch.object(cli.pipeline, 'main') as api_boundary, \
                 patch.object(cli, 'queue_lock') as queue, patch.object(cli, 'process') as process:
                self.assertEqual(cli.main(['--configure', 'C:\\sample.mp4']), 0)
                api_boundary.assert_not_called()
                process.assert_not_called()
                queue.assert_not_called()
            self.assertEqual(list(Path(d).rglob('*')), before)

    def test_confirm_only_then_submits_all_track_parameters(self):
        self.assertTrue(hasattr(cli, 'show_config'), 'configuration dialog not implemented')
        with tempfile.TemporaryDirectory() as d:
            media = Path(d) / 'sample.mp4'
            media.write_bytes(b'test')
            config = dict(CONFIG, videos=[str(media)])
            order = []
            def dialog(*args):
                order.append('confirm')
                return config
            def process(media, settings, log):
                order.append('submit')
                self.assertEqual(settings['subtitle_tracks'], CONFIG['tracks'])
                self.assertEqual(settings['default_subtitle'], 'zh-Hans')
            with patch.dict(os.environ, {'TIRO_HOME': str(d)}), \
                 patch.object(cli, 'show_config', side_effect=dialog), \
                 patch.object(cli, 'queue_lock', return_value=Mock()), \
                 patch.object(cli, 'process', side_effect=process):
                self.assertEqual(cli.main(['--configure', str(media)]), 0)
            self.assertEqual(order, ['confirm', 'submit'])


if __name__ == '__main__':
    unittest.main()
