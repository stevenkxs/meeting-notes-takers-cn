"""Background call watcher and meeting team coordinator.
1. When Teams, Zoom or Slack is in a call, it asks "Record this call?" and records (the
   meeting-recorder-cn job) only after you click Record. It stops when the call ends.
2. While any recording runs (started here or by the meeting-recorder-cn agent), it runs the
   meeting-qa-cn agent continuously (back to back) and shows its <t>.qa.md in a "Live Q&A" window.
3. When the recording stops, it runs meeting-qa-cn's final pass, then meeting-minutes-cn,
   then pops a "Meeting minutes ready" notice.
Agents run headless through kiro-cli. Usage:  pythonw call_watcher.py  (Task Scheduler starts it at logon)
Logs: notes/.watcher.log.txt (watcher), notes/.team.log.txt (agent runs)
"""
import ctypes
import json
import os
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
import winreg
from datetime import datetime
from pathlib import Path

from live_items import extract  # keyword question spotting, shared with the fallback agent

TOOL = Path(__file__).resolve().parent
# install.ps1 writes notes_dir.txt when you choose a notes folder; otherwise notes/ next to this file.
_CFG = TOOL / "notes_dir.txt"
NOTES = Path(_CFG.read_text(encoding="utf-8").strip()) if _CFG.exists() else TOOL / "notes"
REC, STOP = NOTES / ".recording", NOTES / ".stop"
AGENTS = Path.home() / ".kiro" / "agents"
QA_AGENT, MINUTES_AGENT = AGENTS / "meeting-qa-cn.md", AGENTS / "meeting-minutes-cn.md"
ANSWER_AGENT = AGENTS / "meeting-answer-cn.md"  # researches questions the user pastes into the Live Answers window
# Live passes run back to back: the next starts as soon as one finishes and the transcript has new
# lines. A pass takes about 30 to 60 s with the lean runner below.
# ponytail: one agent runs at a time, so a final pass can wait for a live pass to end.
QA_EVERY = 0  # minimum seconds between the starts of live Q&A passes
QA_FIRST = 20  # first live pass this long after recording starts
# A kiro-cli run that has not exited by then is killed, so one hung run cannot block the team.
JOB_TIMEOUT = {"update": 150, "final": 300, "minutes": 300, "research": 480}
# Lean runner: an agent with no MCP servers and file tools only, so kiro-cli skips loading the
# user's MCP servers. (kiro-cli 3.0 removed the faster v1 engine.) If a run on it fails, the
# watcher falls back to the default kiro-cli setup and logs it.
RUNNER = ["--agent", "meeting-team-runner"]
# RESEARCH (knowledge base, then internal search) needs MCP tools, so it has its own runner.
# No fallback: if it fails, no answer is written and .research.log.txt says why.
SEARCH_RUNNER = ["--agent", "meeting-search-runner"]
SEARCH_TRUST = "fs_read,fs_write,read,write,grep,glob,@builder-mcp/InternalSearch,@builder-mcp/ReadInternalWebsites"
APPS = {"teams": "Teams", "zoom": "Zoom", "slack": "Slack"}
POLL_MS = 3000
END_GRACE = 15  # seconds the mic must stay free before the call counts as ended (used before recording starts)
REC_GRACE = 900  # while recording, only a call gone this long stops it on its own; the Stop button is the normal way
RETRY_WAIT = 30  # seconds between recorder restarts once it has stopped more than 3 times in 2 minutes
ASK_TIMEOUT = 120  # an unanswered prompt means "do not record"
NO_WINDOW = subprocess.CREATE_NO_WINDOW
PYTHON = Path(sys.executable).with_name("python.exe")  # console python for the recorder (logs to files)
MIC = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
NOTES.mkdir(parents=True, exist_ok=True)
LOG = NOTES / ".watcher.log.txt"


def log(msg):
    with LOG.open("a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")


def call_app():
    """Name of a call app in a call right now, else None.
    Windows keeps LastUsedTimeStop = 0 while an app is using the microphone."""
    for sub in (MIC, MIC + r"\NonPackaged"):
        try:
            root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub)
        except OSError:
            continue
        with root:
            i = 0
            while True:
                try:
                    name = winreg.EnumKey(root, i)
                except OSError:
                    break
                i += 1
                app = next((v for k, v in APPS.items() if k in name.lower()), None)
                if not app:
                    continue
                try:
                    with winreg.OpenKey(root, name) as k:
                        start = winreg.QueryValueEx(k, "LastUsedTimeStart")[0]
                        stop = winreg.QueryValueEx(k, "LastUsedTimeStop")[0]
                except OSError:
                    continue
                if start and not stop:
                    return app
    # This Windows build (26200) stopped updating the registry flag above in Nov 2026, so also ask
    # the audio engine which apps are recording right now. Slack huddles are found only this way.
    app = mic_session_app()
    if app:
        return app
    # Zoom Workplace often does not report its microphone use to Windows, so also look for its
    # meeting window (window class seen on Zoom Workplace, Nov 2026). Zoom keeps a hidden copy of
    # that window after the meeting ends, so only a visible one counts (minimized still counts).
    if zoom_meeting_visible():
        return "Zoom"
    return None


def mic_session_app():
    """Call app with an active microphone (capture) audio session on any input device, else None."""
    try:
        import comtypes
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import IAudioSessionControl2, IAudioSessionManager2, IMMDeviceEnumerator
        from pycaw.constants import CLSID_MMDeviceEnumerator
        comtypes.CoInitialize()
        en = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, CLSCTX_ALL)
        devs = en.EnumAudioEndpoints(1, 1)  # eCapture, DEVICE_STATE_ACTIVE
        for d in range(devs.GetCount()):
            # QueryInterface, not ctypes.cast: a cast skips COM reference counting, and the freed object
            # crashed the watcher (0xC0000005 in _ctypes.pyd) every few hours (22-24 Dec 2026).
            mgr = devs.Item(d).Activate(IAudioSessionManager2._iid_, CLSCTX_ALL, None)
            sessions = mgr.QueryInterface(IAudioSessionManager2).GetSessionEnumerator()
            for i in range(sessions.GetCount()):
                s = sessions.GetSession(i).QueryInterface(IAudioSessionControl2)
                if s.GetState() == 1 and s.GetProcessId():  # AudioSessionStateActive
                    name = exe_name(s.GetProcessId())
                    app = next((v for k, v in APPS.items() if k in name), None)
                    if app:
                        return app
    except Exception as e:  # never let an audio API hiccup stop the watcher
        log(f"mic session check failed: {e!r}")
    return None


def exe_name(pid):
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf, n = ctypes.create_unicode_buffer(520), ctypes.c_ulong(520)
        ok = k.QueryFullProcessImageNameW(ctypes.c_void_p(h), 0, buf, ctypes.byref(n))
        return buf.value.rsplit("\\", 1)[-1].lower() if ok else ""
    finally:
        k.CloseHandle(ctypes.c_void_p(h))


def zoom_meeting_visible():
    u = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(h, _):
        b = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(ctypes.c_void_p(h), b, 64)
        if b.value == "ConfMultiTabContentWndClass" and u.IsWindowVisible(ctypes.c_void_p(h)):
            found.append(h)
            return False
        return True

    u.EnumWindows(cb, None)
    return bool(found)


def pid_alive(pid):
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True, text=True,
                         creationflags=NO_WINDOW).stdout
    # Windows reuses PIDs, so a stale lock can point at another program; only a Python process counts.
    return f'"{pid}"' in out and out.lower().startswith('"python')


class CallVoices:
    """Voiceprints of the current call, in this process's memory only (never written to disk).
    The recorder prints each update as a VOICE line; a recorder started again in the same call gets
    them back on stdin, so Speaker A stays Speaker A. forget() runs when the call ends or Stop is pressed.
    Also keeps the recorder's STATUS (mute) and device lines for the recording window and the log."""
    SOURCES = ("Mic", "Speaker")

    def __init__(self):
        self.forget()

    def forget(self):
        # gen changes, so a recorder still flushing after Stop cannot add its voices back
        self.voices = {s: {} for s in self.SOURCES}
        self.next = {s: 0 for s in self.SOURCES}
        self.files, self.gen, self.status = [], getattr(self, "gen", 0) + 1, ""

    def seed(self):
        out = {}
        for src in self.SOURCES:
            used = [0]  # highest letter in this call's transcripts, in case voices were lost (watcher restart)
            pat = r"\[(?:Them: Speaker|Speaker) ([A-Z])\]" if src == "Speaker" else r"\[Mic ([A-Z])\]"
            for f in self.files:
                try:
                    used += [ord(c) - 64 for c in re.findall(pat, f.read_text(encoding="utf-8"))]
                except OSError:
                    pass
            out[src] = {"voices": dict(self.voices[src]), "next": max(self.next[src], *used)}
        return out

    def pump(self, pipe, gen):
        """Thread: keep VOICE lines in memory, copy every other line to .log.txt as before."""
        for raw in pipe:
            line = raw.decode("utf-8", errors="replace")
            i = line.find("VOICE [")
            if i >= 0:
                try:
                    if gen != self.gen:
                        raise ValueError("recording already forgotten")
                    src, label, vec, n = json.loads(line[i + 6:])
                    self.voices[src][label] = (vec, n)
                    self.next[src] = max(self.next[src], ord(label) - 64 if label.isalpha() else int(label))
                except (ValueError, TypeError, KeyError):
                    pass
                line = line[:i] + "\n" if i else ""
            if line.startswith("STATUS ") and gen == self.gen:
                self.status = line[7:].strip()
            elif line.startswith(("Mic: ", "Speaker capture: ", "Following speaker device: ", "Devices changed",
                                  "Device change not applied", "Device notices unavailable")):
                log("recorder " + line.strip())  # kept, so a missing side can be traced later
            if line.strip():
                try:
                    with (NOTES / ".log.txt").open("a", encoding="utf-8") as lo:
                        lo.write(line)
                except OSError:
                    pass


VOICES = CallVoices()


def start_recording(out=None):
    """Same launch as the agent's START command, plus voice labels carried across recorder restarts.
    out: an existing transcript to continue (after a crash), else a new one named by the time."""
    out = out or NOTES / f"{datetime.now():%Y-%m-%d_%H%M}.md"
    (NOTES / ".log.txt").write_text("", encoding="utf-8")
    with (NOTES / ".err.txt").open("w") as le:
        p = subprocess.Popen([str(PYTHON), "-u", str(TOOL / "mic_notes.py"), "--model", "base", "--out", str(out),
                              "--voices-stdin"], cwd=TOOL, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=le, creationflags=NO_WINDOW)
    try:
        p.stdin.write((json.dumps(VOICES.seed()) + "\n").encode("utf-8"))
        p.stdin.close()
    except OSError:
        pass
    if out not in VOICES.files:
        VOICES.files.append(out)
    threading.Thread(target=VOICES.pump, args=(p.stdout, VOICES.gen), daemon=True).start()
    REC.write_text(f"{out}\n{p.pid}", encoding="utf-8")
    # No captions.py window by default; Windows Live Captions is the user's own choice (not read by the recorder).
    log(f"recording -> {out} (pid {p.pid})")
    return out, p


def has_speech(t: Path):
    return t.exists() and "\n- **" in t.read_text(encoding="utf-8")


def run_agent(agent: Path, task: str, t: Path, runner=None, trust="fs_read,fs_write,read,write,grep,glob",
              log_file=".team.log.txt", extra=""):
    """Run one team agent headless. `kiro-cli --agent` cannot load these .md agents, so the
    prompt points it at the agent file instead. `runner` overrides the lean default (RESEARCH
    needs one that has InternalSearch); `extra` is appended to the prompt."""
    runner = RUNNER if runner is None else runner
    prompt = (f"You are the agent defined in {agent}. Read that file first and follow it exactly. "
              f"Do its {task} task for the transcript file {t}. "
              f"Nobody is watching this session: do not ask questions. {extra}").strip()
    # ponytail: trusts read/write only (no shell); file writes are not limited to the team's files.
    with (NOTES / log_file).open("a", encoding="utf-8") as f:
        f.write(f"\n=== {datetime.now():%Y-%m-%d %H:%M:%S} {agent.stem} {task} {t.name}\n")
        f.flush()
        p = subprocess.Popen(["kiro-cli", "chat", "--no-interactive", *runner,
                              f"--trust-tools={trust}", prompt],
                             cwd=NOTES, stdout=f, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
    log(f"{agent.stem} {task} -> {t.name} ({' '.join(runner) or 'default kiro-cli setup'})")
    return p, time.time()


def runner_failed():
    """A run on the lean runner failed: fall back to the default kiro-cli setup."""
    global RUNNER
    if RUNNER:
        RUNNER = []
        log(f"team: run failed, falling back to {' '.join(RUNNER) or 'default kiro-cli setup'}")
        return True
    return False


DARK, TEXT, MUTED = "#161D26", "#FFFFFF", "#C0C6CE"
COVERED = re.compile(r"Covers transcript up to (\d\d:\d\d:\d\d)")


def live_qa_text(transcript: str, qa: str) -> str:
    """Live Q&A window text: the agent's checked Q&A, then keyword-spotted questions from lines the
    agent has not read yet, so new questions show within seconds instead of after the next pass.
    ponytail: keyword heuristics from live_items.py, so some misses and some chatter; times are
    compared as HH:MM:SS, so a meeting that runs past midnight shows old lines as new."""
    covered = (COVERED.search(qa) or [None, "00:00:00"])[1]
    pending = [q for q in extract(transcript)[1] if q[:8] > covered]
    body = qa.replace("**", "") if qa else "Checked questions and answers appear here after the first pass, about a minute in.\n"
    if pending:
        body += "\n## Possible questions (spotted just now, not checked yet)\n" + "\n".join(f"? {q}" for q in pending) + "\n"
    return body


MAX_QUESTION = 1000  # characters kept from one pasted question


def clean_question(text: str) -> str:
    """A pasted question as one line: whitespace collapsed, length capped. '' if nothing is left."""
    return " ".join(text.split())[:MAX_QUESTION]


def answers_view(answers: str, status: str = "") -> str:
    """Live Answers window text: each researched question with its answer, markdown marks removed."""
    out = [status] if status else []
    for ln in answers.splitlines():
        if ln.startswith("# ") or not ln.strip():
            continue
        if ln.startswith("## "):
            out.append(f"\n== {ln[3:].strip()} ==")
        elif ln.startswith("### "):
            out.append("\nQ " + ln[4:].strip())
        else:
            out.append(ln)
    text = "\n".join(out).replace("**", "")
    text = re.sub(r"\[\[([^\]|]+)(?:\|[^\]]*)?\]\]", r"\1", text)  # Obsidian link -> its target
    return re.sub(r"\[([^\]]+)\]\(([^)]*)\)", r"\1 (\2)", text).strip() + "\n"  # keep the URL so it can be copied


def replace_text(box, body: str):
    """Replace a Text widget's content without yanking the reader. Follows the newest text while the
    view is at the bottom; otherwise keeps the same top line, so scrolling up to read stays put.
    Does nothing when the text is unchanged, so a selection survives. (Follow-scroll idea from
    VUILabsAI/Luna-Translator.)"""
    if box.get("1.0", "end-1c") == body:
        return
    at_bottom = box.yview()[1] >= 0.999
    top = box.index("@0,0")
    box.delete("1.0", "end")
    box.insert("1.0", body)
    if at_bottom:
        box.see("end")
    else:
        box.yview(top)


TRANSCRIPT = re.compile(r"^\d{4}-\d\d-\d\d_\d{4}\.md$")
RESUME_HOURS = 12  # on start, finish meetings this recent that a stopped watcher left without minutes


def unfinished(notes: Path, current, now: float):
    """Recent transcripts left without minutes (watcher restarted mid hand-off), oldest first, as
    (transcript, step): "minutes" when the Q&A final pass already ran, else "final".
    ponytail: decided from files only, so a failed minutes run is retried once per watcher start."""
    out = []
    for t in sorted(notes.glob("*.md")):
        if not TRANSCRIPT.match(t.name) or t == current or now - t.stat().st_mtime > RESUME_HOURS * 3600:
            continue
        m, qa = t.with_suffix(".minutes.md"), t.with_suffix(".qa.md")
        if (m.exists() and m.stat().st_mtime >= t.stat().st_mtime) or not has_speech(t):
            continue
        qa_final = qa.exists() and qa.stat().st_mtime >= t.stat().st_mtime and "Status: final" in qa.read_text(encoding="utf-8")
        out.append((t, "minutes" if qa_final else "final"))
    return out


class Research:
    """The Live Answers window: the user pastes a question, meeting-answer-cn researches it (knowledge
    base, then internal search) and the answer shows in the window. Runs only on the user's input,
    one question at a time, in its own slot so a long research never delays the Live Q&A."""

    def __init__(self, root):
        self.root = root
        self.queue = []  # (meeting, question) waiting
        self.job = self.job_q = self.job_t = None
        self.job_started = 0.0
        self.t = None  # meeting the window belongs to (current recording, else the last one)
        self.dismissed = None  # meeting whose window the user closed
        self.win = self.box = self.entry = None
        self.state = None

    def ask(self, text: str):
        q = clean_question(text)
        if q and self.t:
            self.queue.append((self.t, q))
            log(f"research: question queued for {self.t.name} ({len(q)} chars)")
        self.render(force=True)

    def step(self, live):
        if live and live != self.t:  # a new recording: the window opens for it
            self.t, self.dismissed = live, None
        now = time.time()
        if self.job and self.job.poll() is None and now - self.job_started > JOB_TIMEOUT["research"]:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.job.pid)], capture_output=True, creationflags=NO_WINDOW)
            self.job.wait()
            log(f"research: timed out after {JOB_TIMEOUT['research']} s, killed")
        if self.job and self.job.poll() is not None:
            log(f"research for {self.job_t.name} finished (code {self.job.returncode})")
            self.job = self.job_q = None
        if self.job is None and self.queue and ANSWER_AGENT.exists():
            self.job_t, self.job_q = self.queue.pop(0)
            self.job, self.job_started = run_agent(
                ANSWER_AGENT, "RESEARCH", self.job_t, SEARCH_RUNNER, SEARCH_TRUST, log_file=".research.log.txt",
                extra=f"The user's question (their own words, between the markers): <<<{self.job_q}>>>")
        if self.t and self.t != self.dismissed and ANSWER_AGENT.exists() and (live or self.win):
            self.open()
            self.render()

    def status(self) -> str:
        parts = []
        if self.job_q:
            mins = int(time.time() - self.job_started) // 60
            parts.append(f"Researching ({mins} min): {self.job_q[:120]}")
        if self.queue:
            parts.append(f"{len(self.queue)} more question(s) waiting")
        return ("\n".join(parts) + "\n") if parts else ""

    def open(self):
        if self.win:
            return
        w = self.win = tk.Toplevel(self.root, bg=DARK)
        w.title("Live Answers")
        w.attributes("-topmost", True)
        w.attributes("-alpha", 0.95)
        w.geometry(f"480x520+{max(0, w.winfo_screenwidth() - 980)}+230")  # left of the Live Q&A window
        tk.Label(w, text="Paste a question, then press Enter (Shift+Enter for a new line).", fg=MUTED, bg=DARK,
                 font=("Segoe UI", 9)).pack(side="bottom", anchor="w", padx=12, pady=(0, 8))
        row = tk.Frame(w, bg=DARK)
        row.pack(side="bottom", fill="x", padx=10, pady=(4, 2))
        self.entry = tk.Text(row, height=3, wrap="word", font=("Segoe UI", 11), relief="flat", padx=6, pady=4)
        self.entry.pack(side="left", fill="x", expand=True)
        tk.Button(row, text="Ask", width=8, command=self.submit).pack(side="left", padx=(6, 0))
        self.entry.bind("<Return>", lambda e: (self.submit(), "break")[1])
        self.box = tk.Text(w, fg=TEXT, bg=DARK, font=("Segoe UI", 11), wrap="word", relief="flat", padx=12, pady=10)
        self.box.pack(fill="both", expand=True)
        w.protocol("WM_DELETE_WINDOW", lambda: (setattr(self, "dismissed", self.t), self.close()))
        self.state = None
        self.entry.focus_set()

    def submit(self):
        self.ask(self.entry.get("1.0", "end"))
        self.entry.delete("1.0", "end")

    def render(self, force=False):
        if not self.win:
            return
        ans = self.t.with_suffix(".answers.md")
        status = self.status()
        state = (self.t, ans.stat().st_mtime if ans.exists() else None, status)
        if state == self.state and not force:
            return
        self.state = state
        body = ans.read_text(encoding="utf-8") if ans.exists() else ""
        text = answers_view(body, status)
        replace_text(self.box, text if body.strip() or status else
                     "Paste a question below. It is researched in your knowledge base and internal sources, "
                     "and the answer shows here, newest first. A research takes about 2 to 5 minutes.\n")

    def close(self):
        if self.win:
            self.win.destroy()
        self.win = self.box = self.entry = None

    def reopen(self):
        """The recording window's Ask button: bring the window back after it was closed."""
        self.dismissed = None
        if self.t:
            self.open()
            self.render(force=True)


class Team:
    """Hands each recording from the recorder to the Q&A tracker, then to the minutes writer.
    Runs one agent at a time. Driven by the watcher's poll loop."""

    def __init__(self, root):
        self.root = root
        self.live = None  # transcript being recorded
        self.no_live = False
        self.done = []  # stopped recordings waiting for Q&A final + minutes
        self.job = self.job_kind = self.job_t = None
        self.job_started = 0.0
        self.last_qa = 0.0
        self.qa_size = -1
        self.win = self.box = None
        self.win_t, self.win_mtime = None, None
        self.qa_dismissed = None  # meeting whose Live Q&A window the user closed
        self.research = Research(root)  # Live Answers: researches only what the user pastes in
        # A watcher restart loses the hand-off queue, so pick up recent meetings left without minutes.
        try:
            current = Path(REC.read_text(encoding="utf-8").splitlines()[0])
        except (OSError, IndexError):
            current = None
        self.minutes_due = []
        for t, step in unfinished(NOTES, current, time.time()):
            (self.minutes_due if step == "minutes" else self.done).append(t)
            log(f"team: resuming {t.name} at its {step} step (left unfinished before this watcher started)")

    def step(self):
        now = time.time()
        try:
            lines = REC.read_text(encoding="utf-8").splitlines()
            rec, no_live = Path(lines[0]), "no-live" in lines[2:]
            if "fallback" in lines[2:]:  # meeting-notes-takers-cn does its own notes
                rec = None
        except (OSError, IndexError):
            rec, no_live = None, False
        if rec and rec != self.live:
            if self.live:
                self.done.append(self.live)
            self.live, self.no_live = rec, no_live
            self.last_qa, self.qa_size = now - QA_EVERY + QA_FIRST, -1
            log(f"team: recording {rec.name}")
        elif not rec and self.live:
            self.done.append(self.live)
            log(f"team: {self.live.name} stopped, finishing")
            self.live = None

        timed_out = False
        if self.job and self.job.poll() is None and now - self.job_started > JOB_TIMEOUT[self.job_kind]:
            # kiro-cli sometimes finishes its work but never exits (seen 2026-11-19: hung 4 h and
            # blocked every later pass). Kill it and carry on; the next step checks the files.
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.job.pid)], capture_output=True,
                           creationflags=NO_WINDOW)
            self.job.wait()
            timed_out = True
            log(f"team: {self.job_kind} for {self.job_t.name} timed out after {JOB_TIMEOUT[self.job_kind]} s, killed")
        if self.job and self.job.poll() is not None:
            kind, t, code = self.job_kind, self.job_t, self.job.returncode
            self.job = self.job_kind = None
            if not timed_out:
                log(f"team: {kind} for {t.name} finished (code {code})")
            if code != 0 and not timed_out and runner_failed():  # retry the same task on the fallback setup
                agent, task = {"update": (QA_AGENT, "UPDATE"), "final": (QA_AGENT, "FINAL"),
                               "minutes": (MINUTES_AGENT, "MINUTES")}[kind]
                self.job_kind, self.job_t = kind, t
                self.job, self.job_started = run_agent(agent, task, t)
            elif kind == "final":
                self.job_kind, self.job_t = "minutes", t
                self.job, self.job_started = run_agent(MINUTES_AGENT, "MINUTES", t)
            elif kind == "minutes":
                self.notify(t)
        if self.job is None:
            if self.minutes_due:  # resumed after a restart: the Q&A final pass already ran
                t = self.minutes_due.pop(0)
                self.job_kind, self.job_t = "minutes", t
                self.job, self.job_started = run_agent(MINUTES_AGENT, "MINUTES", t)
            elif self.done:
                t = self.done.pop(0)
                if has_speech(t):
                    self.job_kind, self.job_t = "final", t
                    self.job, self.job_started = run_agent(QA_AGENT, "FINAL", t)
                else:
                    log(f"team: no speech in {t.name}, no Q&A or minutes")
                    self.close_window()
            elif self.live and not self.no_live and now - self.last_qa >= QA_EVERY:
                size = self.live.stat().st_size if self.live.exists() else 0
                self.last_qa = now
                if size != self.qa_size and has_speech(self.live):
                    self.qa_size = size
                    self.job_kind, self.job_t = "update", self.live
                    self.job, self.job_started = run_agent(QA_AGENT, "UPDATE", self.live)
        self.show_qa()
        self.research.step(self.live)

    # --- Live Q&A window -------------------------------------------------------------------
    def show_qa(self):
        """Show <t>.qa.md for the meeting being recorded or being finished."""
        t = self.live if (self.live and not self.no_live) else (self.job_t if self.job_kind in ("final", "minutes") else None)
        if t is None or t == self.qa_dismissed:  # closed by the user: stay closed for this meeting
            return
        if self.win is None:
            w = self.win = tk.Toplevel(self.root, bg=DARK)
            w.title("Live Q&A")
            w.attributes("-topmost", True)
            w.attributes("-alpha", 0.92)
            w.geometry(f"460x420+{w.winfo_screenwidth() - 480}+230")
            self.box = tk.Text(w, fg=TEXT, bg=DARK, font=("Segoe UI", 11), wrap="word", relief="flat", padx=12, pady=10)
            self.box.pack(fill="both", expand=True)
            w.protocol("WM_DELETE_WINDOW", lambda t=t: (setattr(self, "qa_dismissed", t), self.close_window()))
            self.win_t = self.win_mtime = self.win_size = None
        qa = t.with_suffix(".qa.md")
        mtime = qa.stat().st_mtime if qa.exists() else None
        size = t.stat().st_size if t.exists() else 0
        if (t, mtime, size) == (self.win_t, self.win_mtime, self.win_size):
            return
        self.win_t, self.win_mtime, self.win_size = t, mtime, size
        qa_text = qa.read_text(encoding="utf-8") if qa.exists() else ""
        body = live_qa_text(t.read_text(encoding="utf-8") if t.exists() else "", qa_text)
        replace_text(self.box, body)

    def close_window(self):
        if self.win:
            self.win.destroy()
        self.win = self.box = None

    def notify(self, t: Path):
        self.close_window()
        minutes = t.with_suffix(".minutes.md")
        ok = minutes.exists() and minutes.stat().st_mtime >= t.stat().st_mtime
        log(f"team: minutes for {t.name} {'ready' if ok else 'MISSING, see .team.log.txt'}")
        w = tk.Toplevel(self.root, bg=DARK)
        w.title("Meeting minutes")
        w.attributes("-topmost", True)
        w.geometry(f"420x150+{w.winfo_screenwidth() - 440}+40")
        msg = (f"Meeting minutes ready:\n{minutes.name}" if ok else
               f"Minutes could not be written for {t.name}.\nAsk meeting-minutes-cn to \"summarize my notes\".")
        tk.Label(w, text=msg, fg=TEXT, bg=DARK, font=("Segoe UI", 12), justify="left").pack(padx=16, pady=(14, 4), anchor="w")
        row = tk.Frame(w, bg=DARK)
        row.pack(pady=12)
        if ok:
            tk.Button(row, text="Open", width=12, command=lambda: (os.startfile(minutes), w.destroy())).pack(side="left", padx=6)
        tk.Button(row, text="Close", width=12, command=w.destroy).pack(side="left", padx=6)
        w.after(10 * 60 * 1000, lambda: w.winfo_exists() and w.destroy())


class Watcher:
    def __init__(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.state = "idle"  # idle | asking | recording | declined | stopping
        self.app = self.out = self.proc = self.prompt = None
        self.free_since = None
        self.asked_at = self.stop_at = 0.0
        self.team = Team(self.root)
        log("watcher started")
        self.adopt()
        self.tick()

    def adopt(self):
        """After a watcher restart, keep managing a recording the previous watcher started."""
        try:
            out, pid = REC.read_text(encoding="utf-8").splitlines()[:2]
            pid = int(pid)
        except (OSError, ValueError):
            return
        if not pid_alive(pid):
            if call_app():  # still in the call: continue that transcript
                self.out, self.state, self.app = Path(out), "recording", "The"
                self.show_rec()
                self.respawn()
            else:  # the call is over: hand the transcript to the Q&A and minutes
                REC.unlink(missing_ok=True)
                log(f"recording {Path(out).name} had ended while the watcher was down")
            return

        class Proc:  # the poll()/kill() subset of Popen the state machine uses
            returncode = 0
            def poll(self):
                return None if pid_alive(pid) else 0
            def kill(self):
                subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, creationflags=NO_WINDOW)

        self.out, self.proc, self.state, self.app = Path(out), Proc(), "recording", "The"
        VOICES.files.append(Path(out))
        self.show_rec()
        log(f"took over running recording {Path(out).name} (pid {pid})")

    def ask(self, app):
        w = self.prompt = tk.Toplevel(self.root, bg="#161D26")
        w.title("Meeting notes")
        w.attributes("-topmost", True)
        w.geometry(f"420x170+{w.winfo_screenwidth() - 440}+40")
        tk.Label(w, text=f"{app} is using your microphone.\nRecord this call and take notes?",
                 fg="#FFFFFF", bg="#161D26", font=("Segoe UI", 12), justify="left").pack(padx=16, pady=(14, 4), anchor="w")
        tk.Label(w, text="Tell everyone on the call before you record.", fg="#C0C6CE", bg="#161D26",
                 font=("Segoe UI", 10)).pack(padx=16, anchor="w")
        row = tk.Frame(w, bg="#161D26")
        row.pack(pady=14)
        tk.Button(row, text="Record", width=12, command=lambda: self.answer(True)).pack(side="left", padx=6)
        tk.Button(row, text="Not now", width=12, command=lambda: self.answer(False)).pack(side="left", padx=6)
        w.protocol("WM_DELETE_WINDOW", lambda: self.answer(False))
        self.state, self.asked_at = "asking", time.time()
        log(f"{app} call detected, asking")

    def close_prompt(self):
        if self.prompt:
            self.prompt.destroy()
            self.prompt = None

    def answer(self, record):
        self.close_prompt()
        if record and not REC.exists():
            self.out, self.proc = start_recording()
            self.state = "recording"
            self.show_rec()
        else:
            self.state = "declined"
            log("not recording this call")

    def show_rec(self):
        """Small always-on-top window while recording; its Stop button is the normal way to end a recording."""
        w = self.recwin = tk.Toplevel(self.root, bg="#161D26")
        w.title("Meeting notes")
        w.attributes("-topmost", True)
        w.geometry(f"300x130+{w.winfo_screenwidth() - 320}+40")
        tk.Label(w, text="Recording this call", fg="#FFFFFF", bg="#161D26", font=("Segoe UI", 12)).pack(padx=16, pady=(14, 0), anchor="w")
        self.rec_status = tk.Label(w, text="", fg="#C0C6CE", bg="#161D26", font=("Segoe UI", 9))
        self.rec_status.pack(padx=16, anchor="w")
        row = tk.Frame(w, bg="#161D26")
        row.pack(pady=8)
        tk.Button(row, text="Stop", width=10, command=self.stop_now).pack(side="left", padx=4)
        if ANSWER_AGENT.exists():  # brings back the Live Answers window after it was closed
            tk.Button(row, text="Ask", width=10, command=self.team.research.reopen).pack(side="left", padx=4)
        w.protocol("WM_DELETE_WINDOW", lambda: None)  # only Stop ends it, so a stray close does not hide the button

    def show_status(self):
        """'Mic paused (muted in Zoom)' or 'Mute not detected' under the title of the recording window."""
        if not getattr(self, "recwin", None):
            return
        st = dict(kv.split("=", 1) for kv in VOICES.status.split() if "=" in kv)
        app = st.get("app") if st.get("app") not in (None, "None") else "the call app"
        text = {"on": f"Mic paused (muted in {app})", "unknown": "Mute not detected"}.get(st.get("mute"), "")
        if self.state == "restarting":
            text = "Recorder restarting"
        if self.rec_status.cget("text") != text:
            self.rec_status.config(text=text)

    def restart(self, now):
        """The recorder stopped on its own during the call: continue the same transcript, so one meeting
        stays one file with one set of minutes. Crashing again and again (for example out of memory at
        startup) waits RETRY_WAIT s between tries."""
        self.restarts = [t for t in getattr(self, "restarts", []) if now - t < 120] + [now]
        if len(self.restarts) > 3:
            self.state, self.retry_at = "restarting", now + RETRY_WAIT
            log(f"recorder keeps stopping, next try in {RETRY_WAIT} s")
        else:
            self.respawn()

    def respawn(self):
        with self.out.open("a", encoding="utf-8") as f:
            f.write(f"> Recorder restarted at {datetime.now():%H:%M:%S}\n")
        self.out, self.proc = start_recording(self.out)
        self.state = "recording"
        log(f"recorder restarted into {self.out.name}")

    def stop_now(self):
        if self.state == "restarting":  # no recorder running: just end the recording
            log("Stop pressed while the recorder was restarting")
            VOICES.forget()
            self.finish()
            return
        if self.state == "recording":
            log("Stop pressed, stopping")
            STOP.touch()
            VOICES.forget()
            self.state, self.stop_at = "stopping", time.time()

    def close_rec(self):
        if getattr(self, "recwin", None):
            self.recwin.destroy()
            self.recwin = None

    def finish(self):
        """Recorder has exited: clean the state files (as the recorder agent's STOP does).
        Deleting .recording hands the meeting to the Q&A tracker and minutes writer."""
        for f in (REC, STOP, NOTES / ".log.txt", NOTES / ".err.txt"):
            f.unlink(missing_ok=True)
        self.close_rec()
        self.state, self.out, self.proc = "idle", None, None

    def tick(self):
        for part in (self.step, self.team.step, self.show_status):
            try:
                part()
            except Exception as e:  # never let one bad poll kill the watcher
                log(f"error in {part.__qualname__}: {e!r}")
        self.root.after(POLL_MS, self.tick)

    def step(self):
        app, now = call_app(), time.time()
        if app:
            self.app, self.free_since = app, None
        elif self.free_since is None:
            self.free_since = now
        call_over = not app and now - self.free_since >= END_GRACE
        if call_over and self.state in ("idle", "declined", "asking") and (any(VOICES.voices.values()) or VOICES.files):
            VOICES.forget()  # the call ended: drop its voiceprints
            log("call ended, voice labels forgotten")

        if self.state == "idle":
            if app and not REC.exists():  # a recording started by hand is left alone
                self.ask(app)
        elif self.state == "asking":
            if call_over or now - self.asked_at > ASK_TIMEOUT:
                self.close_prompt()
                self.state = "declined" if not call_over else "idle"
                log("prompt closed without an answer, not recording")
        elif self.state == "declined":
            if call_over:
                self.state = "idle"
        elif self.state == "recording":
            if self.proc.poll() is not None:  # stopped by the agent ("stop") or crashed
                log(f"recorder exited on its own (code {self.proc.returncode})")
                for n in (".err.txt", ".log.txt"):  # finish() deletes these, so keep the crash reason in the log
                    try:
                        tail = (NOTES / n).read_text(encoding="utf-8", errors="replace").strip()[-600:]
                    except OSError:
                        tail = ""
                    if tail and n == ".err.txt":
                        log(f"recorder stderr: {tail!r}")
                if not REC.exists():  # the recorder agent's STOP already cleaned up
                    self.close_rec()
                    self.state, self.out, self.proc = "declined" if app else "idle", None, None
                elif app or (self.free_since and now - self.free_since < REC_GRACE):  # still in the call
                    self.restart(now)
                else:
                    self.finish()
            elif not app and now - self.free_since >= REC_GRACE:
                log(f"{self.app} call gone for {REC_GRACE} s, stopping")
                STOP.touch()
                VOICES.forget()
                self.state, self.stop_at = "stopping", now
        elif self.state == "restarting":
            if not app and now - self.free_since >= REC_GRACE:
                log(f"{self.app} call gone for {REC_GRACE} s, ending the recording")
                VOICES.forget()
                self.finish()
            elif now >= self.retry_at:
                self.respawn()
        elif self.state == "stopping":
            if self.proc.poll() is not None:
                self.finish()
            elif now - self.stop_at > 90:
                self.proc.kill()
                log("recorder did not stop in 90 s, killed; the last seconds may be missing")
                self.finish()


if __name__ == "__main__":
    lock = NOTES / ".watcher"
    if lock.exists():
        try:
            if pid_alive(int(lock.read_text().strip())):
                sys.exit(0)  # already running
        except ValueError:
            pass
    lock.write_text(str(os.getpid()))
    try:
        Watcher().root.mainloop()
    finally:
        lock.unlink(missing_ok=True)
