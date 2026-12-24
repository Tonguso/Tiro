"""Speaker-change detection with sherpa-onnx (pyannote segmentation + speaker embeddings).

Runs in its own process (``python -m tiro_subs.diarize IN.wav OUT.json``) because the sherpa-onnx
package carries its own onnxruntime.dll, which must not share a process with the onnxruntime used
by faster-whisper. The result is a list of {"start", "end", "speaker"} turns. Speaker ids are
anonymous cluster labels ("S0", "S1", ...); they mark changes of voice, not character identity.
"""
import json
import os
import subprocess
import sys
import wave

import numpy as np

from . import paths

MODELS = os.path.join(paths.MODELS, "diarization")
SEGMENTATION = os.path.join(MODELS, "segmentation-pyannote-3.0", "model.onnx")
EMBEDDING = os.path.join(MODELS, "embedding-titanet-small", "model.onnx")
# Clustering distance when the number of speakers is unknown. On the two-voice fixture TitaNet-S
# separated the voices for every threshold from 0.5 to 0.8 and merged them at 0.9.
THRESHOLD = 0.6


# A film has a handful of voices that carry its dialogue. Clustering with a fixed threshold can find hundreds (for
# example 459 clusters on a noisy soundtrack, the largest holding 4 % of the speech); a voice outside the main ones, or heard for under
# MIN_SHARE of the speech, is not evidence of a change of speaker, so its turns are dropped. When the main voices
# do not cover MIN_COVER of the speech, the clustering has not found the voices at all: no turn is kept, and the
# lines are cut without speaker changes (they never decide a cut on their own anyway: asr.make_cues).
MAX_VOICES = 8
MIN_SHARE = 0.02
MIN_COVER = 0.6


def bound_voices(turns, max_voices=MAX_VOICES, min_share=MIN_SHARE, min_cover=MIN_COVER):
    """The turns of the main voices (by total speaking time), or [] when those do not carry the dialogue."""
    total = {}
    for t in turns:
        total[t["speaker"]] = total.get(t["speaker"], 0.0) + max(0.0, t["end"] - t["start"])
    speech = sum(total.values()) or 1.0
    keep = {s for s in sorted(total, key=total.get, reverse=True)[:max_voices] if total[s] / speech >= min_share}
    if sum(total[s] for s in keep) / speech < min_cover:
        return []
    return [t for t in turns if t["speaker"] in keep]


def read_wav16k(path):
    with wave.open(path) as w:
        if w.getframerate() != 16000 or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError("diarization needs 16 kHz mono 16-bit PCM")
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    return data.astype(np.float32) / 32768.0


def diarize(samples, num_speakers=-1, threshold=THRESHOLD, threads=max(1, min(4, (os.cpu_count() or 2) // 2))):
    import sherpa_onnx

    cfg = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(model=SEGMENTATION),
            num_threads=threads,
        ),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=EMBEDDING, num_threads=threads),
        clustering=sherpa_onnx.FastClusteringConfig(num_clusters=num_speakers, threshold=threshold),
        min_duration_on=0.2,
        min_duration_off=0.3,
    )
    if not cfg.validate():
        raise RuntimeError("sherpa-onnx diarization config invalid (models missing?)")
    sd = sherpa_onnx.OfflineSpeakerDiarization(cfg)
    result = sd.process(samples).sort_by_start_time()
    return [{"start": round(r.start, 3), "end": round(r.end, 3), "speaker": f"S{r.speaker}"} for r in result]


def write_wav16k(path, samples):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes((np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16).tobytes())


class Background:
    """Speaker detection for decoded audio in a separate process, so it runs on the CPU while Whisper uses the GPU."""

    def __init__(self, samples, folder, log=print):
        self.wav = os.path.join(folder, "speech16k.wav")
        self.out = os.path.join(folder, "speakers.json")
        self.log = log
        for p in (self.out,):
            if os.path.exists(p):
                os.remove(p)
        write_wav16k(self.wav, samples)
        python = paths.PYTHON if os.path.isfile(paths.PYTHON) else sys.executable
        self.proc = subprocess.Popen([python, "-X", "utf8", "-m", "tiro_subs.diarize", self.wav, self.out],
                                     cwd=paths.APP, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def result(self):
        """Speaker turns, or None when detection failed (the lines are then cut without it, and the log says so)."""
        _, err = self.proc.communicate()
        try:
            os.remove(self.wav)
        except OSError:
            pass
        if self.proc.returncode != 0 or not os.path.exists(self.out):
            self.log("speakers: detection failed (exit %s): %s" % (self.proc.returncode,
                                                                  err.decode("utf-8", "replace")[-400:]))
            return None
        with open(self.out, encoding="utf-8") as f:
            return json.load(f)["turns"]

    def stop(self):
        if self.proc.poll() is None:
            self.proc.kill()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 2:
        print("usage: python -m tiro_subs.diarize IN.wav OUT.json [num_speakers]", file=sys.stderr)
        return 2
    n = int(argv[2]) if len(argv) > 2 else -1
    turns = diarize(read_wav16k(argv[0]), num_speakers=n)
    tmp = argv[1] + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"turns": turns}, f)
    os.replace(tmp, argv[1])
    return 0


if __name__ == "__main__":
    sys.exit(main())
