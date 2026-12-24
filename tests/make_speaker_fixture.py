"""Build an offline two-speaker test video with known speaker turns.

Two Windows SAPI voices (Microsoft David, Microsoft Zira) read alternating lines. Lines are joined
with short gaps (some deliberately tiny, so Whisper is likely to merge two speakers into one
segment), mixed into one mono track and muxed with a synthetic picture. The exact turn times are
written next to the video as <name>.turns.json.

    python make_speaker_fixture.py OUT_DIR [--ffmpeg PATH]
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import wave

LINES = [  # (speaker, text, gap before the line in seconds)
    ("A", "Did you lock the front door before we left the house?", 0.0),
    ("B", "I think so. Why do you ask me that now?", 0.30),
    ("A", "Because the cat is sitting on the porch again.", 0.25),
    ("B", "That cat always finds a way out, no matter what we do.", 0.35),
    ("A", "Then who opened the kitchen window this morning?", 0.20),
    ("B", "It was me. The room smelled of burnt toast.", 0.40),
    ("A", "You promised you would stop making toast at midnight.", 0.30),
    ("B", "And you promised to fix the smoke alarm last winter.", 0.25),
    ("A", "Fair enough. Let us go back and check the door together.", 0.50),
    ("B", "Fine, but you are driving this time.", 0.30),
]
VOICES = {"A": "Microsoft David Desktop", "B": "Microsoft Zira Desktop"}
RATE = 16000


def synth(text, voice, path):
    ps = (
        "Add-Type -AssemblyName System.Speech;"
        "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        f"$s.SelectVoice('{voice}');"
        "$f=New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000,"
        "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,[System.Speech.AudioFormat.AudioChannel]::Mono);"
        f"$s.SetOutputToWaveFile('{path}',$f);$s.Speak('{text.replace(chr(39), chr(39) * 2)}');$s.Dispose()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)


def trim(frames, threshold=300):
    """Drop leading/trailing near-silence so the recorded turn times match audible speech."""
    import array
    a = array.array("h", frames)
    idx = [i for i, v in enumerate(a) if abs(v) > threshold]
    if not idx:
        return frames
    return a[idx[0]:idx[-1] + 1].tobytes()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out_dir")
    ap.add_argument("--ffmpeg", default="ffmpeg")
    ap.add_argument("--name", default="two_speakers")
    a = ap.parse_args()
    os.makedirs(a.out_dir, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="tiro_fixture_")
    pcm = bytearray()
    turns = []
    t = 0.6  # lead-in silence
    pcm += b"\0\0" * int(t * RATE)
    for i, (spk, text, gap) in enumerate(LINES):
        p = os.path.join(tmp, f"{i:02d}.wav")
        synth(text, VOICES[spk], p)
        with wave.open(p) as w:
            assert w.getframerate() == RATE and w.getnchannels() == 1 and w.getsampwidth() == 2
            frames = trim(w.readframes(w.getnframes()))
        pcm += b"\0\0" * int(gap * RATE)
        t += gap
        dur = len(frames) / 2 / RATE
        turns.append({"speaker": spk, "start": round(t, 3), "end": round(t + dur, 3), "text": text})
        pcm += frames
        t += dur
    pcm += b"\0\0" * int(1.0 * RATE)
    wav = os.path.join(a.out_dir, a.name + ".wav")
    with wave.open(wav, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(bytes(pcm))
    total = len(pcm) / 2 / RATE
    mp4 = os.path.join(a.out_dir, a.name + ".mp4")
    subprocess.run([a.ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"testsrc2=size=1280x720:rate=25:duration={total:.3f}", "-i", wav,
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                    "-shortest", mp4], check=True)
    with open(os.path.join(a.out_dir, a.name + ".turns.json"), "w", encoding="utf-8") as f:
        json.dump({"duration": round(total, 3), "voices": VOICES, "turns": turns}, f, indent=1)
    print(json.dumps({"mp4": mp4, "wav": wav, "turns": len(turns), "duration": round(total, 3)}))


if __name__ == "__main__":
    sys.exit(main())
