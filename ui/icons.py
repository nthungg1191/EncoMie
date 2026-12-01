"""Vector icon renderer for EncoMie Dark Studio UI (pure PyQt6 QPainter, zero QtSvg dependency)."""

from __future__ import annotations

from functools import lru_cache

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF

ICON_NAMES = (
    "play",
    "pause",
    "stop",
    "folder",
    "export",
    "layers",
    "subtitles",
    "crop",
    "eyedropper",
    "settings",
    "refresh",
    "json",
    "key",
    "info",
    "grid",
    "safe_area",
    "video",
    "music",
)


def _draw_glyph(p: QPainter, name: str, color: QColor, size: int) -> None:
    """Draw a 24x24 normalized vector glyph scaled to `size`."""
    scale = size / 24.0
    p.save()
    p.scale(scale, scale)

    pen = QPen(color, 1.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    if name == "play":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawPolygon(QPolygonF([QPointF(6.5, 4.5), QPointF(19.5, 12.0), QPointF(6.5, 19.5)]))
    elif name == "pause":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawRoundedRect(QRectF(5.5, 4.5, 4.2, 15.0), 1.0, 1.0)
        p.drawRoundedRect(QRectF(14.3, 4.5, 4.2, 15.0), 1.0, 1.0)
    elif name == "stop":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawRoundedRect(QRectF(5.5, 5.5, 13.0, 13.0), 2.0, 2.0)
    elif name == "folder":
        path = QPainterPath()
        path.moveTo(3.0, 7.0)
        path.lineTo(3.0, 18.5)
        path.quadTo(3.0, 20.0, 4.5, 20.0)
        path.lineTo(19.5, 20.0)
        path.quadTo(21.0, 20.0, 21.0, 18.5)
        path.lineTo(21.0, 9.0)
        path.quadTo(21.0, 7.5, 19.5, 7.5)
        path.lineTo(11.5, 7.5)
        path.lineTo(9.5, 5.0)
        path.lineTo(4.5, 5.0)
        path.quadTo(3.0, 5.0, 3.0, 6.5)
        p.drawPath(path)
    elif name == "export":
        p.drawLine(QPointF(12.0, 3.5), QPointF(12.0, 15.0))
        p.drawPolyline(QPolygonF([QPointF(7.5, 8.0), QPointF(12.0, 3.5), QPointF(16.5, 8.0)]))
        p.drawPolyline(QPolygonF([QPointF(4.0, 15.0), QPointF(4.0, 19.5), QPointF(20.0, 19.5), QPointF(20.0, 15.0)]))
    elif name == "layers":
        p.drawPolygon(QPolygonF([QPointF(12.0, 3.0), QPointF(21.0, 8.0), QPointF(12.0, 13.0), QPointF(3.0, 8.0)]))
        p.drawPolyline(QPolygonF([QPointF(3.0, 12.5), QPointF(12.0, 17.5), QPointF(21.0, 12.5)]))
        p.drawPolyline(QPolygonF([QPointF(3.0, 16.5), QPointF(12.0, 21.0), QPointF(21.0, 16.5)]))
    elif name == "subtitles":
        p.drawRoundedRect(QRectF(2.5, 4.5, 19.0, 15.0), 2.5, 2.5)
        p.drawLine(QPointF(6.5, 11.5), QPointF(17.5, 11.5))
        p.drawLine(QPointF(6.5, 15.2), QPointF(11.5, 15.2))
        p.drawLine(QPointF(14.0, 15.2), QPointF(17.5, 15.2))
    elif name == "crop":
        p.drawPolyline(QPolygonF([QPointF(6.5, 3.0), QPointF(6.5, 17.5), QPointF(21.0, 17.5)]))
        p.drawPolyline(QPolygonF([QPointF(3.0, 6.5), QPointF(17.5, 6.5), QPointF(17.5, 21.0)]))
    elif name == "eyedropper":
        p.drawLine(QPointF(4.0, 20.0), QPointF(8.0, 16.0))
        p.drawLine(QPointF(8.0, 16.0), QPointF(16.5, 7.5))
        p.drawLine(QPointF(13.0, 6.0), QPointF(18.0, 11.0))
        p.drawEllipse(QPointF(18.0, 6.0), 2.2, 2.2)
    elif name == "settings":
        p.drawEllipse(QPointF(12.0, 12.0), 3.3, 3.3)
        p.drawEllipse(QPointF(12.0, 12.0), 8.2, 8.2)
    elif name == "refresh":
        p.drawArc(QRectF(4.5, 4.5, 15.0, 15.0), 40 * 16, 285 * 16)
        p.drawPolyline(QPolygonF([QPointF(16.0, 4.5), QPointF(19.5, 6.0), QPointF(17.5, 9.5)]))
    elif name == "json":
        p.drawPolyline(QPolygonF([QPointF(8.5, 5.0), QPointF(5.5, 7.0), QPointF(5.5, 11.0), QPointF(3.5, 12.0), QPointF(5.5, 13.0), QPointF(5.5, 17.0), QPointF(8.5, 19.0)]))
        p.drawPolyline(QPolygonF([QPointF(15.5, 5.0), QPointF(18.5, 7.0), QPointF(18.5, 11.0), QPointF(20.5, 12.0), QPointF(18.5, 13.0), QPointF(18.5, 17.0), QPointF(15.5, 19.0)]))
    elif name == "key":
        p.drawEllipse(QPointF(8.0, 12.0), 4.0, 4.0)
        p.drawLine(QPointF(12.0, 12.0), QPointF(21.0, 12.0))
        p.drawLine(QPointF(18.0, 12.0), QPointF(18.0, 15.5))
        p.drawLine(QPointF(20.5, 12.0), QPointF(20.5, 14.5))
    elif name == "info":
        p.drawEllipse(QPointF(12.0, 12.0), 9.0, 9.0)
        p.drawLine(QPointF(12.0, 11.0), QPointF(12.0, 16.5))
        p.drawPoint(QPointF(12.0, 7.8))
    elif name == "grid":
        p.drawRoundedRect(QRectF(3.5, 3.5, 17.0, 17.0), 1.5, 1.5)
        p.drawLine(QPointF(9.2, 3.5), QPointF(9.2, 20.5))
        p.drawLine(QPointF(14.8, 3.5), QPointF(14.8, 20.5))
        p.drawLine(QPointF(3.5, 9.2), QPointF(20.5, 9.2))
        p.drawLine(QPointF(3.5, 14.8), QPointF(20.5, 14.8))
    elif name == "safe_area":
        p.drawRoundedRect(QRectF(3.0, 4.5, 18.0, 15.0), 1.5, 1.5)
        p.drawRect(QRectF(6.5, 7.5, 11.0, 9.0))
    elif name == "video":
        p.drawRoundedRect(QRectF(2.5, 5.5, 13.5, 13.0), 2.0, 2.0)
        p.drawPolygon(QPolygonF([QPointF(16.0, 10.0), QPointF(21.5, 7.0), QPointF(21.5, 17.0), QPointF(16.0, 14.0)]))
    elif name == "music":
        p.drawPolyline(QPolygonF([QPointF(9.0, 17.0), QPointF(9.0, 6.0), QPointF(19.0, 4.5), QPointF(19.0, 15.5)]))
        p.drawEllipse(QPointF(7.0, 17.5), 2.3, 2.0)
        p.drawEllipse(QPointF(17.0, 16.0), 2.3, 2.0)
    else:
        p.drawEllipse(QPointF(12.0, 12.0), 6.0, 6.0)

    p.restore()


def _render_pixmap(name: str, color_hex: str, size: int) -> QPixmap:
    dpr = 2
    px = QPixmap(size * dpr, size * dpr)
    px.setDevicePixelRatio(dpr)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    _draw_glyph(p, name, QColor(color_hex), size)
    p.end()
    return px


@lru_cache(maxsize=128)
def get_icon(
    name: str,
    color: str = "#9499a6",
    active_color: str = "#eceef2",
    disabled_color: str = "#525660",
    size: int = 16,
) -> QIcon:
    """Return a cached HiDPI QIcon for the named studio vector glyph."""
    icon = QIcon()
    icon.addPixmap(_render_pixmap(name, color, size), QIcon.Mode.Normal, QIcon.State.Off)
    icon.addPixmap(_render_pixmap(name, active_color, size), QIcon.Mode.Active, QIcon.State.Off)
    icon.addPixmap(_render_pixmap(name, active_color, size), QIcon.Mode.Normal, QIcon.State.On)
    icon.addPixmap(_render_pixmap(name, disabled_color, size), QIcon.Mode.Disabled, QIcon.State.Off)
    return icon
