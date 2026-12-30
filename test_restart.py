"""Check that a recorder crash during a call continues the same transcript and does not hand it to the
minutes, and that repeated crashes back off. Runs the watcher's state machine in a temp copy of this folder
with a stand-in recorder that writes one line and crashes. About 1 minute. Run: python test_restart.py
"""
import shutil
import sys
import tempfile
import time
from pathlib import Path

SRC = Path(__file__).resolve().parent
FAKE = '''import sys, time
from pathlib import Path
out = Path(sys.argv[sys.argv.index("--out") + 1])
with out.open("a", encoding="utf-8") as f:
    f.write(f"- **{time.strftime('%H:%M:%S')}** [Mic A] line from a recorder that will crash\\n")
time.sleep(1)
sys.exit(1)
'''

if __name__ == "__main__":
    tmp = Path(tempfile.mkdtemp(prefix="mn_restart_"))
    for f in SRC.glob("*.py"):
        shutil.copy(f, tmp)
    (tmp / "mic_notes.py").write_text(FAKE, encoding="utf-8")
    sys.path.insert(0, str(tmp))
    import call_watcher as w
    w.call_app = lambda: "Zoom"  # in a call the whole time
    w.RETRY_WAIT = 5
    watcher = w.Watcher.__new__(w.Watcher)  # no tick loop and no Team: only the state machine
    import tkinter as tk
    watcher.root = tk.Tk()
    watcher.root.withdraw()
    watcher.state, watcher.app, watcher.out, watcher.proc, watcher.prompt = "idle", None, None, None, None
    watcher.free_since, watcher.asked_at, watcher.stop_at = None, 0.0, 0.0
    watcher.team = type("T", (), {"research": type("R", (), {"reopen": lambda self: None})()})()
    try:
        watcher.answer(True)  # the user clicked Record
        first = watcher.out
        seen_restarting, end = False, time.time() + 40
        while time.time() < end:
            watcher.step()
            watcher.show_status()
            assert w.REC.exists(), "the recording was handed off after a crash"
            assert watcher.out == first, "a new transcript was started"
            if watcher.state == "restarting":
                seen_restarting = True
                assert watcher.rec_status.cget("text") == "Recorder restarting"
            time.sleep(0.5)
        text = first.read_text(encoding="utf-8")
        print(text)
        assert text.count("> Recorder restarted") >= 4, text
        assert seen_restarting, "no back-off after repeated crashes"
        watcher.stop_now()  # Stop while restarting ends the recording
        assert not w.REC.exists() and watcher.state == "idle"
        print("ok")
    finally:
        if watcher.proc and watcher.proc.poll() is None:
            watcher.proc.kill()
        watcher.root.destroy()
        shutil.rmtree(tmp, ignore_errors=True)
