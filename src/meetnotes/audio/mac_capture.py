"""System-audio capture on macOS.

Planned for phase 4: a small Swift helper (native/mac_audiotap) using
ScreenCaptureKit that streams PCM to stdout. Until then, macOS users can
install BlackHole and select it as the loopback device by name.
"""

from __future__ import annotations

from .mic import MicSource


class MacSystemAudioSource(MicSource):
    """Temporary implementation: records from a virtual device such as BlackHole."""

    def __init__(self, device: str | None = None):
        super().__init__(device or "BlackHole")
        self.channels = 2
