"""Offline speaker-turn regression; no ASR model or network required."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src' / 'subs'))
from tiro_subs.asr import _cues_from_words
from tiro_subs.ass import render_ass


class SpeakerPreservationTests(unittest.TestCase):
    def test_adjacent_turns_do_not_merge_or_lose_identity(self):
        words = [SimpleNamespace(start=0, end=.4, word=' Hello', speaker='A'),
                 SimpleNamespace(start=.4, end=.8, word=' there', speaker='A'),
                 SimpleNamespace(start=.8, end=1.2, word=' Good day', speaker='B')]
        self.assertEqual(_cues_from_words(words), [
            {'start': 0, 'end': .8, 'text': 'Hello there', 'speaker': 'A'},
            {'start': .8, 'end': 1.2, 'text': 'Good day', 'speaker': 'B'}])

    def test_source_and_translation_keep_same_actor_and_turn_times(self):
        cues = [{'id': 0, 'start': 0, 'end': .8, 'text': 'Hello', 'speaker': 'A'},
                {'id': 1, 'start': .8, 'end': 1.2, 'text': 'Good day', 'speaker': 'B'}]
        for lines in (None, {'0': '你好', '1': '日安'}):
            with self.subTest(translated=lines is not None):
                events = [s for s in render_ass(cues, 'Arial', 48, lines, geometry=(1920, 1080, 1, 0)).splitlines()
                          if s.startswith('Dialogue:')]
                self.assertEqual([s.split(',')[4] for s in events], ['A', 'B'])
                self.assertEqual([s.split(',')[1:3] for s in events],
                                 [['0:00:00.00', '0:00:00.80'], ['0:00:00.80', '0:00:01.20']])
                self.assertIn('你好' if lines else 'Hello', events[0])

    def test_missing_speaker_keeps_legacy_grouping_and_empty_actor(self):
        words = [SimpleNamespace(start=0, end=.4, word=' Hello'),
                 SimpleNamespace(start=.4, end=.8, word=' there')]
        cues = _cues_from_words(words)
        self.assertEqual(cues, [{'start': 0, 'end': .8, 'text': 'Hello there'}])
        self.assertIn('Default,,0,0,0,,Hello there', render_ass(cues, 'Arial', 48, geometry=(1920, 1080, 1, 0)))

    def test_actor_cannot_inject_ass_fields_or_events(self):
        cue = {'start': 0, 'end': 1, 'text': 'safe', 'speaker': 'A,B\r\nC'}
        events = [s for s in render_ass([cue], 'Arial', 48, geometry=(1920, 1080, 1, 0)).splitlines() if s.startswith('Dialogue:')]
        self.assertEqual(len(events), 1)
        self.assertEqual(len(events[0].split(',', 9)), 10)
        self.assertEqual(events[0].split(',')[4], 'A，B  C')


if __name__ == '__main__':
    unittest.main()
