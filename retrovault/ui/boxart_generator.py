"""Vector-style placeholder boxart generator for games without online thumbnails."""

from __future__ import annotations

import hashlib
from functools import lru_cache

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap


@lru_cache(maxsize=512)
def generate_placeholder_boxart(
    title: str,
    system_short: str,
    accent_hex: str,
    width: int = 180,
    height: int = 230,
) -> QPixmap:
    """Render an elegant, crisp vector-styled cover card with console gradient & typography."""
    pixmap = QPixmap(width, height)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

    accent = QColor(accent_hex)
    if not accent.isValid():
        accent = QColor("#38BDF8")

    # Derive subtle secondary hue variation from title hash for visual variety
    digest = hashlib.md5(title.encode("utf-8")).digest()
    hue_shift = (digest[0] % 24) - 12
    h, s, v, _ = accent.getHsv()
    secondary = QColor.fromHsv((h + hue_shift) % 360, min(255, int(s * 0.85)), max(48, int(v * 0.42)))
    dark_base = QColor("#0D1322")

    # Rounded background card
    rect = QRectF(0.5, 0.5, width - 1.0, height - 1.0)
    clip = QPainterPath()
    clip.addRoundedRect(rect, 10.0, 10.0)
    painter.setClipPath(clip)

    grad = QLinearGradient(0, 0, width, height)
    grad.setColorAt(0.0, secondary)
    grad.setColorAt(0.55, QColor("#141E33"))
    grad.setColorAt(1.0, dark_base)
    painter.fillRect(rect, grad)

    # Geometric retro diagonal stripes accent (vector art feel)
    painter.setPen(Qt.PenStyle.NoPen)
    stripe_color = QColor(accent)
    stripe_color.setAlpha(36)
    painter.setBrush(stripe_color)
    for idx in range(3):
        offset = idx * 22
        poly = QPainterPath()
        poly.moveTo(width * 0.42 + offset, 0)
        poly.lineTo(width * 0.54 + offset, 0)
        poly.lineTo(width * 0.14 + offset, height)
        poly.lineTo(width * 0.02 + offset, height)
        poly.closeSubpath()
        painter.drawPath(poly)

    # Top accent bar
    painter.setBrush(accent)
    painter.drawRect(QRectF(0, 0, width, 5))

    # Console pill badge (top-left)
    badge_rect = QRectF(12, 16, max(44, len(system_short) * 10 + 18), 22)
    badge_bg = QColor(accent)
    badge_bg.setAlpha(220)
    painter.setBrush(badge_bg)
    painter.drawRoundedRect(badge_rect, 6, 6)

    badge_font = QFont("Inter", 8, QFont.Weight.ExtraBold)
    painter.setFont(badge_font)
    painter.setPen(QColor("#FFFFFF"))
    painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, system_short.upper())

    # Subtle cartridge / disc vector glyph in center-top
    icon_pen = QPen(QColor(255, 255, 255, 38), 2.0)
    painter.setPen(icon_pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    cx = width * 0.78
    cy = 44.0
    painter.drawEllipse(QRectF(cx - 16, cy - 16, 32, 32))
    painter.drawEllipse(QRectF(cx - 5, cy - 5, 10, 10))

    # Title area with clean word wrap
    title_rect = QRectF(12, height * 0.40, width - 24, height * 0.48)
    title_font = QFont("Inter", 11 if width >= 170 else 10, QFont.Weight.Bold)
    painter.setFont(title_font)
    painter.setPen(QColor("#F8FAFC"))
    painter.drawText(
        title_rect,
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap,
        title,
    )

    # Bottom subtle brand label
    foot_font = QFont("Inter", 7, QFont.Weight.DemiBold)
    painter.setFont(foot_font)
    painter.setPen(QColor(148, 163, 184, 170))
    painter.drawText(
        QRectF(12, height - 22, width - 24, 14),
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        "RETROVAULT LIBRARY",
    )

    # Crisp subtle border
    painter.setClipping(False)
    painter.setPen(QPen(QColor(255, 255, 255, 28), 1.0))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(rect, 10.0, 10.0)

    painter.end()
    return pixmap
