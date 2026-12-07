import json
from pathlib import Path

import pytest

from meetnotes.config import Settings
from meetnotes.diarize.align import Utterance
from meetnotes.llm.schema import ActionItem, MeetingSummary
from meetnotes.pipeline.queue import JobQueue
from meetnotes.storage.db import Database
from meetnotes.storage.repository import Repository


def make_meeting(meetings_dir: Path, name: str, *, title="Weekly sync", started="2026-12-01T10:00:00",
                 utterances=None, summary: MeetingSummary | None = None) -> Path:
    d = meetings_dir / name
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"title": title, "started_at": started, "status": "ready",
                                             "duration_sec": 600}))
    utterances = utterances if utterances is not None else [
        Utterance(start=0, end=4, speaker="You", text="Let's talk about the budget for Kubernetes."),
        Utterance(start=5, end=9, speaker="Speaker 1", text="I will send the budget report on Friday."),
        Utterance(start=10, end=12, speaker="Speaker 2", text="Speaker 1 should also check the invoices."),
    ]
    (d / "transcript.json").write_text(json.dumps([u.model_dump() for u in utterances]))
    summary = summary or MeetingSummary(
        title=title, tldr="Budget discussion.",
        action_items=[
            ActionItem(task="Send the budget report", owner="Speaker 1", due="Friday", timestamp="00:00:05"),
            ActionItem(task="Check the invoices", owner="Speaker 1"),
            ActionItem(task="Book the meeting room", owner="You"),
        ],
    )
    (d / "summary.json").write_text(summary.model_dump_json())
    return d


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(data_dir=tmp_path)


@pytest.fixture
def repo(settings) -> Repository:
    settings.meetings_dir.mkdir(parents=True, exist_ok=True)
    return Repository(Database(settings.data_dir / "test.db"), settings.meetings_dir)


@pytest.fixture
def queue_factory(settings, repo):
    def make(runner):
        return JobQueue(settings, repo, runner=runner)

    return make
