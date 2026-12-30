"""Self-check for slack_captions.CaptionTracker, using caption sequences seen in Slack on 30 Dec 2026.
Run: python test_slack_captions.py"""
from slack_captions import CaptionTracker


def feed(c, steps):
    out = []
    for t, snap in steps:
        out += c.update(snap, t)
    return out


# 1. Turns on screen at the start were said before Record; a turn grows and Slack corrects its start.
c = CaptionTracker()
out = feed(c, [
    (0, {"3": ("Old", "said before Record"), "4": ("Old", "also before")}),
    (1, {"3": ("Old", "said before Record"), "4": ("Old", "also before"), "5": ("Ran", "The vendor")}),
    (2, {"4": ("Old", "also before"), "5": ("Ran", "Vendor review is still open and it need")}),
    (3, {"4": ("Old", "also before"), "5": ("Ran", "Vendor review is still open and it needs an owner before Friday.")}),
    (4, {"5": ("Ran", "Vendor review is still open and it needs an owner before Friday."), "6": ("Steven Kong", "Can you")}),
])
assert out == [(1, "Ran", "Vendor review is still open and it needs an owner before Friday.")], out

# 2. Quiet for 3 s: written; growth after that is written as its own line, only the new words.
out = feed(c, [(5, {"6": ("Steven Kong", "Can you send me the numbers")}),
               (8.5, {"6": ("Steven Kong", "Can you send me the numbers")}),
               (9, {"6": ("Steven Kong", "Can you send me the numbers by Friday?")}),
               (12.5, {"6": ("Steven Kong", "Can you send me the numbers by Friday?")})])
assert out == [(4, "Steven Kong", "Can you send me the numbers"), (9, "Steven Kong", "by Friday?")], out

# 3. A full list stops growing: a new turn keeps the last number and the older turns move up (11:20 test).
c = CaptionTracker()
out = feed(c, [
    (0, {"27": ("A", "old one"), "28": ("A", "old two")}),
    (1, {"27": ("A", "old two"), "28": ("Steven Kong", "Let's review the launch plan")}),
    (2, {"27": ("A", "old two"), "28": ("Steven Kong", "Let's review the launch plan for next quarter.")}),
    (3, {"27": ("Steven Kong", "Let's review the launch plan for next quarter."), "28": ("Ran", "The vendor review")}),
    (4, {"27": ("Ran", "The vendor review is open."), "28": ("Steven Kong", "Can you send it")}),
])
assert out == [(1, "Steven Kong", "Let's review the launch plan for next quarter."),
               (3, "Ran", "The vendor review is open.")], out
assert c.flush() == [(4, "Steven Kong", "Can you send it")]

# 4. Old turns redrawn higher up later are ignored; events are skipped; captions off, then on again.
c = CaptionTracker()
out = feed(c, [
    (0, {"20": ("A", "x"), "21": ("A", "y")}),
    (1, {"15": ("B", "old turn redrawn"), "20": ("A", "x"), "21": ("A", "y")}),
    (2, {"21": ("A", "y"), "22": ("A", "started screen sharing.")}),
    (3, {}),  # captions off
    (10, {"21": ("A", "y"), "23": ("Ran", "said while off")}),  # back on: history only
    (14, {"21": ("A", "y"), "23": ("Ran", "said while off")}),
])
assert out == [], out
print("ok")
