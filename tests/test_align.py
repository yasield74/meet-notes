from meetnotes.diarize.align import (
    Utterance,
    assign_speakers,
    friendly_speaker_names,
    merge_consecutive,
    normalize_segments,
    remove_echo,
)
from meetnotes.diarize.pyannote_diarizer import Turn
from meetnotes.transcribe.base import Segment, Word


def seg(*words: tuple[str, float, float], speaker=None) -> Segment:
    ws = [Word(text=f" {t}", start=s, end=e) for t, s, e in words]
    return Segment(start=ws[0].start, end=ws[-1].end, text="".join(w.text for w in ws).strip(), words=ws, speaker=speaker)


def test_assign_speakers_splits_segment_on_speaker_change():
    s = seg(("hello", 0.0, 0.5), ("there.", 0.5, 1.0), ("hi", 1.2, 1.5), ("back", 1.5, 2.0))
    turns = [Turn(0.0, 1.1, "A"), Turn(1.1, 2.5, "B")]
    out = assign_speakers([s], turns)
    assert [(u.speaker, u.text) for u in out] == [("A", "hello there."), ("B", "hi back")]


def test_assign_speakers_keeps_sentence_with_its_majority_speaker():
    # Real case: "Neither did I." where Whisper's "I." spilled into the next turn,
    # even across Whisper segment boundaries.
    s1 = seg(("Neither", 9.9, 10.2), ("did", 10.2, 10.5))
    s2 = seg(("I.", 10.6, 10.9), ("Okay,", 11.0, 11.4), ("I", 11.4, 11.5), ("thought.", 11.5, 12.0))
    turns = [Turn(9.9, 10.55, "B"), Turn(10.55, 14.7, "A")]
    out = assign_speakers([s1, s2], turns)
    assert [(u.speaker, u.text) for u in out] == [("B", "Neither did I."), ("A", "Okay, I thought.")]


def test_assign_speakers_uses_nearest_turn_when_no_overlap():
    s = seg(("late", 5.0, 5.4))
    out = assign_speakers([s], [Turn(0.0, 1.0, "A"), Turn(4.0, 4.8, "B")])
    assert out[0].speaker == "B"


def test_normalize_splits_on_pause_and_moves_stretched_word():
    # Whisper put "the" at 55-56 (in silence); real speech resumes at 66.3
    s = seg(("the", 55.0, 56.0), ("main", 66.4, 66.6), ("risk", 66.6, 66.9))
    speech = [(52.1, 55.3), (66.2, 68.4)]
    out = normalize_segments([s], speech)
    assert len(out) == 1
    assert out[0].text == "the main risk"
    assert 65.9 <= out[0].start < 66.4


def test_normalize_keeps_word_order_and_clamps_long_words():
    s = seg(("a", 0.0, 0.2), ("stretched", 0.3, 4.0), ("b", 4.1, 4.3))
    out = normalize_segments([s])
    assert [w.text.strip() for s_ in out for w in s_.words] == ["a", "stretched", "b"]
    assert all(w.end - w.start <= 1.5 for s_ in out for w in s_.words)


def test_remove_echo_drops_leaked_words_and_mostly_echo_segments():
    system = [seg(("agreed", 50.6, 51.3), ("i", 51.7, 52.0), ("will", 52.0, 52.3))]
    mic = [
        seg(("agreed", 50.7, 51.2)),                                  # pure echo
        seg(("by", 72.1, 72.3), ("good", 73.0, 73.3), ("point", 73.3, 73.6)),  # partial echo
    ]
    system.append(seg(("by", 72.0, 72.3), ("a", 72.3, 72.4), ("week", 72.4, 72.8)))
    out = remove_echo(mic, system)
    assert [s.text for s in out] == ["good point"]


def test_remove_echo_keeps_my_own_speech():
    system = [seg(("until", 18.0, 18.3), ("thursday", 18.3, 18.8))]
    mic = [seg(("thursday", 22.0, 22.4), ("works", 22.4, 22.7))]
    assert [s.text for s in remove_echo(mic, system)] == ["thursday works"]


def test_friendly_names_and_merge():
    us = [
        Utterance(start=0, end=1, speaker="SPEAKER_03", text="a"),
        Utterance(start=1.2, end=2, speaker="SPEAKER_03", text="b"),
        Utterance(start=3, end=4, speaker="You", text="c"),
        Utterance(start=5, end=6, speaker="SPEAKER_01", text="d"),
    ]
    friendly_speaker_names(us, keep={"You"})
    merged = merge_consecutive(us)
    assert [(u.speaker, u.text) for u in merged] == [("Speaker 1", "a b"), ("You", "c"), ("Speaker 2", "d")]
