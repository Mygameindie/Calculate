"""Draw the application icon and write assets/icon.ico (PNG-compressed ICO)."""

from __future__ import annotations

import struct
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QLinearGradient, QPainter, QPen

SIZES = (16, 24, 32, 48, 64, 128, 256)


def draw(size: int) -> bytes:
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    r = QRectF(size * 0.04, size * 0.04, size * 0.92, size * 0.92)
    g = QLinearGradient(0, 0, size, size)
    g.setColorAt(0, QColor("#2563eb"))
    g.setColorAt(1, QColor("#0f766e"))
    p.setBrush(g)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(r, size * 0.2, size * 0.2)
    # rising bars
    p.setBrush(QColor(255, 255, 255, 235))
    bw = size * 0.13
    for i, h in enumerate((0.28, 0.42, 0.58)):
        x = size * (0.2 + i * 0.2)
        p.drawRoundedRect(QRectF(x, size * (0.78 - h), bw, size * h), bw * 0.25, bw * 0.25)
    pen = QPen(QColor("#facc15"))
    pen.setWidthF(max(1.0, size * 0.06))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.drawLine(int(size * 0.2), int(size * 0.42), int(size * 0.78), int(size * 0.18))
    p.end()
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(ba)


def main(out: Path) -> None:
    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])  # noqa: F841
    images = [draw(s) for s in SIZES]
    header = struct.pack("<HHH", 0, 1, len(SIZES))
    offset = 6 + 16 * len(SIZES)
    entries, data = b"", b""
    for s, png in zip(SIZES, images):
        dim = 0 if s >= 256 else s
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset + len(data))
        data += png
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(header + entries + data)
    print(f"wrote {out} ({len(header + entries + data)} bytes)")


if __name__ == "__main__":
    main(Path(__file__).resolve().parent.parent / "assets" / "icon.ico")
