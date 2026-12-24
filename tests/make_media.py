"""Generate Tiro's test media with the bundled ffmpeg. Run: python -I tests/make_media.py
Covers the containers/codecs of item 1, subtitle formats and encodings of items 10 and 14, chapters (7), 4K60 (19)."""
import subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
import shutil
FF = shutil.which('ffmpeg') or str(ROOT / 'vendor' / 'ffmpeg.exe')
OUT = ROOT / 'tests' / 'media'
OUT.mkdir(parents=True, exist_ok=True)


def ff(*args):
    cmd = [FF, '-y', '-v', 'error', '-nostdin', *map(str, args)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print('FAILED', ' '.join(cmd), r.stderr[-800:], sep='\n')
        return False
    return True


def src(dur, size='1280x720', rate=30):
    return ['-f', 'lavfi', '-i', f'testsrc2=size={size}:rate={rate}:duration={dur}',
            '-f', 'lavfi', '-i', f'sine=frequency=440:sample_rate=48000:duration={dur}']


def ts(t):
    h, m, s = int(t // 3600), int(t // 60) % 60, t % 60
    return f'{h:02d}:{m:02d}:{int(s):02d},{int(round((s % 1) * 1000)):03d}'


def srt(lines, step=2.0, start=0.5):
    out = []
    for i, text in enumerate(lines, 1):
        a = start + (i - 1) * step
        out.append(f'{i}\n{ts(a)} --> {ts(a + step - 0.2)}\n{text}\n')
    return '\n'.join(out)


results = {}
# containers / codecs (item 1)
results['smoke.mp4'] = ff(*src(6, '640x360'), '-c:v', 'libx264', '-preset', 'veryfast', '-c:a', 'aac', OUT / 'smoke.mp4')
results['h264_aac.mp4'] = ff(*src(30), '-c:v', 'libx264', '-preset', 'veryfast', '-c:a', 'aac', OUT / 'h264_aac.mp4')
results['av1_opus.webm'] = ff(*src(10), '-c:v', 'libsvtav1', '-preset', '10', '-c:a', 'libopus', OUT / 'av1_opus.webm')
results['vp9_opus.webm'] = ff(*src(10), '-c:v', 'libvpx-vp9', '-deadline', 'realtime', '-cpu-used', '8', '-b:v', '1M',
                              '-c:a', 'libopus', OUT / 'vp9_opus.webm')
results['h264_dts.ts'] = ff(*src(10), '-c:v', 'libx264', '-preset', 'veryfast', '-c:a', 'dca', '-strict', '-2',
                            '-ac', '2', OUT / 'h264_dts.ts')
results['h264_aac.flv'] = ff(*src(10), '-c:v', 'libx264', '-preset', 'veryfast', '-c:a', 'aac', OUT / 'h264_aac.flv')
results['mpeg4_mp3.avi'] = ff(*src(10), '-c:v', 'mpeg4', '-q:v', '4', '-c:a', 'libmp3lame', OUT / 'mpeg4_mp3.avi')
results['h264_aac.mov'] = ff(*src(10), '-c:v', 'libx264', '-preset', 'veryfast', '-c:a', 'aac', OUT / 'h264_aac.mov')
results['hevc_flac.mkv'] = ff(*src(10), '-c:v', 'libx265', '-preset', 'ultrafast', '-x265-params', 'log-level=error',
                              '-c:a', 'flac', OUT / 'hevc_flac.mkv')

# chapters + two audio tracks + embedded SRT and ASS (items 5, 7, 10, 11, 15)
(OUT / '_chapters.txt').write_text(
    ';FFMETADATA1\n' + ''.join(
        f'[CHAPTER]\nTIMEBASE=1/1000\nSTART={i * 20000}\nEND={(i + 1) * 20000}\ntitle=Chapter {i + 1}\n' for i in range(3)),
    encoding='utf-8')
(OUT / '_embedded_en.srt').write_text(srt([f'English line {i}: the quick brown fox' for i in range(1, 29)]), encoding='utf-8')
ass_lines = '\n'.join(
    f'Dialogue: 0,0:00:{1 + 2 * i:02d}.00,0:00:{2 + 2 * i:02d}.80,Default,,0,0,0,,{{\\i1}}ASS line {i + 1} 第{i + 1}句{{\\i0}}'
    for i in range(25))
(OUT / '_embedded.ass').write_text(
    '[Script Info]\nScriptType: v4.00+\nPlayResX: 1280\nPlayResY: 720\n\n[V4+ Styles]\n'
    'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, '
    'Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, '
    'MarginV, Encoding\nStyle: Default,Arial,40,&H0000FFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,8,10,10,30,1\n\n'
    '[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n' + ass_lines + '\n',
    encoding='utf-8')
results['hevc_ac3_multi.mkv'] = ff(
    *src(60), '-f', 'lavfi', '-i', 'sine=frequency=880:sample_rate=48000:duration=60',
    '-i', OUT / '_embedded_en.srt', '-i', OUT / '_embedded.ass', '-i', OUT / '_chapters.txt',
    '-map', '0:v', '-map', '1:a', '-map', '2:a', '-map', '3:s', '-map', '4:s', '-map_metadata', '5', '-map_chapters', '5',
    '-c:v', 'libx265', '-preset', 'ultrafast', '-x265-params', 'log-level=error',
    '-c:a:0', 'ac3', '-c:a:1', 'aac', '-c:s:0', 'srt', '-c:s:1', 'ass',
    '-metadata:s:a:0', 'language=eng', '-metadata:s:a:0', 'title=Main AC3',
    '-metadata:s:a:1', 'language=eng', '-metadata:s:a:1', 'title=Commentary AAC',
    '-metadata:s:s:0', 'language=eng', '-metadata:s:s:0', 'title=English SRT',
    '-metadata:s:s:1', 'language=chi', '-metadata:s:s:1', 'title=Chinese ASS',
    OUT / 'hevc_ac3_multi.mkv')

# external subtitles: auto-load by name, formats, legacy encodings (items 10, 14, 15)
(OUT / 'h264_aac.srt').write_text(srt([f'Autoloaded SRT line {i}' for i in range(1, 15)]), encoding='utf-8')
(OUT / 'h264_aac.zh.vtt').write_text('WEBVTT\n\n' + srt([f'VTT 第{i}行' for i in range(1, 15)]).replace(',', '.'),
                                     encoding='utf-8')
(OUT / 'av1_opus.sub').write_text(''.join(f'{{{30 + i * 60}}}{{{80 + i * 60}}}MicroDVD line {i + 1}\n' for i in range(8)),
                                  encoding='utf-8')
results['gbk_test.mp4'] = ff(*src(20), '-c:v', 'libx264', '-preset', 'veryfast', '-c:a', 'aac', OUT / 'gbk_test.mp4')
results['big5_test.mp4'] = ff(*src(20), '-c:v', 'libx264', '-preset', 'veryfast', '-c:a', 'aac', OUT / 'big5_test.mp4')
(OUT / 'gbk_test.srt').write_bytes(srt([f'简体中文字幕第{i}行，这是国标编码。' for i in range(1, 10)]).encode('gbk'))
(OUT / 'big5_test.srt').write_bytes(srt([f'繁體中文字幕第{i}行，這是大五碼。' for i in range(1, 10)]).encode('big5'))
# a long file for search (item 15)
(OUT / 'search_long.srt').write_text(
    srt([f'Line {i}: ' + ('needle in the haystack' if i == 777 else f'ordinary dialogue number {i}') for i in range(1, 1201)],
        step=1.0), encoding='utf-8')

# 4K60 HEVC 10-bit for the performance check (item 19); NVENC encodes it quickly
results['uhd60_hevc10.mp4'] = ff(
    '-f', 'lavfi', '-i', 'testsrc2=size=3840x2160:rate=60:duration=30', '-f', 'lavfi', '-i',
    'sine=frequency=440:sample_rate=48000:duration=30', '-c:v', 'hevc_nvenc', '-preset', 'p4', '-pix_fmt', 'p010le',
    '-b:v', '40M', '-c:a', 'aac', OUT / 'uhd60_hevc10.mp4')

for k, v in results.items():
    print(('ok   ' if v else 'FAIL ') + k)
sys.exit(0 if all(results.values()) else 1)
