"""Offline tests for the AI subtitle pipeline's pure parts (no GPU, no API).

Run: python -m unittest discover -s tests -p "test_subs.py"
"""
import json
import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src', 'subs'))
from tiro_subs import asr, pipeline, translate as tr  # noqa: E402


def cue(s, e, text='x'):
    return {'start': s, 'end': e, 'text': text}


class ChunkTests(unittest.TestCase):
    def test_chunks_cover_every_line_once_in_order(self):
        cues = [cue(i * 2.0, i * 2.0 + 1.5) for i in range(437)]
        cues[100]['start'] += 0  # uniform
        ranges = tr.chunk_ranges(cues)
        flat = [k for a, b in ranges for k in range(a, b)]
        self.assertEqual(flat, list(range(437)))
        self.assertTrue(all(b - a <= 40 for a, b in ranges))

    def test_chunk_prefers_long_pause(self):
        cues = [cue(i * 2.0, i * 2.0 + 1.5) for i in range(60)]
        for c in cues[33:]:  # 10 s pause after line 33
            c['start'] += 10
            c['end'] += 10
        a, b = tr.chunk_ranges(cues)[0]
        self.assertEqual((a, b), (0, 33))

    def test_chunk_respects_time_limit(self):
        cues = [cue(i * 20.0, i * 20.0 + 5) for i in range(30)]
        self.assertTrue(all(cues[b - 1]['end'] - cues[a]['start'] <= 240 for a, b in tr.chunk_ranges(cues)))

    def test_chunk_key_changes_with_text_and_context(self):
        cues = [cue(0, 1, 'hello'), cue(2, 3, 'world')]
        k1 = tr.chunk_key(cues, 0, 2, 'ctxA')
        self.assertNotEqual(k1, tr.chunk_key(cues, 0, 2, 'ctxB'))
        cues[1]['text'] = 'there'
        self.assertNotEqual(k1, tr.chunk_key(cues, 0, 2, 'ctxA'))


class ParseTests(unittest.TestCase):
    def test_parse_ids_and_fullwidth_bar(self):
        got = tr._parse('12|你好\n13｜ 再见 \nnoise\n99|ignored', {12, 13})
        self.assertEqual(got, {12: '你好', 13: '再见'})


class CostTests(unittest.TestCase):
    def test_sonnet_cost_from_usage(self):
        u = tr.Usage()
        u.add({'input_tokens': 1_000_000, 'output_tokens': 100_000, 'cache_creation_input_tokens': 10_000,
               'cache_read_input_tokens': 200_000})
        d = u.as_dict('claude-sonnet-5-5')
        # 2.00 + 1.00 + 0.025 + 0.02, computed by hand from the published prices
        self.assertAlmostEqual(d['cost_usd'], 3.045, places=4)
        self.assertEqual(d['api_calls'], 1)

    def test_unknown_model_has_no_cost(self):
        u = tr.Usage()
        u.add({'input_tokens': 10})
        self.assertIsNone(u.as_dict('some-future-model')['cost_usd'])
        self.assertEqual(tr.price_for('claude-sonnet-4-5-20250929'), tr.PRICES['claude-sonnet-4-5'])


class TimingTests(unittest.TestCase):
    def test_short_cue_extended_but_not_into_next(self):
        cues = [cue(0.0, 0.4, 'Certified.'), cue(1.0, 2.0, 'Gosh, that took a while to say out loud.')]
        pipeline.settle_timing(cues, 60.0)
        self.assertAlmostEqual(cues[0]['end'], 0.94)
        self.assertGreaterEqual(cues[1]['end'], 2.0)

    def test_long_cue_untouched(self):
        cues = [cue(0.0, 6.0, 'short')]
        pipeline.settle_timing(cues, 60.0)
        self.assertEqual(cues[0]['end'], 6.0)

    def test_last_cue_never_outlasts_the_media(self):
        # Seen on a real 180 s clip: the last line was held 1.4 s past the end and lengthened the MKV.
        cues = [cue(179.07, 179.6, "So, you see, I couldn't...")]
        pipeline.settle_timing(cues, 180.0)
        self.assertEqual(cues[0]['end'], 180.0)


class WordGroupingTests(unittest.TestCase):
    def w(self, s, e, word):
        return types.SimpleNamespace(start=s, end=e, word=word)

    def test_breaks_at_sentence_end_and_long_gap(self):
        words = [self.w(0, 0.3, ' Hello'), self.w(0.3, 0.6, ' there,'), self.w(0.6, 0.9, ' friend.'),
                 self.w(1.0, 1.2, ' Next'), self.w(1.2, 1.4, ' one'), self.w(4.0, 4.2, ' later')]
        cues = asr._cues_from_words(words)
        self.assertEqual([c['text'] for c in cues], ['Hello there, friend.', 'Next one', 'later'])

    def test_hard_limit_on_length(self):
        words = [self.w(i * 0.2, i * 0.2 + 0.2, ' word') for i in range(40)]
        self.assertTrue(all(len(c['text']) <= asr.MAX_CHARS for c in asr._cues_from_words(words)))


class SrtTests(unittest.TestCase):
    def test_write_srt_skips_untranslated_and_renumbers(self):
        cues = [cue(0, 1.5, 'a'), cue(2, 3, 'b'), cue(3661.25, 3662, 'c')]
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'x.srt')
            pipeline.write_srt(p, cues, {0: '甲', 2: '丙'})
            text = open(p, encoding='utf-8').read()
        self.assertEqual(text, '1\n00:00:00,000 --> 00:00:01,500\n甲\n\n2\n01:01:01,250 --> 01:01:02,000\n丙\n')

    def test_key_reader_accepts_bom_and_missing(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(pipeline.load_key(d))
            with open(os.path.join(d, 'api_keys.json'), 'w', encoding='utf-8-sig') as f:
                json.dump({'anthropic': ' test-value '}, f)
            self.assertEqual(pipeline.load_key(d), 'test-value')


class AtomicWriteTests(unittest.TestCase):
    def test_replace_waits_for_a_reader_to_close(self):
        # the player holds the .srt open for a moment while reloading it; the write must not fail
        import threading
        d = tempfile.mkdtemp()
        p = os.path.join(d, 'x.srt')
        pipeline.write_atomic(p, 'one')
        f = open(p, encoding='utf-8')
        threading.Timer(0.3, f.close).start()
        pipeline.write_atomic(p, 'two')
        with open(p, encoding='utf-8') as g:
            self.assertEqual(g.read(), 'two')

class TargetTests(unittest.TestCase):
    def test_prompt_follows_target_language(self):
        ctx = {'work': 'w', 'synopsis': 's', 'characters': [], 'glossary': []}
        ja = tr._system_prompt(ctx, 'ja')
        self.assertIn('Japanese subtitles', ja)
        self.assertNotIn('Mandarin', ja)
        self.assertIn('Mandarin', tr._system_prompt(ctx, 'zh-Hans'))
        self.assertIn('xx-Test', tr._system_prompt(ctx, 'xx-Test'))  # unknown tag still works

    def test_context_hash_differs_by_target(self):
        self.assertNotEqual(tr.context_hash({'a': 1}, 'm', 'ja'), tr.context_hash({'a': 1}, 'm', 'zh-Hans'))

if __name__ == '__main__':
    unittest.main()
