"""Full pipeline: audio -> transcript -> speakers -> summary, written into a meeting folder.

Meeting folder layout:
    meta.json          title, start time, status, timings
    mic.wav            your microphone          (recorded meetings)
    system.wav         other participants       (recorded meetings)
    <any audio/video>  single imported file     (imported meetings)
    transcript.json    utterances with speaker + timestamps
    transcript.md      readable transcript
    summary.json       structured summary (MeetingSummary)
    summary.md         readable summary
    speakers.json      speaker renames, e.g. {"Speaker 2": "Maria"}
"""

from __future__ import annotations

import json
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from ..audio.io import SAMPLE_RATE, load_16k, rms, speech_regions
from ..config import Settings
from ..diarize.align import (
    Utterance,
    assign_speakers,
    friendly_speaker_names,
    label_all,
    merge_consecutive,
    normalize_segments,
    remove_echo,
)
from ..llm.schema import MeetingSummary, to_markdown
from ..llm.summarizer import Summarizer, fmt_ts
from ..speakers import load_names, name_summary, name_utterances, save_names

StatusFn = Callable[[str], None]
ProgressFn = Callable[[float], None]
AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".mp4", ".mkv", ".webm", ".ogg", ".flac", ".aac", ".mov", ".wma"}
SILENT_RMS = 1e-4


def read_meta(meeting_dir: Path) -> dict:
    p = meeting_dir / "meta.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def write_meta(meeting_dir: Path, **updates) -> dict:
    meta = read_meta(meeting_dir) | updates
    (meeting_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def import_file(settings: Settings, src: Path, title: str | None = None) -> Path:
    """Copy an existing recording into a new meeting folder."""
    from ..audio.recorder import new_meeting_dir

    d = new_meeting_dir(settings, title or src.stem)
    shutil.copy2(src, d / f"imported{src.suffix.lower()}")
    write_meta(
        d,
        title=title or src.stem,
        started_at=datetime.fromtimestamp(src.stat().st_mtime).isoformat(timespec="seconds"),
        status="recorded",
        source_file=str(src),
    )
    return d


def _imported_audio(meeting_dir: Path) -> Path | None:
    for p in sorted(meeting_dir.iterdir()):
        if p.suffix.lower() in AUDIO_EXTS and p.stem not in {"mic", "system"}:
            return p
    return None


def transcribe_meeting(
    meeting_dir: Path,
    settings: Settings,
    status: StatusFn,
    progress: ProgressFn | None = None,
    diarize: bool | None = None,
    num_speakers: int | None = None,
) -> list[Utterance]:
    from ..transcribe.base import make_transcriber

    diarize = settings.diarize if diarize is None else diarize
    prompt = ", ".join(settings.vocabulary) or None
    mic_p, sys_p = meeting_dir / "mic.wav", meeting_dir / "system.wav"

    if mic_p.exists() or sys_p.exists():
        tracks = {name: load_16k(p) for name, p in (("mic", mic_p), ("system", sys_p)) if p.exists()}
        tracks = {k: v for k, v in tracks.items() if rms(v) > SILENT_RMS}
        if not tracks:
            raise RuntimeError("Both audio tracks are silent: check the selected devices.")
    else:
        single = _imported_audio(meeting_dir)
        if single is None:
            raise FileNotFoundError(f"No audio found in {meeting_dir}")
        tracks = {"single": load_16k(single)}

    total_sec = sum(len(a) for a in tracks.values()) / SAMPLE_RATE
    write_meta(meeting_dir, duration_sec=round(max(len(a) for a in tracks.values()) / SAMPLE_RATE, 1))

    status(f"Loading Whisper ({settings.whisper_model})")
    transcriber = make_transcriber(settings)
    segments = {}
    done = 0.0
    for name, audio in tracks.items():
        status(f"Transcribing {name} track")
        dur = len(audio) / SAMPLE_RATE
        base = done

        def _p(f: float, base=base, dur=dur) -> None:
            if progress:
                progress((base + f * dur) / total_sec)

        raw = transcriber.transcribe(audio, initial_prompt=prompt, progress=_p)
        segments[name] = normalize_segments(raw, speech_regions(audio))
        done += dur
    transcriber.unload()
    if "mic" in segments and "system" in segments:
        segments["mic"] = remove_echo(segments["mic"], segments["system"])

    # Speaker labels
    others_key = "system" if "system" in tracks else ("single" if "single" in tracks else None)
    utterances: list[Utterance] = []
    if others_key and diarize and segments[others_key]:
        from ..diarize.pyannote_diarizer import DiarizationUnavailable, PyannoteDiarizer

        try:
            status("Identifying speakers")
            diarizer = PyannoteDiarizer(settings)
            turns = diarizer.diarize(tracks[others_key], num_speakers=num_speakers)
            diarizer.unload()
            others = assign_speakers(segments[others_key], turns)
        except DiarizationUnavailable as e:
            status(f"Speaker identification skipped: {e}")
            others = label_all(segments[others_key], "Others")
    elif others_key:
        others = label_all(segments[others_key], "Others" if others_key == "system" else "Speaker")
    else:
        others = []

    if "mic" in segments:
        utterances = label_all(segments["mic"], settings.my_name) + others
    else:
        utterances = others

    friendly_speaker_names(utterances, keep={settings.my_name, "Others", "Speaker"})
    utterances = merge_consecutive(utterances)
    save_transcript(meeting_dir, utterances)
    return utterances


def save_transcript(meeting_dir: Path, utterances: list[Utterance]) -> None:
    (meeting_dir / "transcript.json").write_text(
        json.dumps([u.model_dump() for u in utterances], indent=1), encoding="utf-8"
    )
    render_outputs(meeting_dir)


def load_transcript(meeting_dir: Path) -> list[Utterance]:
    data = json.loads((meeting_dir / "transcript.json").read_text(encoding="utf-8"))
    return [Utterance.model_validate(u) for u in data]


def load_summary(meeting_dir: Path) -> MeetingSummary | None:
    p = meeting_dir / "summary.json"
    return MeetingSummary.model_validate_json(p.read_text(encoding="utf-8")) if p.exists() else None


def render_outputs(meeting_dir: Path) -> None:
    """(Re)write transcript.md and summary.md with the current speaker names."""
    names = load_names(meeting_dir)
    if (meeting_dir / "transcript.json").exists():
        utts = name_utterances(load_transcript(meeting_dir), names)
        md = "\n\n".join(f"**[{fmt_ts(u.start)}] {u.speaker}:** {u.text}" for u in utts)
        (meeting_dir / "transcript.md").write_text(md + "\n", encoding="utf-8")
    summary = load_summary(meeting_dir)
    if summary is not None:
        (meeting_dir / "summary.md").write_text(
            to_markdown(name_summary(summary, names), read_meta(meeting_dir)), encoding="utf-8"
        )


def infer_status(meeting_dir: Path) -> str:
    if (meeting_dir / "summary.json").exists():
        return "ready"
    if (meeting_dir / "transcript.json").exists():
        return "transcribed"
    return "recorded"


class JobCancelled(Exception):
    pass


def _cancellable(progress: ProgressFn | None, cancelled: Callable[[], bool] | None) -> ProgressFn:
    def _p(f: float) -> None:
        if cancelled and cancelled():
            raise JobCancelled()
        if progress:
            progress(f)

    return _p


def _check(cancelled: Callable[[], bool] | None) -> None:
    if cancelled and cancelled():
        raise JobCancelled()


def _run_stage(meeting_dir: Path, running_status: str, fn: Callable[[], object], timing_key: str):
    write_meta(meeting_dir, status=running_status, error=None)
    t = time.perf_counter()
    try:
        result = fn()
    except JobCancelled:
        write_meta(meeting_dir, status=infer_status(meeting_dir))
        raise
    except Exception as e:
        write_meta(meeting_dir, status="error", error=str(e))
        raise
    timings = read_meta(meeting_dir).get("timings", {}) | {timing_key: round(time.perf_counter() - t, 1)}
    write_meta(meeting_dir, status=infer_status(meeting_dir), timings=timings)
    return result


def transcribe_stage(
    meeting_dir: Path,
    settings: Settings,
    status: StatusFn = print,
    progress: ProgressFn | None = None,
    diarize: bool | None = None,
    num_speakers: int | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> list[Utterance]:
    """Audio -> transcript.json. Speaker renames are reset, since labels may change."""

    def run():
        _check(cancelled)
        utts = transcribe_meeting(
            meeting_dir, settings, status, _cancellable(progress, cancelled), diarize, num_speakers
        )
        save_names(meeting_dir, {})
        render_outputs(meeting_dir)
        write_meta(meeting_dir, whisper_model=settings.whisper_model)
        return utts

    return _run_stage(meeting_dir, "transcribing", run, "transcribe_sec")


def summarize_stage(
    meeting_dir: Path,
    settings: Settings,
    status: StatusFn = print,
    cancelled: Callable[[], bool] | None = None,
) -> MeetingSummary:
    """transcript.json -> summary.json (speaker names applied before the LLM sees it)."""

    def run():
        _check(cancelled)
        utterances = name_utterances(load_transcript(meeting_dir), load_names(meeting_dir))
        if not utterances:
            raise RuntimeError("Transcript is empty; nothing to summarize.")
        summary = Summarizer(settings).summarize(utterances, status=status)
        _check(cancelled)
        (meeting_dir / "summary.json").write_text(summary.model_dump_json(indent=2), encoding="utf-8")
        meta = read_meta(meeting_dir)
        if meta.get("title") in (None, "", "Untitled meeting") or (
            meta.get("source_file") and not meta.get("title_locked")
        ):
            write_meta(meeting_dir, title=summary.title)
        write_meta(meeting_dir, llm_model=settings.llm_model)
        render_outputs(meeting_dir)
        return summary

    return _run_stage(meeting_dir, "summarizing", run, "summarize_sec")


def process_meeting(
    meeting_dir: Path,
    settings: Settings,
    status: StatusFn = print,
    progress: ProgressFn | None = None,
    diarize: bool | None = None,
    num_speakers: int | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> MeetingSummary:
    transcribe_stage(meeting_dir, settings, status, progress, diarize, num_speakers, cancelled)
    return summarize_stage(meeting_dir, settings, status, cancelled)
