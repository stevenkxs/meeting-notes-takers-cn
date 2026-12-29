"""Tell voices apart: labels A, B, C... per source (Mic, Speaker), in memory only.
Voiceprints never touch disk. mic_notes.py keeps them while it runs; with --voices-stdin the
watcher hands it the voices of earlier recordings in the same call and gets each update on stdout,
so a recorder restart keeps the labels. The watcher forgets them when the call ends or Stop is pressed.
Also used for echo: a mic piece that sounds like what the speakers played at that moment is echo.
"""
import threading
from pathlib import Path

import numpy as np

MODEL = Path.home() / ".cache" / "sherpa-onnx" / "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
RATE = 16000
# ponytail: one fixed cosine threshold and running-mean voiceprints. Calibrated on Windows TTS voices
# only (same voice 0.83-0.92, two female voices up to 0.55, male vs female under 0.26); real calls may
# need it tuned (too low merges people, too high splits one person).
# Upgrade path: tune SAME from real meetings, or re-cluster all lines at the end of the meeting.
# Kept at 0.6 by choice (2026-12-24): one person scored 0.5 against himself on the demo, but two different
# TTS voices reach 0.55, and a split is fixable ("Speaker C is the same as Speaker B") while a merge is not.
SAME = 0.6
# Short replies ("Thank you", under MIN_NEW seconds of actual voice) give weak voiceprints: on the
# 29-Sep demo the presenter's own "Thank you" scored 0.48 against his voice, another person's 0.17.
# So a short piece never starts a new voice; it joins a known voice from SHORT_SAME up, else stays unlabelled.
SHORT_SAME = 0.4
MIN_NEW = 1.0  # seconds of voice (not of audio: pieces carry silence) needed to start a new voice
VOICED_RMS = 0.01  # a 100 ms block louder than this counts as voice (loopback silence is under 0.006)
MAX_WEIGHT = 30  # a voiceprint averages at most this many pieces, so it can follow a changing voice

_ex, _lock = None, threading.Lock()  # one model for both sources and the echo check


def embed(audio):
    global _ex
    with _lock:
        if _ex is None:
            import sherpa_onnx
            _ex = sherpa_onnx.SpeakerEmbeddingExtractor(
                sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(MODEL), num_threads=1))
        s = _ex.create_stream()
        s.accept_waveform(RATE, np.ascontiguousarray(audio, dtype=np.float32))
        s.input_finished()
        v = np.asarray(_ex.compute(s), dtype=np.float32)
    return v / (np.linalg.norm(v) or 1)


def voiced(audio):
    """Seconds of actual voice in a piece."""
    blocks = audio[:len(audio) // 1600 * 1600].reshape(-1, 1600)
    return int((np.mean(blocks ** 2, axis=1) >= VOICED_RMS ** 2).sum()) * 0.1


def name(i):
    return chr(65 + i) if i < 26 else str(i + 1)


class Voices:
    def __init__(self, seed=None):
        seed = seed or {}
        self.voices = {l: (np.asarray(v, dtype=np.float32), n) for l, (v, n) in seed.get("voices", {}).items()}
        self.next = max(seed.get("next", 0), len(self.voices))
        # The watcher knew earlier labels but lost their voices (it restarted): new labels continue the letters.
        self.reset = self.next > 0 and not self.voices
        embed(np.zeros(RATE, dtype=np.float32))  # load the model now, not on the first line

    def embed(self, audio):
        return embed(audio)

    def label(self, audio):
        """(letter or None, update or None). update = (letter, voiceprint list, weight) for the watcher."""
        e = self.embed(audio)
        best, score = None, -1.0
        for l, (v, _) in self.voices.items():
            s = float(v @ e)
            if s > score:
                best, score = l, s
        if voiced(audio) < MIN_NEW:  # match only, and leave the voiceprint as it is (a weak sample would blur it)
            return (best, None) if score >= SHORT_SAME else (None, None)
        if score < SAME:
            best, self.next = name(self.next), self.next + 1
            v, n = e, 1
        else:
            v, n = self.voices[best]
            v = v * min(n, MAX_WEIGHT) + e
            v, n = v / (np.linalg.norm(v) or 1), n + 1
        self.voices[best] = (v, n)
        return best, (best, v.round(5).tolist(), n)
