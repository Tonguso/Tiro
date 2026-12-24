"""Translation providers against a local mock HTTP server (no network, no real keys).

Every provider except Anthropic is verified ONLY here, by mocked responses shaped like each service's documented
reply; Anthropic is additionally run live by the acceptance runs.
Run: python -m unittest discover -s tests -p test_providers.py -v
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src' / 'subs'))
from tiro_subs import providers, translate as tr  # noqa: E402

GOOD = 'sk-test-GOODKEY-0123456789abcdefWXYZ'
BAD = 'sk-test-BADKEY-9876543210fedcbaQRST'


class Mock(BaseHTTPRequestHandler):
    requests = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['content-length'])))
        key = self.headers.get('x-api-key') or (self.headers.get('authorization') or '').replace('Bearer ', '')
        Mock.requests.append({'path': self.path, 'headers': {k.lower(): v for k, v in self.headers.items()}, 'body': body})
        anthropic = self.path.endswith('/v1/messages')
        if key != GOOD:
            # real services echo part of the key in their 401 text; Tiro must not pass that on
            msg = f'Incorrect API key provided: {key[:12]}...{key[-4:]} ({key})'
            err = ({'type': 'error', 'error': {'type': 'authentication_error', 'message': msg}} if anthropic
                   else {'error': {'message': msg, 'type': 'invalid_request_error', 'code': 'invalid_api_key'}})
            return self.reply(401, err)
        if body.get('model') == 'missing-model':
            return self.reply(404, {'error': {'message': 'The model `missing-model` does not exist'}})
        if body.get('model') == 'busy-model':
            return self.reply(429, {'error': {'message': 'rate limited'}}, {'retry-after': '0'})
        user = body['messages'][-1]['content']
        if 'Return only a JSON object' in user:
            text = json.dumps({'work': 'test', 'synopsis': 's', 'register': 'r', 'characters': [], 'glossary': [],
                               'asr_fixes': []})
        elif 'OK?' in user:
            text = 'OK'
        else:
            block = user.split('Translate these lines:\n', 1)[1].split('\n\n', 1)[0]
            out = []
            for line in block.splitlines():
                i, rest = line.split('|', 1)
                out.append(f'{i}|译{i}')
            text = '\n'.join(out)
        if anthropic:
            return self.reply(200, {'content': [{'type': 'text', 'text': text}], 'stop_reason': 'end_turn',
                                    'usage': {'input_tokens': 100, 'output_tokens': 20,
                                              'cache_creation_input_tokens': 5, 'cache_read_input_tokens': 7}})
        usage = {'prompt_tokens': 120, 'completion_tokens': 30}
        if self.path.startswith('/deepseek'):
            usage['prompt_cache_hit_tokens'] = 40
        else:
            usage['prompt_tokens_details'] = {'cached_tokens': 50}
        return self.reply(200, {'choices': [{'message': {'role': 'assistant', 'content': text},
                                             'finish_reason': 'stop'}], 'usage': usage})

    def reply(self, code, obj, headers=None):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header('content-type', 'application/json')
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header('content-length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


PATHS = {'anthropic': '/v1/messages', 'openai': '/v1/chat/completions',
         'gemini': '/v1beta/openai/chat/completions', 'deepseek': '/deepseek/chat/completions',
         'compatible': '/compat/v1/chat/completions'}


class Providers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Mock)
        cls.base = f'http://127.0.0.1:{cls.server.server_address[1]}'
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        Mock.requests.clear()

    def cfg(self, provider, key=GOOD, model=''):
        c = {'provider': provider, 'model': model, 'key': key, 'base_url': ''}
        if provider == 'compatible':
            c['base_url'] = self.base + '/compat/v1'
            c['model'] = model or 'qwen-test'
        else:
            c['url_override'] = self.base + PATHS[provider]
        return c

    def test_five_providers_listed_with_default_models(self):
        self.assertEqual(providers.ORDER, ['anthropic', 'openai', 'gemini', 'deepseek', 'compatible'])
        for p in providers.ORDER[:4]:
            self.assertTrue(providers.PROVIDERS[p]['model'], p)
        self.assertEqual(providers.PROVIDERS['compatible']['model'], '')

    def test_test_call_succeeds_for_every_provider(self):
        for p in providers.ORDER:
            with self.subTest(p):
                self.assertIsNone(providers.test_call(self.cfg(p)))
        sent = {r['path']: r for r in Mock.requests}
        a = sent['/v1/messages']
        self.assertEqual(a['headers']['x-api-key'], GOOD)
        self.assertEqual(a['headers']['anthropic-version'], providers.ANTHROPIC_VERSION)
        self.assertEqual(a['body']['model'], 'claude-sonnet-5-5')
        o = sent['/v1/chat/completions']['body']
        self.assertEqual((o['model'], o['reasoning_effort']), ('gpt-6.1-sol', 'low'))
        self.assertIn('max_completion_tokens', o)
        self.assertNotIn('max_tokens', o)
        g = sent['/v1beta/openai/chat/completions']['body']
        self.assertEqual((g['model'], g['reasoning_effort']), ('gemini-3.8-flash', 'low'))
        d = sent['/deepseek/chat/completions']['body']
        self.assertEqual(d['model'], 'deepseek-flash')
        self.assertNotIn('reasoning_effort', d)
        self.assertEqual(sent['/compat/v1/chat/completions']['body']['model'], 'qwen-test')
        for r in Mock.requests:
            if r['path'] != '/v1/messages':
                self.assertEqual(r['headers']['authorization'], 'Bearer ' + GOOD)

    def test_bad_key_is_auth_error_without_any_key_fragment(self):
        for p in providers.ORDER:
            with self.subTest(p):
                with self.assertRaises(providers.ApiError) as cm:
                    providers.test_call(self.cfg(p, key=BAD))
                e = cm.exception
                self.assertEqual((e.kind, e.status), ('auth', 401))
                for frag in (BAD, BAD[:16], BAD[-12:], BAD[:12], BAD[-8:]):
                    self.assertNotIn(frag, str(e))

    def test_missing_model_and_rate_limit_and_network(self):
        with self.assertRaises(providers.ApiError) as cm:
            providers.test_call(self.cfg('openai', model='missing-model'))
        self.assertEqual(cm.exception.kind, 'not_found')
        with self.assertRaises(providers.ApiError) as cm:
            providers.test_call(self.cfg('deepseek', model='busy-model'))
        self.assertEqual(cm.exception.kind, 'rate')
        self.assertEqual(len([r for r in Mock.requests if r['body']['model'] == 'busy-model']), 2)  # one retry
        dead = self.cfg('gemini')
        dead['url_override'] = 'http://127.0.0.1:9/v1beta/openai/chat/completions'
        with patch('time.sleep'):
            with self.assertRaises(providers.ApiError) as cm:
                providers.test_call(dead, timeout=2)
        self.assertEqual(cm.exception.kind, 'network')

    def test_compatible_needs_a_real_address_and_model(self):
        with self.assertRaises(providers.ApiError) as cm:
            providers.make_client({'provider': 'compatible', 'model': 'x', 'base_url': 'localhost:8000', 'key': 'k'},
                                  tr.Usage())
        self.assertEqual(cm.exception.kind, 'config')
        with self.assertRaises(providers.ApiError):
            providers.make_client({'provider': 'compatible', 'model': '', 'base_url': 'http://h/v1', 'key': 'k'},
                                  tr.Usage())
        self.assertEqual(providers.endpoint('compatible', 'http://h:1/v1/'), 'http://h:1/v1/chat/completions')
        self.assertEqual(providers.endpoint('compatible', 'https://h/v1/chat/completions'),
                         'https://h/v1/chat/completions')

    def test_whole_document_translation_is_the_same_for_every_provider(self):
        cues = [{'start': i * 2.0, 'end': i * 2.0 + 1.5, 'text': f'Line {i}.', 'speaker': f'S{i % 2}'}
                for i in range(45)]
        for p in providers.ORDER:
            with self.subTest(p):
                Mock.requests.clear()
                usage = tr.Usage()
                client = providers.make_client(self.cfg(p), usage, log=lambda *_: None)
                ctx = tr.build_context(client, cues, 'title', {}, 'zh-Hans', log=lambda *_: None)
                done = {}
                lines, _ = tr.translate_document(client, cues, ctx, 'zh-Hans', {},
                                                 lambda k, rec, all_lines: done.update(rec['lines']),
                                                 workers=2, log=lambda *_: None)
                self.assertEqual(sorted(lines), list(range(45)))  # one line per cue id: boundaries kept
                self.assertEqual(lines[7], '译8')
                texts = json.dumps([r['body'] for r in Mock.requests], ensure_ascii=False)
                self.assertIn('(S0) Line 0.', texts)
                self.assertIn('(S1) Line 1.', texts)
                self.assertIn('never move words from one id to another', texts)
                self.assertGreaterEqual(usage.calls, 3)
                if p == 'anthropic':
                    self.assertEqual((usage.cache_read, usage.cache_write), (7 * usage.calls, 5 * usage.calls))
                    self.assertIsNotNone(usage.as_dict(client.model)['cost_usd'])
                else:
                    cached = 40 if p == 'deepseek' else 50
                    self.assertEqual((usage.input, usage.cache_read), ((120 - cached) * usage.calls, cached * usage.calls))
                    self.assertEqual(usage.output, 30 * usage.calls)

    def test_speaker_tag_echoed_by_a_model_is_removed(self):
        self.assertEqual(tr._parse('3| (S1) 你好\n4|（S0）再见', {3, 4}), {3: '你好', 4: '再见'})


class Storage(unittest.TestCase):
    def test_key_is_encrypted_in_the_user_home_and_summary_masks_it(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {'TIRO_HOME': home}):
            self.assertIsNone(providers.load())
            self.assertIsNone(providers.summary())
            providers.save({'provider': 'deepseek', 'model': '', 'key': GOOD})
            raw = Path(home, 'provider.json').read_text(encoding='utf-8')
            data = json.loads(raw)
            self.assertEqual(data['provider'], 'deepseek')
            self.assertEqual(data['model'], 'deepseek-flash')
            for frag in (GOOD, GOOD[:16], GOOD[-12:]):
                self.assertNotIn(frag, raw)
            self.assertEqual(providers.load()['key'], GOOD)
            s = providers.summary()
            self.assertEqual((s['provider'], s['key_last4']), ('deepseek', 'WXYZ'))
            self.assertEqual(providers.mask(s['key_last4']), '••••••••WXYZ')
            providers.save({'provider': 'compatible', 'model': 'kimi-x', 'base_url': 'https://h/v1', 'key': GOOD})
            self.assertEqual(providers.load()['base_url'], 'https://h/v1')

    def test_redact(self):
        text = providers.redact(f'bad key {GOOD} / {GOOD[:12]}... / AIzaSyD-abcdefghijklmnop', GOOD)
        for frag in (GOOD, GOOD[:12], GOOD[-4:] + ' ', 'AIzaSyD-abcdefghijklmnop'):
            self.assertNotIn(frag, text)


if __name__ == '__main__':
    unittest.main()
