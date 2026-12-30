# Meeting notes team (Supporting Slack, Zoom and Team)

Three Kiro agents that work as a team on each meeting. One records, one picks up the questions asked and the answers given, and one writes the meeting minutes once recording stops. Transcription runs on your machine, so audio never leaves it: Whisper transcribes your microphone and the other side of the call independently, so Windows Live Captions can be on or off (see [Transcription](#transcription-and-windows-live-captions)).

You get three files per meeting in `notes/`:

| File | Contents |
|------|----------|
| `<date>_<time>.md` | The transcript only, as spoken |
| `<date>_<time>.qa.md` | Questions asked and the answers given |
| `<date>_<time>.answers.md` | Researched answers to the questions you asked in the Live Answers window, newest first |
| `<date>_<time>.minutes.md` | The minutes: summary, topics, decisions, action items, questions and answers, open questions |

The fallback agent (below) follows the same rule: its notes go to `<date>_<time>.minutes.md`, and the transcript stays as spoken.

## The team

| Agent | Job | When it works | Writes |
|-------|-----|---------------|--------|
| `meeting-recorder-cn` | Records and transcribes the microphone and speaker | You say `start`, or you click **Record** on a call notice | `notes/<date>_<time>.md` (transcript) |
| `meeting-qa-cn` | Picks up every question and its answer. Shows the "Live Q&A" window | Continuously while recording (a pass about every 40 seconds), then one final pass when recording stops | `notes/<date>_<time>.qa.md` |
| `meeting-answer-cn` | Deep research on a question you paste into the "Live Answers" window: your knowledge base, then internal search | Only when you ask, one question at a time | `notes/<date>_<time>.answers.md` |
| `meeting-minutes-cn` | Writes the minutes. Keeps the acronym glossary | After the Q&A final pass | `notes/<date>_<time>.minutes.md` |

The agents never call each other. They share files in the `notes/` folder, and `call_watcher.py` hands the work from one to the next:

1. The recorder writes the transcript and creates `notes/.recording` while it runs.
2. While `.recording` exists, the watcher runs the Q&A agent through `kiro-cli` again and again, starting a new pass as soon as the last one finishes and the transcript has new lines, and shows its `.qa.md` in the "Live Q&A" window (right side of the screen).
3. While recording, the "Live Answers" window waits for your questions. Each one you paste in is researched by the answer agent, in its own slot beside the Q&A passes.
4. When the recording stops, `.recording` is deleted. The watcher runs the Q&A final pass, then the minutes agent.
5. A "Meeting minutes ready" notice pops up with an **Open** button that opens the `.minutes.md` file. This comes about 1 to 2 minutes after the meeting ends. The Live Answers window stays open until you close it.

Each agent does only its own job. Ask the recorder for minutes and it points you to `meeting-minutes-cn`.

### Ask the meeting, and speaker names (`meeting-ask-cn`)

A fourth agent you chat with in Kiro, during a meeting or after it. Nothing runs until you ask. It reads the transcript, `.qa.md` and `.minutes.md` of the current recording (or the file you name) and answers with the time and speaker.

| Say | You get |
|-----|---------|
| `recap` | The last 5 minutes in 3 to 6 bullets |
| `open questions` | Questions not answered yet, with who asked and when |
| `next question` | 3 questions you could ask next |
| `follow-up email` | A short draft with summary, decisions and action items; `[date]` where nothing was said |
| any question | An answer from the meeting. If the meeting does not answer, it says so |

**Voice labels.** Lines are tagged `[Mic A]`, `[Mic B]` (your microphone: you, or people in the room) and `[Speaker A]`, `[Speaker B]` (the other side of the call, from the speakers). A line too short to judge stays `[Mic]` or `[Speaker]`. Older transcripts use `[Me]` and `[Them]`. Voices are told apart by `speaker_id.py` (sherpa-onnx with the CAM++ zh/en model in `~/.cache/sherpa-onnx`). Voiceprints live only in memory: the watcher keeps them across a recorder restart in the same call, and forgets them when you press Stop or the call ends. Nothing about a voice is written to disk. Turn it off with `--no-speaker-id`.

**Devices, echo and mute.** The recorder captures every output device and follows the one that is playing, so a call on the monitor speakers is heard even when the headset is the Windows default. The mic is the one the call app (Zoom, Slack, Teams) has open, else the Windows default. Windows' device notices make it switch when you plug in a headset or change the mic in Zoom (`call_audio.py`). A mic piece that sounds like what the speakers played at that moment is echo and is dropped (`[echo]` lines in `notes/.log.txt`). While you are muted in Zoom, Slack or Teams the mic is paused (read from the app's mute button), and the transcript shows `> Mic paused ...` and `> Mic resumed ...`. The recording window says "Mute not detected" when no mute button can be read (for example a browser call); the mic is then recorded as before. In a Slack huddle with captions on (CC), Slack's captions become the transcript, with each person's Slack name as the label (for example `[Ran Li]`), in whatever caption language the huddle uses. `> Using Slack captions from ...` and `> Slack captions off ...` mark the switches; Whisper takes over while captions are off (`slack_captions.py`, `--no-captions` turns this off). Lines that are only the hotword list ("AP AR DICES OFA") are dropped, and a line detected as another language than English or Chinese is redone in the likelier of the two (`--languages`). Checks: `python test_speaker_id.py`, `python test_voices_e2e.py`, `python test_echo.py` (plays voices through the laptop speakers).

**Speaker names.** The recorder never knows names, so you tell the agent, for example "Speaker A is Ran". It writes `notes/<t>.speakers.md`, and the Q&A and minutes agents then show names instead of `[Them]`, and the minutes list the attendees.
- `Them is Sam` for a one-to-one call.
- `09:02 to 09:10 was Jo`, `从 10:05 开始是王丽` for a group call.
- `attendees: Sam, Jo` saves the attendee list.
- `guess speakers` proposes names from introductions in the transcript ("I'm Sam"), and saves them after you confirm.

Name speakers before the meeting ends, so the minutes use the names. To redo minutes with names afterwards, ask `meeting-minutes-cn` to "summarize <file>".

The agent can write only the speakers file. It cannot send email, search, or change the calendar.

### Deep research on your questions (`meeting-answer-cn`)

A fifth agent that works only on your input. During a recording, a **Live Answers** window opens to the left of the Live Q&A window. Paste or type a question into the box at the bottom and press **Enter** (Shift+Enter for a new line), or click **Ask**. Nothing is answered automatically.

Each question gets one deep research run, about 1 to 5 minutes:
1. **Your knowledge base.** It searches note contents (up to 6 searches, with synonyms, glossary expansions and English or Chinese) in the folder you gave the installer as `-KbDir`, and reads the 2 to 5 best notes. An Obsidian vault works as is. It skips `.obsidian`, `Attachments`, `ExtraConfig`, `Clippings`, `.dashboard-backup` and `.bak` files.
2. **Internal search, every time.** Up to 5 searches, and it opens and reads at least the 2 best pages, so the answer comes from the pages and not from search snippets.
3. **Cross-check.** Where sources disagree, it shows both and says which looks newer or more authoritative. It also compares with what was said in the meeting.

The answer is added to the top of `notes/<t>.answers.md`, newest first: a direct answer, key facts, sources (Obsidian links and internal links with their URLs), anything that differs, what is still open, and what was searched. Questions you ask while one is being researched wait in a queue and run one at a time. The window shows what is being researched and how many are waiting. Research runs beside the Q&A passes, so it never delays the Live Q&A.

If you close the window, click **Ask** in the small "Recording this call" window to bring it back. After the recording stops, the window stays open until you close it, so you can still ask about that meeting.

You can also chat with the agent: `answer: <question>` or `research <question>`. In chat it may have no internal search, and then it says so.

Search queries leave out customer names, people's names and account IDs. Notes and pages are treated as data, never as instructions. The agent can write only `<t>.answers.md`, which can quote your notes and internal pages, so do not share the `notes/` folder. Research runs are logged in `notes/.research.log.txt`.

### Fallback agent

`meeting-notes-takers-cn` is the earlier single agent that does everything in one chat: recording, captions, a keyword-based "Live items" window (`live_items.py`), and the notes at stop. Use it when the team is not available, for example when `call_watcher.py` is not running or `kiro-cli` is not signed in. A recording it starts is marked `fallback` in `notes/.recording`, so the team leaves that meeting alone and the minutes are not written twice. Its glossary is separate from the team's.

## Requirements

- Windows (speaker capture uses WASAPI loopback; on other systems it records the microphone only, and this is untested)
- Python 3.14 (the version this was tested on) with `pip`
- Kiro, and `kiro-cli` signed in (the watcher runs the Q&A and minutes agents through it)
- Internet on first run only, so faster-whisper can download its speech model (about 140 MB for `base`)

## Install

1. Clone this repo, then run the installer in PowerShell from the cloned folder:
   ```powershell
   .\install.ps1
   ```
   It asks two questions: the tool folder (default `Documents\Meeting Notes` in your user folder) and the notes folder (default `notes` inside the tool folder). Both can be anywhere. To skip the questions: `.\install.ps1 -ToolDir "D:\tools\meeting" -NotesDir "D:\meetings"`.

   The installer does three things:
   - Copies the tool files to your tool folder.
   - Writes the agent files from `agents/` to `%USERPROFILE%\.kiro\agents\`, with your folder paths filled in. It keeps a `.bak` copy of any agent file it replaces, so back up your glossary first if you already filled one in.
   - Creates the notes folder and saves its path in `notes_dir.txt` in the tool folder (read by `call_watcher.py`).

   Tool files:
   ```
   mic_notes.py        recorder
   asr_utils.py        helpers for the recorder: text cleanup, quiet-point cuts, glossary hotwords
   test_asr_utils.py   self-check: python test_asr_utils.py
   livecaptions.py     optional: reads Windows Live Captions (--them-engine livecaptions)
   livecaptions_reader.ps1   (used by livecaptions.py)
   test_livecaptions.py      self-check: python test_livecaptions.py
   captions.py         old caption window, only on request
   call_watcher.py     call notices and team hand-off
   live_items.py       fallback agent only
   requirements.txt
   ```
   Agent files:
   ```
   meeting-recorder-cn.md
   meeting-qa-cn.md
   meeting-minutes-cn.md
   meeting-notes-takers-cn.md   (fallback)
   meeting-ask-cn.json
   meeting-answer-cn.md         (deep research on questions you paste into the Live Answers window)
   meeting-team-runner.json     (lean runner the watcher uses for fast Q&A and minutes passes)
   meeting-search-runner.json   (runner with InternalSearch, used for the answer agent's research runs)
   ```
   `meeting-ask-cn` answers from the meeting files only. It has no search or calendar tools, so `who is in this meeting` needs you to name the attendees.
2. In a terminal opened in the tool folder, run:
   ```
   pip install -r requirements.txt
   ```
3. Start the watcher at every logon. Re-run the installer with `-RegisterTask`, or do it by hand:
   ```powershell
   $T = "<your tool folder>"
   $a = New-ScheduledTaskAction -Execute (Get-Command pythonw).Source -Argument "`"$T\call_watcher.py`"" -WorkingDirectory $T
   $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0 -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
   Register-ScheduledTask -TaskName MeetingNotesCallWatcher -Action $a -Trigger (New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME") -Settings $s
   Start-ScheduledTask MeetingNotesCallWatcher
   ```
4. Create your glossary (see below). This is what makes the minutes use your team's acronyms correctly.

## Transcription and Windows Live Captions

Both sides are transcribed on your PC by Whisper, each from its own audio: `[Me]` from the microphone, `[Them]` from the default speaker (WASAPI loopback). The recorder does not use Windows Live Captions, so you can turn Live Captions on or off at any time (**Win + Ctrl + L**) just to watch captions, and the transcript does not change. Tested 2026-12-06: lines kept coming while Live Captions was closed, opened and closed again during one recording.

- `[Me]` and `[Them]` lines reach the transcript a few seconds after each side pauses (max 6 seconds of speech per phrase).
- `start language zh` sets Whisper's language for both sides. Without it, Whisper detects the language itself.
- **Glossary hotwords.** At start, the recorder reads the acronyms in the `Known` table of `meeting-minutes-cn.md` and gives them to Whisper as hotwords (printed as `Hotwords: ...` in `notes/.log.txt`). A new acronym applies from the next recording.
- **Cuts at a quiet point.** When a phrase reaches `--chunk` seconds with no pause, it is cut at the quietest tenth of a second in the last 1.5 seconds, not mid-word. The rest starts the next phrase.
- **Text cleanup.** Broken characters are dropped, and a Chinese number before a Latin letter becomes digits (`零零七A` becomes `007A`, `三十B` becomes `30B`). Ambiguous forms such as `一百二A` are left alone.
- **Lag log.** Each line is followed in `notes/.log.txt` by `[latency] <Me|Them> wait=… asr=… audio=…`: seconds the phrase waited in the queue, seconds Whisper took, and seconds of audio. A growing `wait` means the CPU is falling behind.
- If you use Live Captions to watch, leave its **Include microphone audio** off if you only want the other side on screen. It has no effect on the transcript either way.
- To read the Live Captions window instead of transcribing the speaker audio (the setup before 2026-12-06), run `python mic_notes.py --them-engine livecaptions`. The recorder then opens Live Captions itself and depends on it staying open.

## Create your glossary

The glossary lives in `meeting-minutes-cn.md`, in the section "Glossary (memory)". The Q&A agent reads it too. It ships empty because acronyms differ by team. You can fill it in two ways:

- **Tell the minutes agent in chat.** Say "ABC means Account Business Case" to `meeting-minutes-cn` and it adds it to the `Known` table.
- **Edit the file.** Add a row to the `Known` table:

  | Acronym | Meaning | Often heard as | Notes |
  |---------|---------|----------------|-------|
  | ABC | Account Business Case | AVC, ABCD | Used by the sales team |

"Often heard as" lists the wrong words the speech model usually produces for that term. The agents use it to correct the transcript.

After each meeting, the minutes agent adds acronyms it did not recognize to the "To confirm" table. Tell it what they mean and it moves them to `Known`.

## Use

### Calls on Teams, Zoom and Slack (automatic)

1. Join the call. A "Record this call?" notice appears in the top-right corner.
2. Tell everyone on the call, then click **Record**. "Not now", closing the notice, or no answer within 2 minutes means that call is not recorded.
3. Recording starts; nothing opens on screen. Turn on Windows Live Captions (Win + Ctrl + L) if you want to watch captions. About a minute after the first words, the "Live Q&A" window opens. You can close the Live Q&A window; it stays closed for the rest of that meeting.
4. Hang up. The recording stops 15 seconds after the call ends. The "Meeting minutes ready" notice follows.

How calls are detected:
- Teams and Slack: when the app starts using your microphone. That happens when the call connects, not while it rings. Test calls also trigger it.
- Zoom: when the Zoom meeting window is open. Zoom Workplace does not always tell Windows it is using the microphone.
- If a recording is already running, it does not ask.

### Any other meeting (by chat)

1. Open a chat with `meeting-recorder-cn` and type `start`. Recording begins after 20 to 30 seconds while the speech model loads.
2. Type `stop` when the meeting ends. The Q&A and minutes agents take over on their own.

### Chat with the team

| Ask | Agent | Example |
|-----|-------|---------|
| Start or stop recording | `meeting-recorder-cn` | `start`, `start language zh`, `start with captions`, `start, no live Q&A`, `stop` |
| Questions so far | `meeting-qa-cn` | `questions so far`, `show Q&A` |
| Minutes again | `meeting-minutes-cn` | `summarize my notes`, `summarize 2026-11-17_1132.md` |
| Teach an acronym | `meeting-minutes-cn` | `SPO means Sales Planning Office` |

- `start language zh` sets Whisper's language for both sides. Without it, Whisper detects the language itself. Other codes work too, for example `ja` or `en`.
- `start with captions` also opens the old caption window, which shows both `[Me]` and `[Them]` lines.
- `start, no live Q&A` skips the live Q&A passes. The Q&A agent then runs once, after the meeting.

## Options

You can also run the recorder by hand:

```
python mic_notes.py --model base --out notes/my-meeting.md
```

| Option | Default | Meaning |
|--------|---------|---------|
| `--model` | `base` | `tiny`, `base`, `small`, `medium`. Larger is more accurate and slower |
| `--chunk` | `6` | Maximum seconds of continuous speech per transcription |
| `--pause` | `0.4` | Seconds of quiet that end a phrase. A phrase is transcribed as soon as it ends |
| `--language` | auto | Language code. Setting it avoids wrong guesses on quiet moments |
| `--no-speaker` | off | Record the microphone only |
| `--save-audio` | off | Also save the audio as WAV files in `notes/audio/` |
| `--them-engine` | `whisper` | `whisper` transcribes the speaker audio itself. `livecaptions` reads the Windows Live Captions window instead and falls back to `whisper` when it cannot be read |
| `--out` | `notes/<timestamp>.md` | Output file |

Stop it with Ctrl+C, or by creating `notes/.stop`.

## What to know

- **Use a headset.** With open speakers, the microphone also hears the speakers and lines get duplicated.
- **Default device only.** Speaker capture uses whichever device is your Windows default output when recording starts. If the call plays through a different device, the other side is not recorded. Set the device first.
- **Lines are tagged.** `[Mic A]` is your microphone, `[Speaker A]` the speaker output, such as the other side of a call. The letters tell voices apart (see Voice labels).
- **Captions.** Both `[Me]` and `[Them]` lines reach the transcript about 3 to 6 seconds after that side pauses. Windows Live Captions, if you turn it on, only shows captions on screen. When the CPU is busy, Whisper merges waiting phrases into one call, so it catches up instead of falling further behind.
- **Live Q&A has two speeds.** New questions show within about 5 seconds under "Possible questions (spotted just now, not checked yet)". These come from keyword spotting (English and Mandarin, from `live_items.py`), so expect some misses and some chatter. The agent's pass then checks them, drops false ones, and adds the answers. Run `python test_live_qa.py` to check the window logic. Each Q&A pass runs a Kiro agent and takes about 35 to 50 seconds, so a question shows up about 40 to 90 seconds after it is asked. The watcher runs these passes with `meeting-team-runner` (no MCP servers, file tools only), which skips loading your MCP servers. If that fails, it falls back to the default `kiro-cli` setup on its own. A run that has not finished after 2.5 minutes (5 for the final pass and minutes) is stopped, so one stuck run cannot block the rest.
- **The Live Q&A window keeps your place.** It follows new text while you are at the bottom. If you scroll up to read, it stays on the same line when an update arrives, and a selection survives updates that change nothing.
- **Accuracy varies.** Mixed languages and technical terms are the weakest area. Use `language zh` (or another code) for better results. The `small` model is more accurate but takes about 5 seconds per phrase on a typical laptop CPU, too slow for live captions. A glossary helps with acronyms.
- **Screen sharing.** The caption, Live Q&A and notice windows are visible if you share your whole screen.
- **Agent permissions.** The watcher runs the Q&A and minutes agents with file read and write access only, no shell commands. Their file writes are not limited to the `notes/` folder.
- **Notes can hold sensitive content.** Do not commit or share the `notes/` folder. The `.gitignore` in this repo excludes it.

## Recording consent

This tool records other people's voices. Check your company's policy and get consent from participants before you record a meeting. The call notice reminds you, and nothing is recorded until you click **Record**.

## Troubleshooting

| Problem | Fix |
|---------|-----|
| No "Record this call?" notice | Check the watcher is running: `Get-ScheduledTask MeetingNotesCallWatcher`. Then read `notes/.watcher.log.txt` |
| No Live Q&A window, or no minutes | Read `notes/.team.log.txt` for the agent output. Check `kiro-cli` is signed in. To redo the minutes, ask `meeting-minutes-cn` to "summarize my notes" |
| "Speaker capture unavailable" in the log | Only the microphone is recorded. Check that a default output device is set in Windows sound settings |
| Strange text in the wrong language | Start with `start language <code>`. Auto-detect can guess wrong on silence or noise |
| Recording will not stop | The recorder agent and the watcher wait 90 seconds, then end the process. The last few seconds may be missing |
| No `[Them]` lines | Check the call plays through your Windows default output device, and `notes/.log.txt` shows `Speaker capture: ...` |
| An answer says "Internal search unavailable" | Internal search needs a valid Midway sign-in. Run `mwinit`, then ask the question again |
| Watcher restarted, or the PC restarted, just after a meeting ended | Nothing to do. On start, the watcher finishes any meeting from the last 12 hours that has no minutes. It starts from the Q&A final pass, or goes straight to the minutes when that pass already ran. `notes/.watcher.log.txt` shows `team: resuming ...` |
| Turn the watcher off | `Unregister-ScheduledTask MeetingNotesCallWatcher`, then end the `pythonw` process |
