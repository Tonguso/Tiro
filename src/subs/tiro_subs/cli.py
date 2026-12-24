"""tiro <video> [...]: AI subtitles (Whisper transcript + Claude translation) muxed into <video>.tiro.mkv.

The original file is only read. Streams are copied, never re-encoded; the two new subtitle tracks are
added after the existing ones and the translation is the default track. Subtitles and the sidecar are
cached in Tiro\\cache, so running the same file again costs no API calls.
"""
import argparse
import hashlib
import json
import msvcrt
import os
import re
import subprocess
import sys
import time

from . import paths, pipeline
from .ass import render_ass

TOOL_DIR = paths.APP   # program files (read only)
FFMPEG = paths.FFMPEG
# model '' = the model saved with the user's translation provider
DEFAULTS = {'target_language': 'en', 'source_language': 'auto', 'model': '', 'workers': 6}
ISO639_2 = {'zh': 'chi', 'en': 'eng', 'ja': 'jpn', 'ko': 'kor', 'fr': 'fre', 'de': 'ger', 'es': 'spa', 'it': 'ita',
            'pt': 'por', 'ru': 'rus', 'nl': 'dut', 'sv': 'swe', 'pl': 'pol', 'ar': 'ara', 'hi': 'hin', 'tr': 'tur',
            'uk': 'ukr', 'vi': 'vie', 'th': 'tha', 'id': 'ind'}
NAMES = {'zh-Hans': '简体中文', 'zh-Hant': 'Chinese (Traditional)', 'zh': 'Chinese', 'en': 'English', 'ja': '日本語',
         'ko': '한국어', 'fr': 'Français', 'de': 'Deutsch', 'es': 'Español', 'it': 'Italiano', 'pt': 'Português',
         'ru': 'Русский'}
VIDEO_EXT = {'.mp4', '.mkv', '.avi', '.ts', '.m2ts', '.mts', '.webm', '.mov', '.wmv', '.flv', '.m4v', '.mpg',
             '.mpeg', '.vob', '.ogv', '.3gp'}
STREAM_RE = re.compile(r'Stream #0:(\d+)(?:\[[^\]]*\])?(?:\(([^)]*)\))?: (Video|Audio|Subtitle|Data|Attachment): (\w+)')


def validate_config(config):
    tracks = config.get('tracks', [])
    languages = [t['language'] for t in tracks]
    if not tracks or len(set(languages)) != len(languages):
        raise ValueError('Select at least one subtitle; duplicate languages are not allowed')
    allowed = {'original', 'zh-Hans', 'en', 'ja', 'ko', 'fr', 'de', 'es', 'pt', 'it', 'ru'}
    if any(t not in allowed for t in languages) or config.get('default_language') not in languages:
        raise ValueError('Invalid subtitle language or default track')
    for track in tracks:
        font, size = track['font'], track['size']
        if not isinstance(font, str) or not font.strip() or len(font) > 128 or any(c in font for c in ',\r\n\x00'):
            raise ValueError('Invalid font name')
        if size != 'auto' and (type(size) is not int or not 8 <= size <= 144):
            raise ValueError('Font size must be auto or an integer from 8 to 144')
    videos = config.get('videos')
    if not isinstance(videos, list) or any(not isinstance(v, str) or not v for v in videos):
        raise ValueError('Invalid video paths')
    if 'outputs' in config:
        validate_output_paths(videos, config['outputs'])
    return config


def validate_output_paths(videos, outputs, suffix='.mkv'):
    import tempfile
    from pathlib import Path
    if not isinstance(outputs, list) or len(outputs) != len(videos):
        raise ValueError('Choose one output path per video')
    seen = set()
    sources = {os.path.normcase(os.path.abspath(v)) for v in videos}
    for output in outputs:
        if not isinstance(output, str) or not os.path.isabs(output):
            raise ValueError('Output must be a full path')
        path = Path(output)
        for part in path.parts[1:]:
            if (part.endswith((' ', '.')) or any(ord(c) < 32 or c in '<>:"|?*' for c in part)
                    or re.fullmatch(r'(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', part, re.I)):
                raise ValueError(f'Invalid output path: {output}')
        key = os.path.normcase(os.path.abspath(output))
        if path.suffix.lower() != suffix or key in sources or key in seen:
            raise ValueError(f'Outputs must be unique {suffix} paths, different from every input')
        if os.path.lexists(output):
            raise FileExistsError(f'Output exists; choose another filename: {output}')
        if not path.parent.is_dir():
            raise ValueError(f'Output directory does not exist: {path.parent}')
        # A delete-on-close probe checks real directory permissions, not an ACL guess.
        with tempfile.TemporaryFile(dir=path.parent):
            pass
        seen.add(key)
    return outputs


def show_config(videos):
    script = os.path.join(os.path.dirname(__file__), 'config_dialog.ps1')
    command = ['powershell.exe', '-NoProfile', '-STA', '-ExecutionPolicy', 'Bypass', '-File', script]
    result = subprocess.run(command, input=json.dumps({'videos': videos}, ensure_ascii=False).encode('utf-8'),
                            capture_output=True)
    if result.returncode:
        raise RuntimeError('Could not open Tiro configuration: ' + result.stderr.decode('utf-8', 'replace')[:1000])
    text = result.stdout.decode('utf-8-sig').strip()
    return validate_config(json.loads(text)) if text else None


def load_settings():
    settings = dict(DEFAULTS)
    try:
        with open(paths.settings_file(), encoding='utf-8-sig') as f:
            settings.update({k: v for k, v in json.load(f).items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return settings


def probe_streams(media):
    """Input streams as (index, type, codec, language) from ffmpeg's own listing (Tiro ships no ffprobe)."""
    r = subprocess.run([FFMPEG, '-hide_banner', '-nostdin', '-i', media], capture_output=True)
    text = r.stderr.decode('utf-8', 'replace')
    return [(int(m[1]), m[3], m[4], m[2]) for m in STREAM_RE.finditer(text)]


def probe_geometry(media):
    """Read display geometry from bundled ffmpeg (no ffprobe runtime dependency)."""
    result = subprocess.run([FFMPEG, '-hide_banner', '-nostdin', '-i', media], capture_output=True)
    text = result.stderr.decode('utf-8', 'replace')
    video = next((line for line in text.splitlines() if STREAM_RE.search(line) and ': Video:' in line), '')
    dimensions = re.search(r',\s*([1-9][0-9]*)x([1-9][0-9]*)(?=[\s,\[])', video)
    if not dimensions:
        raise ValueError('Could not determine video display dimensions')
    sar = re.search(r'SAR ([0-9]+):([0-9]+)', video)
    ratio = int(sar[1]) / int(sar[2]) if sar and int(sar[2]) else 1.
    rotation = re.search(r'display\s*matrix: rotation of ([-+0-9.]+) degrees', text, re.IGNORECASE)
    return int(dimensions[1]), int(dimensions[2]), ratio, float(rotation[1]) % 360 if rotation else 0.


def mkv_lang(tag):
    return ISO639_2.get(tag.split('-')[0].lower(), 'und')


def mux_tracks(media, out, tracks, video=None):
    """Copy every stream of media plus the subtitle tracks into out. With video (a file whose first video stream
    is the watermark-free picture), that picture replaces media's video streams; audio and subtitles still come
    from media, all by stream copy."""
    import tempfile
    if not tracks or any(type(t.get('default')) is not bool for t in tracks) or sum(t['default'] for t in tracks) != 1:
        raise ValueError('Exactly one generated subtitle must be selected as default')
    if os.path.exists(out):
        raise FileExistsError(f'Output exists; choose another filename: {out}')
    streams = probe_streams(media)
    if not streams:
        raise RuntimeError('ffmpeg found no streams in the input')
    cmd = [FFMPEG, '-nostdin', '-hide_banner', '-loglevel', 'error', '-fflags', '+genpts', '-i', media]
    if video:
        cmd += ['-i', video]
    for track in tracks:
        cmd += ['-i', track['path']]
    maps, opts, sub_out, dropped = ([], [], 0, []) if not video else (['-map', '1:v:0'], [], 0, [])
    for idx, kind, codec, _lang in streams:
        if kind == 'Data':
            dropped.append(f'#{idx} data ({codec})')
            continue
        if video and kind == 'Video':
            continue  # replaced by the inpainted picture
        maps += ['-map', f'0:{idx}']
        if kind == 'Subtitle':
            if codec == 'mov_text':
                opts += [f'-c:s:{sub_out}', 'srt']
            opts += [f'-disposition:s:{sub_out}', '-default']
            sub_out += 1
    for i, track in enumerate(tracks, 2 if video else 1):
        maps += ['-map', f'{i}:0']
        opts += [f'-metadata:s:s:{sub_out}', f"language={mkv_lang(track['language'])}",
                 f'-metadata:s:s:{sub_out}', f"title={track['title']}",
                 f'-disposition:s:{sub_out}', 'default' if track['default'] else '0']
        sub_out += 1
    fd, part = tempfile.mkstemp(prefix='.tiro-', suffix='.mkv', dir=os.path.dirname(os.path.abspath(out)))
    os.close(fd)
    t0 = time.perf_counter()
    try:
        result = subprocess.run(cmd + maps + ['-c', 'copy'] + opts + ['-f', 'matroska', '-y', part])
        if result.returncode or not os.path.getsize(part):
            raise RuntimeError(f'ffmpeg mux failed (exit {result.returncode})')
        # Windows rename is atomic and refuses an existing destination, including a late collision.
        os.rename(part, out)
    finally:
        if os.path.exists(part):
            os.remove(part)
    return round(time.perf_counter() - t0, 1), dropped


def mux(media, out, orig_srt, src_lang, tgt_srt, target, model):
    tracks = [{'path': orig_srt, 'language': src_lang, 'title': f'AI transcript ({src_lang})',
               'default': not bool(tgt_srt)}]
    if tgt_srt:
        tracks.append({'path': tgt_srt, 'language': target,
                       'title': f'AI translation ({target}, {model})', 'default': True})
    return mux_tracks(media, out, tracks)


def queue_lock():
    """One job at a time across Explorer multi-select launches: wait for the cache lock file."""
    os.makedirs(paths.cache_dir(), exist_ok=True)
    f = open(os.path.join(paths.cache_dir(), 'queue.lock'), 'a+')
    waited = False
    while True:
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return f
        except OSError:
            if not waited:
                print('  waiting for the Tiro job already running...', flush=True)
                waited = True
            time.sleep(2)


def process(media, s, log_path, output=None, video=None):
    """video: optional callable, called once the subtitles are ready, returning the watermark-free picture to mux
    instead of media's own video (Tiro's 加字幕 + 去水印 mode). Without it nothing changes."""
    if 'subtitle_tracks' in s:
        validate_config({'videos': [media], 'tracks': s['subtitle_tracks'],
                         'default_language': s.get('default_subtitle')})
    selections = s.get('subtitle_tracks')
    folder, name = os.path.split(media)
    stem = os.path.splitext(name)[0]
    out = output or os.path.join(folder, stem + '.tiro.mkv')
    cache = os.path.join(paths.cache_dir(), stem[:60].rstrip(' .') + '-' +
                         hashlib.sha1(media.lower().encode('utf-8')).hexdigest()[:10])
    t0 = time.perf_counter()
    if os.path.exists(out):
        raise FileExistsError(f'Output exists; choose another video basename or move the existing output: {out}')
    selections = s.get('subtitle_tracks')
    targets = [t['language'] for t in selections if t['language'] != 'original'] if selections else [s['target_language']]
    targets = targets or [None]
    records, calls, cost = {}, 0, 0
    for target in targets:
        argv = ['--media', media, '--data', paths.home(), '--models', paths.MODELS,
                '--model', s['model'], '--language', s['source_language'] or 'auto', '--target', target or s['target_language'],
                '--workers', str(s['workers']), '--log', log_path, '--out-dir', cache, '--console']
        if target is None:
            argv += ['--no-translate']
        if s.get('fresh') and target == targets[0]:  # once per video: later targets reuse the new transcript
            argv += ['--fresh']
        from . import supervision
        env = os.environ.copy()
        env['PYTHONPATH'] = os.path.dirname(os.path.dirname(__file__))
        env['TIRO_DATA_DIR'] = paths.home()
        def receive(line, channel):
            if supervision.network_progress(line):
                print(line, file=sys.stderr, flush=True)
            else:
                print(line, flush=True)
        def fatal(line):
            if line.startswith('Traceback (most recent call last)'):
                return supervision.ChildError('subtitle_failed', line)
            return None
        supervision.run([paths.PYTHON, '-u', '-m', 'tiro_subs.pipeline_child'] + argv,
                        gpu=True, env=env, cwd=paths.APP, on_line=receive,
                        fatal=fatal, progress=supervision.json_progress)
        rc = 0
        if rc != 0:
            raise RuntimeError(f'Subtitle step failed ({rc}); see {log_path}')
        with open(os.path.join(cache, stem + '.tiro.json'), encoding='utf-8') as f:
            side = json.load(f)
        src = side['asr']['language']
        tr = side.get('translations', {}).get(target) or {}
        if target:
            records[target] = tr.get('lines', {})
        calls += side.get('runs', [{}])[-1].get('api_calls', 0)
        cost += (tr.get('usage_total') or {}).get('cost_usd', 0) or 0
    if not selections:
        selections = [{'language': 'original', 'font': 'Segoe UI', 'size': 'auto'}]
        if src.split('-')[0] != s['target_language'].split('-')[0]:
            selections.append({'language': s['target_language'], 'font': 'Microsoft YaHei', 'size': 'auto'})
        default = selections[-1]['language']
    else:
        default = s['default_subtitle']
    geometry = probe_geometry(media)
    tracks = []
    cues = [dict(c, id=i) for i,c in enumerate(side['segments'])]
    for selection in selections:
        language = selection['language']
        actual = src if language == 'original' else language
        lines = None if language == 'original' or actual.split('-')[0] == src.split('-')[0] else records[language]
        path = os.path.join(cache, f'{stem}.style-{language}.ass')
        with open(path, 'w', encoding='utf-8-sig') as f:
            f.write(render_ass(cues, selection['font'], selection['size'], lines, geometry=geometry))
        tracks.append({'path': path, 'language': actual, 'default': language == default,
                       'title': f"AI {'transcript' if language == 'original' else 'translation'} ({actual})"})
    t_subs = round(time.perf_counter() - t0, 1)
    picture = video() if video else None
    print('  Writing ' + os.path.basename(out), flush=True)
    t_mux, dropped = mux_tracks(media, out, tracks, video=picture)
    note = f'  done: {out}\n  subtitles {t_subs} s, mux {t_mux} s; API calls this run {calls}'
    if dropped:
        note += '\n  not copied (Matroska cannot hold them): ' + ', '.join(dropped)
    print(note, flush=True)
    pipeline.Log(log_path)(f'mux: {out}; api_calls {calls}; dropped {dropped or "nothing"}')


def main(argv=None):
    ap = argparse.ArgumentParser(prog='tiro', description=__doc__.splitlines()[0])
    ap.add_argument('videos', nargs='*')
    ap.add_argument('--configure', action='store_true', help='choose languages and styles before starting')
    ap.add_argument('--subtitle-config', help='JSON configuration for unattended multi-track ASS output')
    ap.add_argument('--target', help='translation language tag, e.g. zh-Hans, en, ja (default from settings.json)')
    ap.add_argument('--source', help='spoken language, e.g. en; auto detects (default from settings.json)')
    ap.add_argument('--model', help='Claude model id (default from settings.json)')
    ap.add_argument('--fresh', action='store_true',
                    help='recognise the speech again and translate again, ignoring the saved results for each video')
    args = ap.parse_args(argv)
    config = None
    if args.configure:
        config = show_config(args.videos)
        if config is None:
            return 0  # no settings/log/cache writes and no processing before this boundary
    elif args.subtitle_config:
        with open(args.subtitle_config, encoding='utf-8-sig') as f:
            config = validate_config(json.load(f))
    if config:
        validate_config(config)
        args.videos = config['videos']
    if not args.videos:
        ap.error('select at least one video, or use --configure')
    s = load_settings()
    if config:
        s['subtitle_tracks'] = config['tracks']
        s['default_subtitle'] = config['default_language']
    for k, v in (('target_language', args.target), ('source_language', args.source), ('model', args.model)):
        if v:
            s[k] = v
    s['fresh'] = args.fresh
    log_path = paths.log_file()
    files = [os.path.abspath(v) for v in args.videos]
    print(f'Tiro: {len(files)} file(s); translate into {s["target_language"]}, speech {s["source_language"]}, '
          f'model {s["model"]}', flush=True)
    lock = queue_lock()
    failed = 0
    for i, media in enumerate(files, 1):
        print(f'\n[{i}/{len(files)}] {os.path.basename(media)}', flush=True)
        if media.lower().endswith('.tiro.mkv') or not os.path.isfile(media):
            print('  skipped: ' + ('already a Tiro output' if os.path.isfile(media) else 'not a file'), flush=True)
            continue
        if os.path.splitext(media)[1].lower() not in VIDEO_EXT:
            print('  note: unusual extension, trying anyway', flush=True)
        try:
            if config and 'outputs' in config:
                process(media, s, log_path, output=config['outputs'][i - 1])
            else:
                process(media, s, log_path)
        except Exception as e:  # one bad file must not stop the queue
            failed += 1
            print(f'  FAILED: {e}', flush=True)
            pipeline.Log(log_path)(f'failed: {media}: {e!r}')
    lock.close()
    print(f'\nFinished: {len(files) - failed} ok, {failed} failed. Log: {log_path}', flush=True)
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
