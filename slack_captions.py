"""Slack huddle captions as the transcript while they are on (Steven's choice, 2026-12-30).

Slack shows huddle captions as a list in the huddle window, readable through Windows UI Automation
(verified 2026-12-30): one ListItem per speaking turn (class c-virtual_list__item, AutomationId "1", "2"...),
its Name is the speaker's name followed by the text, and its first Text child is the name alone.
A turn keeps its id and grows while the person keeps talking.
CaptionTracker turns those snapshots into finished lines; CaptionWatch reads them once a second.
"""
import difflib
import re
import threading
import time

import call_audio  # sets COM to multi-threaded; also gives exe_name
import comtypes
import comtypes.client
from comtypes import CLSCTX_ALL

SETTLE = 3.0  # a turn unchanged this long is written (its later growth is written as a new line)
OFF_AFTER = 5.0  # captions count as off after this long with no caption list on screen
EVENTS = ("started screen sharing", "stopped screen sharing", "joined the huddle", "left the huddle",
          "started recording", "stopped recording")


def _similar(a, b):
    return difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio() >= 0.6


def _tail(written, text):
    """Words of text after what was already written (Slack may have corrected a word or two since)."""
    w, t = written.split(), text.split()
    norm = lambda x: re.sub(r"\W", "", x.lower())
    k = 0
    while k < min(len(w), len(t)) and norm(w[k]) == norm(t[k]):
        k += 1
    if w and k < len(w) // 2:  # corrected so much that matching fails: do not write it twice
        k = len(t) if _similar(written, text) else 0
    return " ".join(t[k:]) if k < len(t) else ""


class CaptionTracker:
    """Feed it snapshots {id: (name, text)}; it returns finished (time, name, text) lines.
    Only the newest turn (bottom of the list) is followed, because (30 Dec tests):
    - old turns are redrawn higher up as the list scrolls, so their numbers say nothing about age;
    - a long list stops growing: a new turn then keeps the last number and the older turns move up.
    A new turn is therefore a higher last number, or the turn being followed moving up one place."""
    def __init__(self):
        self.cur = None  # [id, name, text, first_seen, last_change, written]

    def update(self, snap, now):
        out = []
        items = sorted((int(i), n, t) for i, (n, t) in snap.items()
                       if i != "0" and not any(t.lower().startswith(e) for e in EVENTS))
        if not items:
            self.cur = None  # captions off: what Slack shows when they come back on was said before
            return out
        last_id, name, text = items[-1]
        if self.cur is None or last_id < self.cur[0]:  # first view, or a new huddle: on screen = said before
            self.cur = [last_id, name, text, now, now, text]
            return out
        cid, cname, ctext = self.cur[0], self.cur[1], self.cur[2]
        moved_up = (last_id == cid and len(items) > 1 and items[-2][1] == cname and _similar(items[-2][2], ctext)
                    and not _similar(text, ctext))
        if last_id > cid or moved_up:
            final = next((t for i, n, t in items if i == cid), None) if last_id > cid else items[-2][2]
            self._emit(out, final or ctext)
            for i, n, t in items:  # turns that started and finished within one read
                if cid < i < last_id:
                    out.append((now, n, t))
            self.cur = [last_id, name, text, now, now, ""]
        elif text != ctext:
            self.cur[1], self.cur[2], self.cur[4] = name, text, now
        if now - self.cur[4] >= SETTLE:
            self._emit(out, self.cur[2])
        return out

    def _emit(self, out, text):
        piece = _tail(self.cur[5], text)
        if piece:
            out.append((self.cur[3] if not self.cur[5] else self.cur[4], self.cur[1], piece))
        self.cur[5] = text

    def flush(self):
        """At stop: the turn still being followed."""
        out = []
        if self.cur:
            self._emit(out, self.cur[2])
        return out


class CaptionWatch(threading.Thread):
    """on: True while a Slack huddle shows captions. write(ts, name, text) gets each finished line."""
    def __init__(self, write):
        super().__init__(daemon=True)
        self.write, self.on, self.stopped = write, False, False
        self.tracker, self._seen = CaptionTracker(), 0.0

    def run(self):
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        UIA = comtypes.client.GetModule("UIAutomationCore.dll")
        uia = comtypes.CoCreateInstance(UIA.CUIAutomation._reg_clsid_, interface=UIA.IUIAutomation,
                                        clsctx=CLSCTX_ALL)
        items = uia.CreatePropertyCondition(UIA.UIA_ControlTypePropertyId, UIA.UIA_ListItemControlTypeId)
        texts = uia.CreatePropertyCondition(UIA.UIA_ControlTypePropertyId, UIA.UIA_TextControlTypeId)
        exes = {}
        while not self.stopped:
            t = time.time()
            try:
                snap = self._read(uia, UIA, items, texts, exes)
            except Exception:  # Slack closing or redrawing mid-read; try again next second
                snap = None
            if snap:
                self._seen = t
                self.on = True
            elif t - self._seen > OFF_AFTER:
                self.on = False
                snap = {}  # off for real: the tracker starts over when captions come back
            else:
                snap = None  # one bad read while Slack redraws is not "captions off"
            if snap is not None:
                for line in self.tracker.update(snap, t):
                    self.write(*line)
            time.sleep(max(0.0, 1.0 - (time.time() - t)))

    @staticmethod
    def _read(uia, UIA, items, texts, exes):
        snap = {}
        wins = uia.GetRootElement().FindAll(UIA.TreeScope_Children, uia.CreateTrueCondition())
        for i in range(wins.Length):
            w = wins.GetElement(i)
            pid = w.CurrentProcessId
            if pid not in exes:
                exes[pid] = call_audio.exe_name(pid) == "slack.exe"
            if not exes[pid]:
                continue
            els = w.FindAll(UIA.TreeScope_Descendants, items)
            for j in range(els.Length):
                try:  # Slack redraws the list while captions grow, so an item can vanish mid-read
                    e = els.GetElement(j)
                    aid = e.CurrentAutomationId or ""
                    if not aid.isdigit() or aid == "0":  # message items have other ids; 0 is the language notice
                        continue
                    full = e.CurrentName or ""
                    kids = e.FindAll(UIA.TreeScope_Descendants, texts)
                    name = (kids.GetElement(0).CurrentName or "").strip() if kids.Length else ""
                except comtypes.COMError:
                    continue
                if name and full.startswith(name):
                    snap[aid] = (name, full[len(name):].strip())
        return snap
