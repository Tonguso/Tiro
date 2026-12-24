"""Translation providers and the user's provider choice (stdlib only).

Every provider offers the same call, message(system, user, max_tokens) -> (text, stop_reason), so the translation
method in translate.py (whole-transcript context, glossary, chunks with neighbours, one line per cue id) is the
same whichever service the user picked.

    anthropic   Anthropic Messages API
    openai      OpenAI Chat Completions
    gemini      Google Gemini through its OpenAI-compatible endpoint
    deepseek    DeepSeek (OpenAI-compatible)
    compatible  any OpenAI-compatible server: base URL + model + key (Qwen, Kimi, a local server, ...)

The choice lives in <home>\\provider.json. The key is encrypted with Windows DPAPI for the current Windows user,
so the file is useless when copied to another account or machine. A key is never logged or written elsewhere,
and error texts from a service are scrubbed of anything that looks like a key before anyone sees them.
"""
import base64
import ctypes
import ctypes.wintypes as wt
import json
import threading
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from . import paths

# Default models read from each provider's documentation on 2026-10-22; the user can type any other model id.
PROVIDERS = {
    'anthropic': {'name': 'Anthropic (Claude)', 'model': 'claude-sonnet-5-5',
                  'url': 'https://api.anthropic.com/v1/messages', 'keys_page': 'https://console.anthropic.com/settings/keys'},
    'openai': {'name': 'OpenAI', 'model': 'gpt-6.1-sol',
               'url': 'https://api.openai.com/v1/chat/completions', 'keys_page': 'https://platform.openai.com/api-keys'},
    'gemini': {'name': 'Google Gemini', 'model': 'gemini-3.8-flash',
               'url': 'https://generativelanguage.googleapis.com/v1beta/openai/chat/completions',
               'keys_page': 'https://aistudio.google.com/apikey'},
    'deepseek': {'name': 'DeepSeek', 'model': 'deepseek-flash',
                 'url': 'https://api.deepseek.com/chat/completions', 'keys_page': 'https://platform.deepseek.com/api_keys'},
    'compatible': {'name': 'OpenAI-compatible', 'model': '', 'url': '', 'keys_page': ''},
}
ORDER = ['anthropic', 'openai', 'gemini', 'deepseek', 'compatible']
ANTHROPIC_VERSION = '2023-06-01'


class ApiError(Exception):
    """kind: auth | not_found | rate | network | bad_request | server | empty | config."""

    def __init__(self, kind, message, status=None):
        super().__init__(message)
        self.kind, self.status = kind, status


def redact(text, key=None):
    """Remove the key, and anything shaped like an API key, from a service's error text."""
    text = str(text)
    if key:
        text = text.replace(key, '****')
        for n in (16, 12, 8):  # services sometimes echo a prefix or suffix of the key
            if len(key) > n:
                text = text.replace(key[:n], '****').replace(key[-n:], '****')
    text = re.sub(r'(sk|key|AIza)[-_A-Za-z0-9*]{12,}', r'\1-****', text)
    return re.sub(r'[A-Za-z0-9_\-]{32,}', '****', text)


# Some services answer an unknown model with 400/422 instead of 404 (DeepSeek "Model Not Exist", Gemini
# "models/x is not found"). Only a phrase about the model counts, so "max_tokens is not supported with this
# model" stays a bad request.
_MODEL_MISSING = re.compile(
    r'model[_ ]not[_ ]found|invalid[_ ]model|(unknown|unsupported|no such) model'
    r'|models?\b(?:[^.\n]|\.(?=\S)){0,80}?\b(does not exist|not exist|not found|is not supported|not available|is invalid)', re.I)


def _kind(status, detail=''):
    if status in (401, 403):
        return 'auth'
    if status == 404:
        return 'not_found'
    if status in (402, 429):
        return 'rate'
    if status in (400, 422):
        return 'not_found' if _MODEL_MISSING.search(detail or '') else 'bad_request'
    return 'server'


NETWORK_WAIT_SECONDS = 30 * 60


class Client:
    """Common HTTP part: POST JSON, retry what is worth retrying, count tokens."""
    provider = None
    retries = 6
    network_wait = NETWORK_WAIT_SECONDS

    def __init__(self, key, model, usage, url, log=print, timeout=180):
        # Parallel chunks share one outage budget, including chunks still in the executor queue.
        self._network_lock = threading.Lock()
        self._deadline = None
        self._key = key  # never logged, never written anywhere
        self.model, self.usage, self.url, self.log, self.timeout = model, usage, url, log, timeout

    def headers(self):
        raise NotImplementedError

    def body(self, system, user, max_tokens):
        raise NotImplementedError

    def parse(self, resp):
        raise NotImplementedError

    def message(self, system, user, max_tokens=4096):
        data = json.dumps(self.body(system, user, max_tokens)).encode('utf-8')
        delay = 4.0
        attempt = 0
        while True:
            started = time.monotonic()
            timeout = self.timeout
            with self._network_lock:
                if self._deadline is not None:
                    timeout = min(timeout, self._deadline - started)
                    if timeout <= 0:
                        raise ApiError('network', 'network: retry window expired')
            req = urllib.request.Request(self.url, data=data, method='POST',
                                         headers=dict(self.headers(), **{'content-type': 'application/json'}))
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    resp = json.load(r)
                with self._network_lock:
                    self._deadline = None
                return self.parse(resp)
            except urllib.error.HTTPError as e:
                with self._network_lock:
                    self._deadline = None
                detail = redact(e.read().decode('utf-8', 'replace')[:400], self._key)
                if e.code in (429, 500, 502, 503, 504, 529) and attempt < self.retries:
                    try:
                        wait = float(e.headers.get('retry-after') or delay)
                    except ValueError:
                        wait = delay
                    attempt += 1
                    self.log(f'api: HTTP {e.code}, retry in {wait:.0f} s')
                    time.sleep(wait)
                    delay = min(delay * 2, 60)
                    continue
                raise ApiError(_kind(e.code, detail), f'HTTP {e.code}: {detail}', e.code) from None
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                if self.network_wait:
                    with self._network_lock:
                        if self._deadline is None:
                            self._deadline = started + self.network_wait
                        remaining = self._deadline - time.monotonic()
                    wait = min(delay, remaining)
                else:  # Settings connection test retains its short retry limit.
                    wait = delay if attempt < self.retries else 0
                    attempt += 1
                if wait <= 0:
                    raise ApiError('network', redact(f'network: {getattr(e, "reason", e)}', self._key)) from None
                self.log(f'api: network error ({type(e).__name__}), retry in {wait:.0f} s; attempt_ns={time.monotonic_ns()}')
                time.sleep(wait)
                delay = min(delay * 2, 60)
            except ValueError:
                raise ApiError('server', 'the service sent a reply that is not JSON') from None


class Anthropic(Client):
    provider = 'anthropic'

    def headers(self):
        return {'x-api-key': self._key, 'anthropic-version': ANTHROPIC_VERSION}

    def body(self, system, user, max_tokens):
        # current models reject temperature; system may carry cache_control blocks
        return {'model': self.model, 'max_tokens': max_tokens, 'system': system,
                'messages': [{'role': 'user', 'content': user}]}

    def parse(self, resp):
        self.usage.add(resp.get('usage', {}))
        text = ''.join(b.get('text', '') for b in resp.get('content', []) if b.get('type') == 'text')
        return text, resp.get('stop_reason')


def _flat(system):
    if isinstance(system, list):
        return '\n\n'.join(b.get('text', '') for b in system)
    return system


class OpenAICompatible(Client):
    provider = 'compatible'
    token_field = 'max_tokens'
    extra = {}
    token_factor = 1  # reasoning models spend output tokens on thinking; give them room

    def headers(self):
        return {'authorization': 'Bearer ' + self._key} if self._key else {}

    def body(self, system, user, max_tokens):
        body = {'model': self.model,
                'messages': [{'role': 'system', 'content': _flat(system)}, {'role': 'user', 'content': user}],
                self.token_field: max_tokens * self.token_factor}
        body.update(self.extra)
        return body

    def parse(self, resp):
        u = resp.get('usage') or {}
        cached = (u.get('prompt_tokens_details') or {}).get('cached_tokens') or u.get('prompt_cache_hit_tokens') or 0
        self.usage.add({'input_tokens': (u.get('prompt_tokens') or 0) - cached,
                        'output_tokens': u.get('completion_tokens') or 0, 'cache_read_input_tokens': cached})
        choices = resp.get('choices') or []
        if not choices:
            raise ApiError('empty', 'the service returned no answer')
        msg = choices[0].get('message') or {}
        content = msg.get('content')
        if isinstance(content, list):
            content = ''.join(p.get('text', '') for p in content if isinstance(p, dict))
        return content or '', choices[0].get('finish_reason')


class OpenAI(OpenAICompatible):
    provider = 'openai'
    token_field = 'max_completion_tokens'
    extra = {'reasoning_effort': 'low'}
    token_factor = 4


class Gemini(OpenAICompatible):
    provider = 'gemini'
    extra = {'reasoning_effort': 'low'}
    token_factor = 4


class DeepSeek(OpenAICompatible):
    provider = 'deepseek'


CLASSES = {'anthropic': Anthropic, 'openai': OpenAI, 'gemini': Gemini, 'deepseek': DeepSeek,
           'compatible': OpenAICompatible}


def endpoint(provider, base_url=''):
    if provider != 'compatible':
        return PROVIDERS[provider]['url']
    url = (base_url or '').strip().rstrip('/')
    if not re.match(r'^https?://[^\s/]+', url):
        raise ApiError('config', 'base URL must start with http:// or https://')
    return url if url.endswith('/chat/completions') else url + '/chat/completions'


def make_client(cfg, usage, log=print):
    """cfg: {'provider', 'model', 'base_url', 'key'} as returned by load()."""
    provider = cfg.get('provider')
    if provider not in CLASSES:
        raise ApiError('config', f'unknown provider {provider!r}')
    model = (cfg.get('model') or PROVIDERS[provider]['model']).strip()
    if not model:
        raise ApiError('config', 'no model given')
    url = cfg.get('url_override') or endpoint(provider, cfg.get('base_url'))
    return CLASSES[provider](cfg.get('key') or '', model, usage, url, log=log)


def test_call(cfg, timeout=40):
    """A tiny request that proves key, model and address work. Returns None or raises ApiError."""
    from .translate import Usage
    client = make_client(cfg, Usage(), log=lambda *_: None)
    client.timeout, client.retries, client.network_wait = timeout, 1, 0
    client.message('Reply with the single word OK.', 'OK?', max_tokens=16)
    return None


# ------------------------------------------------------------------ the services' model lists (for the dropdown)
# Endpoints and reply shapes read from each provider's API reference on 2026-10-23:
#   openai, deepseek, compatible  GET {base}/models          {"data": [{"id", "created"?, "shutdown_date"?}]}
#   anthropic                     GET /v1/models?limit=&after_id=   {"data": [{"id", "created_at", "lifecycle"}],
#                                                                      "has_more", "last_id"}
#   gemini                        GET /v1beta/models?key=&pageSize=&pageToken=
#                                     {"models": [{"name": "models/x", "supportedGenerationMethods"}], "nextPageToken"}

MODELS_URLS = {'openai': 'https://api.openai.com/v1/models', 'anthropic': 'https://api.anthropic.com/v1/models',
               'gemini': 'https://generativelanguage.googleapis.com/v1beta/models',
               'deepseek': 'https://api.deepseek.com/models'}
# Loose: drop only what is plainly not a chat model; anything else stays and the test call has the last word.
NOT_CHAT = re.compile(r'embed|whisper|tts|dall-e|image|moderation|transcribe|realtime|audio|search'
                      r'|^(text-|code-)?(davinci|babbage|curie|ada)\b', re.I)


def models_url(provider, base_url=''):
    if provider != 'compatible':
        return MODELS_URLS[provider]
    url = endpoint('compatible', base_url)
    return url[:-len('/chat/completions')] + '/models'


def parse_models(provider, resp, today=None):
    """One page of a service's reply -> [(model id, release time or '')], minus models the service retires."""
    today = today or time.strftime('%Y-%m-%d')
    out = []
    if provider == 'gemini':
        for m in resp.get('models') or []:
            if 'generateContent' in (m.get('supportedGenerationMethods') or []):
                name = str(m.get('name') or '')
                out.append((name[len('models/'):] if name.startswith('models/') else name, ''))
        return [o for o in out if o[0]]
    items = resp if isinstance(resp, list) else resp.get('data') or []
    for m in items:
        if not isinstance(m, dict) or not m.get('id'):
            continue
        if m.get('lifecycle') in ('deprecated', 'retired'):  # Anthropic: closed to new users
            continue
        if m.get('shutdown_date') and str(m['shutdown_date'])[:10] <= today:  # OpenAI
            continue
        when = m.get('created_at') or m.get('created') or ''
        if isinstance(when, (int, float)):
            when = time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(when))
        out.append((str(m['id']), str(when)))
    return out


def tidy_models(entries, default=''):
    """Filter and order for the dropdown: newest first when dated, otherwise A-Z; the default model on top."""
    seen, rows = set(), []
    for mid, when in entries:
        if mid not in seen and not NOT_CHAT.search(mid):
            seen.add(mid)
            rows.append((mid, when))
    rows.sort(key=lambda r: r[0])
    rows.sort(key=lambda r: r[1], reverse=True)  # stable: undated ids stay A-Z after dated ones
    ids = [r[0] for r in rows]
    if default in ids:
        ids.remove(default)
        ids.insert(0, default)
    return ids


def _get_json(url, headers, key, timeout, retries=1):
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            detail = redact(e.read().decode('utf-8', 'replace')[:300], key)
            if e.code in (429, 500, 502, 503, 504, 529) and attempt < retries:
                time.sleep(1)
                continue
            raise ApiError(_kind(e.code, detail), f'HTTP {e.code}: {detail}', e.code) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            if attempt < retries:
                time.sleep(1)
                continue
            raise ApiError('network', redact(f'network: {getattr(e, "reason", e)}', key)) from None
        except ValueError:
            raise ApiError('server', 'the service sent a model list that is not JSON') from None


def list_models(cfg, timeout=10, max_pages=10):
    """The chat models the service offers this key, for the dropdown. Raises ApiError; the caller treats any
    failure as 'type the model yourself'."""
    provider, key = cfg.get('provider'), cfg.get('key') or ''
    if provider not in CLASSES:
        raise ApiError('config', f'unknown provider {provider!r}')
    url = models_url(provider, cfg.get('base_url'))
    entries = []
    if provider == 'anthropic':
        headers = {'x-api-key': key, 'anthropic-version': ANTHROPIC_VERSION}
        after = ''
        for _ in range(max_pages):
            page = _get_json(url + '?limit=1000' + ('&after_id=' + urllib.parse.quote(after) if after else ''),
                             headers, key, timeout)
            entries += parse_models(provider, page)
            after = page.get('last_id') or ''
            if not page.get('has_more') or not after:
                break
    elif provider == 'gemini':
        token = ''
        for _ in range(max_pages):
            q = {'key': key, 'pageSize': 1000}
            if token:
                q['pageToken'] = token
            page = _get_json(url + '?' + urllib.parse.urlencode(q), {}, key, timeout)
            entries += parse_models(provider, page)
            token = page.get('nextPageToken') or ''
            if not token:
                break
    else:
        headers = {'authorization': 'Bearer ' + key} if key else {}
        entries = parse_models(provider, _get_json(url, headers, key, timeout))
    return tidy_models(entries, PROVIDERS[provider]['model'])


# ------------------------------------------------------------------ storage (DPAPI for the key)

class _Blob(ctypes.Structure):
    _fields_ = [('cbData', wt.DWORD), ('pbData', ctypes.POINTER(ctypes.c_char))]


def _dpapi(data, protect):
    crypt = ctypes.windll.crypt32
    buf = ctypes.create_string_buffer(data, len(data))
    src, out = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), _Blob()
    entropy = b'Tiro translation key'
    ebuf = ctypes.create_string_buffer(entropy, len(entropy))
    ent = _Blob(len(entropy), ctypes.cast(ebuf, ctypes.POINTER(ctypes.c_char)))
    fn = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    ok = fn(ctypes.byref(src), None, ctypes.byref(ent), None, None, 0x01, ctypes.byref(out))  # UI_FORBIDDEN
    if not ok:
        raise OSError('DPAPI failed')
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def protect(key):
    return base64.b64encode(_dpapi(key.encode('utf-8'), True)).decode('ascii')


def unprotect(blob):
    return _dpapi(base64.b64decode(blob), False).decode('utf-8')


def load(path=None):
    """The saved choice with the decrypted key, or None when nothing usable is saved."""
    path = path or paths.provider_file()
    try:
        with open(path, encoding='utf-8-sig') as f:
            data = json.load(f)
        key = unprotect(data['key_dpapi']) if data.get('key_dpapi') else ''
    except (OSError, ValueError, KeyError):
        return None
    if data.get('provider') not in CLASSES or not key:
        return None
    return {'provider': data['provider'], 'model': data.get('model') or PROVIDERS[data['provider']]['model'],
            'base_url': data.get('base_url', ''), 'key': key}


def save(cfg, path=None):
    path = path or paths.provider_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = {'provider': cfg['provider'], 'model': cfg.get('model') or PROVIDERS[cfg['provider']]['model'],
            'base_url': cfg.get('base_url', '') if cfg['provider'] == 'compatible' else '',
            'key_dpapi': protect(cfg['key']), 'key_last4': cfg['key'][-4:],
            'saved': time.strftime('%Y-%m-%dT%H:%M:%S')}
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def summary(path=None):
    """What the window may show without decrypting: provider, model, base URL, last four characters."""
    path = path or paths.provider_file()
    try:
        with open(path, encoding='utf-8-sig') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if data.get('provider') not in CLASSES or not data.get('key_dpapi'):
        return None
    return {'provider': data['provider'], 'model': data.get('model') or PROVIDERS[data['provider']]['model'],
            'base_url': data.get('base_url', ''), 'key_last4': data.get('key_last4', '')}


def mask(last4):
    return '••••••••' + (last4 or '')
