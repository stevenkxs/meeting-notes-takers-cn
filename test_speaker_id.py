"""Check speaker_id with the Windows TTS voices (no audio is saved). Run: python test_speaker_id.py"""
import numpy as np
import win32com.client

from speaker_id import Voices

LINES = ["Let's review the launch plan for next quarter.", "The vendor review is still open and needs an owner.",
         "Can you send me the updated budget numbers by Friday?", "I think we should move the deadline by one week.",
         "We have three blockers on the integration side."]


def say(voice_name, text):
    v = win32com.client.Dispatch("SAPI.SpVoice")
    v.Voice = next(t for t in v.GetVoices() if voice_name in t.GetDescription())
    m = win32com.client.Dispatch("SAPI.SpMemoryStream")
    m.Format.Type = 18  # SAFT16kHz16BitMono
    v.AudioOutputStream = m
    v.Speak(text)
    return np.frombuffer(bytes(m.GetData()), dtype=np.int16).astype(np.float32) / 32768


if __name__ == "__main__":
    names = ["David", "Zira", "Huihui"]
    clips = [(n, say(n, LINES[i % len(LINES)] if n != "Huihui" else "我们下周再讨论这个预算的问题，请大家准备一下。"))
             for i in range(4) for n in names]
    vs = Voices()
    got = {}
    for who, audio in clips:
        label, upd = vs.label(audio)
        got.setdefault(who, set()).add(label)
        print(f"{who:7s} {len(audio) / 16000:4.1f}s -> {label}")
    assert all(len(s) == 1 and None not in s for s in got.values()), got  # one label per voice
    assert len({next(iter(s)) for s in got.values()}) == 3, got  # three different labels
    before = vs.next
    for n in names:  # a short reply never starts a new speaker
        short, _ = vs.label(say(n, "Thank you."))
        print(f"{n:7s} 'Thank you.' -> {short}")
        assert short in (next(iter(got[n])), None), (n, short)
    assert vs.next == before
    # A restart with the watcher's voices keeps the labels; one without them continues the letters.
    seed = {"voices": {l: (v.tolist(), n) for l, (v, n) in vs.voices.items()}, "next": vs.next}
    assert Voices(seed).label(clips[0][1])[0] == next(iter(got["David"]))
    lost = Voices({"next": vs.next})
    assert lost.reset and lost.label(clips[0][1])[0] == "Speaker D"
    print("ok")
