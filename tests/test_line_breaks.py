"""Lines end at language units and are timed by the voice (offline regressions)."""
from pathlib import Path
import sys
import types
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src' / 'subs'))
from tiro_subs import asr, ass  # noqa: E402
from tiro_subs import translate as tr  # noqa: E402
from tiro_subs import diarize  # noqa: E402
from tiro_subs.asr import Word  # noqa: E402


def toks(spec, seg_end_last=True):
    """spec: [(start, end, token)] as Whisper gives Japanese: sub-word tokens without spaces."""
    ws = [Word(s, e, t) for s, e, t in spec]
    if seg_end_last:
        ws[-1].seg_end = True
    return ws


class JapaneseBreaks(unittest.TestCase):
    def test_voice_change_inside_a_word_does_not_cut_it(self):
        # 疲労困憊 split as 困|憊 by a speaker label flip: no word boundary near it, so no cut
        ws = toks([(0.0, 0.4, 'ほんとに'), (0.4, 0.9, '疲労'), (0.9, 1.3, '困'), (1.3, 1.7, '憊'), (1.7, 2.0, 'だ')])
        turns = [{'start': 0.0, 'end': 1.25, 'speaker': 'S0'}, {'start': 1.25, 'end': 2.1, 'speaker': 'S1'}]
        cues = asr.cues_with_speakers(ws, turns, 'ja')
        self.assertEqual([c['text'] for c in cues], ['ほんとに疲労困憊だ'])

    def test_voice_change_moves_to_the_nearest_word_boundary(self):
        ws = toks([(0.0, 0.4, 'そう'), (0.4, 0.7, 'です'), (0.7, 0.9, 'ね'), (1.0, 1.3, '今日'), (1.3, 1.5, 'は'),
                   (1.5, 1.9, '休み')])
        turns = [{'start': 0.0, 'end': 1.1, 'speaker': 'S0'}, {'start': 1.1, 'end': 2.0, 'speaker': 'S1'}]
        cues = asr.cues_with_speakers(ws, turns, 'ja')
        self.assertEqual([(c['text'], c['speaker']) for c in cues], [('そうですね', 'S0'), ('今日は休み', 'S1')])

    def test_full_width_sentence_end_closes_a_line(self):
        ws = toks([(0.0, 0.5, 'わかった'), (0.5, 0.6, '。'), (0.7, 1.0, 'じゃあ'), (1.0, 1.4, '行こう')])
        self.assertEqual([c['text'] for c in asr.make_cues(ws, 'ja')], ['わかった。', 'じゃあ行こう'])

    def test_long_japanese_line_is_cut_at_a_clause_mark_within_the_limit(self):
        spec, t = [], 0.0
        for tok in ['今日', 'は', '朝', 'から', 'ずっと', '雨', 'が', '降っ', 'て', 'いた', 'ので', '、',
                    '私', 'は', '家', 'で', '本', 'を', '読ん', 'で', 'ゆっくり', '過ごし', 'まし', 'た']:
            spec.append((t, t + 0.2, tok))
            t += 0.2
        cues = asr.make_cues(toks(spec), 'ja')
        self.assertGreater(len(cues), 1)
        self.assertTrue(all(len(c['text']) <= 36 for c in cues))
        self.assertTrue(cues[0]['text'].endswith('、'))

    def test_one_character_fragment_joins_the_line_it_is_spoken_with(self):
        ws = toks([(0.0, 0.5, 'そうだ'), (0.5, 0.7, 'よ')])
        ws[0].seg_end = True  # Whisper ended its segment one token early
        self.assertEqual([c['text'] for c in asr.make_cues(ws, 'ja')], ['そうだよ'])

    def test_segment_ends_are_kept(self):
        ws = toks([(0.0, 0.5, 'はい'), (0.9, 1.3, 'お願い'), (1.3, 1.6, 'します')])  # an answer, a pause, a request
        ws[0].seg_end = True
        self.assertEqual([c['text'] for c in asr.make_cues(ws, 'ja')], ['はい', 'お願いします'])


class VoicedTiming(unittest.TestCase):
    def audio(self, voiced, seconds):
        """Silence with noise-free tones at the voiced (start, end) spans."""
        import numpy as np
        x = np.full(int(seconds * 16000), 1e-4, dtype=np.float32)
        for s, e in voiced:
            n = int(e * 16000) - int(s * 16000)
            x[int(s * 16000):int(e * 16000)] = 0.3 * np.sin(np.arange(n) * 0.2)
        return x

    def test_first_word_after_a_long_silence_starts_where_the_voice_does(self):
        # Regression: 'き' spanned 22.6 s when the word was spoken in its last half second
        audio = self.audio([(22.0, 22.5), (22.5, 23.0)], 30)
        ws = [Word(0.0, 22.5, 'き'), Word(22.5, 23.0, 'れい')]
        asr.trim_to_voice(ws, audio, unspaced=True)
        self.assertGreater(ws[0].start, 21.5)
        self.assertAlmostEqual(ws[0].end, 22.5, places=2)

    def test_last_word_before_a_silence_ends_where_the_voice_does(self):
        audio = self.audio([(1.0, 1.4)], 30)
        ws = [Word(0.5, 1.0, 'そう'), Word(1.0, 15.0, 'か')]
        asr.trim_to_voice(ws, audio, unspaced=True)
        self.assertLess(ws[1].end, 2.0)
        self.assertEqual(ws[1].start, 1.0)

    def test_normal_words_are_left_as_whisper_timed_them(self):
        audio = self.audio([], 5)
        ws = [Word(1.0, 1.3, ' Hello'), Word(1.3, 1.7, ' there.')]
        asr.trim_to_voice(ws, audio, unspaced=False)
        self.assertEqual([(w.start, w.end) for w in ws], [(1.0, 1.3), (1.3, 1.7)])


class Hallucinations(unittest.TestCase):
    def test_known_phrases_are_recognised(self):
        for text in ('ご視聴ありがとうございました', ' ご視聴ありがとうございました。', 'Thanks for watching!',
                     '请不吝点赞 订阅 转发 打赏支持明镜与点点栏目'):
            self.assertTrue(asr.is_hallucination(text), text)
        for text in ('ありがとうございました', 'Thank you.', '谢谢', 'ご視聴ありがとうございました、あかりさん'):
            self.assertFalse(asr.is_hallucination(text), text)

    def test_transcribe_drops_them(self):
        info = types.SimpleNamespace(language='ja', language_probability=1.0)
        segs = [types.SimpleNamespace(start=1.0, end=2.0, text='はい', words=[
                    types.SimpleNamespace(start=1.0, end=1.4, word='はい')]),
                types.SimpleNamespace(start=5.0, end=8.0, text='ご視聴ありがとうございました', words=[
                    types.SimpleNamespace(start=5.0, end=8.0, word='ご視聴ありがとうございました')])]
        model = types.SimpleNamespace(transcribe=lambda *a, **k: (iter(segs), info))
        cues, _i, stats, _w = asr.transcribe(model, None, audio=[0.0] * 16000 * 10, log=lambda *_: None)
        self.assertEqual([c['text'] for c in cues], ['はい'])
        self.assertEqual(stats['hallucinations_dropped'], 1)


class Placeholders(unittest.TestCase):
    def test_placeholders_become_empty(self):
        got = tr._parse('1|（省略）\n2|（噪音）\n3|……\n4|[music]\n5|走吧\n6|', {1, 2, 3, 4, 5, 6})
        self.assertEqual(got, {1: '', 2: '', 3: '', 4: '', 5: '走吧', 6: ''})

    def test_empty_continuation_extends_the_line_before(self):
        cues = [{'id': 0, 'start': 0.0, 'end': 1.0, 'text': 'あの'}, {'id': 1, 'start': 1.1, 'end': 2.0, 'text': 'さ'},
                {'id': 2, 'start': 5.0, 'end': 6.0, 'text': 'うっ'}, {'id': 3, 'start': 6.0, 'end': 7.0, 'text': 'x'}]
        lines = {'0': '我说啊', '1': '', '2': '', '3': None}
        evs = ass.visible(cues, lambda i, c: lines.get(str(c['id'])))
        self.assertEqual([(e['start'], e['end'], e['text']) for e in evs], [(0.0, 2.0, '我说啊')])

    def test_long_chinese_line_is_shown_on_two_rows(self):
        out = ass.wrap('我今天早上一直在下雨，所以我在家里看书过得很悠闲')
        self.assertEqual(out.count('\n'), 1)
        self.assertTrue(out.split('\n')[0].endswith('，'))


class BoundedVoices(unittest.TestCase):
    def test_minor_clusters_are_dropped(self):
        turns = [{'start': 0, 'end': 50, 'speaker': 'S0'}, {'start': 50, 'end': 100, 'speaker': 'S1'},
                 {'start': 100, 'end': 100.5, 'speaker': 'S2'}]
        self.assertEqual({t['speaker'] for t in diarize.bound_voices(turns)}, {'S0', 'S1'})

    def test_fragmented_clustering_is_not_used(self):
        # Regression: 459 clusters, the largest holding 4 % of the speech
        turns = [{'start': i, 'end': i + 1, 'speaker': f'S{i}'} for i in range(100)]
        self.assertEqual(diarize.bound_voices(turns), [])


if __name__ == '__main__':
    unittest.main()
