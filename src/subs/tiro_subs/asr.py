"""Speech recognition: faster-whisper (CTranslate2, CUDA) -> subtitle-sized cues.

Weights live in <root>\\models, the runtime in app\\python. There is no CPU build: without a usable NVIDIA GPU
Tiro says so (cuda_devices) instead of running for hours.
"""
import glob
import os
import subprocess
import sys
import time

from . import paths


def _add_cuda_dll_dirs():
    """cuBLAS / cuDNN come from the nvidia-* wheels; Windows will not find them unless told."""
    site = os.path.join(paths.APP, 'python', 'Lib', 'site-packages')
    if not os.path.isdir(site):  # a development run from another interpreter
        site = os.path.join(os.path.dirname(sys.executable), 'Lib', 'site-packages')
    dirs = glob.glob(os.path.join(site, 'nvidia', '*', 'bin'))
    for d in dirs:
        os.add_dll_directory(d)
    os.environ['PATH'] = os.pathsep.join(dirs + [os.environ.get('PATH', '')])


def cuda_devices():
    """Number of CUDA devices CTranslate2 can use. TIRO_SIMULATE_NO_GPU=1 reports none (for testing the message)."""
    if os.environ.get('TIRO_SIMULATE_NO_GPU') == '1':
        return 0
    try:
        _add_cuda_dll_dirs()
        import ctranslate2
        return ctranslate2.get_cuda_device_count()
    except Exception:
        return 0


MAX_CHARS = 84      # a line in a language written with spaces: two rows of ~42
MAX_SECONDS = 7.0
MAX_GAP = 1.2       # s: a pause this long always ends a line
SENTENCE_END = ('.', '?', '!', '…', '。', '？', '！', '‼', '⁉', '♪')
CLAUSE_END = (',', ';', ':', '—', '、', '，', '；', '：', '・')
PUNCT = set('.,?!…;:—-、。，？！；：・「」『』（）()[]【】〈〉《》“”‘’"\'~〜♪‼⁉')
# Languages written without spaces between words: a line is measured in characters and may only be cut where a
# word can end. Rows of about 18 characters, two rows per line (professional Japanese/Chinese releases use 13-20).
UNSPACED = ('ja', 'zh', 'yue', 'th', 'lo', 'my', 'bo', 'km')
ROW_CHARS = {'ja': 18, 'zh': 18, 'yue': 18, 'ko': 20, 'th': 30}


class Profile:
    """How lines are measured and cut for one language."""

    def __init__(self, language=None, words=()):
        lang = (language or '').split('-')[0].lower()
        if not lang:  # not told: judge from the text itself
            text = ''.join(w.word for w in words)
            kana = sum('぀' <= ch <= 'ヿ' for ch in text)
            han = sum('一' <= ch <= '鿿' for ch in text)
            lang = 'ja' if kana else ('zh' if han > len(text) / 3 else '')
        self.language = lang
        self.unspaced = lang in UNSPACED
        self.row = ROW_CHARS.get(lang, 18 if self.unspaced else MAX_CHARS // 2)
        self.max_chars = 2 * self.row
        # a sentence end closes a line once it holds this much; a fragment this short joins its neighbour
        self.sentence_min = 4 if self.unspaced else 13
        self.tiny = 3 if self.unspaced else 4
        self.side_min = 2 if self.unspaced else 1


def _kind(ch):
    if 'ぁ' <= ch <= 'ゟ':
        return 'H'  # hiragana
    if '゠' <= ch <= 'ヿ' or 'ｦ' <= ch <= 'ﾟ':
        return 'K'  # katakana (with ー)
    if '一' <= ch <= '鿿' or '㐀' <= ch <= '䶿' or ch in '々〆ヶ':
        return 'C'  # han
    if ch.isalnum():
        return 'L'
    return 'O'


NEVER_FIRST = set('ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮーゝゞヽヾ々')
# Japanese: a word can begin where the script changes like this (a particle or an inflection never starts with a
# kanji after kana; okurigana and particles follow kanji/katakana as hiragana, so those changes are inside a word).
JA_WORD_START = {('H', 'C'), ('H', 'K'), ('K', 'C'), ('C', 'K'), ('H', 'L'), ('K', 'L'), ('C', 'L'), ('L', 'H'),
                 ('L', 'K'), ('L', 'C')}


def _clean(text):
    return text.strip()


def break_score(prev, nxt, prof):
    """How good a line break between two Whisper tokens is; 0 means it is not allowed (inside a word).

    Allowed: after punctuation, at the end of a Whisper segment, at a pause, and at a word boundary (a token with a
    leading space in spaced languages; a script change that starts a word in Japanese; a token edge in Chinese)."""
    a, b = prev.word.rstrip(), nxt.word
    bs = b.strip()
    if not bs or not a.strip():
        return 0.0
    if bs[0] in PUNCT and bs[0] not in '「『（(【〈《“‘':
        return 0.0  # never start a line with closing punctuation
    pause = max(0.0, nxt.start - prev.end)
    if a.endswith(SENTENCE_END):
        base = 4.0
    elif a.endswith(CLAUSE_END):
        base = 3.0
    elif getattr(prev, 'seg_end', False):
        base = 3.0
    elif pause >= 0.25:
        base = 2.0
    elif not prof.unspaced:
        base = 1.0 if b[:1].isspace() else 0.0
    elif bs[0] in NEVER_FIRST:
        base = 0.0
    elif prof.language == 'ja':
        base = 1.0 if (_kind(a[-1]), _kind(bs[0])) in JA_WORD_START or bs[0] in '「『（(' else 0.0
    else:
        base = 0.5  # Chinese and the like: Whisper's tokens are mostly whole words
    return base + min(pause, 1.0) if base else 0.0


def _text(ws):
    return ''.join(w.word for w in ws).strip()


def _length(ws):
    return len(_text(ws))


def _speaker_of(ws):
    """The voice that speaks most of these words (by duration), or None."""
    share = {}
    for w in ws:
        sp = getattr(w, 'speaker', None)
        if sp is not None:
            share[sp] = share.get(sp, 0.0) + max(w.end - w.start, 0.01)
    return max(share, key=share.get) if share else None


def _cue(ws):
    cue = {'start': round(ws[0].start, 3), 'end': round(ws[-1].end, 3), 'text': _text(ws)}
    sp = _speaker_of(ws)
    if sp is not None:
        cue['speaker'] = sp
    return cue


SNAP_SECONDS = 0.35  # how far a turn edge from diarization can be off (its frames are ~17 ms, its smoothing ~0.3 s)


def _speaker_cuts(words, scores, prof):
    """Boundaries where a change of voice ends a line. A change only ever picks the best allowed break within
    SNAP_SECONDS of where diarization put it (never across another change); with no allowed break near it, or
    when it would leave a piece too short to read, it cuts nothing."""
    changes = [i for i in range(1, len(words))
               if getattr(words[i], 'speaker', None) is not None and getattr(words[i - 1], 'speaker', None) is not None
               and words[i].speaker != words[i - 1].speaker]
    cuts = set()
    for n, i in enumerate(changes):
        lo_bound = changes[n - 1] + 1 if n else 1
        hi_bound = changes[n + 1] - 1 if n + 1 < len(changes) else len(words) - 1
        at = words[i].start
        cands = [j for j in range(lo_bound, hi_bound + 1)
                 if scores[j] > 0 and abs(words[j].start - at) <= SNAP_SECONDS]
        if not cands:
            continue
        j = max(cands, key=lambda k: (scores[k], -abs(words[k].start - at)))
        # the pieces either side, up to the next hard boundary or change
        left = right = 0
        k = j - 1
        while k >= 0 and left < prof.side_min:
            left += len(words[k].word.strip())
            if k and (scores[k] >= 3 or words[k].start - words[k - 1].end >= MAX_GAP):
                break
            k -= 1
        k = j
        while k < len(words) and right < prof.side_min:
            right += len(words[k].word.strip())
            k += 1
            if k < len(words) and (scores[k] >= 3 or words[k].start - words[k - 1].end >= MAX_GAP):
                break
        if left >= prof.side_min and right >= prof.side_min:
            cuts.add(j)
    return cuts


def _split(ws, scores, offset, prof):
    """Cut a piece that is too long (characters or seconds) at its best allowed break, preferring a balanced cut."""
    if len(ws) < 2 or (_length(ws) <= prof.max_chars and ws[-1].end - ws[0].start <= MAX_SECONDS):
        return [ws]
    total = max(1, _length(ws))
    dur = max(0.01, ws[-1].end - ws[0].start)
    best, best_key = None, None
    for j in range(1, len(ws)):
        s = scores[offset + j]
        if s <= 0:
            continue
        left = _length(ws[:j])
        balance = max(abs(2 * left - total) / total, abs(2 * (ws[j].start - ws[0].start) - dur) / dur)
        key = s - 3.0 * balance - (3.0 if min(left, total - left) < prof.tiny else 0.0)
        if best_key is None or key > best_key:
            best, best_key = j, key
    if best is None:  # no allowed break at all (one very long word run): cut at the middle token
        best = len(ws) // 2
    return _split(ws[:best], scores, offset, prof) + _split(ws[best:], scores, offset + best, prof)


def _merge_tiny(pieces, prof):
    """A fragment shorter than prof.tiny joins the neighbour it is spoken with (touching, same voice), if the line
    still fits; standalone interjections after a pause stay lines of their own."""
    out = list(pieces)
    k = 0
    while k < len(out):
        p = out[k]
        if len(out) == 1 or _length(p) >= prof.tiny:
            k += 1
            continue
        options = []
        if k:
            q = out[k - 1]
            gap = p[0].start - q[-1].end
            if gap < 0.3 and not _text(q).endswith(SENTENCE_END) and _speaker_of(q) == _speaker_of(p):
                options.append((gap, k - 1))
        if k + 1 < len(out):
            q = out[k + 1]
            gap = q[0].start - p[-1].end
            if gap < 0.3 and not _text(p).endswith(SENTENCE_END) and _speaker_of(q) == _speaker_of(p):
                options.append((gap, k + 1))
        merged = False
        for _gap, other in sorted(options):
            a, b = (other, k) if other < k else (k, other)
            joined = out[a] + out[b]
            if _length(joined) <= prof.max_chars and joined[-1].end - joined[0].start <= MAX_SECONDS:
                out[a:b + 1] = [joined]
                k = a
                merged = True
                break
        if not merged:
            k += 1
    return out


def make_cues(words, language=None):
    """Group Whisper tokens into subtitle lines. Lines end only at allowed breaks (break_score): a sentence end
    once the line holds enough, every Whisper segment end, every pause of MAX_GAP, and a change of voice moved to the
    nearest allowed break; a line longer than the language's limit is cut at its best allowed break."""
    words = [w for w in words if w.word.strip()]
    if not words:
        return []
    prof = Profile(language, words)
    scores = [0.0] + [break_score(words[i - 1], words[i], prof) for i in range(1, len(words))]
    speaker_cuts = _speaker_cuts(words, scores, prof)
    pieces, start, held = [], 0, 0
    for i in range(1, len(words)):
        held += len(words[i - 1].word.strip())
        prev = words[i - 1]
        cut = words[i].start - prev.end >= MAX_GAP
        if scores[i] > 0:
            cut = cut or getattr(prev, 'seg_end', False) or i in speaker_cuts
            cut = cut or (prev.word.rstrip().endswith(SENTENCE_END) and held >= prof.sentence_min)
        if cut:
            pieces.append((start, i))
            start, held = i, 0
    pieces.append((start, len(words)))
    out = []
    for a, b in pieces:
        out.extend(_split(words[a:b], scores, a, prof))
    return [_cue(p) for p in _merge_tiny(out, prof)]


def _cues_from_words(words, language=None):
    return make_cues(words, language)


def load_model(model_dir, device='cuda'):
    _add_cuda_dll_dirs()
    from faster_whisper import WhisperModel
    # CTranslate2 reads model.bin from disk very slowly on Windows (18 s for 1.6 GB, measured 2026-10-19);
    # handing it the bytes takes about 3 s in total.
    files = {}
    for name in os.listdir(model_dir):
        p = os.path.join(model_dir, name)
        if os.path.isfile(p) and name.endswith(('.bin', '.json', '.txt')):
            with open(p, 'rb') as f:
                files[name] = f.read()
    return WhisperModel(model_dir, device=device, compute_type='float16' if device == 'cuda' else 'int8', files=files)


class Word:
    __slots__ = ('start', 'end', 'word', 'speaker', 'seg_end')

    def __init__(self, start, end, word, speaker=None, seg_end=False):
        self.start, self.end, self.word, self.speaker, self.seg_end = start, end, word, speaker, seg_end


TIMELESS = 0.02  # a word shorter than this has no usable timestamp
TOUCH = 0.05     # words this close are spoken together
FLICKER = 0.5    # s: a voice heard this briefly between two stretches of one other voice is a labelling slip


def assign_speakers(words, turns, reach=1.0):
    """Give each word the voice that covers most of it (speaker turns from diarize.py).

    A word no turn touches takes the nearest turn within `reach` seconds, else the voice of the word before it
    (or after it, at the very start), so an unlabelled word never splits a line by itself. Overlapping speech
    is decided per word: each line still has exactly one voice. A voice that appears for under FLICKER seconds
    inside one other voice's speech is taken as a slip of the clustering and relabelled."""
    out = []
    for w in words:
        best, best_overlap, best_gap = None, 0.0, reach
        for t in turns:
            overlap = min(w.end, t['end']) - max(w.start, t['start'])
            if overlap > best_overlap:
                best, best_overlap = t['speaker'], overlap
            elif best_overlap <= 0:
                gap = max(t['start'] - w.end, w.start - t['end'])
                if gap < best_gap:
                    best, best_gap = t['speaker'], gap
        out.append(Word(w.start, w.end, w.word, best, getattr(w, 'seg_end', False)))
    # A word Whisper gave no length (start == end) carries no timing evidence: which turn it falls in is chance,
    # and on its own it would become a line too short to show. It belongs to the word it is spoken with: the next
    # word when they touch, else the one before.
    for i, w in enumerate(out):
        if w.end - w.start < TIMELESS:
            nxt = out[i + 1] if i + 1 < len(out) else None
            prev = out[i - 1] if i else None
            if nxt and nxt.end - nxt.start >= TIMELESS and nxt.start - w.end < TOUCH:
                w.speaker = nxt.speaker
            elif prev:
                w.speaker = prev.speaker
    known = None
    for w in out:
        if w.speaker is None:
            w.speaker = known
        known = w.speaker
    for w in reversed(out):
        if w.speaker is None:
            w.speaker = known
        known = w.speaker
    runs = []  # [first, last] word index of each stretch of one voice
    for i, w in enumerate(out):
        if runs and out[runs[-1][1]].speaker == w.speaker:
            runs[-1][1] = i
        else:
            runs.append([i, i])
    for n in range(1, len(runs) - 1):
        a, b = runs[n]
        if (out[runs[n - 1][0]].speaker == out[runs[n + 1][0]].speaker
                and out[b].end - out[a].start < FLICKER):
            for k in range(a, b + 1):
                out[k].speaker = out[runs[n - 1][0]].speaker
    return out


def cues_with_speakers(words, turns, language=None):
    return make_cues(assign_speakers(words, turns) if turns else words, language)


# ---------------------------------------------------------------- timing from the voice itself
FRAME = 0.02          # s per energy frame
VOICE_DB = 6.0        # a frame this far above the local noise floor carries voice
BRIDGE = 0.25         # s: quieter frames inside a word up to this long still belong to it


def plausible_seconds(text, unspaced):
    """The longest a token of this text can take to say (generous: drawn-out vowels included)."""
    n = len(text.strip()) or 1
    return 0.5 + (0.3 if unspaced else 0.09) * n


def _voiced_frames(audio, s, e):
    """(frame start times, voiced mask) for [s, e], judged against the noise floor of the 30 s around it."""
    import numpy as np
    sr, hop = 16000, int(16000 * FRAME)
    lo = max(0, int((s - 15) * sr))
    hi = min(len(audio), int((e + 15) * sr))
    x = np.asarray(audio[lo:hi], dtype=np.float32)
    n = len(x) // hop
    if n < 2:
        return None, None
    fr = x[:n * hop].reshape(n, hop)
    db = 10 * np.log10((fr * fr).mean(axis=1) + 1e-10)
    floor = float(np.percentile(db, 20))
    times = lo / sr + np.arange(n) * FRAME
    inside = (times + FRAME > s) & (times < e)
    return times[inside], (db[inside] > max(floor + VOICE_DB, -60.0))


def voiced_span(audio, s, e, cap, at_end):
    """The part of [s, e] a token was really spoken in: at most `cap` long, taken at the end of the span when the
    token leads into the next word (it follows a silence Whisper stretched it over), else at its start."""
    import numpy as np
    times, voiced = _voiced_frames(audio, s, e) if audio is not None else (None, None)
    if times is None or not voiced.any():
        return (max(s, e - cap), e) if at_end else (s, min(e, s + cap))
    idx = np.flatnonzero(voiced)
    if at_end:
        j = len(idx) - 1
        end = min(e, float(times[idx[j]]) + FRAME)
        while j and times[idx[j]] - times[idx[j - 1]] <= BRIDGE and end - times[idx[j - 1]] <= cap:
            j -= 1
        start = max(s, float(times[idx[j]]), end - cap)
    else:
        j = 0
        start = max(s, float(times[idx[0]]))
        while j + 1 < len(idx) and times[idx[j + 1]] - times[idx[j]] <= BRIDGE and times[idx[j + 1]] + FRAME - start <= cap:
            j += 1
        end = min(e, float(times[idx[j]]) + FRAME, start + cap)
    if end - start < 0.12:  # a token is never shown shorter than this; keep it inside Whisper's span
        start, end = (max(s, end - 0.12), end) if at_end else (start, min(e, start + 0.12))
    return round(start, 3), round(end, 3)


def trim_to_voice(words, audio, unspaced, prev_end=None):
    """Whisper hears the whole soundtrack, so a token next to a long silence can be given that silence too (a
    first word after 20 s of quiet spanning all 20 s). Such a token keeps only the part with voice in it; tokens of
    plausible length are left exactly as Whisper timed them. Audio is never removed, only timing corrected."""
    spans = [(w.start, w.end) for w in words]
    for i, w in enumerate(words):
        s, e = spans[i]
        cap = plausible_seconds(w.word, unspaced)
        if e - s <= cap:
            continue
        before = spans[i - 1][1] if i else (prev_end if prev_end is not None else -1e9)
        after = spans[i + 1][0] if i + 1 < len(spans) else 1e9
        w.start, w.end = voiced_span(audio, s, e, cap, at_end=(after - e) <= (s - before))
    return words


# ---------------------------------------------------------------- what Whisper says when nobody does
# Phrases Whisper is known to produce from silence or music (its training data: YouTube end cards, fansub
# credits). A segment made of nothing but these is dropped before it becomes a line. Compared without spaces,
# punctuation or case.
HALLUCINATIONS = (
    'ご視聴ありがとうございました', 'ご清聴ありがとうございました', '最後までご視聴いただきありがとうございました',
    'ご視聴いただきありがとうございました', 'チャンネル登録お願いします', 'チャンネル登録をお願いします',
    'チャンネル登録よろしくお願いします', '高評価とチャンネル登録お願いします', '字幕視聴ありがとうございました',
    '请不吝点赞订阅转发打赏支持明镜与点点栏目', '請不吝點贊訂閱轉發打賞支持明鏡與點點欄目', '字幕由amaraorg社区提供',
    '字幕由amaraorg社區提供', '谢谢观看', '謝謝觀看', '感谢观看', '感謝觀看', '订阅我的频道', '訂閱我的頻道',
    'thanksforwatching', 'thankyouforwatching', 'thankyousomuchforwatching', 'pleasesubscribe',
    'pleaselikeandsubscribe', 'likeandsubscribe', 'subtitlesbytheamaraorgcommunity', 'transcriptionbycastingwords',
    'subtitlesbysubtitleeditor', 'soustitrageststfr', 'sottotitolicreatidallacomunitàamaraorg',
    'untertitelimauftragdeszdffür', 'untertitelderamaraorgcommunity', '시청해주셔서감사합니다', '구독과좋아요부탁드립니다',
)


def _norm(text):
    import unicodedata
    return ''.join(ch for ch in text.lower() if not unicodedata.category(ch)[0] in 'PSZC')


def is_hallucination(text):
    rest = _norm(text)
    if not rest:
        return False
    for p in sorted(HALLUCINATIONS, key=len, reverse=True):
        rest = rest.replace(p, '')
    return not rest


FFMPEG = paths.FFMPEG


def decode_audio(media, ffmpeg=FFMPEG, stream=0):
    """First (or chosen) audio stream -> 16 kHz mono float32, decoded by the ffmpeg Tiro already ships."""
    import numpy as np
    cmd = [ffmpeg, '-nostdin', '-v', 'error', '-i', media, '-map', f'0:a:{stream}', '-vn', '-ac', '1', '-ar', '16000',
           '-f', 's16le', '-']
    r = subprocess.run(cmd, capture_output=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError('ffmpeg could not decode audio: ' + r.stderr.decode('utf-8', 'replace')[-300:])
    return np.frombuffer(r.stdout, np.int16).astype(np.float32) / 32768.0


HALLUCINATION_SILENCE = 2.0  # s: a doubtful segment next to a pause this long is skipped (faster-whisper)
LANGUAGE_WINDOWS = 6         # 30-s windows Whisper may look at to tell the language (an intro can be music)


def transcribe(model, media, language=None, on_start=None, on_cues=None, log=print, audio=None):
    """Transcribe media (or already decoded 16 kHz audio). on_start(language, duration) once known;
    on_cues(all_cues_so_far, seconds_done) as segments arrive (at most every 2 s, and once at the end).
    Returns (cues, info, stats, words); words keep their timings so lines can be re-cut at speaker changes.

    Whisper hears the whole soundtrack, window by window, and decides from the audio itself where nothing is
    said (its no-speech probability with the log-probability check, retried at higher temperatures when the
    text is doubtful). A separate speech detector used to pick the audio first (Silero VAD through
    BatchedInferencePipeline): audio it rejected never reached Whisper. On a long recording it rejected most of
    minutes 20-60 (0.1-0.4 % of frames above its 0.5 threshold, under 1.5 % even at 0.1) although the
    soundtrack there is as loud as elsewhere and Whisper transcribes dialogue from it, so whole scenes had
    no subtitles (measured 2026-11-10)."""
    t0 = time.perf_counter()
    if audio is None:
        audio = decode_audio(media)
    t_decode = time.perf_counter() - t0
    duration = len(audio) / 16000.0
    segments, info = model.transcribe(audio, language=language, word_timestamps=True,
                                      condition_on_previous_text=False, vad_filter=False,
                                      hallucination_silence_threshold=HALLUCINATION_SILENCE,
                                      language_detection_segments=LANGUAGE_WINDOWS)
    log(f'asr: audio {duration:.1f} s decoded in {t_decode:.1f} s; language {info.language} '
        f'(p={info.language_probability:.2f}{", forced" if language else ""})')
    if on_start:
        on_start(info.language, duration)
    lang = info.language
    unspaced = Profile(lang).unspaced
    cues, all_words = [], []
    dropped = 0
    last_report = 0.0
    for seg in segments:
        if is_hallucination(seg.text or ''):
            dropped += 1
            log(f'asr: dropped {seg.start:.1f}-{seg.end:.1f} s {seg.text.strip()!r} (a phrase Whisper makes up)')
            continue
        # Whisper can place a final word past the end of the audio it was given; nothing is said there.
        words = [Word(min(w.start, duration), min(w.end, duration), w.word) for w in seg.words or []]
        if not words and seg.text.strip():
            # no word timings: the segment stands as one word
            words = [Word(min(seg.start, duration), min(seg.end, duration), ' ' + seg.text.strip())]
        words = [w for w in words if w.word.strip()]
        if not words:
            continue
        trim_to_voice(words, audio, unspaced, prev_end=all_words[-1].end if all_words else None)
        words[-1].seg_end = True
        cues.extend(make_cues(words, lang))
        all_words.extend(words)
        now = time.perf_counter()
        if on_cues and now - last_report > 2.0:
            last_report = now
            on_cues(cues, seg.end)
    cues = make_cues(all_words, lang)
    t_total = time.perf_counter() - t0
    stats = {'audio_seconds': round(duration, 2), 'decode_seconds': round(t_decode, 2),
             'total_seconds': round(t_total, 2), 'realtime_factor': round(duration / t_total, 1) if t_total else None,
             'language': info.language, 'language_probability': round(info.language_probability, 3),
             'speech_detection': 'whisper no-speech (no VAD)', 'timing': 'tokens trimmed to voiced audio',
             'hallucinations_dropped': dropped}
    if on_cues:
        on_cues(cues, duration)
    return cues, info, stats, all_words
