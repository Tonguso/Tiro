"""Real ffmpeg integration; synthetic media/cache only, network disabled."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src' / 'subs'))
from tiro_subs import cli, pipeline
import shutil
from tiro_subs import paths
cli.FFMPEG = shutil.which('ffmpeg') or paths.FFMPEG

CONFIG = {'tracks': [{'language': 'original', 'font': 'Arial', 'size': 24},
                     {'language': 'zh-Hans', 'font': 'Microsoft YaHei', 'size': 38},
                     {'language': 'ja', 'font': 'Yu Gothic', 'size': 32}],
          'default_language': 'zh-Hans', 'videos': []}

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

class AssTests(unittest.TestCase):
    def test_ass_escapes_and_uses_selected_style(self):
        text = cli.render_ass([{'start': 1.25, 'end': 2.5, 'text': r'Hello {\\pos(1,2)}' + '\nnext'}],
                              'Arial', 24, geometry=(1920, 1080, 1, 0))
        self.assertIn('Style: Default,Arial,24,', text)
        self.assertIn('0:00:01.25,0:00:02.50', text)
        self.assertNotIn(r'{\\pos(', text)
        self.assertIn(r'\Nnext', text)

    def test_real_cached_multitrack_stream_copy_and_collision(self):
        with tempfile.TemporaryDirectory(prefix='Tiro unicode ') as d:
            root=Path(d); media=root/'sample clip.mp4'
            subprocess.run([cli.FFMPEG,'-v','error','-f','lavfi','-i','testsrc2=s=160x90:r=12:d=3',
                            '-f','lavfi','-i','sine=duration=3','-c:v','libx264','-c:a','aac',str(media)],check=True)
            before=sha(media)
            cache=root/'cache'/('sample clip-'+hashlib.sha1(str(media).lower().encode()).hexdigest()[:10])
            cache.mkdir(parents=True)
            cues=[{'start':.25,'end':1.5,'text':'Hello world.'},{'start':1.75,'end':2.8,'text':'Second line.'}]
            side={'version':pipeline.SIDECAR_VERSION,'fingerprint':pipeline.fingerprint(str(media)),
                  'asr':{'recipe':pipeline.ASR_RECIPE,'language':'en','complete':True,'stats':{'audio_seconds':3.0}},'segments':cues,'runs':[],
                  'translations':{lang:{'model':'fixture','complete':True,'lines':{'0':a,'1':b},'usage_total':{}}
                                  for lang,a,b in [('zh-Hans','你好，世界。','第二行。'),('ja','こんにちは。','二行目。')]}}
            (cache/'sample clip.tiro.json').write_text(json.dumps(side,ensure_ascii=False),encoding='utf8')
            settings=dict(cli.DEFAULTS, model='fixture', subtitle_tracks=CONFIG['tracks'],default_subtitle='zh-Hans')
            with patch.dict(os.environ, {'TIRO_HOME': str(d)}), patch.object(pipeline,'load_key',side_effect=AssertionError('network forbidden')):
                destination=root/'chosen output'; destination.mkdir()
                out=destination/'custom 名称.mkv'
                cli.process(str(media),settings,str(root/'test.log'),output=str(out))
                self.assertTrue(out.is_file()); output_hash=sha(out)
                self.assertEqual(sha(media),before)
                probe=Path(cli.FFMPEG).with_name('ffprobe.exe')
                info=json.loads(subprocess.check_output([str(probe),'-v','error','-show_streams','-of','json',str(out)]))
                subs=[s for s in info['streams'] if s['codec_type']=='subtitle']
                self.assertEqual([s['codec_name'] for s in subs],['ass']*3)
                self.assertEqual([s['tags']['language'] for s in subs],['eng','chi','jpn'])
                self.assertEqual([s['disposition']['default'] for s in subs],[0,1,0])
                for i,track in enumerate(CONFIG['tracks']):
                    text=subprocess.check_output([cli.FFMPEG,'-v','error','-i',str(out),'-map',f'0:s:{i}','-f','ass','-']).decode('utf-8-sig')
                    self.assertIn(f"Style: Default,{track['font']},{track['size']},",text)
                for stream in ('v','a'):
                    def packets(path):
                        return subprocess.check_output([cli.FFMPEG,'-v','error','-i',str(path),'-map',f'0:{stream}:0','-c','copy','-f','streamhash','-hash','sha256','-']).decode().split('SHA256=')[-1]
                    self.assertEqual(packets(media),packets(out))
                with patch.object(pipeline,'main',side_effect=AssertionError('must reject before processing')):
                    with self.assertRaises(FileExistsError): cli.process(str(media),settings,str(root/'test.log'),output=str(out))
                self.assertEqual(sha(out),output_hash)
                cached=json.loads((cache/'sample clip.tiro.json').read_text(encoding='utf8'))
                self.assertTrue(cached['runs']); self.assertTrue(all(r['api_calls']==0 for r in cached['runs']))

if __name__=='__main__': unittest.main()
