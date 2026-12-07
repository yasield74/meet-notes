"""Backend pieces added for the desktop app (no Qt needed except where noted)."""

import json
import os
import time

import numpy as np
import pytest
import soundfile as sf
from conftest import make_meeting

from meetnotes.audio.devices import find, level_to_meter
from meetnotes.audio.recorder import recover_interrupted


def test_level_to_meter_scale():
    assert level_to_meter(0) == 0
    assert level_to_meter(1.0) == 1.0
    assert level_to_meter(0.001) == pytest.approx(0.0, abs=1e-9)  # -60 dBFS
    assert level_to_meter(0.0316) == pytest.approx(0.5, abs=0.01)  # -30 dBFS


def test_find_device_by_saved_substring():
    names = ["SteelSeries Sonar - Chat (Virtual) [Loopback]", "Headphones (Arctis Nova Elite) [Loopback]"]
    assert find(names, "Sonar - Chat") == names[0]
    assert find(names, names[1]) == names[1]
    assert find(names, "Unplugged headset") is None
    assert find(names, None) is None


def test_recover_interrupted_recording(tmp_path):
    d = tmp_path / "2026-12-06_100000_crashed"
    d.mkdir()
    sf.write(d / "mic.wav", np.zeros(16000 * 3, dtype=np.float32), 16000)
    (d / "meta.json").write_text(json.dumps({"title": "x", "status": "recording"}))
    old = time.time() - 60
    os.utime(d / "mic.wav", (old, old))
    live = tmp_path / "2026-12-06_110000_live"  # still being written: left alone
    live.mkdir()
    sf.write(live / "mic.wav", np.zeros(1600, dtype=np.float32), 16000)
    (live / "meta.json").write_text(json.dumps({"status": "recording"}))

    assert recover_interrupted(tmp_path) == [d]
    meta = json.loads((d / "meta.json").read_text())
    assert meta["status"] == "recorded" and meta["duration_sec"] == 3.0 and meta["interrupted"]
    assert json.loads((live / "meta.json").read_text())["status"] == "recording"


def test_requeue_own_running_job(repo, queue_factory):
    make_meeting(repo.meetings_dir, "m1")
    repo.ingest_new()
    q = queue_factory(lambda *a: None)
    job = q.submit("m1", "summarize")
    assert q._claim().id == job.id
    assert q.requeue_own() == 1
    assert q.get(job.id).status == "queued"


def test_config_folder_defines_data_dir(tmp_path, monkeypatch):
    from meetnotes.config import Settings, load_settings

    moved = tmp_path / "moved"
    moved.mkdir()
    Settings(data_dir=tmp_path / "old-location", my_name="Ana").model_copy(update={"data_dir": moved}).save()
    cfg = json.loads((moved / "config.json").read_text())
    cfg["data_dir"] = str(tmp_path / "old-location")  # stale path, as after moving the folder
    (moved / "config.json").write_text(json.dumps(cfg))
    monkeypatch.setenv("MEETNOTES_HOME", str(moved))
    s = load_settings()
    assert s.data_dir == moved and s.my_name == "Ana"


def test_hotkey_parsing():
    pytest.importorskip("PySide6")
    from meetnotes.ui.hotkey import MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, _to_win

    assert _to_win("Ctrl+Alt+R") == (MOD_NOREPEAT | MOD_CONTROL | MOD_ALT, ord("R"))
    assert _to_win("Ctrl+Shift+F9") == (MOD_NOREPEAT | MOD_CONTROL | MOD_SHIFT, 0x78)
    assert _to_win("") is None
    assert _to_win("Ctrl+Space") is None


def test_short_device_names():
    pytest.importorskip("PySide6")
    from meetnotes.ui.devices_widget import _short

    assert _short("SteelSeries Sonar - Chat (SteelSeries Sonar Virtual Audio Device) [Loopback]") == \
        "SteelSeries Sonar - Chat"
    assert _short("Headphones (Arctis Nova Elite) [Loopback]") == "Headphones (Arctis Nova Elite)"
