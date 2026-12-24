"""Lines are cut where the voice changes: word-to-turn assignment and cue building (offline)."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src' / 'subs'))
from tiro_subs import asr  # noqa: E402
from tiro_subs.asr import Word  # noqa: E402


def words(spec):
    """spec: [(start, end, text)]"""
    return [Word(s, e, ' ' + t) for s, e, t in spec]


class SpeakerSplit(unittest.TestCase):
    def test_change_inside_a_sentence_starts_a_new_line(self):
        ws = words([(0.0, 0.3, 'Are'), (0.3, 0.6, 'you'), (0.6, 0.9, 'coming'), (1.0, 1.3, 'Yes'), (1.3, 1.6, 'I'),
                    (1.6, 1.9, 'am.')])
        turns = [{'start': 0.0, 'end': 0.95, 'speaker': 'S0'}, {'start': 0.95, 'end': 2.0, 'speaker': 'S1'}]
        cues = asr.cues_with_speakers(ws, turns)
        self.assertEqual([(c['text'], c['speaker']) for c in cues], [('Are you coming', 'S0'), ('Yes I am.', 'S1')])
        self.assertEqual((cues[0]['end'], cues[1]['start']), (0.9, 1.0))

    def test_late_turn_end_does_not_take_the_next_speakers_first_word(self):
        # Real case (dialogue sample, 147 s): the earlier turn ran ~50 ms into the reply, giving 'I' a line of its own.
        ws = words([(145.6, 146.0, 'doing'), (146.0, 146.4, 'around'), (146.4, 146.96, 'here?'), (147.02, 147.04, 'I'),
                    (147.04, 147.3, 'want'), (147.3, 147.5, 'an'), (147.5, 148.16, 'interview.')])
        turns = [{'start': 145.0, 'end': 147.04, 'speaker': 'S32'}, {'start': 147.04, 'end': 148.5, 'speaker': 'S30'}]
        cues = asr.cues_with_speakers(ws, turns)
        self.assertEqual([(c['text'], c['speaker']) for c in cues],
                         [('doing around here?', 'S32'), ('I want an interview.', 'S30')])

    def test_early_turn_start_does_not_take_the_previous_speakers_last_word(self):
        # Real case (dialogue sample, 81 s): 'Neither' was cut from 'did I.' and left with the other voice.
        ws = words([(80.6, 80.9, 'heard'), (80.9, 81.3, 'before.'), (81.3, 81.5, 'Neither'), (81.5, 81.7, 'did'),
                    (81.7, 81.9, 'I.')])
        turns = [{'start': 80.0, 'end': 81.5, 'speaker': 'S17'}, {'start': 81.5, 'end': 82.5, 'speaker': 'S12'}]
        cues = asr.cues_with_speakers(ws, turns)
        self.assertEqual([(c['text'], c['speaker']) for c in cues],
                         [('heard before.', 'S17'), ('Neither did I.', 'S12')])

    def test_word_without_duration_joins_the_word_it_is_spoken_with(self):
        # Real case (dialogue sample, 118 s): Whisper gave 'I' start == end inside the other voice's turn; it became a
        # zero-length line of its own and was dropped from the subtitles.
        ws = words([(117.9, 118.26, 'so'), (118.26, 118.26, 'I'), (118.26, 118.5, 'have'), (118.5, 118.72, 'work.')])
        turns = [{'start': 117.0, 'end': 118.4, 'speaker': 'S22'}, {'start': 118.24, 'end': 119.0, 'speaker': 'S4'}]
        cues = asr.cues_with_speakers(ws, turns)
        self.assertIn(('I have work.', 'S4'), [(c['text'], c['speaker']) for c in cues])

    def test_change_far_from_any_break_is_left_where_diarization_put_it(self):
        ws = words([(0.0, 0.4, 'one,'), (0.4, 1.0, 'two'), (1.0, 1.6, 'three'), (1.6, 2.2, 'four.')])
        turns = [{'start': 0.0, 'end': 1.0, 'speaker': 'S0'}, {'start': 1.0, 'end': 2.5, 'speaker': 'S1'}]
        self.assertEqual([w.speaker for w in asr.assign_speakers(ws, turns)], ['S0', 'S0', 'S1', 'S1'])

    def test_word_goes_to_the_voice_covering_most_of_it(self):
        ws = words([(1.0, 2.0, 'long')])
        turns = [{'start': 0.0, 'end': 1.3, 'speaker': 'S0'}, {'start': 1.3, 'end': 3.0, 'speaker': 'S1'}]
        self.assertEqual(asr.assign_speakers(ws, turns)[0].speaker, 'S1')

    def test_overlapping_turns_still_give_one_voice_per_line(self):
        ws = words([(0.0, 0.5, 'Hello'), (0.5, 1.0, 'there.'), (0.9, 1.4, 'Hi'), (1.4, 1.8, 'back.')])
        turns = [{'start': 0.0, 'end': 1.2, 'speaker': 'S0'}, {'start': 0.85, 'end': 2.0, 'speaker': 'S1'}]
        cues = asr.cues_with_speakers(ws, turns)
        for c in cues:
            self.assertIn(c['speaker'], ('S0', 'S1'))
        self.assertEqual([c['speaker'] for c in cues], ['S0', 'S1'])

    def test_unlabelled_words_do_not_split_a_line(self):
        ws = words([(0.0, 0.3, 'one'), (5.0, 5.3, 'two'), (5.3, 5.6, 'three.')])
        turns = [{'start': 0.0, 'end': 0.4, 'speaker': 'S0'}]
        out = asr.assign_speakers(ws, turns)
        self.assertEqual([w.speaker for w in out], ['S0', 'S0', 'S0'])  # two/three are 4.6 s from any turn
        lead = asr.assign_speakers(words([(0.0, 0.2, 'uh'), (3.0, 3.3, 'yes')]),
                                   [{'start': 2.9, 'end': 3.5, 'speaker': 'S1'}])
        self.assertEqual([w.speaker for w in lead], ['S1', 'S1'])

    def test_near_miss_takes_the_nearest_turn(self):
        ws = words([(2.05, 2.3, 'late')])
        turns = [{'start': 0.0, 'end': 1.0, 'speaker': 'S0'}, {'start': 2.4, 'end': 3.0, 'speaker': 'S1'}]
        self.assertEqual(asr.assign_speakers(ws, turns)[0].speaker, 'S1')

    def test_without_turns_cues_are_cut_as_before(self):
        ws = words([(0.0, 0.3, 'Hello'), (0.3, 0.6, 'world.')])
        self.assertEqual(asr.cues_with_speakers(ws, None), [{'start': 0.0, 'end': 0.6, 'text': 'Hello world.'}])


class TimesStayInsideTheAudio(unittest.TestCase):
    """Whisper put the last line of a 180.0 s clip at 179.07-181.40; nothing can be said after the audio ends."""

    def transcribe(self, segments, seconds):
        import types
        from unittest import mock
        info = types.SimpleNamespace(language='en', language_probability=1.0)
        model = types.SimpleNamespace(transcribe=lambda *a, **k: (iter(segments), info))
        return asr.transcribe(model, None, audio=[0.0] * int(seconds * 16000), log=lambda *_: None)

    def test_words_and_cues_are_clamped_to_the_audio_end(self):
        import types
        seg = types.SimpleNamespace(start=1.0, end=3.4, text=' So, you see.', words=[
            types.SimpleNamespace(start=1.0, end=1.5, word=' So,'),
            types.SimpleNamespace(start=1.6, end=2.2, word=' you'),
            types.SimpleNamespace(start=2.3, end=3.4, word=' see.')])
        cues, _info, _stats, ws = self.transcribe([seg], 2.0)
        self.assertEqual(max(c['end'] for c in cues), 2.0)
        self.assertEqual(max(w.end for w in ws), 2.0)
        self.assertTrue(all(w.start <= w.end for w in ws))

    def test_segment_without_word_timings_is_clamped_too(self):
        import types
        seg = types.SimpleNamespace(start=1.0, end=3.4, text=' Goodbye.', words=None)
        cues, _info, _stats, ws = self.transcribe([seg], 2.0)
        self.assertEqual((cues[0]['start'], cues[0]['end']), (1.0, 2.0))
        self.assertEqual((ws[0].start, ws[0].end), (1.0, 2.0))


if __name__ == '__main__':
    unittest.main()
