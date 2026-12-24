"""Score diarization turns against known fixture turns.

boundary recall: share of true speaker changes with a predicted change within TOL seconds.
spurious: predicted changes with no true change within TOL.
frame accuracy: share of 10 ms speech frames whose predicted cluster maps (best one-to-one) to the
true speaker.
"""
import itertools
import json
import sys

TOL = 0.5


def changes(turns):
    out = []
    for a, b in zip(turns, turns[1:]):
        if a["speaker"] != b["speaker"]:
            out.append((a["end"] + b["start"]) / 2)
    return out


def score(truth, pred, tol=TOL):
    tc, pc = changes(truth), changes(pred)
    hit = sum(1 for c in tc if any(abs(c - p) <= tol for p in pc))
    spurious = sum(1 for p in pc if not any(abs(c - p) <= tol for c in tc))
    t_spk = sorted({t["speaker"] for t in truth})
    p_spk = sorted({t["speaker"] for t in pred})

    def lab(turns, x):
        for t in turns:
            if t["start"] <= x < t["end"]:
                return t["speaker"]
        return None

    frames = [i / 100 for i in range(int(max(t["end"] for t in truth) * 100))]
    pairs = [(lab(truth, x), lab(pred, x)) for x in frames]
    pairs = [(a, b) for a, b in pairs if a]
    best = 0
    for perm in itertools.permutations(p_spk, min(len(p_spk), len(t_spk))):
        m = dict(zip(perm, t_spk))
        best = max(best, sum(1 for a, b in pairs if m.get(b) == a))
    return {"true_changes": len(tc), "found": hit, "spurious": spurious,
            "pred_speakers": len(p_spk), "frame_acc": round(best / max(1, len(pairs)), 3)}


if __name__ == "__main__":
    truth = json.load(open(sys.argv[1], encoding="utf-8"))["turns"]
    pred = json.load(open(sys.argv[2], encoding="utf-8"))["turns"]
    print(json.dumps(score(truth, pred)))
