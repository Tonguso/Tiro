"""Verify Tiro defaults to English UI and English default subtitle tracks on a fresh launch."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tiro_subs import cli, gui, paths, webui


ROOT = Path(__file__).resolve().parents[1]


class EnglishDefaultLanguageTests(unittest.TestCase):
    def test_fresh_launch_defaults_to_english_ui_and_english_subtitle_track_even_on_chinese_windows(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {'TIRO_HOME': home}), \
                patch.object(gui, '_windows_ui_is_chinese', return_value=True):
            app = webui.WebApp([], ['Arial', 'Segoe UI', 'Microsoft YaHei'])
            self.assertEqual(gui.Strings.code, 'en')
            self.assertEqual(gui.T('btn.start'), 'Start')
            ticked = [r['code'] for r in app.rows if r['var'].get()]
            self.assertEqual(ticked, ['original', 'en'])
            self.assertEqual(app.default_lang, 'en')

    def test_saved_language_preference_in_settings_json_is_preserved(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {'TIRO_HOME': home}):
            settings_path = Path(paths.settings_file())
            settings_path.parent.mkdir(parents=True, exist_ok=True)
            settings_path.write_text(json.dumps({
                'ui_language': 'zh-Hans',
                'default_language': 'zh-Hans',
                'tracks': {
                    'original': {'checked': True, 'font': 'Segoe UI', 'size': 'auto'},
                    'zh-Hans': {'checked': True, 'font': 'Microsoft YaHei', 'size': 'auto'},
                    'en': {'checked': False, 'font': 'Arial', 'size': 'auto'},
                },
            }), encoding='utf-8')
            app = webui.WebApp([], ['Arial', 'Segoe UI', 'Microsoft YaHei'])
            self.assertEqual(gui.Strings.code, 'zh-Hans')
            ticked = [r['code'] for r in app.rows if r['var'].get()]
            self.assertEqual(ticked, ['original', 'zh-Hans'])
            self.assertEqual(app.default_lang, 'zh-Hans')
        gui.Strings.load('en')

    def test_static_web_and_cli_defaults_are_english(self):
        html = (ROOT / 'src' / 'subs' / 'tiro_subs' / 'web' / 'index.html').read_text(encoding='utf-8')
        js = (ROOT / 'src' / 'subs' / 'tiro_subs' / 'web' / 'app.js').read_text(encoding='utf-8')
        self.assertIn('<html lang="en">', html)
        self.assertIn("STR = {code: 'en'", js)
        self.assertEqual(cli.DEFAULTS['target_language'], 'en')


if __name__ == '__main__':
    unittest.main()
