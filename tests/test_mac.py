"""macOS support that can be checked on any OS: the audiotap protocol (via a fake helper),
target parsing, the mlx-whisper chunking, and hotkey translation."""

import json
import sys
import threading
import time
import types
from pathlib import Path

import numpy as np
import pytest

from meetnotes.audio import mac_capture as mc

FAKE = [sys.executable, "-u", str(Path(__file__).parent / "fake_audiotap.py")]


def test_parse_target():
    assert mc.parse_target(None) is None
    assert mc.parse_target("All system audio") is None
    assert mc.parse_target("Microsoft Teams (com.microsoft.teams2)") == "com.microsoft.teams2"
    assert mc.parse_target("zoom.us (us.zoom.xos)") == "us.zoom.xos"
    assert mc.parse_target("Microsoft Teams") == "Microsoft Teams"
    assert mc.is_virtual_device("BlackHole 2ch")
    assert not mc.is_virtual_device("Microsoft Teams (com.microsoft.teams2)")
    assert not mc.is_virtual_device(None)


def test_list_apps_puts_meeting_apps_first():
    apps = mc.list_apps(FAKE)
    assert [a.name for a in apps] == ["Microsoft Teams", "Google Chrome", "Finder", "Notes"]
    assert apps[0].label == "Microsoft Teams (com.microsoft.teams2)"
    assert mc.parse_target(apps[0].label) == "com.microsoft.teams2"


def test_only_meeting_apps_are_offered(monkeypatch):
    from meetnotes.audio import devices

    monkeypatch.setattr(mc, "helper_command", lambda: FAKE)
    sd = types.SimpleNamespace(query_devices=lambda: [{"name": "BlackHole 2ch", "max_input_channels": 2}])
    teams, chrome = "Microsoft Teams (com.microsoft.teams2)", "Google Chrome (com.google.Chrome)"
    notes = "Notes (com.apple.Notes)"
    assert devices._mac_targets(sd)[0] == [teams, chrome, "BlackHole 2ch"]
    assert devices._mac_targets(sd, saved=notes)[0] == [teams, chrome, notes, "BlackHole 2ch"]
    assert devices._mac_targets(sd, saved="BlackHole")[0] == [teams, chrome, "BlackHole 2ch"]
    assert notes in devices._mac_targets(sd, all_apps=True)[0]


def test_permission_errors(monkeypatch):
    monkeypatch.setenv("FAKE_AUDIOTAP_MODE", "denied")
    assert mc.screen_recording_allowed(FAKE) is False
    monkeypatch.setenv("FAKE_AUDIOTAP_MODE", "permission")
    with pytest.raises(mc.CapturePermissionError, match="Allow screen"):
        mc.list_apps(FAKE)
    src = mc.MacSystemAudioSource(None, command=FAKE)
    with pytest.raises(mc.CapturePermissionError):
        src.start(lambda f: None)
    assert src._proc is None


def test_app_not_running_fails_cleanly():
    src = mc.MacSystemAudioSource("Not Running (not.running)", command=FAKE)
    with pytest.raises(RuntimeError, match="not running"):
        src.start(lambda f: None)


def test_capture_streams_pcm_and_stops(tmp_path, monkeypatch):
    args_file = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_AUDIOTAP_ARGS", str(args_file))
    src = mc.MacSystemAudioSource("Microsoft Teams (com.microsoft.teams2)", command=FAKE)
    got: list[np.ndarray] = []
    lock = threading.Lock()

    def cb(frames):
        with lock:
            got.append(frames)

    src.start(cb)
    time.sleep(0.6)
    src.stop()
    assert src._proc is None
    sent = json.loads(args_file.read_text())
    assert sent[sent.index("--app") + 1] == "com.microsoft.teams2"
    assert "--exclude-pid" in sent
    assert src.name == "com.microsoft.teams2"  # the fake reports the target it was given

    audio = np.concatenate(got)
    assert audio.shape[1] == 2 and audio.dtype == np.float32
    assert len(audio) > 48000 * 0.2
    # the byte stream was split mid-sample by the fake; reassembly must keep a clean sine
    assert np.allclose(audio[:, 0], audio[:, 1])
    assert 0.3 < float(np.sqrt(np.mean(audio**2))) < 0.4  # 0.5 amplitude sine -> RMS 0.354
    assert np.abs(np.diff(audio[:, 0])).max() < 0.05


def test_recorder_writes_mac_system_track(tmp_path, monkeypatch):
    """The fake helper feeding the real TrackWriter: 48 kHz stereo -> 16 kHz mono WAV."""
    import soundfile as sf

    from meetnotes.audio.recorder import TrackWriter

    src = mc.MacSystemAudioSource(None, command=FAKE)
    tw = TrackWriter(src, tmp_path / "system.wav", time.monotonic())
    tw.start()
    time.sleep(1.0)
    tw.stop()
    data, sr = sf.read(str(tmp_path / "system.wav"))
    assert sr == 16000 and data.ndim == 1
    assert 0.8 < len(data) / sr < 2.0
    # continuous tone: no silence padding was needed anywhere except possibly the last moments
    body = data[160:int(sr * 0.8)]
    assert float(np.sqrt(np.mean(body ** 2))) > 0.3


def test_speech_windows():
    from meetnotes.transcribe.mlx_backend import speech_windows

    regions = [(1.0, 3.0), (3.5, 6.0), (20.0, 25.0), (25.5, 30.0)]
    assert speech_windows(regions, 40.0) == [(0.8, 6.2), (19.8, 30.2)]
    # never longer than the window limit
    long = [(i * 10.0, i * 10.0 + 9.5) for i in range(60)]
    wins = speech_windows(long, 600.0, max_window=100.0)
    assert all(e - s <= 100.0 + 0.4 for s, e in wins) and len(wins) >= 6
    assert speech_windows([], 10.0) == []
    assert speech_windows([(0.05, 9.95)], 10.0) == [(0.0, 10.0)]


def test_mlx_transcriber_offsets_and_progress(monkeypatch):
    """Runs MlxWhisperTranscriber against a fake mlx_whisper module."""
    calls = []

    def fake_transcribe(audio, path_or_hf_repo, language, word_timestamps, initial_prompt,
                        condition_on_previous_text, verbose, hallucination_silence_threshold=None):
        calls.append((len(audio), path_or_hf_repo, hallucination_silence_threshold))
        return {"segments": [
            {"start": 0.5, "end": 1.5, "text": " hello there ",
             "words": [{"start": 0.5, "end": 1.0, "word": " hello", "probability": 0.9},
                       {"start": 1.0, "end": 1.5, "word": " there"}]},
            {"start": 1.6, "end": 1.7, "text": "  ", "words": []},
        ]}

    monkeypatch.setitem(sys.modules, "mlx_whisper", types.SimpleNamespace(transcribe=fake_transcribe))
    import meetnotes.audio.io as io
    import meetnotes.transcribe.mlx_backend as mb
    from meetnotes.config import Settings

    monkeypatch.setattr(io, "speech_regions", lambda audio: [(2.0, 4.0), (30.0, 33.0)])
    t = mb.MlxWhisperTranscriber(Settings(whisper_model="large-v3-turbo"))
    progress = []
    segs = t.transcribe(np.zeros(16000 * 40, dtype=np.float32), progress=progress.append)

    assert [c[1] for c in calls] == ["mlx-community/whisper-large-v3-turbo"] * 2
    assert calls[0][2] == 2.0
    assert [round(s.start, 2) for s in segs] == [2.3, 30.3]       # window start (minus pad) added
    assert segs[0].text == "hello there" and len(segs) == 2       # empty segments dropped
    assert round(segs[1].words[0].start, 2) == 30.3
    assert progress[-1] == 1.0 and progress == sorted(progress)
    t.unload()


def test_mac_hotkey_translation():
    from meetnotes.ui.hotkey import _MAC_CMD, _MAC_CONTROL, _MAC_OPTION, _MAC_SHIFT, _to_mac

    assert _to_mac("Ctrl+Alt+R") == (_MAC_CMD | _MAC_OPTION, 0x0F)   # ⌘⌥R
    assert _to_mac("Meta+Shift+M") == (_MAC_CONTROL | _MAC_SHIFT, 0x2E)
    assert _to_mac("Ctrl+F5") == (_MAC_CMD, 0x60)
    assert _to_mac("Ctrl+1") == (_MAC_CMD, 0x12)
    assert _to_mac("Ctrl+Space") is None
    assert _to_mac("") is None
