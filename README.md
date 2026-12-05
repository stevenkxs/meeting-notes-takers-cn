# Meeting notes team (Supporting Slack, Zoom and Team)

Three Kiro agents that work as a team on each meeting. One records, one picks up the questions asked and the answers given, and one writes the meeting minutes once recording stops. Transcription runs on your machine, so audio never leaves it: Windows Live Captions transcribes the other side of the call, and Whisper transcribes your microphone (see [Live captions](#live-captions-windows-live-captions)).

You get three files per meeting in `notes/`:

| File | Contents |
|------|----------|
| `<date>_<time>.md` | The transcript only, as spoken |
| `<date>_<time>.qa.md` | Questions asked and the answers given |
| `<date>_<time>.minutes.md` | The minutes: summary, topics, decisions, action items, questions and answers, open questions |

The fallback agent (below) follows the same rule: its notes go to `<date>_<time>.minutes.md`, and the transcript stays as spoken.

## The team

| Agent | Job | When it works | Writes |
|-------|-----|---------------|--------|
| `meeting-recorder-cn` | Records the microphone and speaker. Opens Windows Live Captions | You say `start`, or you click **Record** on a call notice | `notes/<date>_<time>.md` (transcript) |
| `meeting-qa-cn` | Picks up every question and its answer. Shows the "Live Q&A" window | Continuously while recording (a pass about every 40 seconds), then one final pass when recording stops | `notes/<date>_<time>.qa.md` |
| `meeting-minutes-cn` | Writes the minutes. Keeps the acronym glossary | After the Q&A final pass | `notes/<date>_<time>.minutes.md` |

The agents never call each other. They share files in the `notes/` folder, and `call_watcher.py` hands the work from one to the next:

1. The recorder writes the transcript and creates `notes/.recording` while it runs.
2. While `.recording` exists, the watcher runs the Q&A agent through `kiro-cli` again and again, starting a new pass as soon as the last one finishes and the transcript has new lines, and shows its `.qa.md` in the "Live Q&A" window (right side of the screen).
3. When the recording stops, `.recording` is deleted. The watcher runs the Q&A final pass, then the minutes agent.
4. A "Meeting minutes ready" notice pops up with an **Open** button that opens the `.minutes.md` file. This comes about 1 to 2 minutes after the meeting ends.

Each agent does only its own job. Ask the recorder for minutes and it points you to `meeting-minutes-cn`.

### Ask the meeting, and speaker names (`meeting-ask-cn`)

A fourth agent you chat with in Kiro, during a meeting or after it. Nothing runs until you ask. It reads the transcript, `.qa.md` and `.minutes.md` of the current recording (or the file you name) and answers with the time and speaker.

| Say | You get |
|-----|---------|
| `recap` | The last 5 minutes in 3 to 6 bullets |
| `open questions` | Questions not answered yet, with who asked and when |
| `next question` | 3 questions you could ask next |
| `follow-up email` | A short draft with summary, decisions and action items; `[date]` where nothing was said |
| any question | An answer from the meeting. It searches internal docs (read only) only when the meeting does not answer, and links its sources |

**Speaker names.** No speech-to-text here names speakers (Meeting Hub tags lines by hand for the same reason), so you tell the agent. It writes `notes/<t>.speakers.md`, and the Q&A and minutes agents then show names instead of `[Them]`, and the minutes list the attendees.
- `Them is Ran` for a one-to-one call.
- `09:02 to 09:10 was Lily`, `从 10:05 开始是王丽` for a group call.
- `who is in this meeting` reads the attendees of the matching Outlook event, and saves them after you confirm.
- `guess speakers` proposes names from introductions in the transcript ("I'm Ran"), and saves them after you confirm.

Name speakers before the meeting ends, so the minutes use the names. To redo minutes with names afterwards, ask `meeting-minutes-cn` to "summarize <file>".

The agent can write only the speakers file. It cannot send email or change the calendar.

### Fallback agent

`meeting-notes-takers-cn` is the earlier single agent that does everything in one chat: recording, captions, a keyword-based "Live items" window (`live_items.py`), and the notes at stop. Use it when the team is not available, for example when `call_watcher.py` is not running or `kiro-cli` is not signed in. A recording it starts is marked `fallback` in `notes/.recording`, so the team leaves that meeting alone and the minutes are not written twice. Its glossary is separate from the team's.

## Requirements

- Windows (speaker capture uses WASAPI loopback; on other systems it records the microphone only, and this is untested)
- Python 3.14 (the version this was tested on) with `pip`
- Kiro, and `kiro-cli` signed in (the watcher runs the Q&A and minutes agents through it)
- Internet on first run only, so faster-whisper can download its speech model (about 140 MB for `base`)

## Install

1. Put the tool files in one folder. This setup uses `C:\Users\stevekxs\Documents\Meeting Notes`:
   ```
   Meeting Notes/
     mic_notes.py        recorder
     livecaptions.py     reads Windows Live Captions for the [Them] side
     livecaptions_reader.ps1   (used by livecaptions.py)
     test_livecaptions.py      self-check: python test_livecaptions.py
     captions.py         old caption window, only on request
     call_watcher.py     call notices and team hand-off
     live_items.py       fallback agent only
     requirements.txt
   ```
2. Put the agent files in your user agents folder, `%USERPROFILE%\.kiro\agents\`, so they work from any workspace. Copies are in this repo's `.kiro/agents/`:
   ```
   meeting-recorder-cn.md
   meeting-qa-cn.md
   meeting-minutes-cn.md
   meeting-notes-takers-cn.md   (fallback)
   meeting-team-runner.json     (lean runner the watcher uses for fast Q&A and minutes passes)
   ```
   The agent files use absolute paths. If your tool folder is somewhere else, change the paths at the top of each file.
3. In a terminal opened in the tool folder, run:
   ```
   pip install -r requirements.txt
   ```
4. Start the watcher at every logon:
   ```powershell
   $T = "C:\Users\stevekxs\Documents\Meeting Notes"
   $a = New-ScheduledTaskAction -Execute (Get-Command pythonw).Source -Argument "`"$T\call_watcher.py`"" -WorkingDirectory $T
   $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0 -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
   Register-ScheduledTask -TaskName MeetingNotesCallWatcher -Action $a -Trigger (New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME") -Settings $s
   Start-ScheduledTask MeetingNotesCallWatcher
   ```
5. Set up Windows Live Captions once (see below).
6. Create your glossary (see below). This is what makes the minutes use your team's acronyms correctly.

## Live captions (Windows Live Captions)

The recorder uses the Live Captions feature built into Windows 11 (22H2 or later) for the other side of the call, instead of the earlier Python caption window (`captions.py`) with Whisper.

| | Before | Now |
|---|---|---|
| On screen | `captions.py` window at the bottom | Windows Live Captions bar at the top |
| `[Them]` lines | Whisper, about 3 to 6 seconds after a pause; fell further behind when the CPU was busy | Live Captions, shown as people speak |
| `[Me]` lines | Whisper | Whisper (unchanged) |
| CPU | Whisper runs for both sides | Whisper runs for your microphone only |

### One-time setup

1. Press **Win + Ctrl + L** to open Live Captions. Click **Yes, continue** on the privacy prompt. Speech is processed on your PC.
2. Click the gear icon, then **Change language**, and pick the language of your meetings, for example **Chinese (Simplified)**. Wait for the language file to download.
3. Leave **Include microphone audio** off. Your microphone is transcribed by Whisper, and turning it on would put your words in `[Them]` lines.

### How it works

- When a recording starts (Record on a call notice, or `start`), `mic_notes.py` opens Live Captions if it is not open and starts `livecaptions_reader.ps1`. That script reads the caption text twice a second through Windows UI Automation.
- `livecaptions.py` turns the rolling caption text into finished sentences and writes each one once as a `[Them]` line. A sentence still being spoken is written after 2 seconds without change.
- The log line `Them side: Windows Live Captions` in `notes/.log.txt` confirms it is in use.
- If Live Captions is closed during a meeting, the recorder reopens it within about 10 seconds. A few seconds of the other side can be missing.
- If Live Captions cannot be read (not installed, or no window within 15 seconds), the log shows `Live Captions unavailable; Them side uses Whisper` and the recorder works as before.

### Limits

- Live Captions recognises one language at a time, the one in its settings. `start language zh` does not change it; set it in Live Captions before the meeting. Mixed Chinese and English is weaker.
- Do not close the Live Captions bar during a meeting. You can move or resize it.
- To use the old way for one recording, run `python mic_notes.py --them-engine whisper`. To see the old caption window, say `start with captions`.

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
3. Windows Live Captions opens at the top of the screen. About a minute after the first words, the "Live Q&A" window opens. You can close the Live Q&A window; it stays closed for the rest of that meeting.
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

- `start language zh` sets Whisper's language for your microphone. Without it, Whisper detects the language itself. Other codes work too, for example `ja` or `en`. The other side follows the language set in Live Captions.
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
| `--them-engine` | `livecaptions` | `livecaptions` or `whisper`: what transcribes the other side. Falls back to `whisper` when Live Captions cannot be read |
| `--out` | `notes/<timestamp>.md` | Output file |

Stop it with Ctrl+C, or by creating `notes/.stop`.

## What to know

- **Use a headset.** With open speakers, the microphone also hears the speakers and lines get duplicated.
- **Default device only.** Speaker capture uses whichever device is your Windows default output when recording starts. If the call plays through a different device, the other side is not recorded. Set the device first.
- **Lines are tagged.** `[Me]` is your microphone. `[Them]` is the speaker output, such as the other side of a call. It does not identify individual speakers.
- **Captions.** The other side shows in Live Captions as people speak. Your own `[Me]` lines reach the transcript about 3 to 6 seconds after you pause. When the CPU is busy, Whisper merges waiting phrases into one call, so it catches up instead of falling further behind.
- **Live Q&A has two speeds.** New questions show within about 5 seconds under "Possible questions (spotted just now, not checked yet)". These come from keyword spotting (English and Mandarin, from `live_items.py`), so expect some misses and some chatter. The agent's pass then checks them, drops false ones, and adds the answers. Run `python test_live_qa.py` to check the window logic. Each Q&A pass runs a Kiro agent and takes about 35 to 50 seconds, so a question shows up about 40 to 90 seconds after it is asked. The watcher runs these passes with `meeting-team-runner` (no MCP servers, file tools only), which skips loading your MCP servers. If that fails, it falls back to the default `kiro-cli` setup on its own. A run that has not finished after 2.5 minutes (5 for the final pass and minutes) is stopped, so one stuck run cannot block the rest.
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
| No `[Them]` lines, or Live Captions shows nonsense | Check Live Captions is set to the meeting's language (gear icon > Change language). Check `notes/.log.txt` says `Them side: Windows Live Captions` |
| Live Captions does not open | Press Win + Ctrl + L once and accept the privacy prompt. Needs Windows 11 22H2 or later |
| Turn the watcher off | `Unregister-ScheduledTask MeetingNotesCallWatcher`, then end the `pythonw` process |
