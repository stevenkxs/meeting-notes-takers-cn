"""Temporary side-by-side test: log what Windows Live Captions says, in the recorder's own sentence format.
Read-only. Does not touch the recording. Stops when notes/.recording disappears or after MAX seconds.
Usage: python lc_sidebyside_test.py <out.log> [max_seconds]
"""
import os
import sys
import time
from datetime import datetime
from pathlib import Path
import livecaptions

out = Path(sys.argv[1])
max_s = int(sys.argv[2]) if len(sys.argv) > 2 else 900
flag = Path(__file__).parent / "notes" / ".recording"
f = out.open("a", encoding="utf-8", buffering=1)

def on_sentence(ts, text):
    f.write(f"- **{datetime.fromtimestamp(ts):%H:%M:%S}** [LC] {text}\n")

stop = livecaptions.start(on_sentence, os.getpid())
if stop is None:
    f.write("FAIL: could not read Live Captions\n")
    sys.exit(1)
f.write(f"START {datetime.now():%H:%M:%S}\n")
t0 = time.time()
while flag.exists() and time.time() - t0 < max_s:
    time.sleep(2)
stop()
f.write(f"END {datetime.now():%H:%M:%S}\n")
