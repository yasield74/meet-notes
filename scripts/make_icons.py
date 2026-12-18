"""Render the app icon (drawn in code, see meetnotes.ui.common.app_icon) into the files installers need.

    python scripts/make_icons.py <out_dir>

Writes MeetNotes.ico (Windows, 16-256 px) and MeetNotes.iconset/ (turn it into .icns on a Mac with
`iconutil -c icns MeetNotes.iconset`)."""

from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QByteArray, QIODevice  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from meetnotes.ui.common import app_icon  # noqa: E402


def png(size: int) -> bytes:
    pm = app_icon(size=size).pixmap(size, size)
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    pm.save(buf, "PNG")
    return bytes(data.data())


def write_ico(path: Path, sizes=(16, 20, 24, 32, 40, 48, 64, 128, 256)) -> None:
    """An .ico whose images are PNGs (supported since Windows Vista)."""
    images = [png(s) for s in sizes]
    out = bytearray(struct.pack("<HHH", 0, 1, len(images)))
    offset = 6 + 16 * len(images)
    for s, img in zip(sizes, images):
        out += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(img), offset)
        offset += len(img)
    for img in images:
        out += img
    path.write_bytes(bytes(out))


def write_iconset(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for s in (16, 32, 128, 256, 512):
        (folder / f"icon_{s}x{s}.png").write_bytes(png(s))
        (folder / f"icon_{s}x{s}@2x.png").write_bytes(png(s * 2))


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "build/icons")
    out.mkdir(parents=True, exist_ok=True)
    QApplication.instance() or QApplication(sys.argv[:1])
    write_ico(out / "MeetNotes.ico")
    write_iconset(out / "MeetNotes.iconset")
    print(f"Icons written to {out}")


if __name__ == "__main__":
    main()
