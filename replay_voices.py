"""Replay a saved call (notes/audio/<t>_them.wav, from --save-audio) through the voice labeller and print
each [Them] line with its label. Memory only: nothing is written. Use it to judge or tune SAME.
Run: python replay_voices.py 2026-12-22_1729 [threshold ...]
"""
import re
import sys
import wave
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

import speaker_id
from speaker_id import Voices

NOTES = Path(__file__).resolve().parent / "notes"
LINE = re.compile(r"^- \*\*(\d\d:\d\d:\d\d)\*\* \[(Me|Them[^\]]*)\] (.+)$")


def lines(t):
    day = datetime.strptime(t[:10], "%Y-%m-%d")
    out = []
    for raw in (NOTES / f"{t}.md").read_text(encoding="utf-8").splitlines():
        m = LINE.match(raw.strip())
        if m:
            hh, mm, ss = map(int, m.group(1).split(":"))
            out.append((day + timedelta(hours=hh, minutes=mm, seconds=ss), m.group(2), m.group(3)))
    return out


if __name__ == "__main__":
    t = sys.argv[1]
    thresholds = [float(x) for x in sys.argv[2:]] or [speaker_id.SAME]
    import json
    start = datetime.fromisoformat(json.loads((NOTES / "audio" / f"{t}.json").read_text())["start"])
    with wave.open(str(NOTES / "audio" / f"{t}_them.wav")) as w:
        audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
    ls = lines(t)
    them = [i for i, l in enumerate(ls) if l[1].startswith("Them")]
    vs = Voices()
    pieces = []
    for i in them:
        a = max(0.0, (ls[i][0] - start).total_seconds() - 0.5)
        b = min(a + 24, (ls[i + 1][0] - start).total_seconds() + 0.5 if i + 1 < len(ls) else a + 24)
        seg = audio[int(a * 16000):int(max(b, a + 1) * 16000)]
        seg = seg[np.abs(seg) > 1e-4] if len(seg) else seg  # drop the zero padding of silent loopback
        pieces.append((ls[i], seg, vs.embed(seg) if len(seg) > 8000 else None))
    for th in thresholds:
        speaker_id.SAME = th
        v = Voices()
        print(f"\n=== threshold {th}")
        counts = {}
        for (ts, _, text), seg, e in pieces:
            who = None
            if e is not None:
                v.embed = lambda _s, e=e: e  # reuse the embedding computed above
                who, _ = v.label(seg)
            counts[who] = counts.get(who, 0) + 1
            print(f"{ts:%H:%M:%S} {who or '-':10s} {len(seg) / 16000:4.1f}s  {text[:90]}")
        print("lines per label:", counts)
