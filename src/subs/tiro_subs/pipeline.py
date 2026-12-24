"""Tiro AI subtitles, pre-pass mode for local files.

    pythonw -m tiro_subs --media <file> [--ipc <pipe>] --data <Tiro data dir> --models <Tiro models dir>
                         [--model claude-sonnet-5-5] [--language auto|en|ja|...] [--target zh-Hans] [--log <file>]

Writes beside the video: <stem>.<lang>.srt (original), <stem>.zh-Hans.srt (translation) and <stem>.tiro.json
(segments, timings, model, glossary, tokens, cost). A finished file is a cache: running again makes no API call.
--fresh ignores that cache for the file: speech is recognised again and translated again.
Started by Tiro (subsource.lua) once per file; Tiro aborts it when another file is opened or the player closes.
"""
import argparse
import datetime
import json
import os
import sys
import threading
import time
import traceback

from . import paths, providers
from . import translate as tr

SIDECAR_VERSION = 2  # 2: lines are cut at speaker changes
# exit codes the window turns into sentences: 3 no key, 4 translation failed, 5 no GPU, 6-9 below
EXIT_FOR_ERROR = {'auth': 6, 'rate': 7, 'network': 8, 'not_found': 9}
ASR_MODEL = 'whisper-large-v3-turbo'
# How the transcript was made. A cached transcript made another way is not reused: those made before 2026-11-10
# let a speech detector (Silero VAD) throw away dialogue Whisper never heard; those made before 2026-11-14 cut a line
# at every change of the speaker label, inside words, and timed a token over the silence Whisper stretched it across.
ASR_RECIPE = 'whole-audio; lines cut at word breaks; timing from voiced audio'


class Log:
    def __init__(self, path):
        self.path = path
        if path:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            if os.path.exists(path) and os.path.getsize(path) > 2_000_000:
                os.replace(path, path + '.old')

    def __call__(self, text):
        line = f'{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {text}'
        if self.path:
            with open(self.path, 'a', encoding='utf-8') as f:
                f.write(line + '\n')
        if sys.stderr:
            try:
                print(line, file=sys.stderr, flush=True)
            except Exception:
                pass


class Mpv:
    """Minimal JSON IPC client: send a command, read its reply (events are disabled first)."""

    def __init__(self, pipe, log):
        self.f = None
        self.log = log
        self.lock = threading.Lock()
        if not pipe:
            return
        for _ in range(50):
            try:
                self.f = open(pipe, 'r+b', buffering=0)
                break
            except OSError:
                time.sleep(0.1)
        if not self.f:
            log(f'ipc: could not open {pipe}; running without the player')
            return
        self._send(['disable_event', 'all'])

    def _send(self, cmd):
        if not self.f:
            return
        with self.lock:
            try:
                self.f.write((json.dumps({'command': cmd}, ensure_ascii=False) + '\n').encode('utf-8'))
                buf = b''
                while not buf.endswith(b'\n'):
                    ch = self.f.read(1)
                    if not ch:
                        raise OSError('pipe closed')
                    buf += ch
            except OSError as e:
                self.log(f'ipc: {e}; player gone')
                self.f = None

    def tell(self, *args):
        self._send(['script-message-to', 'tiro'] + [str(a) for a in args])


def fmt_srt_time(t):
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f'{h:02}:{m:02}:{s:02},{ms:03}'


def write_atomic(path, text):
    tmp = path + '.part'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)
    # Windows refuses to replace a file another process has open, and the player reads the subtitle file each
    # time it is told the file grew; those reads take milliseconds, so wait them out.
    for attempt in range(100):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 99:
                raise
            time.sleep(0.05)


def write_srt(path, cues, texts=None):
    from .ass import visible
    out = []
    for n, ev in enumerate(visible(cues, lambda i, c: c['text'] if texts is None else texts.get(i)), 1):
        out.append(f'{n}\n{fmt_srt_time(ev["start"])} --> {fmt_srt_time(ev["end"])}\n{ev["text"]}\n')
    write_atomic(path, '\n'.join(out))


def settle_timing(cues, media_end):
    """Whisper ends a cue on its last word; keep short lines up long enough to read, never into the next line
    and never past the end of the media (a later line would make the output file longer than the video)."""
    for i, c in enumerate(cues):
        want = c['start'] + min(7.0, 0.9 + 0.055 * len(c['text']))
        limit = cues[i + 1]['start'] - 0.06 if i + 1 < len(cues) else media_end
        c['end'] = round(min(max(c['end'], min(want, limit)), media_end), 3)
    return cues


def fingerprint(media):
    st = os.stat(media)
    return {'size': st.st_size, 'mtime_ns': st.st_mtime_ns}


def media_metadata(media, ffprobe_dir):
    """Title/comment tags from the container, via the ffmpeg Tiro ships (ffmpeg -i prints them)."""
    import subprocess
    ff = os.path.join(ffprobe_dir, 'ffmpeg.exe')
    meta = {}
    try:
        r = subprocess.run([ff, '-hide_banner', '-i', media], capture_output=True, timeout=20,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        text = r.stderr.decode('utf-8', 'replace')
        head = text.split('Stream #', 1)[0]
        for key in ('title', 'comment', 'description', 'artist', 'date', 'show', 'episode_id'):
            for line in head.splitlines():
                s = line.strip()
                if s.lower().startswith(key + ' ') and ':' in s:
                    meta[key] = s.split(':', 1)[1].strip()[:300]
                    break
    except Exception:
        pass
    return meta


def load_key(data_dir):
    # Older builds: an Anthropic key in api_keys.json (data dir, or the file named in TIRO_API_KEY_FILE).
    path = os.environ.get('TIRO_API_KEY_FILE') or os.path.join(data_dir, 'api_keys.json')
    try:
        with open(path, encoding='utf-8-sig') as f:
            return (json.load(f).get('anthropic') or '').strip() or None
    except (OSError, ValueError):
        return None


def load_provider(data_dir, model=None):
    """The user's provider choice from <home>\\provider.json; failing that an older api_keys.json (Anthropic).
    A model given on the command line overrides the saved one."""
    cfg = providers.load()
    if not cfg:
        key = load_key(data_dir)
        if not key:
            return None
        cfg = {'provider': 'anthropic', 'model': '', 'base_url': '', 'key': key}
    if model:
        cfg['model'] = model
    cfg['model'] = cfg.get('model') or providers.PROVIDERS[cfg['provider']]['model']
    return cfg


def exit_with_parent(pid):
    """Block until the player process ends, then end this one (finished chunks are already saved)."""
    import ctypes
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not h:
        return
    k32.WaitForSingleObject(h, 0xFFFFFFFF)
    os._exit(0)


def main(argv=None):
    ap = argparse.ArgumentParser(prog='tiro_subs')
    ap.add_argument('--media', required=True)
    ap.add_argument('--ipc')
    ap.add_argument('--data', default=None, help='older builds: folder with api_keys.json; default the user home')
    ap.add_argument('--models', default=paths.MODELS)
    ap.add_argument('--model', default='', help='translation model id; default the one saved with the provider')
    ap.add_argument('--no-speakers', action='store_true', help='do not cut lines at speaker changes')
    ap.add_argument('--language', default='auto')
    ap.add_argument('--target', default='en')
    ap.add_argument('--workers', type=int, default=6)
    ap.add_argument('--log')
    ap.add_argument('--no-translate', action='store_true')
    ap.add_argument('--fresh', action='store_true',
                    help='recognise the speech again and translate again, ignoring the saved results for this video')
    ap.add_argument('--parent-pid', type=int, default=0, help='exit when this process (the player) ends')
    ap.add_argument('--out-dir', help='write subtitles and sidecar here instead of beside the video')
    ap.add_argument('--console', action='store_true', help='print progress lines to stdout')
    args = ap.parse_args(argv)
    if args.parent_pid:
        threading.Thread(target=exit_with_parent, args=(args.parent_pid,), daemon=True).start()

    app_dir = paths.APP
    args.data = args.data or paths.home()
    log = Log(args.log or paths.log_file())
    # pythonw has no console: an unexpected error must still reach the log (Tiro reports the exit code)
    sys.excepthook = lambda t, v, tb: log('crashed:\n' + ''.join(traceback.format_exception(t, v, tb)))
    media = os.path.abspath(args.media)
    mpv = Mpv(args.ipc, log)
    t_run = time.perf_counter()
    run = {'started': datetime.datetime.now().isoformat(timespec='seconds'), 'asr': None, 'translation': None}

    last_shown = [None]

    def status(stage, text, progress=None, cost=None):
        if args.console:
            line = f'  {text}' + (f' {progress * 100:.0f}%' if progress is not None else '') + \
                   (f'  (${cost:.3f})' if cost else '')
            if line != last_shown[0]:
                last_shown[0] = line
                print(line, flush=True)
        mpv.tell('aisubs-status', json.dumps({'stage': stage, 'text': text, 'progress': progress, 'cost': cost},
                                             ensure_ascii=False))

    if not os.path.isfile(media):
        log(f'not a local file: {media}')
        return 2

    folder, name = os.path.split(media)
    stem = os.path.splitext(name)[0]
    if args.out_dir:
        folder = args.out_dir
        os.makedirs(folder, exist_ok=True)
    elif not os.access(folder, os.W_OK):
        folder = os.path.join(args.data, 'subtitles')
        os.makedirs(folder, exist_ok=True)
        log(f'video folder not writable; writing subtitles to {folder}')
    side_path = os.path.join(folder, stem + '.tiro.json')
    log(f'start: {media}')

    side = None
    if os.path.exists(side_path):
        try:
            with open(side_path, encoding='utf-8') as f:
                side = json.load(f)
        except (OSError, ValueError):
            side = None
    fp = fingerprint(media)
    if not side or side.get('version') != SIDECAR_VERSION or side.get('fingerprint') != fp:
        side = {'version': SIDECAR_VERSION, 'media': name, 'fingerprint': fp, 'runs': []}
    old_asr = side.get('asr')
    if args.fresh or (old_asr and old_asr.get('recipe') != ASR_RECIPE):
        # the transcript is made again, so nothing derived from the old one stays: its lines, every translation
        log('asr: saved transcript and translations ignored (' +
            ('re-recognise requested' if args.fresh else 'made before speech was recognised on the whole audio') + ')')
        for k in ('asr', 'segments', 'translations', 'translation'):
            side.pop(k, None)
    if 'translation' in side:  # early 2a sidecars held a single translation
        old = side.pop('translation')
        side.setdefault('translations', {})[old.get('target', 'zh-Hans')] = old
    side_lock = threading.Lock()

    def save_side():
        with side_lock:
            write_atomic(side_path, json.dumps(side, ensure_ascii=False, indent=1))

    # ---------------- speech recognition
    asr = side.get('asr')
    want_lang = None if args.language in ('', 'auto') else args.language
    media_end = (asr or {}).get('stats', {}).get('audio_seconds')
    if asr and asr.get('complete') and media_end and (want_lang is None or asr.get('language') == want_lang):
        # Timing rules may have changed since the cache was written; apply the current ones.
        cues = settle_timing(side['segments'], media_end)
        lang = asr['language']
        orig_path = os.path.join(folder, f'{stem}.{lang}.srt')
        if not os.path.exists(orig_path):
            write_srt(orig_path, cues)
        run['asr'] = 'cached'
        log(f'asr: cache hit ({len(cues)} lines, {lang})')
        mpv.tell('aisubs-track', 'original', orig_path, lang)
    else:
        from . import asr as asr_mod
        gpus = asr_mod.cuda_devices()
        if not gpus:
            log('asr: no usable NVIDIA GPU (CUDA devices: 0); Tiro has no CPU speech model')
            status('error', 'An NVIDIA GPU is required', None)
            return 5
        status('asr', 'Loading speech model', 0)
        t0 = time.perf_counter()
        audio = asr_mod.decode_audio(media)
        speakers = None
        if not args.no_speakers:
            from . import diarize
            try:
                speakers = diarize.Background(audio, folder, log=log)
            except Exception as e:  # detection is an improvement, never a reason to lose the transcript
                log(f'speakers: could not start detection: {e!r}')
        model = asr_mod.load_model(os.path.join(args.models, ASR_MODEL))
        t_load = time.perf_counter() - t0
        log(f'asr: model loaded in {t_load:.1f} s on {model.model.device} (CUDA devices: {gpus})')
        state = {}

        def on_start(lang_found, duration):
            state['lang'], state['duration'] = lang_found, duration
            status('asr', 'Transcribing', 0)

        def on_cues(cues_so_far, done_s):
            if not cues_so_far:
                return
            path = os.path.join(folder, f'{stem}.{state["lang"]}.srt')
            write_srt(path, settle_timing([dict(c) for c in cues_so_far], state['duration']))
            mpv.tell('aisubs-track', 'original', path, state['lang'])
            status('asr', 'Transcribing', round(min(1.0, done_s / max(1.0, state['duration'])), 3))

        try:
            cues, info, stats, words = asr_mod.transcribe(model, media, language=want_lang, on_start=on_start,
                                                          on_cues=on_cues, log=log, audio=audio)
        except BaseException:
            if speakers:
                speakers.stop()
            raise
        del model, audio
        stats['model_load_seconds'] = round(t_load, 2)
        stats['device'] = 'cuda'
        lang = info.language
        speaker_info = {'engine': 'sherpa-onnx: pyannote segmentation 3.0 + NeMo TitaNet-S', 'ok': False}
        if speakers:
            status('asr', 'Separating speakers', 1.0)
            t_wait = time.perf_counter()
            turns = speakers.result()
            if turns is not None:
                whisper_lines = len(cues)
                found = len({t['speaker'] for t in turns})
                turns = diarize.bound_voices(turns)
                cues = asr_mod.cues_with_speakers(words, turns, info.language)
                voices = len({t['speaker'] for t in turns})
                if not turns:
                    log(f'speakers: {found} voices found, the main ones do not carry the dialogue; '
                        'lines are cut without speaker changes')
                speaker_info.update(ok=True, turns=len(turns), voices=voices, voices_found=found,
                                    used=bool(turns),
                                    wait_seconds=round(time.perf_counter() - t_wait, 1))
                log(f'speakers: {len(turns)} turns, {voices} voices; {whisper_lines} lines from speech recognition, '
                    f'{len(cues)} after cutting at changes '
                    f'(waited {speaker_info["wait_seconds"]} s after transcription)')
        else:
            speaker_info['skipped'] = True
        cues = settle_timing(cues, stats['audio_seconds'])
        orig_path = os.path.join(folder, f'{stem}.{lang}.srt')
        write_srt(orig_path, cues)
        side['segments'] = cues
        side['asr'] = {'model': ASR_MODEL, 'engine': 'faster-whisper/ctranslate2', 'recipe': ASR_RECIPE, 'language': lang,
                       'language_forced': bool(want_lang), 'complete': True, 'stats': stats,
                       'speakers': speaker_info, 'finished': datetime.datetime.now().isoformat(timespec='seconds')}
        side.pop('translations', None)  # a new transcript invalidates every earlier translation
        save_side()
        run['asr'] = stats
        log(f'asr: {len(cues)} lines in {stats["total_seconds"]} s (+{t_load:.1f} s model load), '
            f'{stats["realtime_factor"]}x real time')
        mpv.tell('aisubs-track', 'original', orig_path, lang)

    # ---------------- translation
    target = args.target
    if args.no_translate or lang.split('-')[0] == target.split('-')[0]:
        log('translate: skipped (' + ('disabled' if args.no_translate else f'audio is already {lang}') + ')')
        status('done', 'Original subtitles ready', 1.0)
        side['runs'].append(run | {'seconds': round(time.perf_counter() - t_run, 1), 'api_calls': 0})
        save_side()
        return 0

    # one translation per target language, so switching language never reuses another language's lines
    all_tr = side.setdefault('translations', {})
    trans = all_tr.get(target)
    # the saved choice decides whether a cached translation still fits; the key is only read to translate
    chosen = providers.summary()
    if chosen and args.model:
        chosen['model'] = args.model
    if not trans or (chosen and (trans.get('model') != chosen['model']
                                 or trans.get('provider', 'anthropic') != chosen['provider'])):
        trans = {'provider': chosen and chosen['provider'], 'model': chosen and chosen['model'], 'target': target,
                 'source_language': lang, 'chunks': {}, 'complete': False}
        all_tr[target] = trans
    tgt_path = os.path.join(folder, f'{stem}.{target}.srt')
    usage = tr.Usage()

    if trans.get('complete') and trans.get('lines'):
        lines = {int(k): v for k, v in trans['lines'].items()}
        if not os.path.exists(tgt_path):
            write_srt(tgt_path, cues, lines)
        log(f'translate: cache hit, {len(lines)} lines, 0 API calls')
        mpv.tell('aisubs-track', 'translation', tgt_path, target)
        cost = trans.get('usage_total', {}).get('cost_usd')
        status('done', 'Subtitles ready', 1.0, cost)
        side['runs'].append(run | {'translation': 'cached', 'api_calls': 0,
                                   'seconds': round(time.perf_counter() - t_run, 1)})
        save_side()
        return 0

    cfg = load_provider(args.data, args.model)
    if not cfg:
        log('translate: no translation provider and key set up; original subtitles only')
        status('error', 'No translation key: open Settings', 1.0)
        return 3
    if (trans.get('provider'), trans.get('model')) != (cfg['provider'], cfg['model']):
        trans.update(provider=cfg['provider'], model=cfg['model'], chunks={}, complete=False)
        trans.pop('context', None)
    try:
        client = providers.make_client(cfg, usage, log=log)
    except tr.ApiError as e:
        log(f'translate: provider settings unusable: {e}')
        return 4
    log(f'translate: provider {cfg["provider"]}, model {client.model}')
    t_tr = time.perf_counter()
    try:
        if not trans.get('context'):
            status('translate', 'Reading the whole transcript', 0)
            title = os.path.splitext(name)[0].replace('_', ' ').replace('.', ' ')
            trans['context'] = tr.build_context(client, cues, title, media_metadata(media, app_dir), target, log=log)
            trans['context_seconds'] = round(time.perf_counter() - t_tr, 1)
            save_side()
        else:
            log('translate: context cached')
        total = len(cues)
        prior_cost = trans.get('usage_total', {}).get('cost_usd') or 0.0

        def on_chunk(ckey, rec, all_lines):
            trans['chunks'][ckey] = rec
            trans['usage_run'] = usage.as_dict(client.model)
            write_srt(tgt_path, cues, all_lines)
            save_side()
            mpv.tell('aisubs-track', 'translation', tgt_path, target)
            run_cost = trans['usage_run']['cost_usd'] or 0.0
            status('translate', 'Translating', round(len(all_lines) / max(1, total), 3), round(prior_cost + run_cost, 4))
            log(f'translate: chunk lines {rec["a"] + 1}-{rec["b"]} done in {rec["seconds"]} s; '
                f'{len(all_lines)}/{total} lines; t+{time.perf_counter() - t_tr:.1f} s')

        lines, chash = tr.translate_document(client, cues, trans['context'], target, trans['chunks'], on_chunk,
                                             workers=args.workers, log=log)
    except tr.ApiError as e:
        log(f'translate: API error ({e.kind}): {e}')
        trans['usage_run'] = usage.as_dict(client.model)
        save_side()
        status('error', 'Translation failed: ' + str(e)[:80], None)
        return EXIT_FOR_ERROR.get(e.kind, 4)
    # keep only chunks of the current context
    trans['context_hash'] = chash
    trans['lines'] = {str(k): v for k, v in sorted(lines.items())}
    trans['missing_lines'] = [i for i in range(len(cues)) if i not in lines]
    trans['complete'] = True
    trans['seconds'] = round(time.perf_counter() - t_tr, 1)
    this_run = usage.as_dict(client.model)
    tot = trans.get('usage_total') or {}
    merged = {k: (tot.get(k) or 0) + (this_run.get(k) or 0)
              for k in ('api_calls', 'input_tokens', 'output_tokens', 'cache_write_tokens', 'cache_read_tokens')}
    merged['cost_usd'] = round((tot.get('cost_usd') or 0) + (this_run['cost_usd'] or 0), 4) if this_run['cost_usd'] is not None else None
    merged['price_per_mtok'] = this_run['price_per_mtok']
    trans['usage_total'] = merged
    trans.pop('usage_run', None)
    write_srt(tgt_path, cues, lines)
    run['translation'] = this_run | {'seconds': trans['seconds']}
    side['runs'].append(run | {'api_calls': this_run['api_calls'], 'seconds': round(time.perf_counter() - t_run, 1)})
    save_side()
    log(f'translate: done, {len(lines)}/{len(cues)} lines in {trans["seconds"]} s; this run {this_run["api_calls"]} '
        f'API calls, {this_run["input_tokens"]} in / {this_run["output_tokens"]} out / '
        f'{this_run["cache_read_tokens"]} cache-read tokens, ${this_run["cost_usd"]}')
    mpv.tell('aisubs-track', 'translation', tgt_path, target)
    status('done', 'Subtitles ready', 1.0, merged['cost_usd'])
    return 0
