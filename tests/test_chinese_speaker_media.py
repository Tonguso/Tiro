"""Cached real-MKV Chinese default/actor regression. No network or model load."""
import hashlib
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
from tiro_subs import cli, pipeline


class ChineseSpeakerMediaTests(unittest.TestCase):
    def test_chinese_default_orders_and_extracted_speaker_turns(self):
        fixture_env = os.environ.get('TIRO_SPEAKER_MEDIA_FIXTURE', '')
        fixture = Path(fixture_env) if fixture_env else None
        if not fixture or not fixture.is_file():
            self.skipTest('retained synthetic media fixture unavailable')
        retained = os.environ.get('TIRO_SCOPE13_MEDIA')
        with tempfile.TemporaryDirectory(prefix='tiro-chinese-') as temp:
            root = Path(retained or temp)
            root.mkdir(parents=True, exist_ok=True)
            for index, order in enumerate((['original', 'zh-Hans', 'ja'], ['ja', 'zh-Hans', 'original'])):
                folder = root / str(index)
                folder.mkdir(exist_ok=True)
                source = folder / 'input.mkv'
                shutil.copy2(fixture, source)
                original_hash = hashlib.sha256(source.read_bytes()).hexdigest()
                stem = source.stem
                cache = folder / 'cache' / (stem + '-' + hashlib.sha1(str(source).lower().encode()).hexdigest()[:10])
                cache.mkdir(parents=True, exist_ok=True)
                cues = [{'start': .1, 'end': .8, 'text': 'Hello there', 'speaker': 'A'},
                        {'start': .9, 'end': 1.8, 'text': 'Good day', 'speaker': 'B'}]
                side = {'version': pipeline.SIDECAR_VERSION, 'fingerprint': pipeline.fingerprint(str(source)),
                        'asr': {'language': 'en', 'complete': True, 'stats': {'audio_seconds': 2.0}}, 'segments': cues, 'runs': [],
                        'translations': {lang: {'model': 'fixture', 'complete': True, 'usage_total': {},
                                               'lines': {'0': '你好' if lang == 'zh-Hans' else 'こんにちは',
                                                         '1': '日安' if lang == 'zh-Hans' else '良い一日を'}}
                                         for lang in ['zh-Hans', 'ja']}}
                (cache / 'input.tiro.json').write_text(json.dumps(side, ensure_ascii=False), encoding='utf8')
                config = {'videos': [str(source)], 'tracks': [{'language': lang, 'font': 'Microsoft YaHei', 'size': 'auto'} for lang in order],
                          'default_language': 'zh-Hans'}
                (folder / 'selection.json').write_text(json.dumps(config, ensure_ascii=False), encoding='utf8')
                serialized = cli.validate_config(json.loads((folder / 'selection.json').read_text(encoding='utf8')))
                settings = dict(cli.DEFAULTS, model='fixture', subtitle_tracks=serialized['tracks'], default_subtitle=serialized['default_language'])
                output = folder / 'output.mkv'
                self.assertFalse(output.exists(), 'Use a fresh evidence directory; do not overwrite unknown outputs')
                with patch.dict(os.environ, {'TIRO_HOME': str(folder)}), patch.object(cli, 'FFMPEG', shutil.which('ffmpeg')), patch.object(pipeline, 'load_key', side_effect=AssertionError('offline only')):
                    cli.process(str(source), settings, str(folder / 'process.log'), str(output))
                probe = subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(output)])
                (folder / 'ffprobe.json').write_bytes(probe)
                subs = [s for s in json.loads(probe)['streams'] if s['codec_type'] == 'subtitle']
                self.assertEqual(sum(s['disposition']['default'] for s in subs), 1)
                chosen = next(s for s in subs if s['disposition']['default'])
                self.assertEqual(chosen['tags']['language'], 'chi')
                self.assertIn('zh-Hans', chosen['tags']['title'])
                for lang in ['original', 'zh-Hans']:
                    track = subs[-len(order) + order.index(lang)]
                    self.assertEqual(track['tags']['language'], 'eng' if lang == 'original' else 'chi')
                    extracted = folder / (lang + '.ass')
                    subprocess.run([shutil.which('ffmpeg'), '-nostdin', '-v', 'error', '-i', str(output), '-map', '0:' + str(track['index']), '-c', 'copy', str(extracted)], check=True)
                    events = [line for line in extracted.read_text(encoding='utf-8-sig').splitlines() if line.startswith('Dialogue:')]
                    self.assertEqual([e.split(',')[4] for e in events], ['A', 'B'])
                    self.assertIn('你好' if lang == 'zh-Hans' else 'Hello there', events[0])
                packet_hashes = []
                for media in [source, output]:
                    data = subprocess.check_output(['ffprobe', '-v', 'error', '-show_packets', '-show_data_hash', 'sha256', '-of', 'json', str(media)])
                    (folder / (media.stem + '.packets.json')).write_bytes(data)
                    packet_hashes.append([(p['codec_type'], p.get('data_hash')) for p in json.loads(data)['packets'] if p['codec_type'] in ['audio', 'video']])
                self.assertEqual(packet_hashes[0], packet_hashes[1])
                self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), original_hash)
                (folder / 'safety.json').write_text(json.dumps({'input_sha256': original_hash, 'av_packets_equal': True, 'unique_chinese_default': True}))


if __name__ == '__main__':
    unittest.main()
