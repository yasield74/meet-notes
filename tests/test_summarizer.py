from meetnotes.config import Settings
from meetnotes.diarize.align import Utterance
from meetnotes.llm.schema import ActionItem, MeetingSummary, to_markdown
from meetnotes.llm.summarizer import Summarizer, chunk_utterances, fmt_ts, transcript_text


def utts(n: int, every: float = 10.0) -> list[Utterance]:
    return [Utterance(start=i * every, end=i * every + 5, speaker="You", text="word " * 20) for i in range(n)]


def test_fmt_ts():
    assert fmt_ts(3725.9) == "01:02:05"


def test_transcript_text_format():
    assert transcript_text(utts(1)).startswith("[00:00:00] You: word")


def test_chunking_respects_chars_and_time():
    chunks = chunk_utterances(utts(100), max_chars=10_000, max_seconds=300)
    assert sum(len(c) for c in chunks) == 100
    for c in chunks:
        assert c[-1].start - c[0].start <= 300
    assert len(chunks) == 4  # 100 utterances * 10 s / 300 s


def test_num_ctx_scales_with_input_and_is_capped(tmp_path):
    s = Settings(data_dir=tmp_path, llm_max_ctx=24576)
    summ = Summarizer.__new__(Summarizer)
    summ.settings = s
    assert summ._num_ctx(1000) == 8192
    assert summ._num_ctx(40_000) == 20480
    assert summ._num_ctx(10_000_000) == 24576


def test_long_meeting_uses_map_reduce(tmp_path):
    s = Settings(data_dir=tmp_path, llm_max_ctx=8192, chunk_minutes=10)
    calls = []

    class FakeSummarizer(Summarizer):
        def __init__(self, settings):
            self.settings = settings

        def _chat(self, system, user):
            calls.append(user[:40])
            return MeetingSummary(title="t", tldr="x")

    FakeSummarizer(s).summarize(utts(400))  # ~66 min, far beyond 8k tokens
    assert len(calls) > 2
    assert calls[0].startswith("This is part 1 of")
    assert calls[-1].startswith("[")  # merge step receives JSON list


def test_markdown_render():
    md = to_markdown(
        MeetingSummary(
            title="Launch sync",
            tldr="We planned.",
            decisions=["Ship Friday"],
            action_items=[ActionItem(task="Send report", owner="Sarah", due="Thursday", timestamp="00:00:28")],
        )
    )
    assert "# Launch sync" in md
    assert "- [ ] Send report (**Sarah**, due Thursday) `[00:00:28]`" in md
