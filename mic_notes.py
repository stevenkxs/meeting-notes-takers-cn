"""Listen to the microphone AND the speakers (WASAPI loopback) and append labelled, timestamped
transcripts to a markdown file.
Lines are tagged [Mic A], [Mic B]... (the microphone: you, or people in the room) and [Speaker A],
[Speaker B]... (what plays through any output device: the other side of the call). The letters tell
voices apart within one meeting; voiceprints stay in memory (speaker_id.py).
Devices: every output device is captured, and the one that is playing is followed. The mic is the one
the call app (Zoom, Slack, Teams) has open, else the Windows default; Windows' device notices make the
recorder switch when that changes (call_audio.py). While you are muted in the call app the mic is paused.
A mic piece that sounds like what the speakers played at that moment is echo and is dropped.
In a Slack huddle with captions on, Slack's captions are the transcript instead, with each person's name
(slack_captions.py); Whisper takes over again when captions are turned off.
Each phrase is transcribed as soon as the speaker pauses (--pause), or after --chunk seconds
of continuous speech, so captions trail speech by a few seconds. Each source has its own
transcription thread, so Mic and Speaker never wait for each other.
Usage:  python mic_notes.py [--model base] [--chunk 6] [--pause 0.4] [--language zh] [--no-speaker] [--save-audio] [--out notes/<timestamp>.md]
Stop with Ctrl+C, or by creating notes/.stop. Audio stays local (Whisper runs on this machine).
"""
import os
# numpy's OpenBLAS reserves a ~30 MB buffer per CPU core at import (about 420 MB on this 14-core PC) for
# matrix maths the recorder never does; one thread keeps it at about 20 MB. Must be set before numpy loads.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
import call_audio  # first: sets COM to multi-threaded before anything else imports comtypes
import argparse
import collections
import difflib
import json
import os
import queue
import re
import sys
import threading
import time
import wave
from datetime import datetime
from pathlib import Path
import numpy as np
import pyaudiowpatch as pyaudio
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")  # harmless Windows cache warning
from faster_whisper import WhisperModel
from asr_utils import clean_text, glossary_hotwords, hotword_only, quiet_cut
RATE = 16000  # Whisper expects 16 kHz mono
LABELS = ("Me", "Them")  # internal source names
OUT = {"Me": "Mic", "Them": "Speaker"}  # names written to the transcript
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
# Echo: a mic piece whose voice matches the speaker audio of the same moment (+-ECHO_PAD s) is dropped.
# ponytail: one threshold, set from a laptop-speaker test (see test_echo.py); a person talking over the
# other side makes a mixed piece, which is kept. Upgrade path: real echo cancellation (WebRTC AEC).
ECHO_SAME = 0.5
ECHO_PAD = 0.5
# Second echo check, on words: the mic heard the speakers through the room, so its voice differs, but its
# words are the Speaker line's words (30 Dec test: "Now I could have also put power query down here" twice).
# A mic line is echo when ECHO_WORDS of its words appear in order in Speaker lines of the same time +-ECHO_SPAN s.
ECHO_WORDS = 0.6
ECHO_SPAN = 6.0
SPEAKER_HOLD = 1.0  # another output device takes over only after the followed one is quiet this long
# Redirected stdout defaults to the system code page (GBK here) and crashes on other scripts.
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")
p = argparse.ArgumentParser()
p.add_argument("--model", default="base", help="tiny/base/small/medium (bigger = slower, more accurate)")
p.add_argument("--chunk", type=int, default=6, help="max seconds of continuous speech per transcription")
p.add_argument("--pause", type=float, default=0.4, help="seconds of quiet that end a phrase")
p.add_argument("--out", default=f"notes/{datetime.now():%Y-%m-%d_%H%M}.md")
p.add_argument("--language", default=None, help="e.g. en, zh; default: detect, limited to --languages")
p.add_argument("--languages", default="en,zh",
               help="languages detection may pick; a line detected as another language is redone in the likeliest of these")
p.add_argument("--no-speaker", action="store_true", help="record the microphone only")
p.add_argument("--mic", default=None, help="use the input device whose name contains this text (testing)")
p.add_argument("--no-mute", action="store_true", help="keep recording the mic while muted in the call app")
p.add_argument("--no-captions", action="store_true", help="never use Slack huddle captions as the transcript")
p.add_argument("--save-audio", action="store_true",
               help="also save notes/audio/<name>_me.wav and _them.wav")
p.add_argument("--them-engine", choices=("livecaptions", "whisper"), default="whisper",
               help="whisper (default): transcribe the speaker audio itself, so Windows Live Captions can be "
                    "on or off; livecaptions: read the Live Captions window instead (falls back to Whisper)")
p.add_argument("--no-speaker-id", action="store_true", help="do not label lines by voice (A, B...) or drop echo")
p.add_argument("--workers", type=int, default=2, help="Whisper workers (each holds its own buffers)")
p.add_argument("--voices-stdin", action="store_true",
               help="used by call_watcher.py: read earlier voices of this call from stdin, print updates as VOICE lines")
args = p.parse_args()
LANGS = [l.strip() for l in args.languages.split(",") if l.strip()]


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
# int8 on CPU; num_workers=2 lets the Mic and Speaker threads transcribe in parallel.
model = WhisperModel(args.model, device="cpu", compute_type="int8", num_workers=args.workers)
# Team acronyms (Known table of the minutes agent) bias Whisper toward the right spelling.
HOTWORDS = glossary_hotwords(Path.home() / ".kiro" / "agents" / "meeting-minutes-cn.md") or None
if HOTWORDS:
    print(f"Hotwords: {HOTWORDS}")
audio_q: queue.Queue = queue.Queue()  # items: (label, mono float32 @ RATE, capture time, device name)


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


write_lock = threading.Lock()


def note(text):
    """A '>' line in the transcript (not a spoken line)."""
    with write_lock:
        with out.open("a", encoding="utf-8") as f:
            f.write(f"> {text}\n")
        print(f"> {text}")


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
    lc_stop = livecaptions.start(lambda ts, text: write_line(ts, OUT["Them"], text), os.getpid())
    print("Speaker side: Windows Live Captions" if lc_stop else "Live Captions unavailable; Speaker side uses Whisper")
TRANSCRIBE = ("Me",) if lc_stop else LABELS  # sources Whisper transcribes
LOOPBACK = not args.no_speaker and (not lc_stop or args.save_audio)

# --- voice labels (A, B...) per source; voiceprints stay in memory (speaker_id.py) ---
voices = {}
if not args.no_speaker_id:
    try:
        seed = json.loads(sys.stdin.readline() or "{}") if args.voices_stdin else {}
        import speaker_id
        from speaker_id import Voices
        voices = {l: Voices(seed.get(OUT[l])) for l in TRANSCRIBE}
        print(f"Voice labels on ({sum(len(v.voices) for v in voices.values())} known voices)")
    except Exception as e:  # labels are optional; never block the recording
        print(f"Voice labels off: {e!r}")


def voice_tag(label, audio):
    """'Mic A' / 'Speaker B', or plain 'Mic' / 'Speaker' when the piece matches no voice."""
    v = voices.get(label)
    if not v:
        return OUT[label]
    try:
        who, update = v.label(audio)
    except Exception as e:
        print(f"Voice labels off: {e!r}")
        voices.clear()
        return OUT[label]
    if update and args.voices_stdin:
        with write_lock:  # one write call, so a line from the other thread cannot split it
            sys.stdout.write("VOICE " + json.dumps([OUT[label], *update]) + "\n")
    if who and v.reset:
        v.reset = False
        note(f"{OUT[label]} labels reset at {datetime.now():%H:%M:%S} (earlier voices were lost); "
             f"new labels start at {OUT[label]} {who}.")
    return f"{OUT[label]} {who}" if who else OUT[label]


# --- capture: the mic and every output device; reopened when Windows reports a device change ---
watch = None
try:
    watch = call_audio.DeviceWatch()
except Exception as e:
    print(f"Device notices unavailable ({e!r}); using the default devices")
spk_hist = collections.deque()  # (capture time, chunk) of the followed speaker device, last 60 s
spk_lock = threading.Lock()  # the Mic thread reads spk_hist while the main loop appends
spk = {"dev": None, "loud": 0.0}
mute = None if args.no_mute else call_audio.MuteWatch(hint=lambda: cap.app)
captions = None
if not args.no_captions:
    import slack_captions
    captions = slack_captions.CaptionWatch(lambda ts, name, text: write_line(ts, name, clean_text(text)))


class Capture:
    def __init__(self):
        self.pa, self.streams, self.key, self.app = None, [], None, None

    def open(self):
        """(Re)open streams when the device choice changed. Returns True when it reopened."""
        mic, self.app = watch.mic() if watch else (None, None)
        outs = watch.outputs() if watch and LOOPBACK else []
        key = (args.mic or mic, tuple(outs))
        if key == self.key and self.streams:
            return False
        self.close()
        self.key = key
        self.pa = pyaudio.PyAudio()  # a new PortAudio instance sees devices added since the last one
        wasapi = self.pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        devs = [self.pa.get_device_info_by_index(i) for i in range(self.pa.get_device_count())]
        devs = [d for d in devs if d["hostApi"] == wasapi["index"]]
        inputs = [d for d in devs if d["maxInputChannels"] > 0 and not d.get("isLoopbackDevice")]
        want = args.mic or mic or ""
        m = (next((d for d in inputs if want and want.lower() in d["name"].lower()), None)
             or next((d for d in inputs if d["index"] == wasapi["defaultInputDevice"]), None))
        if m:
            self._open(m, "Me")
            print(f"Mic: {m['name']}" + (f" (used by {self.app})" if self.app else ""))
        else:
            print("Mic: none found")
        if LOOPBACK:
            loops = [d for d in devs if d.get("isLoopbackDevice")]
            for d in loops:
                self._open(d, "Them")
            print("Speaker capture: " + (", ".join(d["name"] for d in loops) or "none"))
        return True

    def _open(self, d, label):
        ch, rate, name = max(1, d["maxInputChannels"]), int(d["defaultSampleRate"]), d["name"]

        def cb(in_data, frame_count, time_info, status):
            if label == "Me" and mute and mute.muted:
                return (None, pyaudio.paContinue)  # muted in the call app: the mic audio is not kept
            x = np.frombuffer(in_data, dtype=np.float32).reshape(-1, ch)
            audio_q.put((label, to_16k_mono(x, rate), time.time(), name))
            return (None, pyaudio.paContinue)
        try:
            s = self.pa.open(format=pyaudio.paFloat32, channels=ch, rate=rate, input=True,
                             input_device_index=d["index"], frames_per_buffer=rate // 10, stream_callback=cb)
            self.streams.append(s)
        except Exception as e:  # one device failing must not stop the others
            print(f"Could not open {name}: {e!r}")

    def close(self):
        for s in self.streams:
            try:
                s.stop_stream()
                s.close()
            except Exception:
                pass
        self.streams = []
        if self.pa:
            self.pa.terminate()
            self.pa = None


cap = Capture()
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
    if LOOPBACK:
        wavs["Them"] = Wav(adir / f"{out.stem}_them.wav")
    (adir / f"{out.stem}.json").write_text(
        json.dumps({"start": datetime.now().isoformat(timespec="seconds"), "language": args.language}),
        encoding="utf-8")
    print(f"Saving audio -> {adir}")


def take(item):
    """Buffer one captured block, track speech/pauses, and write it to its WAV if enabled."""
    label, chunk, ts, dev = item
    level = float(np.sqrt(np.mean(chunk ** 2))) if len(chunk) else 0.0
    if label == "Them":
        # ponytail: follow one output device at a time (the one playing); when two play at once the
        # other is ignored until the followed one has been quiet SPEAKER_HOLD seconds.
        if dev != spk["dev"]:
            if level < VOICE_RMS or ts - spk["loud"] < SPEAKER_HOLD:
                return
            spk["dev"] = dev
            print(f"Following speaker device: {dev}")
        if level >= VOICE_RMS:
            spk["loud"] = ts
        with spk_lock:
            spk_hist.append((ts, chunk))
            while spk_hist and spk_hist[0][0] < ts - 60:
                spk_hist.popleft()
    if label in wavs:
        wavs[label].add(chunk, ts)
    if label not in TRANSCRIBE:  # captured only for the WAV
        return
    bufs[label].append(chunk)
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


def is_echo(audio, start, end):
    """Did the speakers play the same voice at that moment? Then the mic only heard the speakers."""
    if not voices or not LOOPBACK:
        return False
    with spk_lock:
        ref = [c for t, c in spk_hist if start - ECHO_PAD <= t <= end + ECHO_PAD]
    if not ref:
        return False
    ref = np.concatenate(ref)
    if speaker_id.voiced(ref) < 0.5:
        return False
    try:
        score = float(speaker_id.embed(audio) @ speaker_id.embed(ref))
    except Exception:
        return False
    print(f"[echo] score={score:.2f} {'dropped' if score >= ECHO_SAME else 'kept'}")
    return score >= ECHO_SAME


spk_lines = collections.deque(maxlen=50)  # (start, end, text) of written Speaker lines, for the word check
spk_done = [0.0]  # end time of the last speaker piece the Speaker thread has finished


def words_echo(text, start, end):
    """Are this mic line's words what the speakers said at that time? Waits up to 4 s for the Speaker
    thread to finish the same moment, since both sides are transcribed in parallel."""
    if "Them" not in TRANSCRIBE:
        return False
    with spk_lock:
        heard = any(start - ECHO_PAD <= t <= end + ECHO_PAD for t, _ in spk_hist)
    if not heard:
        return False
    deadline = time.time() + 4
    while spk_done[0] < end and time.time() < deadline:
        time.sleep(0.2)
    near = " ".join(t for a, b, t in list(spk_lines) if a - ECHO_SPAN <= end and b + ECHO_SPAN >= start)
    mine = re.findall(r"\w+", text.lower())
    if not mine or not near:
        return False
    m = difflib.SequenceMatcher(None, mine, re.findall(r"\w+", near.lower()), autojunk=False)
    share = sum(b.size for b in m.get_matching_blocks()) / len(mine)
    if share >= ECHO_WORDS:
        print(f"[echo] words {share:.2f} dropped: {text[:60]}")
    return share >= ECHO_WORDS


def transcribe(audio):
    kw = dict(vad_filter=True, without_timestamps=True, hotwords=HOTWORDS)
    # vad_filter skips non-speech, which otherwise makes Whisper hallucinate slowly.
    segs, info = model.transcribe(audio, language=args.language, **kw)
    if args.language is None and LANGS and info.language not in LANGS:  # a wrong-language guess: redo it
        probs = dict(info.all_language_probs or [])
        segs, info = model.transcribe(audio, language=max(LANGS, key=lambda l: probs.get(l, 0.0)), **kw)
    return clean_text("".join(s.text for s in segs).strip())


def transcriber(label):
    done = False
    while not done and (job := work[label].get()) is not None:
        # A call costs about the same for 2 s or 25 s of audio (Whisper pads to 30 s), so when
        # phrases queue up (busy CPU), merge them into one call. The backlog then clears instead of growing.
        jobs = [job]
        while sum(len(j[1]) for j in jobs) < MERGE_MAX * RATE:
            try:
                nxt = work[label].get_nowait()
            except queue.Empty:
                break
            if nxt is None:
                done = True
                break
            jobs.append(nxt)
        if captions and captions.on:  # Slack captions are the transcript right now
            continue
        if label == "Me":
            jobs = [j for j in jobs if not is_echo(j[1], j[0], j[2])]
            if not jobs:
                continue
        ts, ended = jobs[0][0], jobs[-1][2]
        audio = np.concatenate([j[1] for j in jobs])
        started = time.time()
        try:
            text = transcribe(audio)
        except Exception as e:  # incl. MemoryError: drop this phrase, keep recording
            print(f"transcribe failed for {label} chunk, skipped: {e!r}")
            continue
        if label == "Them":
            spk_done[0] = ended
            if text:
                spk_lines.append((ts, ended, text))
        elif text and words_echo(text, ts, ended):
            continue
        if text and not hotword_only(text, HOTWORDS):
            # ponytail: a merged backlog piece gets one label even if two people spoke in it.
            write_line(ts, voice_tag(label, audio), text)
            # Lag from the end of speech to the line being written, split into waiting and Whisper time.
            print(f"[latency] {OUT[label]} wait={started - ended:.1f}s asr={time.time() - started:.1f}s "
                  f"audio={len(audio) / RATE:.1f}s")


threads = [threading.Thread(target=transcriber, args=(l,), daemon=True) for l in TRANSCRIBE]
for t in threads:
    t.start()
if mute:
    mute.start()
if captions:
    captions.start()
cap.open()
print(f"Listening (phrases end after {args.pause}s quiet, max {args.chunk}s) -> {out}  |  Ctrl+C to stop")
last_mute, told, started_at, last_caps = None, False, time.time(), False
try:
    while True:
        if STOP.exists():  # external stop signal (used by the meeting-notes-takers-cn agent)
            STOP.unlink()
            raise KeyboardInterrupt
        if watch and watch.changed.is_set():  # Windows reported a device or session change
            watch.changed.clear()
            try:
                watch.refresh()
                if cap.open():
                    print("Devices changed, capture reopened")
            except Exception as e:  # a device mid-change; Windows sends another notice when it settles
                print(f"Device change not applied: {e!r}")
        if mute:
            m = mute.muted
            if m != last_mute or (m is None and not told and time.time() - started_at > 15):
                told = True
                if m:
                    note(f"Mic paused at {datetime.now():%H:%M:%S} (muted in {mute.app})")
                    bufs["Me"], first_voice["Me"], loudness["Me"] = [], None, (0.0, 0)
                elif last_mute:
                    note(f"Mic resumed at {datetime.now():%H:%M:%S}")
                print(f"STATUS mute={'on' if m else 'off' if m is False else 'unknown'} app={mute.app}")
                last_mute = m
        if captions and captions.on != last_caps:
            last_caps = captions.on
            note(f"Using Slack captions from {datetime.now():%H:%M:%S}" if last_caps
                 else f"Slack captions off at {datetime.now():%H:%M:%S}, transcribing with Whisper")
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
    if captions:
        captions.stopped = True
        captions.join(3)
        for line in captions.tracker.flush():  # the caption turn still on screen
            write_line(line[0], line[1], clean_text(line[2]))
    for t in threads:
        t.join()
    print(f"\nSaved: {out}")
finally:
    if mute:
        mute.stopped = True
    if lc_stop:
        lc_stop()
    for w in wavs.values():
        w.w.close()
    cap.close()
sys.exit(0)
