"""Use Windows Live Captions for the [Them] side of a recording.

livecaptions_reader.ps1 reads the caption text through UI Automation. Live Captions shows one
rolling block of text that keeps growing and drops old lines off the top, so Segmenter turns it
into finished sentences, each written once.
"""
import json
import os
import re
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

# Sentence ends: Chinese/English end punctuation, a period followed by a space (not "7.8K"), or a line break.
SPLIT = re.compile(r"(?<=[。！？!?])|(?<=\.)\s+|\n+")
# A period before a space is not a sentence end after a title ("Dr. Wang"), a dotted abbreviation
# ("9 a.m. tomorrow", "e.g. this", "U.S. sales"), or when the next word starts in lower case.
# Idea from VUILabsAI/Luna-Translator's transcript segmentation.
ABBREV = re.compile(r"(?:\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|vs|etc|No|Inc|Ltd|St)|(?:\b[A-Za-z]\.){1,}[A-Za-z])\.$", re.I)


def split_sentences(text):
    """Split caption text into sentence pieces (not stripped; empty ones possible)."""
    out, start = [], 0
    for m in SPLIT.finditer(text):
        if text[m.start() - 1:m.start()] == "." and "\n" not in m.group():
            nxt = text[m.end():m.end() + 1]
            if ABBREV.search(text[:m.start()]) or nxt.islower():
                continue
        out.append(text[start:m.start()])
        start = m.end()
    out.append(text[start:])
    return out


def norm(s):
    return re.sub(r"\W+", "", s.lower())


class Segmenter:
    """feed() the full caption text each poll; get back newly finished (time, sentence) pairs.

    Every sentence but the last is finished. The last one is still being spoken, so it is written
    only after it stays unchanged for `hold` seconds (the speaker paused). If that speaker then
    continues the same sentence, only the new words are written. New sentences are found by
    position: everything after the last sentence written.
    """

    def __init__(self, hold=2.0):
        self.hold = hold
        self.last_key = ""  # normalized last sentence written
        self.recent = deque(maxlen=20)  # recent written sentences, for when last_key scrolls off
        self.started = {}  # prefix of the sentence being spoken -> time it first appeared
        self.tail, self.tail_since = "", 0.0
        self.partial = ""  # last sentence, written early on a pause

    def _new_from(self, keys):
        """Index of the first piece not written yet."""
        if not self.last_key:
            return 0
        for i in range(len(keys) - 1, -1, -1):
            if keys[i] == self.last_key:
                return i + 1
            if self.partial and keys[i].startswith(self.last_key):
                return i  # the paused sentence continued
        # Last sentence written is gone (scrolled off or rewritten): skip leading pieces already written.
        i = 0
        while i < len(keys) - 1 and any(keys[i] in d for d in self.recent):
            i += 1
        return i

    def _emit(self, s, k, now, out):
        ts = self.started.pop(k[:12], now)
        text = s[len(self.partial):].strip() if self.partial and s.startswith(self.partial) else s
        self.partial = ""
        self.last_key = k
        self.recent.append(k)
        if norm(text):
            out.append((ts, text))

    def feed(self, text, now):
        out = []
        pieces = [p.strip() for p in split_sentences(text or "") if p and norm(p)]
        if not pieces:
            return out
        keys = [norm(p) for p in pieces]
        if len(self.started) > 500:  # ponytail: bounded; clearing only loses a few start times
            self.started.clear()
        self.started.setdefault(keys[-1][:12], now)
        start = self._new_from(keys)
        for i in range(start, len(pieces) - 1):
            self._emit(pieces[i], keys[i], now, out)
        last = pieces[-1]
        if last != self.tail:
            self.tail, self.tail_since = last, now
        elif start < len(pieces) and now - self.tail_since >= self.hold:
            self._emit(last, keys[-1], now, out)
            self.partial = last
        return out

    def flush(self, now):
        out = []
        if self.tail and norm(self.tail) != self.last_key:
            self._emit(self.tail, norm(self.tail), now, out)
        return out


def start(on_sentence, parent_pid):
    """Open Live Captions and call on_sentence(time, text) for each finished sentence.
    Returns a stop() function that writes the last sentence, or None if captions cannot be read."""
    if not Path(os.environ.get("WINDIR", r"C:\Windows"), "System32", "LiveCaptions.exe").exists():
        return None
    proc = subprocess.Popen(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
         str(Path(__file__).with_name("livecaptions_reader.ps1")), "-ParentPid", str(parent_pid)],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace",
        creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.stdout.readline().strip() != "READY":  # the reader gives up after 15 s
        proc.kill()
        return None
    seg, lock = Segmenter(), threading.Lock()

    def pump():
        for line in proc.stdout:
            try:
                text = json.loads(line)
            except ValueError:
                continue
            with lock:
                found = seg.feed(text, time.time())
            for ts, s in found:
                on_sentence(ts, s)

    threading.Thread(target=pump, daemon=True).start()
    stopped = []

    def stop():
        if stopped:
            return
        stopped.append(1)
        proc.kill()
        with lock:
            found = seg.flush(time.time())
        for ts, s in found:
            on_sentence(ts, s)

    return stop
