"""Listen to the microphone AND the default speaker (WASAPI loopback) and append
labelled, timestamped transcripts to a markdown file.
Lines are tagged "Me" (microphone) or "Them" (what plays through your speakers/headset,
e.g. the other side of a Teams or Chime call).
Each phrase is transcribed as soon as the speaker pauses (--pause), or after --chunk seconds
of continuous speech, so captions trail speech by a few seconds. Each source has its own
transcription thread, so "Me" and "Them" never wait for each other.
Usage:  python mic_notes.py [--model base] [--chunk 6] [--pause 0.4] [--language zh] [--no-speaker] [--save-audio] [--out notes/<timestamp>.md]
Stop with Ctrl+C, or by creating notes/.stop. Audio stays local (Whisper runs on this machine).
Tip: use a headset. With open speakers the mic also hears the speakers and lines get duplicated.
"""
import argparse
import json
import os
import queue
import sys
import threading
import time
import wave
from datetime import datetime
from pathlib import Path
import numpy as np
import pyaudiowpatch as pyaudio
import sounddevice as sd
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")  # harmless Windows cache warning
from faster_whisper import WhisperModel
from asr_utils import clean_text, glossary_hotwords, quiet_cut
RATE = 16000  # Whisper expects 16 kHz mono
BLOCK = RATE // 10  # 100 ms capture blocks
LABELS = ("Me", "Them")
# ponytail: energy gates, measured on loopback audio (speech ~0.05 RMS, quiet <0.003).
# A block starts a phrase above VOICE_RMS; inside a phrase, a block counts as a pause when it is
# below PAUSE_RATIO of the phrase's average loudness, so breaths between phrases end it.
# A mic whose background noise stays loud never "pauses" and falls back to --chunk.
# Upgrade path: run Silero VAD (faster_whisper.vad) per block instead.
VOICE_RMS = 0.005
PAUSE_RATIO = 0.3
# Each transcription costs ~1 s on CPU however short the audio, so a pause only ends a phrase
# once it is this old. Many tiny phrases would otherwise queue up and add delay.
MIN_PHRASE = 2.0
MERGE_MAX = 24  # seconds of queued audio merged into one transcription when behind
# Redirected stdout defaults to the system code page (GBK here) and crashes on other scripts.
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")
p = argparse.ArgumentParser()
p.add_argument("--model", default="base", help="tiny/base/small/medium (bigger = slower, more accurate)")
p.add_argument("--chunk", type=int, default=6, help="max seconds of continuous speech per transcription")
p.add_argument("--pause", type=float, default=0.4, help="seconds of quiet that end a phrase")
p.add_argument("--out", default=f"notes/{datetime.now():%Y-%m-%d_%H%M}.md")
p.add_argument("--language", default=None, help="e.g. en, zh; default auto-detects")
p.add_argument("--no-speaker", action="store_true", help="record the microphone only")
p.add_argument("--save-audio", action="store_true",
               help="also save notes/audio/<name>_me.wav and _them.wav")
p.add_argument("--them-engine", choices=("livecaptions", "whisper"), default="whisper",
               help="whisper (default): transcribe the speaker audio itself, so Windows Live Captions can be "
                    "on or off; livecaptions: read the Live Captions window instead (falls back to Whisper)")
p.add_argument("--no-speaker-id", action="store_true", help="do not label [Them] lines by voice (Speaker A, B...)")
p.add_argument("--voices-stdin", action="store_true",
               help="used by call_watcher.py: read earlier voices of this call from stdin, print updates as VOICE lines")
args = p.parse_args()


class SafeOut:
    """With --voices-stdin, stdout is the watcher's pipe; if the watcher dies, keep recording."""
    def __init__(self, f):
        self.f = f
    def write(self, s):
        try:
            return self.f.write(s)
        except (OSError, ValueError):
            return len(s)
    def flush(self):
        try:
            self.f.flush()
        except (OSError, ValueError):
            pass
    def __getattr__(self, a):
        return getattr(self.f, a)


if args.voices_stdin:
    sys.stdout = SafeOut(sys.stdout)
out = Path(args.out)
out.parent.mkdir(parents=True, exist_ok=True)
STOP = out.parent / ".stop"
STOP.unlink(missing_ok=True)  # clear any stale signal
if not out.exists():
    out.write_text(f"# Meeting notes {datetime.now():%Y-%m-%d %H:%M}\n\n", encoding="utf-8")
print(f"Loading Whisper '{args.model}'...")
# int8 on CPU; num_workers=2 lets the Me and Them threads transcribe in parallel.
model = WhisperModel(args.model, device="cpu", compute_type="int8", num_workers=2)
# Team acronyms (Known table of the minutes agent) bias Whisper toward the right spelling.
HOTWORDS = glossary_hotwords(Path.home() / ".kiro" / "agents" / "meeting-minutes-cn.md") or None
if HOTWORDS:
    print(f"Hotwords: {HOTWORDS}")
audio_q: queue.Queue = queue.Queue()  # items: (label, mono float32 @ RATE, capture time)
def to_16k_mono(x: np.ndarray, rate: int) -> np.ndarray:
    """x: (frames, channels) float32 -> mono float32 at 16 kHz."""
    mono = x.mean(axis=1)
    if rate == RATE:
        return mono
    n = int(len(mono) * RATE / rate)
    return np.interp(np.linspace(0, len(mono) - 1, n), np.arange(len(mono)), mono).astype(np.float32)
class Wav:
    """Append-only 16 kHz mono WAV kept aligned to wall-clock time.
    Loopback sends nothing while the speaker is silent, so gaps are padded with zeros.
    Padding uses each chunk's capture time (not the time it is dequeued), so a slow
    transcription never shifts the audio.
    """
    def __init__(self, path):
        self.w = wave.open(str(path), "wb")
        self.w.setnchannels(1)
        self.w.setsampwidth(2)
        self.w.setframerate(RATE)
        self.t0, self.n = time.time(), 0
    def add(self, chunk, ts):
        gap = int((ts - self.t0) * RATE) - self.n - len(chunk)
        if gap > RATE // 2:
            self.w.writeframes(np.zeros(gap, dtype=np.int16).tobytes())
            self.n += gap
        self.w.writeframes((np.clip(chunk, -1, 1) * 32767).astype(np.int16).tobytes())
        self.n += len(chunk)
def on_mic(indata, frames, t, status):
    audio_q.put(("Me", indata[:, 0].copy(), time.time()))
write_lock = threading.Lock()
def write_line(ts, label, text):
    line = f"- **{datetime.fromtimestamp(ts):%H:%M:%S}** [{label}] {text}"
    with write_lock:
        with out.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        print(line)
# --- speaker side through Windows Live Captions: streams as people speak and spares the CPU ---
lc_stop = None
if not args.no_speaker and args.them_engine == "livecaptions":
    import livecaptions
    lc_stop = livecaptions.start(lambda ts, text: write_line(ts, "Them", text), os.getpid())
    print("Them side: Windows Live Captions" if lc_stop else "Live Captions unavailable; Them side uses Whisper")
TRANSCRIBE = ("Me",) if lc_stop else LABELS  # sources Whisper transcribes
# --- voice labels for [Them] lines; voiceprints stay in memory (speaker_id.py) ---
voices = None
if "Them" in TRANSCRIBE and not args.no_speaker and not args.no_speaker_id:
    try:
        seed = json.loads(sys.stdin.readline() or "{}") if args.voices_stdin else None
        from speaker_id import Voices
        voices = Voices(seed)
        print(f"Speaker labels on ({len(voices.voices)} known voices)")
    except Exception as e:  # labels are optional; never block the recording
        print(f"Speaker labels off: {e!r}")


def voice_tag(audio):
    """'Them: Speaker A', or 'Them' when the piece matches no voice."""
    global voices
    try:
        who, update = voices.label(audio)
    except Exception as e:
        print(f"Speaker labels off: {e!r}")
        voices = None
        return "Them"
    if update and args.voices_stdin:
        with write_lock:  # one write call, so a line from the other thread cannot split it
            sys.stdout.write("VOICE " + json.dumps(update) + "\n")
    if who and voices.reset:
        voices.reset = False
        with write_lock:
            with out.open("a", encoding="utf-8") as f:
                f.write(f"> Speaker labels reset at {datetime.now():%H:%M:%S} (earlier voices were lost); "
                        f"new labels start at {who}.\n")
    return f"Them: {who}" if who else "Them"
# --- speaker loopback (WASAPI), for Whisper or for --save-audio ---
pa = None
loop_stream = None
if not args.no_speaker and (not lc_stop or args.save_audio):
    try:
        pa = pyaudio.PyAudio()
        dev = pa.get_default_wasapi_loopback()
        ch, rate = dev["maxInputChannels"], int(dev["defaultSampleRate"])
        def on_loop(in_data, frame_count, time_info, status):
            x = np.frombuffer(in_data, dtype=np.float32).reshape(-1, ch)
            audio_q.put(("Them", to_16k_mono(x, rate), time.time()))
            return (None, pyaudio.paContinue)
        loop_stream = pa.open(format=pyaudio.paFloat32, channels=ch, rate=rate, input=True,
                              input_device_index=dev["index"], frames_per_buffer=rate // 10,
                              stream_callback=on_loop)
        print(f"Speaker capture: {dev['name']}")
    except Exception as e:  # keep the mic working even if loopback is unavailable
        print(f"Speaker capture unavailable ({e}); recording microphone only")
        loop_stream = None
bufs = {l: [] for l in LABELS}
first_voice = {l: None for l in LABELS}  # capture time of the first voiced block in the buffer
last_voice = {l: 0.0 for l in LABELS}
loudness = {l: (0.0, 0) for l in LABELS}  # (sum, count) of voiced block RMS in the current phrase
work = {l: queue.Queue() for l in LABELS}  # finished phrases waiting for transcription
wavs = {}
if args.save_audio:
    adir = out.parent / "audio"
    adir.mkdir(exist_ok=True)
    wavs["Me"] = Wav(adir / f"{out.stem}_me.wav")
    if loop_stream:
        wavs["Them"] = Wav(adir / f"{out.stem}_them.wav")
    (adir / f"{out.stem}.json").write_text(
        json.dumps({"start": datetime.now().isoformat(timespec="seconds"), "language": args.language}),
        encoding="utf-8")
    print(f"Saving audio -> {adir}")
def take(item):
    """Buffer one captured block, track speech/pauses, and write it to its WAV if enabled."""
    label, chunk, ts = item
    if label in wavs:
        wavs[label].add(chunk, ts)
    if label not in TRANSCRIBE:  # captured only for the WAV
        return
    bufs[label].append(chunk)
    level = float(np.sqrt(np.mean(chunk ** 2)))
    total, n = loudness[label]
    if level >= max(VOICE_RMS, PAUSE_RATIO * total / n if n else 0):
        last_voice[label] = ts
        loudness[label] = (total + level, n + 1)
        if first_voice[label] is None:
            first_voice[label] = ts
    elif first_voice[label] is None:
        del bufs[label][:-3]  # no speech yet: keep only ~0.3 s of lead-in
def flush(label, split=False):
    """Hand the buffered phrase to that source's transcription thread.
    split=True (phrase hit --chunk without a pause): cut at the quietest recent block, not mid-word,
    and keep the rest as the start of the next phrase."""
    buf = bufs[label]
    ts, now = first_voice[label], time.time()
    cut = quiet_cut(buf) if split else len(buf)
    buf, bufs[label] = buf[:cut], buf[cut:]
    loudness[label] = (0.0, 0)
    # the rest (if any) is already speech; date it by its length
    first_voice[label] = now - sum(map(len, bufs[label])) / RATE if bufs[label] else None
    if buf and ts is not None:
        work[label].put((ts, np.concatenate(buf).astype(np.float32), now))
def transcriber(label):
    done = False
    while not done and (job := work[label].get()) is not None:
        ts, audio, ended = job
        # A call costs about the same for 2 s or 25 s of audio (Whisper pads to 30 s), so when
        # phrases queue up (busy CPU), merge them into one call. The backlog then clears instead of growing.
        parts = [audio]
        while sum(map(len, parts)) < MERGE_MAX * RATE:
            try:
                nxt = work[label].get_nowait()
            except queue.Empty:
                break
            if nxt is None:
                done = True
                break
            parts.append(nxt[1])
        audio = np.concatenate(parts)
        started = time.time()
        try:
            # vad_filter skips non-speech, which otherwise makes Whisper hallucinate slowly.
            segs, _ = model.transcribe(audio, language=args.language, vad_filter=True,
                                       without_timestamps=True, hotwords=HOTWORDS)
            text = clean_text("".join(s.text for s in segs).strip())
        except Exception as e:  # incl. MemoryError: drop this phrase, keep recording
            print(f"transcribe failed for {label} chunk, skipped: {e!r}")
            continue
        if text:
            # ponytail: a merged backlog piece gets one label even if two people spoke in it.
            write_line(ts, voice_tag(audio) if label == "Them" and voices else label, text)
            # Lag from the end of speech to the line being written, split into waiting and Whisper time.
            print(f"[latency] {label} wait={started - ended:.1f}s asr={time.time() - started:.1f}s "
                  f"audio={len(audio) / RATE:.1f}s")
threads = [threading.Thread(target=transcriber, args=(l,), daemon=True) for l in TRANSCRIBE]
for t in threads:
    t.start()
print(f"Listening (phrases end after {args.pause}s quiet, max {args.chunk}s) -> {out}  |  Ctrl+C to stop")
try:
    with sd.InputStream(samplerate=RATE, channels=1, dtype="float32", blocksize=BLOCK, callback=on_mic):
        while True:
            if STOP.exists():  # external stop signal (used by the meeting-notes-takers-cn agent)
                STOP.unlink()
                raise KeyboardInterrupt
            try:
                take(audio_q.get(timeout=0.1))
            except queue.Empty:
                pass
            # Loopback sends nothing while the speaker is silent, so pauses are measured on wall-clock time.
            now = time.time()
            for label in TRANSCRIBE:
                age = now - first_voice[label] if first_voice[label] is not None else -1
                paused = age >= MIN_PHRASE and now - last_voice[label] >= args.pause
                if paused or age >= args.chunk:
                    flush(label, split=not paused)
except KeyboardInterrupt:
    while not audio_q.empty():  # audio captured but not yet buffered
        take(audio_q.get_nowait())
    for label in TRANSCRIBE:
        flush(label)
        work[label].put(None)  # let each thread finish its queue, then exit
    if lc_stop:
        lc_stop()  # writes the sentence still being spoken
    for t in threads:
        t.join()
    print(f"\nSaved: {out}")
finally:
    if lc_stop:
        lc_stop()
    for w in wavs.values():
        w.w.close()
    if loop_stream:
        loop_stream.stop_stream()
        loop_stream.close()
    if pa:
        pa.terminate()
sys.exit(0)
