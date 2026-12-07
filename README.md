# MeetNotes

Record Teams (or any) meetings, transcribe them, identify speakers, and get a summary with
decisions and action items, all **locally**: Whisper for transcription, pyannote for speaker
identification, and an Ollama LLM for the summary. No API keys or subscriptions.

Status: **phase 1, the command-line version.** The desktop UI comes in phase 3.

## How it works

The app records two tracks:

- `mic.wav`: your microphone, labeled **You**.
- `system.wav`: what your computer plays, i.e. the other participants. This uses WASAPI loopback on Windows.

Recording works with any Teams client and needs no bot or admin rights. After you stop:

1. **Transcription:** faster-whisper `large-v3-turbo` runs on the GPU.
2. **Clean-up:** word timings are fixed, and speaker sound that leaked into your mic (echo) is removed.
3. **Speaker identification:** pyannote labels the people on the system track (Speaker 1, Speaker 2, …).
4. **Summary:** Ollama (`qwen3:14b`) produces a structured summary: TL;DR, key points, decisions, action items (owner, due date, timestamp), open questions, next topics and risks.

The files go to `~/MeetNotes/meetings/<date>_<title>/`: `transcript.md`, `summary.md`, and the JSON versions.

## Setup (Windows)

```powershell
python -m pip install --user uv
uv sync --native-tls            # --native-tls is needed if antivirus/proxy intercepts HTTPS
winget install Ollama.Ollama
ollama pull qwen3:14b
uv run meetnotes doctor         # checks GPU, Ollama, speaker ID, audio devices
```

### Speaker identification (one-time)

1. Create a free account at https://huggingface.co.
2. Accept the terms at https://huggingface.co/pyannote/speaker-diarization-community-1.
3. Create a *read* token at https://huggingface.co/settings/tokens.
4. Run `uv run meetnotes set hf_token hf_xxx`.

The model downloads on first use. After that, everything runs offline.

### Choosing audio devices

```powershell
uv run meetnotes devices
uv run meetnotes set loopback_device "Sonar - Chat"   # any part of the device name
uv run meetnotes set mic_device "Arctis Nova Elite"
```

**SteelSeries Sonar users:** Sonar splits audio into Game, Chat and Media channels. The loopback
device must be the channel Teams plays through (Teams → Settings → Devices → Speaker).
By default the app uses Windows' default output device.

## Usage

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
- **Speed:** on an RTX 5080 the 86-second test meeting processed in about 13 s end to end (warm). Expect a few minutes for a 1-hour meeting.

## Development

```powershell
uv run pytest
```
