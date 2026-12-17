"""Command-line interface. Uses the same database and job queue as the desktop UI."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.progress import BarColumn, Progress, TextColumn, TimeElapsedColumn
from rich.table import Table

from .config import IS_MAC, IS_WINDOWS, load_settings

app = typer.Typer(help="MeetNotes: record, transcribe and summarize meetings locally.", no_args_is_help=True)
console = Console()


def _services():
    from .services import open_services

    return open_services()


def _resolve(svc, ref: str) -> str:
    try:
        return svc.repo.resolve(ref)
    except KeyError as e:
        raise typer.BadParameter(str(e.args[0]))


def _fmt_date(iso: str | None) -> str:
    return (iso or "")[:16].replace("T", " ")


def _run_queue(svc) -> None:
    """Run all queued jobs here, with a progress bar per job."""
    from .pipeline.queue import Job

    with Progress(TextColumn("{task.description}"), BarColumn(), TimeElapsedColumn(), console=console) as prog:
        bars: dict[int, int] = {}

        def on_job(job: Job) -> None:
            if job.status == "queued":
                return
            if job.id not in bars:
                bars[job.id] = prog.add_task("", total=1.0)
            prog.update(bars[job.id], completed=job.progress,
                        description=f"[{job.kind} {job.meeting_id[:28]}] {job.message or ''}"[:90])

        svc.queue.add_listener(on_job)
        svc.queue.run_pending()
    failed = [j for j in svc.queue.jobs(limit=20) if j.status == "failed" and j.id in bars]
    for j in failed:
        console.print(f"[red]Job {j.id} failed:[/] {j.error}")


def _show(svc, mid: str, transcript: bool = False) -> None:
    from .llm.schema import to_markdown
    from .llm.summarizer import fmt_ts

    m = svc.repo.get_meeting(mid)
    if m is None:
        raise typer.BadParameter(f"Unknown meeting {mid}")
    summary = svc.repo.summary(mid)
    if summary:
        console.print(Markdown(to_markdown(summary, {"started_at": m["started_at"], "duration_sec": m["duration_sec"]})))
        items = svc.repo.action_items(meeting_id=mid)
        if items:
            console.print("[dim]Task ids for `meetnotes done <id>`: " +
                          ", ".join(f"{'✓' if i['done'] else '○'} {i['id']}" for i in items) + "[/]")
    else:
        console.print(f"[bold]{m['title']}[/] — status: {m['status']}" + (f" ({m['error']})" if m["error"] else ""))
    if transcript:
        console.print()
        for u in svc.repo.transcript(mid):
            console.print(f"[dim]{fmt_ts(u.start)}[/] [bold]{u.speaker}:[/] {u.text}")
    console.print(f"\n[dim]{m['folder']}[/]")


# ---------------------------------------------------------------- setup
@app.command("app")
def app_() -> None:
    """Open the desktop app."""
    from .ui.app import main

    raise typer.Exit(main())


@app.command()
def doctor() -> None:
    """Check GPU, models, Ollama, speaker-ID access and audio devices."""
    from .doctor import run_checks

    ok = run_checks(load_settings(), console)
    raise typer.Exit(0 if ok else 1)


@app.command()
def devices(all_: bool = typer.Option(False, "--all", help="macOS: list every running app, not just meeting apps")) -> None:
    """List microphones and system-audio (loopback) devices."""
    import sounddevice as sd

    t = Table(title="Input devices (microphones)")
    t.add_column("#")
    t.add_column("Name")
    t.add_column("Host API")
    apis = sd.query_hostapis()
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0 and (not IS_WINDOWS or apis[d["hostapi"]]["name"] == "Windows WASAPI"):
            t.add_row(str(i), d["name"], apis[d["hostapi"]]["name"])
    console.print(t)
    if IS_WINDOWS:
        from .audio.windows_loopback import list_loopback_devices

        console.print("[bold]Loopback devices (system audio):[/]")
        for name in list_loopback_devices():
            console.print(f"  - {name}")
    elif IS_MAC:
        from .audio.devices import list_devices

        devs = list_devices(saved_system=load_settings().loopback_device, all_apps=all_)
        console.print("[bold]System audio (loopback_device):[/]")
        console.print(f"  - {devs.default_system or 'All system audio'}  [dim](default)[/]")
        for name in devs.system:
            console.print(f"  - {name}")
        if devs.problem:
            console.print(f"[yellow]{devs.problem}[/]")
    console.print("\nSet with `meetnotes set mic_device \"...\"` / `meetnotes set loopback_device \"...\"` "
                  "(any part of the name).")


@app.command("set")
def set_(key: str = typer.Argument(..., help="Setting name, e.g. loopback_device"),
         value: str = typer.Argument(..., help="New value; JSON for lists, 'null' to clear")) -> None:
    """Change one setting, e.g. `meetnotes set loopback_device "Sonar - Chat"`."""
    import json

    s = load_settings()
    if key not in type(s).model_fields:
        raise typer.BadParameter(f"Unknown setting {key!r}. See `meetnotes config`.")
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        parsed = value
    new = type(s).model_validate(s.model_dump() | {key: parsed})
    new.save()
    shown = "***" if key == "hf_token" and parsed else getattr(new, key)
    console.print(f"[green]{key}[/] = {shown}")


@app.command()
def config() -> None:
    """Show the config file location and current settings."""
    s = load_settings()
    console.print(f"[bold]{s.config_path}[/]")
    data = s.model_dump(mode="json")
    if data.get("hf_token"):
        data["hf_token"] = "***"
    console.print_json(data=data)


# ---------------------------------------------------------------- capture
@app.command()
def record(
    title: Optional[str] = typer.Option(None, "--title", "-t", help="Meeting title"),
    process: bool = typer.Option(True, help="Transcribe and summarize after stopping"),
    no_system: bool = typer.Option(False, "--mic-only", help="Record only the microphone"),
    speakers: Optional[int] = typer.Option(None, help="Number of other speakers, if known"),
) -> None:
    """Record mic + system audio until Ctrl+C, then process it."""
    from .audio.recorder import Recorder

    svc = _services()
    rec = Recorder(svc.settings, title, capture_system=not no_system)
    folder = rec.start()
    svc.repo.ingest(folder)
    console.print(f"[bold red]● Recording[/] to {folder}")
    for name, tw in rec.tracks.items():
        console.print(f"  {name}: {tw.source.describe()}")
    console.print("Press [bold]Ctrl+C[/] to stop.\n")

    def meter(level: float) -> str:
        n = min(int(level * 300), 30)
        return "[green]" + "█" * n + "[/]" + "·" * (30 - n)

    try:
        with Live(console=console, refresh_per_second=8) as live:
            while True:
                el = int(rec.elapsed)
                lines = [f"⏱  {el // 3600:02d}:{el % 3600 // 60:02d}:{el % 60:02d}"]
                lines += [f"{k:>6} {meter(v)}" for k, v in rec.levels().items()]
                lines += [f"[red]{k} error: {e}[/]" for k, e in rec.errors().items()]
                live.update("\n".join(lines))
                time.sleep(0.125)
    except KeyboardInterrupt:
        pass
    folder = rec.stop()
    svc.repo.ingest(folder)
    console.print(f"[bold]■ Stopped.[/] Saved {rec.elapsed / 60:.1f} min to {folder}")
    if process:
        svc.queue.submit(folder.name, "process", **({"speakers": speakers} if speakers else {}))
        _run_queue(svc)
        _show(svc, folder.name)


@app.command("import")
def import_(
    file: Path = typer.Argument(..., exists=True, dir_okay=False, help="Audio or video file"),
    title: Optional[str] = typer.Option(None, "--title", "-t"),
    process: bool = typer.Option(True),
    speakers: Optional[int] = typer.Option(None, help="Number of speakers, if known"),
) -> None:
    """Import an existing recording (wav/mp3/m4a/mp4/...) as a meeting."""
    from .pipeline.process import import_file

    svc = _services()
    folder = import_file(svc.settings, file, title)
    svc.repo.ingest(folder)
    console.print(f"Imported to {folder}")
    if process:
        svc.queue.submit(folder.name, "process", **({"speakers": speakers} if speakers else {}))
        _run_queue(svc)
        _show(svc, folder.name)


# ---------------------------------------------------------------- processing
@app.command()
def process(
    meeting: str = typer.Argument("last", help="Meeting id, part of it, or 'last'"),
    no_diarize: bool = typer.Option(False, "--no-diarize", help="Skip speaker identification"),
    speakers: Optional[int] = typer.Option(None, help="Number of other speakers, if known"),
    background: bool = typer.Option(False, "--queue", help="Only queue it (for a running worker/app)"),
) -> None:
    """(Re)run transcription, speaker ID and summarization. Resets speaker names."""
    svc = _services()
    mid = _resolve(svc, meeting)
    opts = {k: v for k, v in {"diarize": False if no_diarize else None, "speakers": speakers}.items() if v is not None}
    job = svc.queue.submit(mid, "process", **opts)
    console.print(f"Queued job {job.id}: process {mid}")
    if not background:
        _run_queue(svc)
        _show(svc, mid)


@app.command()
def summarize(
    meeting: str = typer.Argument("last"),
    model: Optional[str] = typer.Option(None, help="Override the Ollama model"),
    template: Optional[str] = typer.Option(None, help="Prompt template name"),
    background: bool = typer.Option(False, "--queue", help="Only queue it"),
) -> None:
    """Re-run only the LLM summary (e.g. with another model or prompt). Keeps done flags."""
    svc = _services()
    mid = _resolve(svc, meeting)
    opts = {k: v for k, v in {"model": model, "template": template}.items() if v}
    job = svc.queue.submit(mid, "summarize", **opts)
    console.print(f"Queued job {job.id}: summarize {mid}")
    if not background:
        _run_queue(svc)
        _show(svc, mid)


@app.command()
def jobs(all_: bool = typer.Option(False, "--all", help="Include finished jobs")) -> None:
    """Show the processing queue."""
    svc = _services()
    t = Table(title="Jobs")
    for c in ("Id", "Kind", "Meeting", "Status", "Progress", "Message", "Created"):
        t.add_column(c)
    for j in svc.queue.jobs(active_only=not all_, limit=50):
        color = {"failed": "red", "done": "green", "running": "yellow", "cancelled": "dim"}.get(j.status, "")
        t.add_row(str(j.id), j.kind, j.meeting_id, f"[{color}]{j.status}[/]" if color else j.status,
                  f"{j.progress:.0%}", (j.message or "")[:40], _fmt_date(j.created_at))
    console.print(t)


@app.command()
def cancel(job_id: int) -> None:
    """Cancel a queued or running job."""
    svc = _services()
    svc.queue.cancel(job_id)
    console.print(f"Job {job_id}: {svc.queue.get(job_id).status} ({svc.queue.get(job_id).message})")


@app.command()
def worker(watch: bool = typer.Option(False, help="Keep running and wait for new jobs")) -> None:
    """Run queued jobs (e.g. ones added with --queue)."""
    svc = _services()
    _run_queue(svc)
    if watch:
        console.print("Waiting for jobs (Ctrl+C to stop)...")
        try:
            while True:
                time.sleep(2)
                _run_queue(svc)
        except KeyboardInterrupt:
            pass


# ---------------------------------------------------------------- library
@app.command("list")
def list_meetings(
    search: Optional[str] = typer.Option(None, "--search", "-s", help="Filter by title/summary/transcript text"),
    status: Optional[str] = typer.Option(None, help="ready, error, recorded, queued..."),
) -> None:
    """List meetings."""
    svc = _services()
    t = Table(title="Meetings")
    for c in ("Meeting", "Title", "Date", "Min", "Status", "Open tasks"):
        t.add_column(c)
    for m in svc.repo.list_meetings(search, status):
        t.add_row(m["id"], m["title"] or "", _fmt_date(m["started_at"]), f"{(m['duration_sec'] or 0) / 60:.0f}",
                  m["status"] or "?", str(m["open_tasks"] or ""))
    console.print(t)


@app.command()
def show(meeting: str = typer.Argument("last"),
         transcript: bool = typer.Option(False, "--transcript", "-T", help="Also print the transcript")) -> None:
    """Show a meeting's summary (and transcript)."""
    svc = _services()
    _show(svc, _resolve(svc, meeting), transcript)


@app.command()
def search(query: str = typer.Argument(..., help="Words to find in any transcript")) -> None:
    """Full-text search across all transcripts."""
    from .llm.summarizer import fmt_ts

    svc = _services()
    from rich.markup import escape

    hits = svc.repo.search(query, mark=("\x02", "\x03"))
    if not hits:
        console.print("No matches.")
    for h in hits:
        snip = escape(h.snippet).replace("\x02", "[bold yellow]").replace("\x03", "[/]")
        console.print(f"[cyan]{h.title}[/] [dim]{_fmt_date(h.started_at)} @ {fmt_ts(h.start)} · {h.meeting_id}[/]\n"
                      f"  [bold]{h.speaker}:[/] {snip}")


@app.command()
def tasks(
    all_: bool = typer.Option(False, "--all", help="Include completed tasks"),
    owner: Optional[str] = typer.Option(None, help="Filter by owner (part of name)"),
    meeting: Optional[str] = typer.Option(None, help="Only this meeting"),
    mine: bool = typer.Option(False, "--mine", help="Only tasks assigned to you"),
) -> None:
    """Action items across all meetings (open ones by default)."""
    svc = _services()
    mid = _resolve(svc, meeting) if meeting else None
    owner = svc.settings.my_name if mine else owner
    t = Table(title="Action items")
    for c in ("Id", "", "Task", "Owner", "Due", "Priority", "Meeting"):
        t.add_column(c, overflow="fold")
    for a in svc.repo.action_items(meeting_id=mid, open_only=not all_, owner=owner):
        t.add_row(str(a["id"]), "✓" if a["done"] else "○", a["task"], a["owner"] or "", a["due"] or "",
                  a["priority"] or "", f"{a['meeting_title']} ({_fmt_date(a['meeting_started_at'])[:10]})")
    console.print(t)
    console.print("[dim]Mark done: meetnotes done <id> [<id>...][/]")


@app.command()
def done(ids: list[int] = typer.Argument(...), undo: bool = typer.Option(False, "--undo", help="Mark as not done")) -> None:
    """Mark action items as done (or not done with --undo)."""
    svc = _services()
    for i in ids:
        svc.repo.set_done(i, not undo)
    console.print(f"{len(ids)} task(s) marked {'open' if undo else 'done'}.")


@app.command()
def speakers(meeting: str = typer.Argument("last")) -> None:
    """List the speakers in a meeting, with talk time."""
    svc = _services()
    mid = _resolve(svc, meeting)
    t = Table(title=f"Speakers · {mid}")
    for c in ("Label", "Name", "Talk time", "Turns"):
        t.add_column(c)
    for s in svc.repo.speakers(mid):
        t.add_row(s["label"], s["name"], f"{s['seconds'] / 60:.1f} min", str(s["turns"]))
    console.print(t)
    console.print('[dim]Rename: meetnotes rename-speaker <meeting> "Speaker 2" "Maria"[/]')


@app.command("rename-speaker")
def rename_speaker(meeting: str, label: str, name: str) -> None:
    """Give a speaker a real name (updates transcript, summary and tasks; no reprocessing)."""
    svc = _services()
    mid = _resolve(svc, meeting)
    labels = {s["label"] for s in svc.repo.speakers(mid)}
    if label not in labels:
        raise typer.BadParameter(f"{label!r} is not a speaker here. Speakers: {', '.join(sorted(labels))}")
    svc.repo.rename_speaker(mid, label, name)
    console.print(f"{label} → [bold]{name}[/]")


@app.command()
def title(meeting: str, new_title: str) -> None:
    """Rename a meeting (won't be overwritten by later summaries)."""
    svc = _services()
    svc.repo.set_title(_resolve(svc, meeting), new_title)
    console.print(f"Title set to [bold]{new_title}[/]")


@app.command()
def delete(meeting: str, yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask for confirmation")) -> None:
    """Delete a meeting, including its audio files."""
    svc = _services()
    mid = _resolve(svc, meeting)
    if not yes and not typer.confirm(f"Delete {mid} and all its files?"):
        raise typer.Abort()
    svc.repo.delete_meeting(mid)
    console.print(f"Deleted {mid}")


@app.command()
def reindex() -> None:
    """Rebuild the database from the meeting folders on disk."""
    svc = _services()
    r = svc.repo.reindex()
    console.print(f"Indexed {r['indexed']} meeting(s); removed {r['removed']} missing.")


@app.command()
def ask(
    question: str = typer.Argument(..., help="e.g. \"What did we decide about the Q3 budget?\""),
    meeting: Optional[str] = typer.Option(None, "--meeting", "-m", help="Only this meeting (id, number or 'last')"),
    days: Optional[int] = typer.Option(None, "--days", help="Only meetings from the last N days"),
) -> None:
    """Ask a question about your meetings (answered locally, with sources)."""
    from .llm.ask import Answer, AskEngine, EmbeddingUnavailable
    from .llm.summarizer import fmt_ts

    svc = _services()
    mid = _resolve(svc, meeting) if meeting else None
    engine = AskEngine(svc.settings, svc.repo)
    answer = None
    try:
        with console.status("Searching…") as st:
            stream = engine.ask(question, meeting_id=mid, days=days, status=lambda m: st.update(m))
            answer = next(stream)
            first = next(stream, "")
        console.print(first, end="")
        for piece in stream:
            console.print(piece, end="")
        console.print()
    except EmbeddingUnavailable as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(1)
    assert isinstance(answer, Answer)
    if answer.sources:
        console.print("\n[dim]Sources:[/]")
        for n, p in enumerate(answer.sources, 1):
            at = f" at {fmt_ts(p.start)}" if p.start is not None else " (summary)"
            console.print(f"[dim]  [{n}] {p.title}, {(p.started_at or '')[:10]}{at}[/]")


@app.command()
def export(
    meeting: str = typer.Argument("last"),
    fmt: str = typer.Option("md", "--format", "-f", help="md, docx or email"),
    output: Optional[Path] = typer.Option(None, "--output", "-o", help="File to write (default: Downloads/Desktop)"),
    no_transcript: bool = typer.Option(False, "--no-transcript", help="Summary and notes only"),
) -> None:
    """Export a meeting as Markdown, Word, or a follow-up email (printed)."""
    from .export import followup_email, load_doc, safe_filename, to_docx, to_markdown

    svc = _services()
    doc = load_doc(svc.repo, _resolve(svc, meeting))
    if fmt == "email":
        sender = "" if svc.settings.my_name == "You" else svc.settings.my_name
        mail = followup_email(doc, sender)
        console.print(f"[bold]Subject:[/] {mail.subject}\n")
        console.print(mail.text, markup=False, highlight=False)
        return
    if fmt not in ("md", "docx"):
        raise typer.BadParameter("format must be md, docx or email")
    if output is None:
        folder = next((p for p in (Path.home() / "Downloads", Path.home() / "Desktop") if p.is_dir()), Path.cwd())
        output = folder / f"{safe_filename(doc.title)}.{fmt}"
    if fmt == "md":
        output.write_text(to_markdown(doc, transcript=not no_transcript), encoding="utf-8")
    else:
        to_docx(doc, output, transcript=not no_transcript)
    console.print(f"Saved [bold]{output}[/]")


@app.command("purge-audio")
def purge_audio(
    days: Optional[int] = typer.Option(None, help="Older than N days (default: the delete_audio_after_days setting)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Only show what would be deleted"),
) -> None:
    """Delete the audio of processed meetings older than N days (transcripts and summaries are kept)."""
    from .retention import purge_old_audio

    svc = _services()
    days = days if days is not None else svc.settings.delete_audio_after_days
    if days <= 0:
        console.print("Set a number of days: --days 30, or `meetnotes set delete_audio_after_days 30`.")
        raise typer.Exit(1)
    freed = purge_old_audio(svc.repo, days, dry_run=dry_run)
    total = sum(b for _, b in freed) / 1e6
    verb = "Would free" if dry_run else "Freed"
    console.print(f"{verb} {total:.0f} MB from {len(freed)} meeting(s) older than {days} days.")


if __name__ == "__main__":
    app()
