import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from meetnotes import setup_check as sc
from meetnotes.config import Settings


class _FakeOllama(BaseHTTPRequestHandler):
    models = ["qwen3:14b", "nomic-embed-text:latest"]

    def log_message(self, *a):
        pass

    def _json(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/version":
            self._json({"version": "0.0.0"})
        elif self.path == "/api/tags":
            self._json({"models": [{"name": m} for m in self.models]})
        else:
            self.send_error(404)

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        if req["model"] == "bad":
            self.wfile.write(b'{"error": "pull model manifest: file does not exist"}\n')
            return
        for ev in ({"status": "pulling manifest"}, {"status": "pulling", "total": 100, "completed": 40},
                   {"status": "pulling", "total": 100, "completed": 100}, {"status": "success"}):
            self.wfile.write(json.dumps(ev).encode() + b"\n")


@pytest.fixture
def host():
    srv = HTTPServer(("127.0.0.1", 0), _FakeOllama)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_running(host):
    assert sc.ollama_running(host)
    assert not sc.ollama_running("http://127.0.0.1:9", timeout=0.5)


def test_has_model(host):
    assert sc.has_model(host, "qwen3:14b")
    assert sc.has_model(host, "nomic-embed-text")          # ":latest" is implied
    assert not sc.has_model(host, "qwen3:8b")


def test_pull_reports_progress(host):
    seen = []
    sc.pull_model(host, "qwen3:8b", lambda t, f: seen.append(f), lambda: False)
    assert 0.4 in seen and 1.0 in seen


def test_pull_error_and_cancel(host):
    with pytest.raises(RuntimeError, match="does not exist"):
        sc.pull_model(host, "bad", lambda t, f: None, lambda: False)
    with pytest.raises(sc.Aborted):
        sc.pull_model(host, "qwen3:8b", lambda t, f: None, lambda: True)


def test_speaker_model_ready_with_token(tmp_path, monkeypatch):
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.delenv("HUGGINGFACE_TOKEN", raising=False)
    s = Settings(data_dir=tmp_path, diarization_model="nobody/not-a-real-model", hf_token=None)
    assert not sc.speaker_model_ready(s)
    s.hf_token = "hf_x"
    assert sc.speaker_model_ready(s)
