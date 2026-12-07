import json

import pytest
from conftest import make_meeting

from meetnotes.llm.schema import ActionItem, MeetingSummary


def test_ingest_and_list(repo):
    make_meeting(repo.meetings_dir, "2026-12-01_100000_sync")
    make_meeting(repo.meetings_dir, "2026-12-02_100000_later", title="Later one", started="2026-12-02T10:00:00")
    assert repo.ingest_new() == 2
    assert repo.ingest_new() == 0
    ms = repo.list_meetings()
    assert [m["id"] for m in ms] == ["2026-12-02_100000_later", "2026-12-01_100000_sync"]  # newest first
    assert ms[0]["open_tasks"] == 3
    assert ms[0]["tldr"] == "Budget discussion."


def test_resolve(repo):
    make_meeting(repo.meetings_dir, "2026-12-01_100000_sync")
    make_meeting(repo.meetings_dir, "2026-12-02_100000_later", started="2026-12-02T10:00:00")
    repo.ingest_new()
    assert repo.resolve("last") == "2026-12-02_100000_later"
    assert repo.resolve("sync") == "2026-12-01_100000_sync"
    with pytest.raises(KeyError):
        repo.resolve("2026-12")  # ambiguous


def test_full_text_search(repo):
    make_meeting(repo.meetings_dir, "m1")
    repo.ingest_new()
    hits = repo.search("budget report")
    assert len(hits) == 1 and hits[0].speaker == "Speaker 1" and hits[0].start == 5
    assert "[budget]" in hits[0].snippet
    assert repo.search("kube")[0].speaker == "You"  # prefix match
    assert repo.search('weird "quotes" AND (') == []  # never raises on FTS syntax
    assert [m["id"] for m in repo.list_meetings(query="invoices")] == ["m1"]


def test_done_flags_survive_resummarize(repo):
    d = make_meeting(repo.meetings_dir, "m1")
    repo.ingest(d)
    items = {a["task"]: a for a in repo.action_items(meeting_id="m1")}
    repo.set_done(items["Send the budget report"]["id"])

    # new summary: same task slightly reworded, one task removed, one added
    new = MeetingSummary(title="t", tldr="x", action_items=[
        ActionItem(task="Send the budget report.", owner="Speaker 1"),
        ActionItem(task="Order new laptops", owner="You"),
    ])
    (d / "summary.json").write_text(new.model_dump_json())
    repo.ingest(d)
    after = {a["task"]: a["done"] for a in repo.action_items(meeting_id="m1")}
    assert after == {"Send the budget report.": 1, "Order new laptops": 0}
    assert [a["task"] for a in repo.action_items(open_only=True)] == ["Order new laptops"]


def test_rename_speaker_updates_everything(repo):
    d = make_meeting(repo.meetings_dir, "m1")
    repo.ingest(d)
    repo.rename_speaker("m1", "Speaker 1", "Maria")

    assert json.loads((d / "speakers.json").read_text()) == {"Speaker 1": "Maria"}
    assert [u.speaker for u in repo.transcript("m1")] == ["You", "Maria", "Speaker 2"]
    assert {a["owner"] for a in repo.action_items(meeting_id="m1")} == {"Maria", "You"}
    assert "**Maria**" in (d / "summary.md").read_text(encoding="utf-8")
    assert "**[00:00:05] Maria:**" in (d / "transcript.md").read_text(encoding="utf-8")
    assert repo.action_items(owner="mar")[0]["owner"] == "Maria"
    assert repo.search("invoices")[0].speaker == "Speaker 2"

    repo.rename_speaker("m1", "Speaker 1", "")  # clearing restores the label
    assert not (d / "speakers.json").exists()
    assert repo.transcript("m1")[1].speaker == "Speaker 1"


def test_names_survive_reindex(repo):
    d = make_meeting(repo.meetings_dir, "m1")
    repo.ingest(d)
    repo.rename_speaker("m1", "Speaker 2", "Ana")
    repo.db.close()
    (repo.db.path).unlink()  # lose the database entirely
    from meetnotes.storage.db import Database

    repo.db = Database(repo.db.path)
    repo.reindex()
    assert repo.speaker_names("m1") == {"Speaker 2": "Ana"}


def test_title_and_notes(repo):
    d = make_meeting(repo.meetings_dir, "m1")
    repo.ingest(d)
    repo.set_title("m1", "Budget Q1")
    repo.set_notes("m1", "remember the invoices")
    repo.ingest(d)  # re-ingest keeps both (they're in meta.json)
    m = repo.get_meeting("m1")
    assert (m["title"], m["notes"]) == ("Budget Q1", "remember the invoices")
    assert json.loads((d / "meta.json").read_text())["title_locked"] is True


def test_reindex_removes_deleted_folders_and_delete(repo):
    make_meeting(repo.meetings_dir, "m1")
    d2 = make_meeting(repo.meetings_dir, "m2")
    repo.ingest_new()
    import shutil

    shutil.rmtree(d2)
    assert repo.reindex() == {"indexed": 1, "removed": 1}
    repo.delete_meeting("m1")
    assert repo.list_meetings() == [] and not (repo.meetings_dir / "m1").exists()
    assert repo.search("budget") == []


def test_meeting_without_transcript(repo):
    d = repo.meetings_dir / "rec"
    d.mkdir()
    (d / "meta.json").write_text(json.dumps({"title": "Untitled meeting", "status": "recorded"}))
    repo.ingest(d)
    m = repo.get_meeting("rec")
    assert m["status"] == "recorded" and m["open_tasks"] == 0
    assert repo.summary("rec") is None and repo.transcript("rec") == []


def test_apply_names_respects_word_boundaries():
    from meetnotes.speakers import apply_names

    names = {"Speaker 1": "Maria", "Speaker 10": "Leo"}
    assert apply_names("Speaker 1 and Speaker 10 met Speaker 11.", names) == "Maria and Leo met Speaker 11."


def test_done_flag_matches_across_speaker_rename(repo):
    d = make_meeting(repo.meetings_dir, "m1", summary=MeetingSummary(title="t", tldr="x", action_items=[
        ActionItem(task="Speaker 1 will send the budget report to the finance team", owner="Speaker 1")]))
    repo.ingest(d)
    repo.set_done(repo.action_items(meeting_id="m1")[0]["id"])
    repo.rename_speaker("m1", "Speaker 1", "Maximiliana")
    # re-summarized after the rename: the LLM now writes the real name
    (d / "summary.json").write_text(MeetingSummary(title="t", tldr="x", action_items=[
        ActionItem(task="Maximiliana will send the budget report to the finance team", owner="Maximiliana")
    ]).model_dump_json())
    repo.ingest(d)
    assert repo.action_items(meeting_id="m1")[0]["done"] == 1


def test_task_matching_rules():
    from meetnotes.storage.repository import _norm_task as n, _same_task

    assert _same_task(n("Send the load test report"), n("Sarah to send load test report by Thursday afternoon."),
                      "Sarah", "Sarah")
    assert not _same_task(n("Send the load test report"), n("Send the load test report"), "Sarah", "Mark")
    assert not _same_task(n("Send the report"), n("Send the budget report"), None, None)  # too few words to tell
    assert not _same_task(n("Update the Figma file"), n("Update the roadmap document"), None, None)


def test_null_strings_become_none():
    from meetnotes.llm.schema import ActionItem

    a = ActionItem.model_validate({"task": "x", "owner": "null", "due": "N/A", "timestamp": ""})
    assert (a.owner, a.due, a.timestamp) == (None, None, None)


def test_task_ids_are_never_reused(repo):
    d = make_meeting(repo.meetings_dir, "m1")
    repo.ingest(d)
    first = {a["id"] for a in repo.action_items()}
    repo.ingest(d)  # re-summarize replaces the rows
    assert first.isdisjoint({a["id"] for a in repo.action_items()})
