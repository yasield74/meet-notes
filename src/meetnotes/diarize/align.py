"""Combine Whisper words with speaker turns, and merge the mic + system tracks."""

from __future__ import annotations

import bisect
from difflib import SequenceMatcher

from pydantic import BaseModel

from ..transcribe.base import Segment, Word
from .pyannote_diarizer import Turn


class Utterance(BaseModel):
    start: float
    end: float
    speaker: str
    text: str


def _speaker_for(start: float, end: float, turns: list[Turn], starts: list[float]) -> str | None:
    """Speaker whose turn overlaps [start, end] most; nearest turn if none overlap."""
    if not turns:
        return None
    best, best_overlap = None, 0.0
    i = max(bisect.bisect_right(starts, start) - 1, 0)
    # walk back a little in case an earlier long turn covers this word
    j = max(i - 3, 0)
    while j < len(turns) and turns[j].start <= end:
        t = turns[j]
        overlap = min(end, t.end) - max(start, t.start)
        if overlap > best_overlap:
            best, best_overlap = t.speaker, overlap
        j += 1
    if best is not None:
        return best
    mid = (start + end) / 2
    nearest = min(turns, key=lambda t: min(abs(mid - t.start), abs(mid - t.end)))
    return nearest.speaker


SENTENCE_END = (".", "?", "!")


def _sentences(words: list[Word], max_gap: float = 1.0) -> list[list[Word]]:
    """Group words into sentences: split after . ? ! or at a pause."""
    out: list[list[Word]] = []
    cur: list[Word] = []
    for w in words:
        if cur and w.start - cur[-1].end > max_gap:
            out.append(cur)
            cur = []
        cur.append(w)
        if w.text.strip().endswith(SENTENCE_END):
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def assign_speakers(segments: list[Segment], turns: list[Turn], by_sentence: bool = True) -> list[Utterance]:
    """Label words with speakers and group them into single-speaker utterances.

    Word timestamps are imprecise right where speakers change, so labeling
    word by word tends to hand the first/last word of a turn to the wrong
    person ("Neither did | I."). With `by_sentence`, each sentence goes to the
    speaker who covers most of its duration.
    """
    turns = sorted(turns, key=lambda t: t.start)
    starts = [t.start for t in turns]
    words = [w for seg in segments for w in (seg.words or [Word(start=seg.start, end=seg.end, text=seg.text)])]
    fallback = {id(w): seg.speaker for seg in segments for w in seg.words}
    labels = [_speaker_for(w.start, w.end, turns, starts) or fallback.get(id(w)) or "Unknown" for w in words]

    if by_sentence:
        idx = 0
        for sent in _sentences(words):
            weights: dict[str, float] = {}
            for k in range(idx, idx + len(sent)):
                w = words[k]
                weights[labels[k]] = weights.get(labels[k], 0.0) + max(w.end - w.start, 0.01)
            winner = max(weights, key=weights.get)
            labels[idx: idx + len(sent)] = [winner] * len(sent)
            idx += len(sent)

    out: list[Utterance] = []
    for w, spk in zip(words, labels):
        if out and out[-1].speaker == spk and w.start - out[-1].end <= PAUSE_SPLIT_SECONDS:
            out[-1].text += w.text
            out[-1].end = w.end
        else:
            out.append(Utterance(start=w.start, end=w.end, speaker=spk, text=w.text))
    for u in out:
        u.text = u.text.strip()
    return [u for u in out if u.text]


def label_all(segments: list[Segment], speaker: str) -> list[Utterance]:
    return [Utterance(start=s.start, end=s.end, speaker=speaker, text=s.text) for s in segments if s.text]


def friendly_speaker_names(utterances: list[Utterance], keep: set[str] = frozenset()) -> dict[str, str]:
    """Map SPEAKER_00-style labels to 'Speaker 1', 'Speaker 2'... in order of first appearance."""
    mapping: dict[str, str] = {}
    n = 0
    for u in sorted(utterances, key=lambda u: u.start):
        if u.speaker in keep or u.speaker in mapping:
            continue
        n += 1
        mapping[u.speaker] = f"Speaker {n}"
    for u in utterances:
        u.speaker = mapping.get(u.speaker, u.speaker)
    return mapping


MAX_WORD_SECONDS = 1.5
PAUSE_SPLIT_SECONDS = 1.5


def _norm(word: str) -> str:
    return "".join(c for c in word.lower() if c.isalnum())


def _segment_from_words(words: list[Word], speaker: str | None = None) -> Segment:
    return Segment(
        start=words[0].start,
        end=words[-1].end,
        text="".join(w.text for w in words).strip(),
        words=words,
        speaker=speaker,
    )


def _speech_fraction(w: Word, regions: list[tuple[float, float]], starts: list[float]) -> float:
    """Fraction of the word's duration that falls inside detected speech."""
    dur = max(w.end - w.start, 1e-3)
    covered = 0.0
    i = max(bisect.bisect_right(starts, w.start) - 1, 0)
    while i < len(regions) and regions[i][0] < w.end:
        covered += max(0.0, min(w.end, regions[i][1]) - max(w.start, regions[i][0]))
        i += 1
    return covered / dur


def normalize_segments(segments: list[Segment], speech: list[tuple[float, float]] | None = None) -> list[Segment]:
    """Fix Whisper word timing and split segments at long pauses.

    After a long silence Whisper often stretches words back to the end of the
    previous speech, so a reply can appear before the question it answers.
    Overly long words are clamped and segments are split at real pauses, so
    turns from the mic and system tracks interleave in the correct order.
    Word order is never changed.

    When voice-activity regions are given, a word just before a pause that lies
    mostly in silence (Whisper's stretched first word of the next sentence) is
    moved over the pause to the start of the following words.
    """
    starts = [r[0] for r in speech] if speech else []
    out: list[Segment] = []
    for seg in segments:
        if not seg.words:
            out.append(seg)
            continue
        words = [w.model_copy() for w in seg.words]
        for w in words:
            if w.end - w.start > MAX_WORD_SECONDS:
                w.start = w.end - 0.6
        groups: list[list[Word]] = [[words[0]]]
        for w in words[1:]:
            if w.start - groups[-1][-1].end > PAUSE_SPLIT_SECONDS:
                groups.append([])
            groups[-1].append(w)
        if speech:
            for k in range(len(groups) - 1):
                prev, nxt = groups[k], groups[k + 1]
                while prev and _speech_fraction(prev[-1], speech, starts) < 0.5:
                    moved = prev.pop()
                    dur = min(moved.end - moved.start, 0.4)
                    moved.end = nxt[0].start
                    moved.start = moved.end - dur
                    nxt.insert(0, moved)
        out.extend(_segment_from_words(g, seg.speaker) for g in groups if g)
    return [s for s in out if s.text]


def remove_echo(mic: list[Segment], system: list[Segment], window: float = 1.0,
                drop_ratio: float = 0.5) -> list[Segment]:
    """Remove the other participants' voices that leaked into the mic.

    Without headphones the mic also hears the speakers, so those words would
    appear twice. A mic word is echo when the same word occurs on the system
    track within `window` seconds. A segment that is mostly echo is dropped
    entirely (its leftovers are usually mis-heard fragments).
    """
    sys_words = sorted(((w.start, _norm(w.text)) for s in system for w in s.words), key=lambda x: x[0])
    sys_starts = [t for t, _ in sys_words]

    def is_echo(w: Word) -> bool:
        n = _norm(w.text)
        if not n:
            return False
        lo = bisect.bisect_left(sys_starts, w.start - window)
        hi = bisect.bisect_right(sys_starts, w.start + window)
        return any(sys_words[k][1] == n for k in range(lo, hi))

    out: list[Segment] = []
    for seg in mic:
        if not seg.words:
            out.append(seg)
            continue
        flags = [is_echo(w) for w in seg.words]
        if sum(flags) / len(flags) >= drop_ratio:
            continue
        run: list[Word] = []
        for w, echo in zip(seg.words, flags):
            if echo:
                if run:
                    out.append(_segment_from_words(run, seg.speaker))
                run = []
            else:
                run.append(w)
        if run:
            out.append(_segment_from_words(run, seg.speaker))
    return [s for s in out if s.text]


def drop_echo(mic: list[Utterance], system: list[Utterance], min_similarity: float = 0.6) -> list[Utterance]:
    """Utterance-level fallback for transcripts without word timestamps."""
    kept = []
    for m in mic:
        echo = False
        for s in system:
            if s.end < m.start - 1.0 or s.start > m.end + 1.0:
                continue
            ratio = SequenceMatcher(None, m.text.lower(), s.text.lower()).ratio()
            if ratio >= min_similarity or (len(m.text) > 8 and m.text.lower() in s.text.lower()):
                echo = True
                break
        if not echo:
            kept.append(m)
    return kept


def merge_consecutive(utterances: list[Utterance], max_gap: float = 1.5) -> list[Utterance]:
    out: list[Utterance] = []
    for u in sorted(utterances, key=lambda u: u.start):
        if out and out[-1].speaker == u.speaker and u.start - out[-1].end <= max_gap:
            out[-1].text = f"{out[-1].text} {u.text}"
            out[-1].end = max(out[-1].end, u.end)
        else:
            out.append(u.model_copy())
    return out
