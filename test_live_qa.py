"""Self-check for the Live Q&A window text in call_watcher.py. Run: python test_live_qa.py"""
from call_watcher import live_qa_text

transcript = """# Meeting notes
- **10:00:02** [Them] Can you hear me okay?
- **10:00:10** [Them] When is the launch date?
- **10:00:16** [Me] December 3rd.
- **10:01:05** [Them] 这个预算批下来了吗？
- **10:01:20** [Them] Who owns the vendor review?
"""
qa = """# Questions and answers: m.md
Status: live. Covers transcript up to 10:00:16.

## Answered
- **10:00:10 [Them]** When is the launch date?
  - **Answer (10:00:16 [Me]):** December 3rd.
"""
body = live_qa_text(transcript, qa)
assert "When is the launch date?" in body and "**" not in body
pending = body.split("Possible questions")[1]
assert "预算" in pending and "vendor review" in pending, pending  # new lines, spotted at once
assert "launch date" not in pending  # already checked by the agent
assert "hear me" not in pending  # a request/check, not a question
assert "Possible questions" not in live_qa_text(transcript[:transcript.index("- **10:01")], qa)
assert "Possible questions" in live_qa_text(transcript, "")  # before the first agent pass
print("ok")

# The window keeps the reader's place: follows new text at the bottom, stays put when scrolled up.
import tkinter as tk
from call_watcher import replace_text
root = tk.Tk()
root.geometry("+-4000+0")  # off-screen, but laid out (a withdrawn window is not)
box = tk.Text(root, height=5, width=40)
box.pack()
root.update()
lines = lambda n: "\n".join(f"line {i}" for i in range(n))
replace_text(box, lines(30))
root.update()
assert box.yview()[1] >= 0.999  # was at the bottom: follows
replace_text(box, lines(40))
root.update()
assert box.yview()[1] >= 0.999  # still follows new text
box.yview_moveto(0.0)
root.update()
replace_text(box, lines(45))
root.update()
assert box.index("@0,0").startswith("1."), box.index("@0,0")  # scrolled up: stays at the top
box.yview("10.0")
root.update()
replace_text(box, lines(50))
root.update()
assert box.index("@0,0").startswith("10."), box.index("@0,0")  # keeps the same top line
box.tag_add("sel", "11.0", "12.0")
replace_text(box, lines(50))  # unchanged text: selection survives
assert box.tag_ranges("sel")
root.destroy()
print("scroll ok")

# Live Answers: a pasted question becomes one line, and answers read cleanly in the window.
from call_watcher import clean_question, answers_view
assert clean_question("  What is\n\nOFA?\t ") == "What is OFA?"
assert clean_question(" \n ") == ""
assert len(clean_question("x" * 5000)) == 1000
view = answers_view("# Answers: m.md\n\n### 10:05 What is ABC?\n**Answer:** A billing tool.\n"
                    "**Sources:** [[Systems and Owners#ABC]]; [ABC wiki](https://w.example/abc) (internal)\n",
                    status="Researching (1 min): What is XYZ?\n")
assert "**" not in view and "[[" not in view and "](" not in view, view
assert view.startswith("Researching (1 min)") and "Q 10:05 What is ABC?" in view, view
assert "Systems and Owners#ABC; ABC wiki (https://w.example/abc) (internal)" in view, view  # URL kept to copy
print("answers ok")

# On start, the watcher resumes recent meetings left without minutes, at the right step.
import os, tempfile, time
from pathlib import Path
from call_watcher import unfinished
d, now = Path(tempfile.mkdtemp()), time.time()
speech = "# Meeting notes\n- **10:00:00** [Them] Hello there.\n"
def make(name, minutes=False, qa_final=None, age_h=1, text=speech):
    t = d / name
    t.write_text(text, encoding="utf-8")
    os.utime(t, (now - age_h * 3600, now - age_h * 3600))
    if qa_final is not None:
        t.with_suffix(".qa.md").write_text("Status: final." if qa_final else "Status: live.", encoding="utf-8")
    if minutes:
        t.with_suffix(".minutes.md").write_text("# Minutes", encoding="utf-8")
    return t
make("2026-01-01_0900.md", minutes=True)                       # done
a = make("2026-01-01_1000.md", qa_final=True)                  # Q&A final ran: straight to minutes
b = make("2026-01-01_1100.md", qa_final=False)                 # Q&A still live: from the final pass
make("2026-01-01_0800.md", age_h=30)                           # too old
make("2026-01-01_1200.md", text="# Meeting notes\n")           # no speech
cur = make("2026-01-01_1300.md")                               # being recorded now
make("2026-01-01_1400.minutes.md")                             # not a transcript
assert unfinished(d, cur, now) == [(a, "minutes"), (b, "final")], unfinished(d, cur, now)
print("resume ok")
