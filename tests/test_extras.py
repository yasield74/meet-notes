"""Phase 5: meeting detection, Ask (retrieval), export and audio retention."""

import re
import types
import zipfile
from datetime import datetime

import numpy as np
import pytest
from conftest import make_meeting

from meetnotes.config import DEFAULT_DETECT_APPS
from meetnotes.detect.meeting_watcher import MeetingWatcher, friendly_name, matches
from meetnotes.diarize.align import Utterance


# ---------------------------------------------------------------- detection
@pytest.mark.parametrize("key,expected,name", [
    ("MSTeams_8wekyb3d8bbwe", True, "Microsoft Teams"),
    ("C:#Users#x#AppData#Local#Microsoft#Teams#current#Teams.exe", True, "Microsoft Teams"),
    ("C:#Program Files#Google#Chrome#Application#chrome.exe", True, "Google Chrome"),
    ("C:#x#Zoom#bin#Zoom.exe", True, "Zoom"),
    ("zoom.us", True, "Zoom"),
    ("C:#Users#x#AppData#Local#Discord#app-1.0#Discord.exe", False, "Discord"),
    ("E:#SteamLibrary#steamapps#common#dota 2 beta#game#bin#win64#dota2.exe", False, "dota2"),
    ("C:#Windows#SystemApps#SearchHost.exe", False, "SearchHost"),        # 'arc' inside 'search'
    ("C:#Program Files#SomethingArc#tool.exe", False, "tool"),            # pattern only in the folder
    ("5319275A.WhatsAppDesktop_cv1g1gvanyjgm", False, None),
])
def test_app_matching(key, expected, name):
    assert matches(key, DEFAULT_DETECT_APPS) is expected
    if name:
        assert friendly_name(key) == name


def test_watcher_events():
    state = {"now": ["MSTeams_8wekyb3d8bbwe"]}
    w = MeetingWatcher(lambda: list(state["now"]))
    assert w.poll() == ([], [])                       # already in a call at startup: no prompt
    state["now"] = []
    started, ended = w.poll()
    assert started == [] and [u.name for u in ended] == ["Microsoft Teams"]
    state["now"] = ["C:#x#Zoom.exe"]
    started, ended = w.poll()
    assert [u.name for u in started] == ["Zoom"] and ended == []
    assert w.poll() == ([], [])                       # no repeat while it stays active
    w.probe = lambda: (_ for _ in ()).throw(OSError("registry gone"))
    assert w.poll() == ([], [])                       # probe failures are ignored
    w.reset()
    w.probe = lambda: ["C:#x#Zoom.exe"]
    assert w.poll() == ([], [])                       # after a reset it primes again


# ---------------------------------------------------------------- ask
from meetnotes.llm.ask import AskEngine, keyword_query, make_passages  # noqa: E402


def test_passages_cover_everything_with_overlap():
    utts = [Utterance(start=i * 10, end=i * 10 + 8, speaker="A", text=f"sentence {i}") for i in range(30)]
    ps = make_passages(utts, seconds=60)
    assert ps[0][0] == 0 and ps[-1][1] == 298
    assert all(s2 <= e1 for (_, e1, _), (s2, _, _) in zip(ps, ps[1:]))   # neighbours overlap
    text = "\n".join(p[2] for p in ps)
    assert all(f"sentence {i}\n" in text + "\n" for i in range(30))
    assert make_passages([]) == []


def test_keyword_query_drops_stopwords():
    assert keyword_query("What did we decide about the Q3 budget?") == '"budget"* OR "decide"* OR "q3"*'
    assert keyword_query("what was it?") is None


class FakeOllama:
    """Bag-of-words embeddings (so word overlap = similarity) and a canned streamed answer."""

    def __init__(self):
        self.chats = []

    def embed(self, model, input):
        vecs = []
        for text in input:
            v = np.zeros(256, dtype=np.float32)
            for w in re.findall(r"[a-z]+", text.lower().split(":", 1)[-1]):
                v[hash(w) % 256] += 1
            vecs.append(v)
        return types.SimpleNamespace(embeddings=vecs)

    def chat(self, model, messages, stream, options, think):
        self.chats.append(messages)
        for piece in ["Sarah sends ", "the report [1]."]:
            yield types.SimpleNamespace(message=types.SimpleNamespace(content=piece))


def test_ask_indexes_lazily_and_cites(settings, repo):
    make_meeting(settings.meetings_dir, "2026-12-01_a", title="Budget sync", utterances=[
        Utterance(start=0, end=5, speaker="You", text="Who sends the load test report?"),
        Utterance(start=6, end=9, speaker="Speaker 1", text="I will send the load test report on Thursday."),
    ])
    make_meeting(settings.meetings_dir, "2026-12-02_b", title="Design review", started="2026-12-02T10:00:00",
                 utterances=[Utterance(start=0, end=5, speaker="Speaker 1", text="The new logo colors look great.")])
    repo.reindex()
    repo.rename_speaker("2026-12-01_a", "Speaker 1", "Sarah")
    fake = FakeOllama()
    eng = AskEngine(settings, repo, client=fake)
    assert sorted(eng.stale_meetings()) == ["2026-12-01_a", "2026-12-02_b"]

    items = list(eng.ask("When is the load test report due?", status=lambda m: None))
    answer, text = items[0], "".join(items[1:])
    assert text == "Sarah sends the report [1]." == answer.text
    assert eng.stale_meetings() == []
    assert answer.sources[0].meeting_id == "2026-12-01_a"
    context = fake.chats[0][-1]["content"]
    assert "Sarah: I will send the load test report" in context    # names applied
    assert "Budget sync" in context

    # renaming a speaker makes that meeting stale again
    repo.rename_speaker("2026-12-02_b", "Speaker 1", "Mark")
    assert eng.stale_meetings() == ["2026-12-02_b"]

    # scoped to one short meeting: the whole meeting is used
    list(eng.ask("logo?", meeting_id="2026-12-02_b"))
    assert "Mark: The new logo colors" in fake.chats[-1][-1]["content"]
    assert "load test" not in fake.chats[-1][-1]["content"]

    # date scope excludes older meetings
    hits = eng.retrieve("load test report", since=datetime(2026, 12, 2))
    assert all(p.meeting_id == "2026-12-02_b" for p in hits)


def test_ask_without_matches(settings, repo):
    fake = FakeOllama()
    eng = AskEngine(settings, repo, client=fake)
    items = list(eng.ask("anything?"))
    assert "couldn't find" in "".join(items[1:]) and not fake.chats


# ---------------------------------------------------------------- export
from meetnotes.export import followup_email, load_doc, safe_filename, to_docx, to_markdown  # noqa: E402


def test_exports(settings, repo, tmp_path):
    make_meeting(settings.meetings_dir, "2026-12-01_a")
    repo.reindex()
    repo.rename_speaker("2026-12-01_a", "Speaker 1", "Sarah")
    first = repo.action_items(meeting_id="2026-12-01_a")[0]
    repo.set_done(first["id"])
    repo.set_notes("2026-12-01_a", "Remember the invoices")
    doc = load_doc(repo, "2026-12-01_a")
    assert doc.participants == ["You", "Sarah", "1 other"]
    assert doc.when.startswith("Tuesday, December 1, 2026 · 10:00")

    md = to_markdown(doc)
    assert "- [x] Send the budget report (Sarah, due Friday) `[00:00:05]`" in md
    assert "- [ ] Check the invoices (Sarah)" in md
    assert "## My notes\nRemember the invoices" in md
    assert "**[00:00:05] Sarah:** I will send the budget report" in md
    assert "Transcript" not in to_markdown(doc, transcript=False)

    path = to_docx(doc, tmp_path / "m.docx")
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8")
    assert "Send the budget report" in xml and "Sarah" in xml and "Remember the invoices" in xml

    mail = followup_email(doc, "Yasiel")
    assert mail.subject == "Follow-up: Weekly sync (2026-12-01)"
    assert "Send the budget report" not in mail.text          # done items are left out
    assert "• Check the invoices (Sarah)" in mail.text and mail.text.endswith("Thanks,\nYasiel")
    assert "<li>Check the invoices (Sarah)</li>" in mail.html
    assert mail.mailto().startswith("mailto:?subject=Follow-up%3A%20Weekly%20sync")
    assert safe_filename('Q3: "plan"/review?') == "Q3 planreview"


# ---------------------------------------------------------------- retention
def test_purge_old_audio(settings, repo):
    from meetnotes.pipeline.process import read_meta
    from meetnotes.retention import purge_old_audio

    old = make_meeting(settings.meetings_dir, "2026-10-01_old", started="2026-10-01T10:00:00")
    new = make_meeting(settings.meetings_dir, "2026-12-05_new", started="2026-12-05T10:00:00")
    pending = make_meeting(settings.meetings_dir, "2026-09-01_pending", started="2026-09-01T10:00:00")
    for d in (old, new, pending):
        (d / "mic.wav").write_bytes(b"x" * 1000)
        (d / "system.wav").write_bytes(b"x" * 500)
    meta = (pending / "meta.json").read_text().replace('"ready"', '"error"')
    (pending / "meta.json").write_text(meta)
    repo.reindex()
    now = datetime(2026, 12, 7)

    assert purge_old_audio(repo, 0, now) == []
    assert purge_old_audio(repo, 30, now, dry_run=True) == [("2026-10-01_old", 1500)]
    assert (old / "mic.wav").exists()
    assert purge_old_audio(repo, 30, now) == [("2026-10-01_old", 1500)]
    assert not (old / "mic.wav").exists() and (old / "transcript.json").exists()
    assert read_meta(old).get("audio_deleted")
    assert (new / "mic.wav").exists() and (pending / "mic.wav").exists()   # too new / not finished
    assert purge_old_audio(repo, 30, now) == []
