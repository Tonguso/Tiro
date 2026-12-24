"""Document translation of a transcript with whichever provider the user chose (providers.py, stdlib only).

Quality comes from context, not from translating line by line:
  1. one call reads the whole transcript and returns a synopsis, a character list and a glossary (names, terms);
  2. the lines are cut into chunks; each chunk is translated with the synopsis and glossary (prompt-cached),
     the preceding lines (and their translation when that chunk is already done) and the lines that follow.
Chunks run in parallel, in time order, so the part near the playhead is ready first.
"""
import concurrent.futures as cf
import hashlib
import json
import re
import threading
import time

from .providers import ApiError  # noqa: F401  (callers catch translate.ApiError)

# USD per million tokens: input, output, 5-minute cache write, cache read.
# Source: platform.claude.com/docs/en/about-claude/pricing, read 2026-10-19. Unknown models: tokens kept, cost None.
PRICES = {
    'claude-sonnet-5-5': (2.0, 10.0, 2.5, 0.10),
    'claude-sonnet-5': (2.0, 10.0, 2.5, 0.20),
    'claude-opus-5-5': (4.0, 20.0, 5.0, 0.20),
    'claude-opus-5': (5.0, 25.0, 6.25, 0.50),
    'claude-haiku-5-5': (0.10, 0.50, 0.125, 0.01),
    'claude-sonnet-4-6': (3.0, 15.0, 3.75, 0.30),
    'claude-sonnet-4-5': (3.0, 15.0, 3.75, 0.30),
    'claude-haiku-4-5': (1.0, 5.0, 1.25, 0.10),
}

# Target subtitle languages (BCP-47 tag -> name, how to speak, reading speed, punctuation, names, filler example).
STYLES = {
    'zh-Hans': ('Simplified Chinese (mainland usage)', 'natural spoken Mandarin as used in mainland China',
                'roughly 8 Chinese characters per second of display at most',
                'full-width Chinese punctuation inside a line; no full stop or comma at the end of a line; keep ？ ！ and …… '
                'where they carry tone; use “” for quotes',
                'transliterate in the standard Xinhua way', '嗯 or 喂'),
    'zh-Hant': ('Traditional Chinese (Taiwan usage)', 'natural spoken Mandarin as used in Taiwan, in Traditional characters',
                'roughly 8 Chinese characters per second of display at most',
                'full-width punctuation inside a line; no full stop or comma at the end of a line; keep ？ ！ and …… '
                'where they carry tone; use 「」 for quotes',
                'use the established Taiwan rendering, else transliterate consistently', '嗯 or 喂'),
    'en': ('English', 'natural, idiomatic spoken English', 'roughly 17 characters per second of display at most',
           'normal English punctuation', 'keep names in their usual English spelling or standard romanisation',
           'Mm or Hey'),
    'ja': ('Japanese', 'natural spoken Japanese as in a professional Japanese subtitle release',
           'roughly 4 Japanese characters per second of display at most',
           'Japanese punctuation; no 。 at the end of a line; use 「」 for quotes',
           'write foreign names in katakana consistently', 'うん or おい'),
    'ko': ('Korean', 'natural spoken Korean', 'roughly 7 Korean characters per second of display at most',
           'normal Korean punctuation; no full stop at the end of a line', 'write foreign names in standard Hangul',
           '음 or 야'),
}


def style_for(target):
    if target in STYLES:
        return STYLES[target]
    return (target, f'natural spoken language for the tag {target}', 'roughly 17 characters per second of display at most',
            'normal punctuation for that language', 'use the usual spelling for names in that language', 'a short interjection')


TARGETS = {k: v[0] for k, v in STYLES.items()}


def price_for(model):
    for k in sorted(PRICES, key=len, reverse=True):
        if model == k or model.startswith(k + '-'):
            return PRICES[k]
    return None


class Usage:
    def __init__(self):
        self.lock = threading.Lock()
        self.calls = 0
        self.input = self.output = self.cache_write = self.cache_read = 0

    def add(self, u):
        with self.lock:
            self.calls += 1
            self.input += u.get('input_tokens', 0) or 0
            self.output += u.get('output_tokens', 0) or 0
            self.cache_write += u.get('cache_creation_input_tokens', 0) or 0
            self.cache_read += u.get('cache_read_input_tokens', 0) or 0

    def as_dict(self, model):
        p = price_for(model)
        cost = None
        if p:
            cost = round((self.input * p[0] + self.output * p[1] + self.cache_write * p[2] + self.cache_read * p[3]) / 1e6, 4)
        return {'api_calls': self.calls, 'input_tokens': self.input, 'output_tokens': self.output,
                'cache_write_tokens': self.cache_write, 'cache_read_tokens': self.cache_read,
                'cost_usd': cost, 'price_per_mtok': p and {'input': p[0], 'output': p[1], 'cache_write': p[2], 'cache_read': p[3]}}


def _ts(t):
    return f'{int(t // 3600)}:{int(t // 60) % 60:02}:{int(t) % 60:02}'


def _who(cue):
    """' (S1)' when speaker detection marked the voice: one voice per line, never a character name."""
    return f' ({cue["speaker"]})' if cue.get('speaker') else ''


def build_context(client, cues, title, metadata, target, log=print):
    """One pass over the whole transcript: synopsis, characters and glossary in the target language."""
    lines = '\n'.join(f'[{_ts(c["start"])}]{_who(c)} {c["text"]}' for c in cues)
    meta = '\n'.join(f'{k}: {v}' for k, v in metadata.items() if v) or '(none)'
    system = ('You prepare a professional subtitle translator for a film or video. You read the full transcript and '
              'produce reference material that keeps names, terms and tone consistent across the whole translation.')
    user = f"""File name: {title}
Container metadata:
{meta}

Transcript (automatic speech recognition; may contain recognition errors, especially in names):
{lines}

Return only a JSON object, no prose, with these keys:
"work": what this most likely is (title and year if you can tell, else a short description),
"synopsis": 120-220 words in English: premise, setting/era, who the main people are and how they relate, tone,
"register": 1-3 sentences on the speech style a {style_for(target)[0]} subtitle should use (era, slang, formality, humour),
"characters": [{{"name": as heard (correct obvious recognition errors), "target": the name in {style_for(target)[0]} as it would appear in a professional release, "gender": "m"/"f"/"?", "role": a few words}}],
"glossary": [{{"source": term or recurring phrase, "target": consistent rendering, "note": optional}}] (places, organisations, jargon, running jokes, recurring idioms; at most 60 entries),
"asr_fixes": [{{"heard": misrecognised word, "meant": likely correct word}}] (only confident ones)."""
    text, _ = client.message(system, user, max_tokens=6000)
    m = re.search(r'\{.*\}', text, re.S)
    if not m:
        raise ApiError('context step returned no JSON')
    ctx = json.loads(m.group(0))
    log(f'context: work={ctx.get("work")!r}; {len(ctx.get("characters", []))} characters, '
        f'{len(ctx.get("glossary", []))} glossary entries')
    return ctx


def _system_prompt(ctx, target):
    chars = '\n'.join(f'- {c.get("name")} -> {c.get("target")} ({c.get("gender", "?")}; {c.get("role", "")})'
                      for c in ctx.get('characters', []))
    gloss = '\n'.join(f'- {g.get("source")} -> {g.get("target")}' + (f' ({g["note"]})' if g.get('note') else '')
                      for g in ctx.get('glossary', []))
    fixes = '\n'.join(f'- "{f.get("heard")}" is probably "{f.get("meant")}"' for f in ctx.get('asr_fixes', []))
    lang, speech, speed, punct, names, filler = style_for(target)
    return f"""You are a senior subtitle translator producing {lang} subtitles for a film, of the quality of a professional theatrical release. A native viewer should feel the subtitles were written by a person, not a machine.

How to translate:
- Translate meaning, intent and tone, not words. Use {speech} that these characters would say in this situation; render idioms, wordplay and jokes with expressions that have the same effect.
- Keep the speaker's register: fast banter stays snappy, formal speech stays formal. Do not add explanations or translator notes.
- Subtitles must be readable in the time they are on screen: be concise ({speed}); cut filler, never meaning.
- Each input line has an id and must get exactly one output line with the same id. A sentence split across several lines may be rephrased so each line reads naturally on its own, keeping each part on its own id, in order. When a line is only a piece of a sentence that cannot stand on its own, give the whole sentence on the earlier id and leave the later id empty.
- An empty translation (id| with nothing after it) means nothing is shown for that line. Use it for a line that is only noise, breathing, a sound, garbled recognition or a phrase with no meaning in the scene. A short real interjection may be kept (for example {filler}). Never write a placeholder, a note or a sound description such as （省略）, （噪音）, (noise), [music] or ……; leave the line empty instead.
- A tag such as (S0) or (S1) after the time marks which voice speaks the line, from automatic speaker detection (it can be wrong, and it is not a name). Lines with different tags are different people: never move words from one id to another and never write a tag in your output.
- Names and terms: always use the renderings below. A person introduced in the transcript but missing here: {names}, and keep it consistent.
- The transcript comes from speech recognition and may contain errors; translate what was most plausibly said.
- Punctuation: {punct}.
- Output only lines of the form  id|translation  with no other text.

The work: {ctx.get('work', 'unknown')}
Synopsis: {ctx.get('synopsis', '')}
Register: {ctx.get('register', '')}

Characters:
{chars or '- (none identified)'}

Glossary:
{gloss or '- (none)'}

Likely recognition errors:
{fixes or '- (none)'}"""


def context_hash(ctx, model, target):
    return hashlib.sha256(json.dumps([ctx, model, target], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def chunk_ranges(cues, size=40, max_seconds=240):
    """Cut cues into chunks of at most `size` lines / `max_seconds`, preferring a cut at a long pause."""
    out, i, n = [], 0, len(cues)
    while i < n:
        j = i
        while j < n and j - i < size and cues[j]['end'] - cues[i]['start'] < max_seconds:
            j += 1
        if j < n and j - i >= size // 2:
            # back up to the longest pause in the last third of the chunk
            lo = i + (2 * (j - i)) // 3
            best = max(range(lo, j), key=lambda k: cues[k + 1]['start'] - cues[k]['end'] if k + 1 < n else 0)
            j = best + 1
        out.append((i, max(j, i + 1)))
        i = max(j, i + 1)
    return out


def chunk_key(cues, a, b, chash):
    src = json.dumps([[c['start'], c['end'], c['text']] for c in cues[a:b]], ensure_ascii=False)
    return hashlib.sha256((chash + src).encode('utf-8')).hexdigest()[:20]


_LINE = re.compile(r'^\s*(\d+)\s*[|｜]\s*(.*?)\s*$')
# A line that is only a bracketed note, a sound or bare punctuation is not a subtitle (for example: （省略）,
# （噪音）); it is kept as an empty translation, which shows nothing.
_NOTE = re.compile(r'^\s*[(（\[［【〔<＜][^)）\]］】〕>＞]*[)）\]］】〕>＞]\s*$')
_BARE = re.compile(r'^[\s.,…。，、!?！？~〜・\-—♪*]*$')


def is_placeholder(text):
    return bool(_NOTE.match(text) or _BARE.match(text))


def _parse(text, ids):
    got = {}
    for line in text.splitlines():
        m = _LINE.match(line)
        if m and int(m.group(1)) in ids:
            t = re.sub(r'^[(（]S\d+[)）]\s*', '', m.group(2).strip())
            got[int(m.group(1))] = '' if is_placeholder(t) else t
    return got


def translate_chunk(client, system, cues, a, b, done_lines, before=14, after=6):
    """Translate cues[a:b]; ids are 1-based cue numbers. done_lines: {index: translation} known so far."""
    ctx_before = []
    for k in range(max(0, a - before), a):
        t = done_lines.get(k)
        ctx_before.append(f'{k + 1}|{_who(cues[k])} {cues[k]["text"]}' + (f'   => {t}' if t else ''))
    ctx_after = [f'{k + 1}|{_who(cues[k])} {cues[k]["text"]}' for k in range(b, min(len(cues), b + after))]
    body = [f'{k + 1}| [{_ts(cues[k]["start"])}]{_who(cues[k])} {cues[k]["text"]}' for k in range(a, b)]
    user = ''
    if ctx_before:
        user += 'Lines just before (context only, with the translation already used where available):\n' + '\n'.join(ctx_before) + '\n\n'
    user += 'Translate these lines:\n' + '\n'.join(body) + '\n\n'
    if ctx_after:
        user += 'Lines that follow (context only, do not translate):\n' + '\n'.join(ctx_after) + '\n'
    ids = set(range(a + 1, b + 1))
    sys_blocks = [{'type': 'text', 'text': system, 'cache_control': {'type': 'ephemeral'}}]
    text, _ = client.message(sys_blocks, user, max_tokens=4096)
    got = _parse(text, ids)
    missing = sorted(ids - got.keys())
    if missing:
        retry = user + f'\nYour previous answer missed ids {missing}. Output every id from {a + 1} to {b}.'
        text, _ = client.message(sys_blocks, retry, max_tokens=4096)
        got.update({k: v for k, v in _parse(text, ids).items() if k not in got})
    return {k - 1: v for k, v in got.items()}


def translate_document(client, cues, ctx, target, cached_chunks, on_chunk, workers=6, log=print, should_stop=None):
    """Translate all chunks not in cached_chunks; on_chunk(key, record, all_lines) after each one (any thread).

    Returns {cue index: translation}. cached_chunks: {key: {'a','b','lines': {index: text}}}."""
    chash = context_hash(ctx, client.model, target)
    system = _system_prompt(ctx, target)
    ranges = chunk_ranges(cues)
    lines, lock = {}, threading.Lock()
    todo = []
    for a, b in ranges:
        key = chunk_key(cues, a, b, chash)
        rec = cached_chunks.get(key)
        if rec:
            lines.update({int(k): v for k, v in rec['lines'].items()})
        else:
            todo.append((a, b, key))
    log(f'translate: {len(ranges)} chunks, {len(ranges) - len(todo)} cached, {len(todo)} to do, {workers} in parallel')

    def work(a, b, key):
        if should_stop and should_stop():
            return
        t0 = time.perf_counter()
        with lock:
            snapshot = dict(lines)
        got = translate_chunk(client, system, cues, a, b, snapshot)
        rec = {'a': a, 'b': b, 'lines': {str(k): v for k, v in sorted(got.items())},
               'missing': [k for k in range(a, b) if k not in got], 'seconds': round(time.perf_counter() - t0, 1),
               'finished': time.time()}
        with lock:
            lines.update(got)
            on_chunk(key, rec, dict(lines))

    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(work, a, b, key) for a, b, key in todo]  # submitted in time order
        for f in cf.as_completed(futs):
            f.result()
    return lines, chash
