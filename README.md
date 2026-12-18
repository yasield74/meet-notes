# MeetNotes

Record Teams (or any) meetings, transcribe them, identify speakers, and get a summary with
decisions and action items, all **locally**: Whisper for transcription, pyannote for speaker
identification, and an Ollama LLM for the summary. No API keys or subscriptions.

Status: **desktop app and command line, on Windows and macOS (Apple Silicon, macOS 14+).**

## How it works

The app records two tracks:

- `mic.wav`: your microphone, labeled **You**.
- `system.wav`: what your computer plays, i.e. the other participants. This uses WASAPI loopback on
  Windows and ScreenCaptureKit on macOS (no virtual audio driver needed).

Recording works with any Teams client and needs no bot or admin rights. After you stop:

1. **Transcription:** Whisper `large-v3-turbo` runs on the GPU: faster-whisper with CUDA on Windows,
   mlx-whisper with Metal on Apple Silicon.
2. **Clean-up:** word timings are fixed, and speaker sound that leaked into your mic (echo) is removed.
3. **Speaker identification:** pyannote labels the people on the system track (Speaker 1, Speaker 2, …).
4. **Summary:** Ollama (`qwen3:14b` on Windows, `qwen3:8b` on a Mac by default) produces a structured summary: TL;DR, key points, decisions, action items (owner, due date, timestamp), open questions, next topics and risks.

The files go to `~/MeetNotes/meetings/<date>_<title>/`: `transcript.md`, `summary.md`, and the JSON versions.

## Setup (Windows)

```powershell
python -m pip install --user uv
uv sync --native-tls            # --native-tls is needed if antivirus/proxy intercepts HTTPS
winget install Ollama.Ollama
ollama pull qwen3:14b
ollama pull nomic-embed-text    # small model for "Ask your meetings"
uv run meetnotes doctor         # checks GPU, Ollama, speaker ID, audio devices
```

## Setup (macOS)

Needs an Apple Silicon Mac with macOS 14 (Sonoma) or later. 16 GB of memory or more is recommended.

```sh
xcode-select --install                         # Command Line Tools (for the audio helper)
curl -LsSf https://astral.sh/uv/install.sh | sh
uv sync
sh scripts/build_mac_helper.sh                  # builds src/meetnotes/bin/mac_audiotap
brew install ollama && brew services start ollama   # or download the app from ollama.com
ollama pull qwen3:8b                           # qwen3:14b if you have 32 GB or more
ollama pull nomic-embed-text                   # for "Ask your meetings"
uv run meetnotes doctor
```

Then set up speaker identification as described below.

**Permissions.** The first recording asks for two permissions. Both are granted to the app that
started MeetNotes: Terminal (or iTerm, VS Code) when you use `uv run`.

- **Microphone**, for your voice.
- **Screen & System Audio Recording**, for the other participants. ScreenCaptureKit requires it even
  though MeetNotes only keeps the audio. macOS asks again from time to time. If you deny it, allow it later
  in System Settings → Privacy & Security, then restart MeetNotes.

**Listen to** offers:

- **All system audio** (the default): everything the Mac plays, except MeetNotes' own playback.
- **One app**, e.g. *Microsoft Teams* or *Google Chrome* for Teams on the web. Notification sounds and
  music stay out of the recording. The app must be running when you press Record. Only meeting apps and
  browsers are listed; `uv run meetnotes devices --all` shows every app you can set from the command line.
- A **BlackHole** virtual device, if you already route audio that way.

From the command line: `uv run meetnotes devices`, then
`uv run meetnotes set loopback_device "com.microsoft.teams2"` (a bundle id or app name).

On a Mac, the global hotkey `Ctrl+Alt+R` means **⌘⌥R** (Qt's Ctrl is the Command key).

### Speaker identification (one-time)

1. Create a free account at https://huggingface.co.
2. Accept the terms at https://huggingface.co/pyannote/speaker-diarization-community-1.
3. Create a *read* token at https://huggingface.co/settings/tokens.
4. Run `uv run meetnotes set hf_token hf_xxx`.

The model downloads on first use. After that, everything runs offline.

The token is optional. Without it, MeetNotes still transcribes and summarizes, and labels people as
**You** and **Others**. The Whisper transcription models need no token.

### Choosing audio devices (Windows)

```powershell
uv run meetnotes devices
uv run meetnotes set loopback_device "Sonar - Chat"   # any part of the device name
uv run meetnotes set mic_device "Arctis Nova Elite"
```

**SteelSeries Sonar users:** Sonar splits audio into Game, Chat and Media channels. The loopback
device must be the channel Teams plays through (Teams → Settings → Devices → Speaker).
By default the app uses Windows' default output device. In the desktop app, choose both devices on the
Record page or in Settings → Audio.

## Desktop app

```powershell
uv run meetnotes app            # or run .venv\Scripts\meetnotes-app.exe
```

On start, the app checks for what it needs:

- **Ollama** is required. If it is not installed, the app offers to download and install it, or to open
  the download page. If you decline, the app does not start. If Ollama is installed but not running, the
  app starts it. If the summary model is missing, the app offers to download it.
- **Speaker identification** is optional. If it is turned on but no Hugging Face token is set, the app
  asks for one once. Choose **Continue without** to turn it off; you can turn it back on in Settings.

Start with `--skip-setup` to skip these checks.

- **Record:** pick the meeting title, then check the devices. **Listen to** is the output Teams plays through,
  and **Microphone** is your mic; each has a live level meter, so play something or talk to see which one is
  active. Changes are saved for the next time. ⟳ re-scans devices after you plug in a headset. Type notes
  while recording; **Ctrl+T** inserts the current time.
- **Hotkey:** **Ctrl+Alt+R** starts and stops recording from any app, even with the window closed
  (change it in Settings).
- **Meetings:** the list on the left is searchable. For each meeting you get:
  - **Summary:** click a timestamp to hear that moment.
  - **Action items:** tick them off.
  - **Transcript:** click a time to play it; it follows playback.
  - **Speakers:** ▶ plays a sample of each voice so you can name them.
  - **Notes.**
  - **Process ▾:** run it again, or re-summarize with another model or template.
  - **Share ▾:** copy the summary, copy a ready-to-send **follow-up email** (pastes formatted into
    Outlook or Gmail, open action items only), open it in your mail app, or export to **Word** or **Markdown**.
  - **Ask…:** questions about just this meeting.
- **Tasks:** open action items from every meeting, yours first.
- **Search:** everything that was said, in every meeting.
- **Ask:** questions in plain English across all your meetings ("What did we decide about the launch
  date?", "What does Sarah owe me?"). The answer comes from your local LLM, using only your transcripts and
  summaries, with numbered sources; click one to hear that moment. Follow-up questions work.
- **Queue:** processing jobs, with errors for failed ones.
- **Import:** drag audio or video files onto the window, or use **Import…**.

**Meeting detection.** When Teams, Zoom, Webex, Slack or a browser starts using your microphone, a small
prompt offers to record (you can type a title). "Not now" stays quiet until that call ends. When the call
ends during a recording, a 30-second countdown stops it, unless you click **Keep recording**. Configure or
turn it off in Settings → Meetings. On Windows this reads which app uses the mic (no extra permissions).
On a Mac it notices the mic being in use while a meeting app is open; ending a call isn't detected there.

**Consent and storage.** Settings → Meetings can copy a consent message ("I'm recording this meeting to take
notes…") to the clipboard each time recording starts, for pasting into the meeting chat; the tray menu
copies it too. Settings → Storage can delete audio after N days (about 230 MB per hour of meeting);
transcripts, summaries and notes are kept, and only fully processed meetings lose their audio.

Closing the window keeps MeetNotes running in the tray, so recording and processing continue. Use
**Quit** in the tray menu to exit. Only one copy runs at a time; opening it again shows the existing window.

## Command line

```powershell
uv run meetnotes record -t "Weekly sync"   # Ctrl+C to stop; then transcribes + summarizes
uv run meetnotes import call.mp4           # process an existing recording
uv run meetnotes list
uv run meetnotes process last --speakers 3 # re-run; give the speaker count if you know it
uv run meetnotes summarize last --model gemma3:12b   # re-run only the summary
uv run meetnotes config                    # show settings
uv run meetnotes set vocabulary '["Figma", "Kubernetes", "ACME"]'  # names Whisper should spell correctly
```

Meetings are referred to by their folder name, any unique part of it (`test-sync`), or `last`.

### Library, tasks and search

```powershell
uv run meetnotes show last -T                  # summary + transcript
uv run meetnotes list -s budget                # filter by title/summary/transcript text
uv run meetnotes search "load test"            # full-text search across all transcripts
uv run meetnotes tasks                         # open action items from every meeting
uv run meetnotes tasks --mine                  # only yours
uv run meetnotes done 12 13                    # tick tasks off (--undo to reopen)
uv run meetnotes speakers last                 # who spoke, and for how long
uv run meetnotes rename-speaker last "Speaker 2" "Sarah"   # updates transcript, summary and tasks
uv run meetnotes title last "Q1 budget review"
uv run meetnotes delete <meeting>              # removes its audio too
```

### Ask, export and housekeeping

```powershell
uv run meetnotes ask "What did we decide about dark mode?"      # with numbered sources
uv run meetnotes ask "Open questions?" --meeting last          # one meeting (or --days 7)
uv run meetnotes export last -f docx                           # Word file in Downloads (-o to choose)
uv run meetnotes export last -f md --no-transcript             # Markdown, summary only
uv run meetnotes export last -f email                          # print a follow-up email
uv run meetnotes purge-audio --days 30 --dry-run               # see what deleting old audio would free
```

Ask indexes meetings the first time you use it, and again after a meeting changes (about a second per meeting).

### Processing queue

Processing runs through a job queue, stored in `~/MeetNotes/meetnotes.db`. It runs one job at a time, so jobs don't
fight over the GPU, and it resumes jobs left unfinished by a crash.

```powershell
uv run meetnotes process last --queue          # only queue it
uv run meetnotes jobs                          # see what's queued/running (--all for history)
uv run meetnotes cancel 7
uv run meetnotes worker --watch                # run queued jobs as they arrive
uv run meetnotes reindex                       # rebuild the database from the meeting folders
```

**How data is stored.** Each meeting folder is self-contained: audio, `transcript.json`, `summary.json`,
`speakers.json` (renames), and `meta.json` (title, notes). The database is an index on top of the folders.
It also stores which tasks are done. Re-summarizing keeps a task's done flag when the new summary words it
differently. Re-running transcription (`process`) resets speaker names, because the labels can change.

Custom prompts: copy `src/meetnotes/llm/prompts/general.md` to `~/MeetNotes/prompts/<name>.md`,
edit it, then run `meetnotes set prompt_template <name>`.

## Tips

- **Use headphones** when you can. Echo removal handles speaker bleed, but a clean mic is better.
- **Consent:** tell participants the meeting is being recorded. Recording laws vary by location.
- **Muting in Teams doesn't mute the recording.** MeetNotes records your microphone device directly, so
  what you say while muted in Teams is still in your track. Mute the device itself (or in Sonar) for
  private side conversations.
- **Shared library:** put the data folder in OneDrive or iCloud Drive and point `MEETNOTES_HOME` at it
  on both machines, so the Windows PC and the Mac see the same meetings. Only record on one at a time.
- **Speed:** on an RTX 5080 the 86-second test meeting processed in about 13 s end to end (warm). Expect a few minutes for a 1-hour meeting.

## Development

```powershell
uv run pytest
```

## Building the installers

The installers contain a private copy of Python 3.12 with the exact packages in `uv.lock`, plus a small
launcher. They are not frozen bundles, so the installed app behaves like the development setup.
Ollama and the AI models are not included: the app installs or downloads them on first start.

### Windows

Needs uv and Inno Setup (`winget install JRSoftware.InnoSetup`).

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
```

This writes `dist\MeetNotes-Setup-<version>.exe` (about 3 GB, mostly the CUDA build of PyTorch). It takes
10 to 30 minutes. Add `-SkipInstaller` to build only `build\windows\MeetNotes\`, which you can run directly.

The installer installs for the current user, under `%LOCALAPPDATA%\Programs\MeetNotes`, without
administrator rights. It adds Start menu and desktop shortcuts, and can start MeetNotes when you sign in.
You can change that later in Settings. Uninstalling keeps your meetings and settings.

### macOS

Needs the Xcode Command Line Tools (`xcode-select --install`) and uv (`brew install uv`).

```sh
sh scripts/build_mac.sh
```

This writes `dist/MeetNotes.app` and `dist/MeetNotes-<version>.dmg`. The app is signed ad hoc, which is
free and fine for your own Macs. Two things follow from that:

- After you install a new build, macOS asks again for the Microphone and Screen Recording permissions.
- An app copied from another Mac (AirDrop, download) is blocked as "damaged". Clear the flag with
  `xattr -dr com.apple.quarantine /Applications/MeetNotes.app`. An app built on the same Mac isn't affected.

Sharing the app with other people would need an Apple Developer ID and notarization.

### Logs

The installed app writes its output to `logs/meetnotes.log` in the data folder.
