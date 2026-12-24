"""Retained synthetic MKVs, extracted ASS, render bounds and packet-copy evidence.
Run: python -m unittest discover -s tests -p test_subtitle_media_matrix.py -v
Set TIRO_MEDIA_EVIDENCE to keep artifacts at a different empty directory.
"""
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

from tiro_subs import paths
FFMPEG = shutil.which('ffmpeg') or paths.FFMPEG
FFPROBE = str(Path(FFMPEG).with_name('ffprobe.exe'))
cli.FFMPEG = FFMPEG

def run(*args):
    return subprocess.check_output([str(a) for a in args], stderr=subprocess.PIPE)

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

class SubtitleMediaMatrix(unittest.TestCase):
    def test_real_media_matrix(self):
        root = Path(os.environ.get('TIRO_MEDIA_EVIDENCE') or tempfile.mkdtemp(prefix='tiro-media-'))
        root.mkdir(parents=True, exist_ok=True)
        cases = [('720p',1280,720,1,'auto'), ('1080p',1920,1080,2,'auto'),
                 ('4k',3840,2160,0,'auto'), ('portrait',1080,1920,1,'auto'),
                 ('ultrawide',2560,1080,2,'auto'), ('manual',1920,1080,1,41),
                 ('sar',720,576,1,'auto'), ('rotated',1920,1080,1,'auto')]
        evidence = []
        for name,w,h,old_count,size in cases:
            folder=root/name; folder.mkdir(exist_ok=True)
            source=folder/'input.mkv'
            if name == 'rotated':
                source=folder/'input.mp4'
                base=folder/'unrotated.mp4'
            else:
                base=source
            run(FFMPEG,'-v','error','-f','lavfi','-i',f'color=c=black:s={w}x{h}:r=2:d=2',
                '-f','lavfi','-i','sine=duration=2', '-vf','setsar=16/15' if name=='sar' else 'setsar=1',
                '-c:v','libx264','-threads','2','-preset','ultrafast','-c:a','aac','-y',base)
            if name=='rotated':
                run(FFMPEG,'-v','error','-display_rotation','90','-i',base,'-c','copy','-y',source)
            if old_count:
                srt=folder/'old.srt'; srt.write_text('1\n00:00:00,100 --> 00:00:01,900\nStale original\n',encoding='utf8')
                staging=folder/'with-old.mkv'
                cmd=[FFMPEG,'-v','error','-i',source,'-i',srt,'-map','0:v','-map','0:a']
                for i in range(old_count): cmd+=['-map','1:s:0']
                cmd+=['-c','copy']
                for i in range(old_count): cmd += [f'-disposition:s:{i}','default']
                run(*cmd,'-y',staging)
                source=staging
            original_hash=sha(source)
            geometry=cli.probe_geometry(str(source))
            self.assertEqual(geometry[3] % 180, 90 if name=='rotated' else 0)
            # Exercise process with cache only; no credential or paid network path.
            stem=source.stem
            cache=folder/'cache'/(stem+'-'+hashlib.sha1(str(source).lower().encode()).hexdigest()[:10])
            cache.mkdir(parents=True,exist_ok=True)
            side={'version':pipeline.SIDECAR_VERSION,'fingerprint':pipeline.fingerprint(str(source)),
                  'asr':{'recipe':pipeline.ASR_RECIPE,'language':'en','complete':True,'stats':{'audio_seconds':2.0}},
                  'segments':[{'start':0.1,'end':1.9,'text':'Readable subtitle 123'}], 'runs':[],
                  'translations':{'ja':{'model':'fixture','complete':True,'lines':{'0':'Readable subtitle 123'},'usage_total':{}},
                                  'zh-Hans':{'model':'fixture','complete':True,'lines':{'0':'清晰可读的中文字幕'},'usage_total':{}}}}
            (cache/(stem+'.tiro.json')).write_text(json.dumps(side,ensure_ascii=False),encoding='utf8')
            order=['ja','original','zh-Hans'] if len(evidence)%2 else ['original','zh-Hans','ja']
            selected=order[len(evidence)%3]
            tracks=[{'language':lang,'font':'Microsoft YaHei' if lang=='zh-Hans' else 'Arial','size':size} for lang in order]
            settings=dict(cli.DEFAULTS,model='fixture',subtitle_tracks=tracks,default_subtitle=selected)
            output=folder/'output.mkv'
            with patch.dict(os.environ, {'TIRO_HOME': str(folder)}), patch.object(pipeline,'load_key',side_effect=AssertionError('network forbidden')):
                cli.process(str(source),settings,str(folder/'process.log'),str(output))
            info=json.loads(run(FFPROBE,'-v','error','-show_streams','-show_format','-of','json',output))
            (folder/'ffprobe.json').write_text(json.dumps(info,indent=2),encoding='utf8')
            self.assertEqual(cli.probe_geometry(str(output)), geometry)
            subtitles=[s for s in info['streams'] if s['codec_type']=='subtitle']
            defaults=[s['disposition']['default'] for s in subtitles]
            expected=[0]*old_count+[int(lang==selected) for lang in order]
            self.assertEqual(defaults,expected)
            packet_hashes={}
            for stream in ('v','a'):
                def packets(path):
                    return run(FFMPEG,'-v','error','-i',path,'-map',f'0:{stream}:0','-c','copy','-f','streamhash','-hash','sha256','-').decode().strip().split('SHA256=')[-1]
                packet_hashes[stream]=[packets(source),packets(output)]
                self.assertEqual(*packet_hashes[stream])
            self.assertEqual(sha(source),original_hash)
            chosen=old_count+order.index(selected)
            ass=folder/'selected.ass'
            ass.write_bytes(run(FFMPEG,'-v','error','-i',output,'-map',f'0:s:{chosen}','-f','ass','-'))
            text=ass.read_text(encoding='utf-8-sig')
            self.assertIn(f',{size},',text) if size!='auto' else self.assertIn('PlayResY: 1080',text)
            # ffmpeg autorotates decoded frame. SAR is normalized before libass render.
            dw=round(w*geometry[2]); dh=h
            if geometry[3]%180: dw,dh=dh,dw
            # Local cwd avoids Windows drive-colon escaping in libass filename.
            png=folder/'render.png'
            subprocess.run([FFMPEG,'-v','error','-threads','2','-i',str(output),'-ss','0.5',
                            '-vf',f'scale={dw}:{dh},setsar=1,ass=selected.ass','-frames:v','1','-threads','2','-y','render.png'],cwd=folder,check=True,capture_output=True)
            rgb=run(FFMPEG,'-v','error','-i',png,'-f','rawvideo','-pix_fmt','rgb24','-')
            # White-fill bounds exclude black background and dark outline/shadow.
            xs=[]; ys=[]
            for y in range(dh):
                row=rgb[y*dw*3:(y+1)*dw*3]
                hits=[x for x in range(dw) if min(row[x*3:x*3+3])>180]
                if hits: xs.extend((hits[0],hits[-1])); ys.append(y)
            self.assertTrue(xs,'visible glyphs required')
            bounds=[min(xs),min(ys),max(xs),max(ys)]
            self.assertGreater(bounds[3]-bounds[1]+1,min(dw,dh)*.022)
            self.assertLess(bounds[3]-bounds[1]+1,min(dw,dh)*.08)
            evidence.append({'case':name,'source':str(source),'output':str(output),'geometry':geometry,
                             'selected':selected,'order':order,'defaults':defaults,'source_sha256_before_after':[original_hash,sha(source)],
                             'av_packet_sha256':packet_hashes,'glyph_bounds':bounds,'display':[dw,dh],
                             'glyph_height_short_edge':(bounds[3]-bounds[1]+1)/min(dw,dh),
                             'ass':str(ass),'render':str(png)})
            (root/'evidence.json').write_text(json.dumps(evidence,indent=2),encoding='utf8')
        print('MEDIA EVIDENCE:',root)

if __name__=='__main__': unittest.main()
