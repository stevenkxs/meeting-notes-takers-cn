"""End-to-end check of voice labels through call_watcher.start_recording, in a throwaway copy of this
folder (so the running watcher never sees it). Plays two Windows TTS voices through the speakers, kills
the recorder (a crash), starts it again and checks Speaker A/B carry over, then that no voiceprint is
on disk. Takes about 3 minutes. Run: python test_voices_e2e.py
"""
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import win32com.client

SRC = Path(__file__).resolve().parent
LINES = ["Let's review the launch plan for next quarter, starting with the integration work.",
         "The vendor review is still open and it needs an owner before Friday.",
         "Can you send me the updated budget numbers by the end of this week?",
         "We have three blockers on the integration side and one of them is urgent."]


def speak(voice, text):
    v = win32com.client.Dispatch("SAPI.SpVoice")
    v.Voice = next(t for t in v.GetVoices() if voice in t.GetDescription())
    v.Speak(text)
    time.sleep(1.5)  # a pause ends the phrase


def mem_mb(pid):
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True).stdout
    m = re.search(r'"([\d,.]+) K"', out)
    return int(re.sub(r"\D", "", m.group(1))) // 1024 if m else -1


def wait_listening(log, timeout=90):
    end = time.time() + timeout
    while time.time() < end:
        if "Listening" in (log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""):
            return
        time.sleep(1)
    raise SystemExit("recorder did not start: " + log.read_text(encoding="utf-8", errors="replace")[-500:])


def labels(t):
    return re.findall(r"\[(Speaker [A-Z])\] (.+)", t.read_text(encoding="utf-8"))


if __name__ == "__main__":
    tmp = Path(tempfile.mkdtemp(prefix="mn_e2e_"))
    for f in SRC.glob("*.py"):
        shutil.copy(f, tmp)
    sys.path.insert(0, str(tmp))
    import call_watcher as w
    log = w.NOTES / ".log.txt"
    try:
        out1, p = w.start_recording()
        wait_listening(log)
        for i in range(4):
            speak("David" if i % 2 == 0 else "Zira", LINES[i])
        time.sleep(12)  # let Whisper finish
        print(f"recorder memory with speaker labels: {mem_mb(p.pid)} MB")
        subprocess.run(["taskkill", "/F", "/PID", str(p.pid)], capture_output=True)  # crash
        p.wait()
        time.sleep(1)
        l1 = labels(out1)
        print("first recording:", l1)
        known = set(w.VOICES.voices["Speaker"])
        assert len(known) >= 2, known

        w.REC.unlink(missing_ok=True)
        time.sleep(61)  # a new minute, so the second transcript gets its own file name
        out2, p = w.start_recording()
        wait_listening(log)
        speak("Zira", LINES[2])
        speak("David", LINES[3])
        time.sleep(12)
        w.STOP.touch()
        w.VOICES.forget()  # what Stop does in the watcher
        p.wait(60)
        l2 = labels(out2)
        print("after restart:", l2)
        first = {}  # David said the "launch" line first, Zira the "vendor" line
        for who, text in l1:
            for key, voice in (("launch", "David"), ("vendor", "Zira")):
                if key in text.lower():
                    first.setdefault(voice, who)
        assert len(set(first.values())) == 2, first
        for who, text in l2:  # each voice keeps its label after the crash (Zira said "budget" this time)
            assert who == first["Zira" if "budget" in text.lower() else "David"], (first, l2)
        assert len(l2) >= 2, l2
        time.sleep(2)
        assert not any(w.VOICES.voices.values()), "voices kept after Stop"
        # nothing on disk may hold a voiceprint
        for f in tmp.rglob("*"):
            if f.is_file() and f.suffix in (".txt", ".md", ".json", ""):
                assert "VOICE [" not in f.read_text(encoding="utf-8", errors="replace"), f
        print("no voiceprints on disk; ok")
    finally:
        subprocess.run(["taskkill", "/F", "/PID", str(p.pid)], capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)
