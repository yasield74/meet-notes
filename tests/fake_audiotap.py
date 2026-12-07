"""Stand-in for native/mac_audiotap that speaks the same protocol (for tests on any OS).

FAKE_AUDIOTAP_MODE: "ok" (default), "permission" (capture/list fail as if access was
denied), "denied" (check reports no permission).
"""

import json
import math
import os
import struct
import sys
import threading
import time

mode = os.environ.get("FAKE_AUDIOTAP_MODE", "ok")
args = sys.argv[1:]
cmd = args[0] if args else "help"


def opt(name, default=None):
    return args[args.index(name) + 1] if name in args else default


def event(**kw):
    sys.stderr.write(json.dumps(kw) + "\n")
    sys.stderr.flush()


if cmd == "check":
    print(json.dumps({"screen_recording": mode != "denied"}))
elif cmd == "list":
    if mode == "permission":
        event(event="error", code="permission", message="Allow screen and system audio recording")
        sys.exit(1)
    print(json.dumps({"apps": [
        {"bundle_id": "com.apple.finder", "name": "Finder", "pid": 1},
        {"bundle_id": "com.google.Chrome", "name": "Google Chrome", "pid": 2},
        {"bundle_id": "com.microsoft.teams2", "name": "Microsoft Teams", "pid": 3},
        {"bundle_id": "com.apple.Notes", "name": "Notes", "pid": 4},
    ]}))
elif cmd == "capture":
    if mode == "permission":
        event(event="error", code="permission", message="Allow screen and system audio recording")
        sys.exit(1)
    app = opt("--app")
    if app == "not.running":
        event(event="error", code="app_not_running", message=f"{app} is not running")
        sys.exit(1)
    rate, ch = int(opt("--sample-rate", 48000)), int(opt("--channels", 2))
    with open(os.environ["FAKE_AUDIOTAP_ARGS"], "w") if "FAKE_AUDIOTAP_ARGS" in os.environ else open(os.devnull, "w") as f:
        f.write(json.dumps(args))
    sys.stdout.write("")  # stray log noise on stderr must be ignored by the reader
    sys.stderr.write("2026-01-01 some framework log line\n")
    event(event="started", sample_rate=rate, channels=ch, source=app or "All system audio")
    stop = threading.Event()
    threading.Thread(target=lambda: (sys.stdin.read(), stop.set()), daemon=True).start()
    out = sys.stdout.buffer
    n, i = rate // 100, 0  # 10 ms blocks of a 440 Hz tone at -6 dBFS; odd byte splits on purpose
    t0 = time.monotonic()
    while not stop.is_set():
        if i >= (time.monotonic() - t0) * rate:  # real-time pacing (sleep granularity is coarse on Windows)
            time.sleep(0.002)
            continue
        frames = []
        for k in range(n):
            v = 0.5 * math.sin(2 * math.pi * 440 * (i + k) / rate)
            frames.extend([v] * ch)
        i += n
        data = struct.pack(f"<{len(frames)}f", *frames)
        try:
            out.write(data[:7])
            out.flush()
            out.write(data[7:])
            out.flush()
        except (BrokenPipeError, OSError):
            break
    sys.exit(0)
else:
    sys.exit(2)
