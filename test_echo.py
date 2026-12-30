"""Live check of the 28 Dec case: the call plays through the laptop speakers (not the Windows default
output) and the laptop mic hears it. Plays Windows TTS voices through "Speakers (Realtek" while the
recorder listens with the laptop mic. Expect [Speaker A]/[Speaker B] lines and no echo [Mic] lines.
Writes only to a temp folder, deleted at the end. About 2 minutes, and it is audible.
Run: python test_echo.py [output device name part] [mic name part]
"""
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import pyaudiowpatch as pyaudio

from test_speaker_id import say

HERE = Path(__file__).resolve().parent
OUT_DEV = sys.argv[1] if len(sys.argv) > 1 else "Speakers (Realtek"
MIC = sys.argv[2] if len(sys.argv) > 2 else "Microphone Array"
LINES = [("David", "Let's review the launch plan for next quarter, starting with the integration work."),
         ("Zira", "The vendor review is still open and it needs an owner before Friday."),
         ("David", "Can you send me the updated budget numbers by the end of this week?"),
         ("Zira", "We have three blockers on the integration side and one of them is urgent.")]


def play(pa, dev, audio16k):
    rate = int(dev["defaultSampleRate"])
    x = np.interp(np.linspace(0, len(audio16k) - 1, int(len(audio16k) * rate / 16000)),
                  np.arange(len(audio16k)), audio16k).astype(np.float32)
    s = pa.open(format=pyaudio.paFloat32, channels=2, rate=rate, output=True, output_device_index=dev["index"])
    s.write(np.repeat(x[:, None], 2, axis=1).tobytes())
    s.stop_stream()
    s.close()


if __name__ == "__main__":
    tmp = Path(tempfile.mkdtemp(prefix="mn_echo_"))
    t, log = tmp / "t.md", tmp / "log.txt"
    with log.open("w") as lo:
        rec = subprocess.Popen([sys.executable, "-u", str(HERE / "mic_notes.py"), "--out", str(t), "--mic", MIC,
                                "--no-mute", "--no-captions"], cwd=HERE, stdout=lo, stderr=subprocess.STDOUT)
    try:
        end = time.time() + 90
        while "Listening" not in log.read_text(encoding="utf-8", errors="replace"):
            assert time.time() < end and rec.poll() is None, log.read_text(encoding="utf-8", errors="replace")
            time.sleep(1)
        pa = pyaudio.PyAudio()
        wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)["index"]
        dev = next(d for d in (pa.get_device_info_by_index(i) for i in range(pa.get_device_count()))
                   if d["hostApi"] == wasapi and d["maxOutputChannels"] > 0 and OUT_DEV.lower() in d["name"].lower())
        for voice, text in LINES:
            play(pa, dev, say(voice, text))
            time.sleep(1.5)
        pa.terminate()
        time.sleep(15)  # let Whisper finish
        (tmp / ".stop").touch()
        rec.wait(60)
    finally:
        if rec.poll() is None:
            rec.kill()
    lines = [l for l in t.read_text(encoding="utf-8").splitlines() if l.startswith("- **")]
    rlog = log.read_text(encoding="utf-8", errors="replace")
    print("\n".join(l for l in rlog.splitlines() if l.startswith(("Mic:", "Speaker capture", "Following", "[echo]"))))
    print("\n".join(lines))
    spk = re.findall(r"\[Speaker ([A-Z])\]", "\n".join(lines))
    mic = [l for l in lines if "[Mic" in l]
    shutil.rmtree(tmp, ignore_errors=True)
    assert len(spk) >= 3 and len(set(spk)) >= 2, spk
    assert not mic, mic  # the mic only heard the speakers: every mic piece is echo
    print("ok")
