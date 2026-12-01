"""
Subtitle Preview Widget & Style Editor.

Renders a styled subtitle line using QPainter, with accurate simulation of:
  - Fill (text color)
  - Stroke (outline)
  - Background box (with rounded corners)
  - Drop shadow

Also provides SubtitleStyleEditor for Fill / Stroke / Background / Shadow / Layout.
"""
from __future__ import annotations
import sys as _sys
from pathlib import Path as _Path
import os 

_root = str(_Path(__file__).parent.parent)
if _root not in _sys.path:
    _sys.path.insert(0, _root)

from ui.theme import (
    C_ACCENT,
    C_ACCENT_DIM,
    C_BG,
    C_BORDER,
    C_ELEVATED_BG,
    C_HOVER,
    C_PREVIEW_BG,
    C_PREVIEW_BORDER,
    C_SECTION_BG,
    C_SECTION_BORDER,
    C_SUCCESS,
    C_TEXT,
    C_TEXT_MUTED,
    spinbox_arrows_qss,
)

import math

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QComboBox, QSpinBox, QDoubleSpinBox,
    QPushButton, QFrame, QSizePolicy,
    QLineEdit, QSlider, QDialog, QScrollArea, QLayout,
)
from PyQt6.QtCore import Qt, QRect, QSize, pyqtSignal, QPoint
from PyQt6.QtGui import (
    QPainter, QColor, QFont, QPen, QBrush,
    QPainterPath, QImage, QPixmap,
    QMouseEvent, QRadialGradient,
)
from ui.flow_layout import FlowWidget

from core.subtitle_model import SubtitleEntry, SubtitleStylePreset
from core.srt_service import SrtService
from ui.color_picker import (
    ColorPickerButton,
    ColorPickerPopup,
    HueWheel,
    SVCanvas,
    SwatchButton,
)


# ---------------------------------------------------------------------------
# Subtitle Preview Widget
# ---------------------------------------------------------------------------

class SubtitlePreviewWidget(QWidget):
    """
    Dark canvas rendering a styled subtitle line with accurate simulation of:
      - Background box (rounded rectangle, opacity, padding)
      - Drop shadow (angle, distance, blur, opacity)
      - Stroke / outline (color, width)
      - Text fill (color, font, size, alignment)
    """

    clicked = pyqtSignal()
    colorPicked = pyqtSignal(int, str) # index (1-based), hex_color

    def __init__(self, parent=None):
        super().__init__(parent)
        self._style = SubtitleStylePreset(name="Default")
        self._sample_text = "Day la phu de mau\nNhiep anh dep trai"
        self._entries: list[SubtitleEntry] = []
        self._srt_path: str | None = None
        self._eyedropper_active = 0
        self._ws_w = 1280
        self._ws_h = 720
        self.setMinimumHeight(180)  # Expand default height for better visibility
        self.setStyleSheet(
            f"background: {C_PREVIEW_BG}; border-radius: 6px; "
            f"border: 1px solid {C_PREVIEW_BORDER};"
        )

    def set_target_resolution(self, w: int, h: int):
        self._ws_w = w
        self._ws_h = h
        self.update()

    def set_eyedropper_active(self, layer_num: int):
        self._eyedropper_active = layer_num
        if layer_num > 0:
            self.setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def set_style(self, style: SubtitleStylePreset):
        self._style = style
        self.update()

    def set_sample_text(self, text: str):
        self._sample_text = text
        self.update()

    def reload_srt(self, srt_path: str | None):
        """Reload SRT entries from disk and refresh the preview."""
        self._srt_path = srt_path
        self._entries = SrtService.parse(srt_path) if srt_path else []
        self.update()

    def _wrap_line_text(self, text: str, fm, max_w: int) -> list[str]:
        """Wrap text to fit within max_w pixels using font metrics fm."""
        max_w = max(50, max_w)
        paragraphs = text.split("\n")
        wrapped = []
        for para in paragraphs:
            words = para.split(" ")
            current_line = []
            for word in words:
                if not word:
                    continue
                test_line = " ".join(current_line + [word]) if current_line else word
                if fm.horizontalAdvance(test_line) <= max_w:
                    current_line.append(word)
                else:
                    if current_line:
                        wrapped.append(" ".join(current_line))
                        current_line = [word]
                    else:
                        wrapped.append(word)
            if current_line:
                wrapped.append(" ".join(current_line))
        return wrapped

    def minimumSizeHint(self) -> QSize:
        return QSize(200, 160)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if hasattr(self, "_eyedropper_active") and self._eyedropper_active > 0:
                pos = event.position().toPoint()
                grab_img = self.grab().toImage()
                px_color = grab_img.pixelColor(pos)
                self.colorPicked.emit(self._eyedropper_active, px_color.name())
                self.set_eyedropper_active(0)
                self.update()
                return
            self.clicked.emit()
        super().mousePressEvent(event)

    # ------------------------------------------------------------------
    # Painting helpers
    # ------------------------------------------------------------------

    def _anchor_to_pos(self, canvas_w, canvas_h, box_w, box_h,
                       h_anchor, v_anchor,
                       margin_l, margin_r, margin_v):
        if h_anchor == 0.0:
            bx = margin_l
        elif h_anchor == 0.5:
            bx = int((canvas_w - box_w) / 2)
        else:
            bx = canvas_w - margin_r - box_w

        if v_anchor == 0.0:
            by = margin_v
        elif v_anchor == 0.5:
            by = int((canvas_h - box_h) / 2)
        else:
            by = canvas_h - margin_v - box_h
        return bx, by

    def _draw_shadow(self, p: QPainter, x: float, y: float,
                     w: float, h: float, style: SubtitleStylePreset):
        """Draw a soft drop-shadow for the subtitle box."""
        if not style.shadow_enabled or style.shadow_distance <= 0:
            return

        rad = math.radians(style.shadow_angle)
        dx = style.shadow_distance * math.cos(rad)
        dy = style.shadow_distance * math.sin(rad)
        blur = max(0.0, style.shadow_blur)
        alpha = style.shadow_opacity

        col = QColor(style.shadow_color)
        col.setAlphaF(alpha)

        for i in range(int(blur) + 2, 0, -1):
            a = alpha * (i / max(blur, 1))
            c = QColor(col)
            c.setAlphaF(a)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            p.drawRoundedRect(
                int(x + dx - i / 2),
                int(y + dy - i / 2),
                int(w + i),
                int(h + i),
                style.bg_corner_radius + i / 2,
                style.bg_corner_radius + i / 2,
            )

    def _draw_background(self, p: QPainter, rect: QRect,
                         style: SubtitleStylePreset):
        """Draw the rounded-rectangle background box."""
        if not style.bg_enabled:
            return
        col = QColor(style.bg_color)
        col.setAlphaF(style.bg_opacity)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(
            rect.x(), rect.y(),
            rect.width(), rect.height(),
            style.bg_corner_radius,
            style.bg_corner_radius,
        )

    def _draw_text_with_stroke(self, p: QPainter, lines: list[str],
                               x: float, y: float,
                               txt_w: float, h_anchor: float,
                               style: SubtitleStylePreset,
                               fm):
        """Draw text lines with stroke (outline) then fill, supporting alignment & shadows."""
        font = QFont(style.font_name)
        font.setPixelSize(style.font_size)
        p.setFont(font)

        line_h = fm.height()
        spacing = int(line_h * 0.15)

        # 1. Text Shadow (drawn only when shadow is enabled and background box is disabled)
        if style.shadow_enabled and not style.bg_enabled:
            rad = math.radians(style.shadow_angle)
            dx = style.shadow_distance * math.cos(rad)
            dy = style.shadow_distance * math.sin(rad)

            shadow_col = QColor(style.shadow_color)
            shadow_col.setAlphaF(style.shadow_opacity)
            p.save()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(shadow_col)

            for i, line in enumerate(lines):
                line_w = fm.horizontalAdvance(line)
                if h_anchor == 0.0:  # Left
                    lx = x
                elif h_anchor == 0.5:  # Center
                    lx = x + (txt_w - line_w) / 2
                else:  # Right
                    lx = x + (txt_w - line_w)

                ty = y + i * (line_h + spacing)
                path = QPainterPath()
                path.addText(lx + dx, ty + dy, font, line)
                p.drawPath(path)
            p.restore()

        # 2. Text Stroke/Outline (drawn using QPainterPath to support contour width)
        if style.stroke_enabled and style.stroke_width > 0:
            stroke_col = QColor(style.stroke_color)
            pen_stroke = QPen(stroke_col)
            pen_stroke.setWidthF(style.stroke_width * 2)
            pen_stroke.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.save()
            p.setPen(pen_stroke)
            p.setBrush(Qt.BrushStyle.NoBrush)

            for i, line in enumerate(lines):
                line_w = fm.horizontalAdvance(line)
                if h_anchor == 0.0:  # Left
                    lx = x
                elif h_anchor == 0.5:  # Center
                    lx = x + (txt_w - line_w) / 2
                else:  # Right
                    lx = x + (txt_w - line_w)

                ty = y + i * (line_h + spacing)
                path = QPainterPath()
                path.addText(lx, ty, font, line)
                p.drawPath(path)
            p.restore()

        # 3. Text Fill (drawn as solid path on top of outline)
        fill_col = QColor(style.font_color)
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill_col)
        for i, line in enumerate(lines):
            line_w = fm.horizontalAdvance(line)
            if h_anchor == 0.0:  # Left
                lx = x
            elif h_anchor == 0.5:  # Center
                lx = x + (txt_w - line_w) / 2
            else:  # Right
                lx = x + (txt_w - line_w)

            ty = y + i * (line_h + spacing)
            path = QPainterPath()
            path.addText(lx, ty, font, line)
            p.drawPath(path)
        p.restore()

    # ------------------------------------------------------------------
    # Shared paint pipeline
    # ------------------------------------------------------------------

    def _paint_subtitle(self, p: QPainter, cw: int, ch: int, video_w: int = 1280, video_h: int = 720):
        # Scale coordinates relative to the reference height to ensure a 1:1 match with target resolution.
        scale = ch / float(video_h) if video_h > 0 else ch / 720.0
        if scale <= 0:
            scale = 1.0

        # Create scaled style clone specifically for QPainter drawing in preview
        style = SubtitleStylePreset(
            name=self._style.name,
            font_name=self._style.font_name,
            font_size=max(6, int(self._style.font_size * scale)),
            font_color=self._style.font_color,
            stroke_color=self._style.stroke_color,
            stroke_width=self._style.stroke_width * scale,
            stroke_enabled=self._style.stroke_enabled,
            bg_color=self._style.bg_color,
            bg_opacity=self._style.bg_opacity,
            bg_padding_x=max(0, int(self._style.bg_padding_x * scale)),
            bg_padding_y=max(0, int(self._style.bg_padding_y * scale)),
            bg_corner_radius=max(0, int(self._style.bg_corner_radius * scale)),
            bg_enabled=self._style.bg_enabled,
            shadow_color=self._style.shadow_color,
            shadow_opacity=self._style.shadow_opacity,
            shadow_angle=self._style.shadow_angle,
            shadow_distance=self._style.shadow_distance * scale,
            shadow_blur=self._style.shadow_blur * scale,
            shadow_enabled=self._style.shadow_enabled,
            alignment=self._style.alignment,
            margin_v=max(0, int(self._style.margin_v * scale)),
            margin_l=max(0, int(self._style.margin_l * scale)),
            margin_r=max(0, int(self._style.margin_r * scale)),
        )

        margin_l = style.margin_l
        margin_r = style.margin_r
        margin_v = style.margin_v

        font = QFont(style.font_name)
        font.setPixelSize(style.font_size)
        p.setFont(font)
        fm = p.fontMetrics()

        # Show first SRT entry if loaded, otherwise sample text
        if self._entries:
            raw_text = self._entries[0].text
        else:
            raw_text = self._sample_text

        # Compute max text width allowed inside the canvas
        max_allowed_w = cw - margin_l - margin_r - 2 * style.bg_padding_x
        lines = self._wrap_line_text(raw_text, fm, max_allowed_w)

        max_lw = max(fm.horizontalAdvance(ln) for ln in lines) if lines else 0
        line_h = fm.height()
        spacing = int(line_h * 0.15)
        n = len(lines)
        txt_h = n * line_h + (n - 1) * spacing
        txt_w = max_lw

        # Bounding box of the background (including padding)
        inner_rect = QRect(
            0,
            0,
            txt_w + 2 * style.bg_padding_x,
            txt_h + 2 * style.bg_padding_y,
        )

        # Map alignment code (7-9 top, 4-6 middle, 1-3 bottom)
        align_map = {
            7: (0.0, 0.0), 8: (0.5, 0.0), 9: (1.0, 0.0),
            4: (0.0, 0.5), 5: (0.5, 0.5), 6: (1.0, 0.5),
            1: (0.0, 1.0), 2: (0.5, 1.0), 3: (1.0, 1.0),
            10: (0.5, 1.0),
        }
        h_a, v_a = align_map.get(style.alignment, (0.5, 1.0))

        bx, by = self._anchor_to_pos(
            cw, ch, inner_rect.width(), inner_rect.height(),
            h_a, v_a, margin_l, margin_r, margin_v,
        )

        inner_rect.translate(bx, by)

        # 1. Shadow (drawn behind the box only if shadow is enabled and bg is enabled)
        if style.shadow_enabled and style.bg_enabled:
            self._draw_shadow(
                p,
                float(inner_rect.x()), float(inner_rect.y()),
                float(inner_rect.width()), float(inner_rect.height()),
                style,
            )

        # 2. Background Box
        self._draw_background(p, inner_rect, style)

        # 3. Text Overlay
        txt_x = float(inner_rect.x() + style.bg_padding_x)
        txt_y = float(inner_rect.y() + style.bg_padding_y + fm.ascent())
        self._draw_text_with_stroke(p, lines, txt_x, txt_y, txt_w, h_a, style, fm)

    # ------------------------------------------------------------------
    # Main paint
    # ------------------------------------------------------------------

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cw = self.width()
        ch = self.height()
        p.fillRect(0, 0, cw, ch, QColor(C_PREVIEW_BG))
        
        # Fallback 16:9 virtual frame centering
        video_w = 1280
        video_h = 720
        scale_factor = min(cw / video_w, ch / video_h)
        vw = int(video_w * scale_factor)
        vh = int(video_h * scale_factor)
        vx = (cw - vw) // 2
        vy = (ch - vh) // 2
        
        p.save()
        p.translate(vx, vy)
        self._paint_subtitle(p, vw, vh, video_w, video_h)
        p.restore()


# ---------------------------------------------------------------------------
# Live Frame Preview — video/image frame with subtitle overlay
# ---------------------------------------------------------------------------

class LiveFramePreview(SubtitlePreviewWidget):
    """
    Drop-in replacement for SubtitlePreviewWidget.
    Displays a video frame (or image) as the background, then overlays
    the styled subtitle on top using the exact same rendering pipeline.
    """
    layerSelected = pyqtSignal(int)
    layerMoved = pyqtSignal(int, int, int, int, int)
    layerResized = pyqtSignal(int, int)
    layerCropped = pyqtSignal(int, int, int, int, int)
    bgZoomChanged = pyqtSignal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self._frame_img: QImage | None = None
        self._bg_zoom: float = 100.0
        self._logo_img: QImage | None = None
        self._logo_path: str | None = None
        self._logo_position: int = 0
        self._logo_size: int = 100
        self._logo_opacity: float = 0.8
        self._logo_layers = []
        self._logo_images = {}
        
        self._selected_index = 1
        self._is_crop_mode = False
        self._active_drag = None
        self._resize_handle = None
        self._crop_handle = None
        self._start_mouse = QPoint()
        
        self._ws_w = 1280
        self._ws_h = 720
        self._ws_x = 0
        self._ws_y = 0
        self._ws_w_rendered = 0
        self._ws_h_rendered = 0
        
        self._layer_rects = {}
        self._uncropped_layer_rects = {}
        self._crop_rect = QRect()
        
        self.setStyleSheet(
            f"background: #0a0a0a; border-radius: 6px; "
            f"border: 1px solid {C_PREVIEW_BORDER};"
        )

    def set_frame(self, frame: QImage | QPixmap | None):
        """Set the background frame. Pass None to show a dark placeholder."""
        if isinstance(frame, QPixmap):
            self._frame_img = frame.toImage()
        else:
            self._frame_img = frame
        self.update()

    def set_bg_zoom(self, zoom: float):
        """Set background zoom factor in percent (e.g. 100.0)."""
        self._bg_zoom = float(zoom)
        self.update()

    def set_logo(self, logo_path: str | None, position: int, size: int, opacity: float):
        """Legacy compatibility setter."""
        self._logo_path = logo_path
        self._logo_position = position
        self._logo_size = size
        self._logo_opacity = opacity
        import os
        if logo_path and os.path.exists(logo_path):
            self._logo_img = QImage(logo_path)
        else:
            self._logo_img = None
        self.update()

    def set_logo_layers(self, layers: list):
        """Set the logo layers and load their images for rendering."""
        self._logo_layers = []
        import os
        for layer in layers:
            self._logo_layers.append(layer)
            if layer.path and os.path.exists(layer.path):
                if layer.path not in self._logo_images:
                    lower_path = layer.path.lower()
                    if any(lower_path.endswith(ext) for ext in [".png", ".jpg", ".jpeg", ".bmp", ".webp"]):
                        self._logo_images[layer.path] = QImage(layer.path)
        self.update()

    def select_layer(self, index: int | None):
        if index is None or (1 <= index <= 5):
            self._selected_index = index
            self.layerSelected.emit(index if index is not None else 0)
            self.update()

    def set_crop_mode(self, enabled: bool):
        self._is_crop_mode = enabled
        self._active_drag = None
        self.update()

    def _get_layer_rect(self, index: int, vx: int, vy: int, vw: int, vh: int) -> QRect:
        cfg = self._logo_layers[index - 1] if 1 <= index <= len(self._logo_layers) else None
        if not cfg or not cfg.enabled:
            return QRect()
            
        orig_img = self._logo_images.get(cfg.path)
        if orig_img and not orig_img.isNull():
            lw = orig_img.width()
            lh = orig_img.height()
        else:
            lw, lh = 16, 9
            
        if cfg.size <= 150:
            max_w = vw * (cfg.size / 100.0)
            max_h = vh * (cfg.size / 100.0)
            scale_factor = min(max_w / float(lw), max_h / float(lh)) if lw > 0 and lh > 0 else 1.0
            layer_w = int(lw * scale_factor)
            layer_h = int(lh * scale_factor)
        else:
            layer_w = int(vw * (cfg.size / float(self._ws_w))) if self._ws_w > 0 else int(cfg.size)
            layer_h = int(layer_w * lh / float(lw)) if lw > 0 else 10
        
        scale_x = vw / float(self._ws_w) if self._ws_w > 0 else 1.0
        scale_y = vh / float(self._ws_h) if self._ws_h > 0 else 1.0
        
        ml = int(cfg.margin_l * scale_x)
        mr = int(cfg.margin_r * scale_x)
        mt = int(cfg.margin_t * scale_y)
        mb = int(cfg.margin_b * scale_y)
        
        # position combo mapping index:
        # 0: BR, 1: BL, 2: TR, 3: TL, 4: Center
        if cfg.position == 4:  # Center
            lx = vx + (vw - layer_w) // 2 + (ml - mr) // 2
            ly = vy + (vh - layer_h) // 2 + (mt - mb) // 2
        elif cfg.position == 0:  # BR
            lx = vx + vw - layer_w - mr
            ly = vy + vh - layer_h - mb
        elif cfg.position == 1:  # BL
            lx = vx + ml
            ly = vy + vh - layer_h - mb
        elif cfg.position == 2:  # TR
            lx = vx + vw - layer_w - mr
            ly = vy + mt
        else:  # 3: TL
            lx = vx + ml
            ly = vy + mt
            
        return QRect(int(lx), int(ly), int(layer_w), int(layer_h))

    def _get_processed_logo(self, index: int, img: QImage, layer) -> QImage:
        if not hasattr(self, "_processed_logos_cache"):
            self._processed_logos_cache = {}
            
        chroma_enabled = getattr(layer, "chroma_key_enabled", False)
        sim = getattr(layer, "chroma_key_similarity", 0.38)
        blend = getattr(layer, "chroma_key_blend", 0.08)
        color = getattr(layer, "chroma_key_color", "#00FF00")
        spill = getattr(layer, "chroma_key_spill", 0.0)

        luma_enabled = getattr(layer, "luma_key_enabled", False)
        luma_t = getattr(layer, "luma_key_threshold", 0.10)
        luma_o = getattr(layer, "luma_key_tolerance", 0.05)
        luma_s = getattr(layer, "luma_key_softness", 0.05)

        blur_sigma = float(getattr(layer, "blur", 0.0) or 0.0)
        cg = getattr(layer, "color_grade", None)
        cg_key = None
        if cg is not None and cg.is_active():
            cg_key = (
                tuple(tuple(p) for p in cg.curve_m),
                tuple(tuple(p) for p in cg.curve_r),
                tuple(tuple(p) for p in cg.curve_g),
                tuple(tuple(p) for p in cg.curve_b),
            )
        
        crop_t = getattr(layer, "crop_t", 0)
        crop_b = getattr(layer, "crop_b", 0)
        crop_l = getattr(layer, "crop_l", 0)
        crop_r = getattr(layer, "crop_r", 0)
        size_val = getattr(layer, "size", 100)
        
        state_key = (
            img.cacheKey(), chroma_enabled, sim, blend, color, spill,
            luma_enabled, luma_t, luma_o, luma_s, blur_sigma, cg_key,
            crop_t, crop_b, crop_l, crop_r, size_val,
        )
        cached = self._processed_logos_cache.get(index)
        if cached and cached[0] == state_key:
            return cached[1]
            
        # 1. Apply Crop
        layer_w_virt = size_val
        layer_h_virt = size_val * (img.height() / float(img.width())) if img.width() > 0 else 100
        
        src_l = int(img.width() * (crop_l / float(layer_w_virt))) if layer_w_virt > 0 else 0
        src_r = int(img.width() * (crop_r / float(layer_w_virt))) if layer_w_virt > 0 else 0
        src_t = int(img.height() * (crop_t / float(layer_h_virt))) if layer_h_virt > 0 else 0
        src_b = int(img.height() * (crop_b / float(layer_h_virt))) if layer_h_virt > 0 else 0
        
        src_l = max(0, min(img.width() - 10, src_l))
        src_r = max(0, min(img.width() - src_l - 10, src_r))
        src_t = max(0, min(img.height() - 10, src_t))
        src_b = max(0, min(img.height() - src_t - 10, src_b))
        
        proc_img = img.copy(src_l, src_t, img.width() - src_l - src_r, img.height() - src_t - src_b)
        
        # 2. Apply Chroma Key or Luma Key (mutually exclusive, matching FFmpeg export)
        if chroma_enabled:
            proc_img = self._apply_chroma_key(proc_img, sim, blend, color, spill)
        elif luma_enabled:
            from ui.layer_canvas_utils import apply_luma_key
            proc_img = apply_luma_key(proc_img, luma_t, luma_o, luma_s)

        # 3. Apply Blur (scaled proportionally to preview image vs export target width)
        if blur_sigma > 0.05:
            from ui.layer_canvas_utils import apply_blur
            target_w = max(1, int(size_val))
            scaled_sigma = max(0.2, blur_sigma * (proc_img.width() / float(target_w))) if proc_img.width() < target_w else blur_sigma
            proc_img = apply_blur(proc_img, scaled_sigma)

        # 4. Apply Color Grading Curves
        if cg_key is not None:
            from core.color_preview import grade_qimage
            proc_img = grade_qimage(proc_img, cg)
            
        self._processed_logos_cache[index] = (state_key, proc_img)
        return proc_img

    def _apply_chroma_key(self, img: QImage, similarity: float, blend: float, color: str, spill: float = 0.0) -> QImage:
        from ui.layer_canvas_utils import apply_chroma_key
        return apply_chroma_key(img, similarity, blend, color, spill)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return

        pos = event.position().toPoint()

        # Eyedropper mode check
        if hasattr(self, "_eyedropper_active") and self._eyedropper_active > 0:
            grab_img = self.grab().toImage()
            px_color = grab_img.pixelColor(pos)
            self.colorPicked.emit(self._eyedropper_active, px_color.name())
            self.set_eyedropper_active(0)
            self.update()
            return

        # 1. Check Crop Mode click interaction
        if self._is_crop_mode:
            active_rect = self._uncropped_layer_rects.get(self._selected_index)
            if active_rect:
                if self._hit_test_handle(self._crop_rect.left() + self._crop_rect.width() // 2, self._crop_rect.top(), pos):
                    self._active_drag = 'crop-resize'
                    self._crop_handle = 'n'
                elif self._hit_test_handle(self._crop_rect.left() + self._crop_rect.width() // 2, self._crop_rect.bottom(), pos):
                    self._active_drag = 'crop-resize'
                    self._crop_handle = 's'
                elif self._hit_test_handle(self._crop_rect.left(), self._crop_rect.top() + self._crop_rect.height() // 2, pos):
                    self._active_drag = 'crop-resize'
                    self._crop_handle = 'w'
                elif self._hit_test_handle(self._crop_rect.right(), self._crop_rect.top() + self._crop_rect.height() // 2, pos):
                    self._active_drag = 'crop-resize'
                    self._crop_handle = 'e'
                elif self._crop_rect.contains(pos):
                    self._active_drag = 'crop-move'
                else:
                    return

                self._start_mouse = pos
                cfg = self._logo_layers[self._selected_index - 1]
                self._start_crop_t = cfg.crop_t
                self._start_crop_b = cfg.crop_b
                self._start_crop_l = cfg.crop_l
                self._start_crop_r = cfg.crop_r
                self._start_crop_rect = QRect(self._crop_rect)
            return

        # 2. Check standard Layout Mode click interaction
        active_rect = self._layer_rects.get(self._selected_index)
        if active_rect:
            if self._hit_test_handle(active_rect.left(), active_rect.top(), pos):
                self._active_drag = 'resize'
                self._resize_handle = 'nw'
                self._start_mouse = pos
                self._start_size = self._logo_layers[self._selected_index - 1].size
                return
            elif self._hit_test_handle(active_rect.right(), active_rect.top(), pos):
                self._active_drag = 'resize'
                self._resize_handle = 'ne'
                self._start_mouse = pos
                self._start_size = self._logo_layers[self._selected_index - 1].size
                return
            elif self._hit_test_handle(active_rect.left(), active_rect.bottom(), pos):
                self._active_drag = 'resize'
                self._resize_handle = 'sw'
                self._start_mouse = pos
                self._start_size = self._logo_layers[self._selected_index - 1].size
                return
            elif self._hit_test_handle(active_rect.right(), active_rect.bottom(), pos):
                self._active_drag = 'resize'
                self._resize_handle = 'se'
                self._start_mouse = pos
                self._start_size = self._logo_layers[self._selected_index - 1].size
                return
            elif self._hit_test_handle(active_rect.left() + active_rect.width() // 2, active_rect.top(), pos):
                self._active_drag = 'resize'
                self._resize_handle = 'n'
                self._start_mouse = pos
                self._start_size = self._logo_layers[self._selected_index - 1].size
                return
            elif self._hit_test_handle(active_rect.left() + active_rect.width() // 2, active_rect.bottom(), pos):
                self._active_drag = 'resize'
                self._resize_handle = 's'
                self._start_mouse = pos
                self._start_size = self._logo_layers[self._selected_index - 1].size
                return
            elif self._hit_test_handle(active_rect.left(), active_rect.top() + active_rect.height() // 2, pos):
                self._active_drag = 'resize'
                self._resize_handle = 'w'
                self._start_mouse = pos
                self._start_size = self._logo_layers[self._selected_index - 1].size
                return
            elif self._hit_test_handle(active_rect.right(), active_rect.top() + active_rect.height() // 2, pos):
                self._active_drag = 'resize'
                self._resize_handle = 'e'
                self._start_mouse = pos
                self._start_size = self._logo_layers[self._selected_index - 1].size
                return

        # Click inside any enabled layer
        for i in sorted(self._layer_rects.keys(), reverse=True):
            rect = self._layer_rects[i]
            if rect.contains(pos):
                self.select_layer(i)
                self._active_drag = 'move'
                self._start_mouse = pos
                cfg = self._logo_layers[i - 1]
                self._start_margin_l = cfg.margin_l
                self._start_margin_r = cfg.margin_r
                self._start_margin_t = cfg.margin_t
                self._start_margin_b = cfg.margin_b
                return

        # Click outside all layers -> deselect
        self.select_layer(None)

    def _hit_test_handle(self, hx: int, hy: int, mouse_pos: QPoint) -> bool:
        return abs(hx - mouse_pos.x()) <= 8 and abs(hy - mouse_pos.y()) <= 8

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint()
        if not self._active_drag:
            self._update_cursor(pos)
            return

        dx = pos.x() - self._start_mouse.x()
        dy = pos.y() - self._start_mouse.y()

        scale_x = self._ws_w_rendered / float(self._ws_w) if self._ws_w_rendered > 0 else 1.0
        scale_y = self._ws_h_rendered / float(self._ws_h) if self._ws_h_rendered > 0 else 1.0

        ws_dx = int(dx / scale_x)
        ws_dy = int(dy / scale_y)

        # 1. Moving layer position
        if self._active_drag == 'move':
            cfg = self._logo_layers[self._selected_index - 1]
            if cfg.position == 0:  # BR
                cfg.margin_r = max(0, self._start_margin_r - ws_dx)
                cfg.margin_b = max(0, self._start_margin_b - ws_dy)
            elif cfg.position == 1:  # BL
                cfg.margin_l = max(0, self._start_margin_l + ws_dx)
                cfg.margin_b = max(0, self._start_margin_b - ws_dy)
            elif cfg.position == 2:  # TR
                cfg.margin_r = max(0, self._start_margin_r - ws_dx)
                cfg.margin_t = max(0, self._start_margin_t + ws_dy)
            elif cfg.position == 3:  # TL
                cfg.margin_l = max(0, self._start_margin_l + ws_dx)
                cfg.margin_t = max(0, self._start_margin_t + ws_dy)
            else:  # Center (4)
                cfg.margin_l = max(0, self._start_margin_l + ws_dx)
                cfg.margin_r = max(0, self._start_margin_r - ws_dx)
                cfg.margin_t = max(0, self._start_margin_t + ws_dy)
                cfg.margin_b = max(0, self._start_margin_b - ws_dy)

            self.layerMoved.emit(self._selected_index, cfg.margin_t, cfg.margin_b, cfg.margin_l, cfg.margin_r)
            self.update()

        # 2. Resizing layer
        elif self._active_drag == 'resize':
            cfg = self._logo_layers[self._selected_index - 1]
            if self._resize_handle in ('se', 'ne', 'e'):
                new_size = max(20, min(500, self._start_size + ws_dx))
            elif self._resize_handle in ('sw', 'nw', 'w'):
                new_size = max(20, min(500, self._start_size - ws_dx))
            elif self._resize_handle == 's':
                new_size = max(20, min(500, self._start_size + ws_dy))
            else: # 'n'
                new_size = max(20, min(500, self._start_size - ws_dy))
                
            cfg.size = new_size
            self.layerResized.emit(self._selected_index, new_size)
            self.update()

        # 3. Cropping layer
        elif self._active_drag == 'crop-resize':
            cfg = self._logo_layers[self._selected_index - 1]
            uncropped_rect = self._uncropped_layer_rects[self._selected_index]
            ws_layer_w = int(uncropped_rect.width() / scale_x)
            ws_layer_h = int(uncropped_rect.height() / scale_y)

            if self._crop_handle == 'n':
                cfg.crop_t = max(0, min(ws_layer_h - cfg.crop_b - 10, self._start_crop_t + ws_dy))
            elif self._crop_handle == 's':
                cfg.crop_b = max(0, min(ws_layer_h - cfg.crop_t - 10, self._start_crop_b - ws_dy))
            elif self._crop_handle == 'w':
                cfg.crop_l = max(0, min(ws_layer_w - cfg.crop_r - 10, self._start_crop_l + ws_dx))
            elif self._crop_handle == 'e':
                cfg.crop_r = max(0, min(ws_layer_w - cfg.crop_l - 10, self._start_crop_r - ws_dx))

            self.layerCropped.emit(self._selected_index, cfg.crop_t, cfg.crop_b, cfg.crop_l, cfg.crop_r)
            self.update()

    def mouseReleaseEvent(self, event):
        self._active_drag = None
        self._resize_handle = None
        self._crop_handle = None
        self.setCursor(Qt.CursorShape.ArrowCursor)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = 5.0 if event.angleDelta().y() > 0 else -5.0
            new_zoom = max(20.0, min(300.0, getattr(self, "_bg_zoom", 100.0) + delta))
            self.bgZoomChanged.emit(new_zoom)
            event.accept()
            return
        super().wheelEvent(event)

    def _update_cursor(self, pos: QPoint):
        if hasattr(self, "_eyedropper_active") and self._eyedropper_active > 0:
            self.setCursor(Qt.CursorShape.CrossCursor)
            return

        if self._is_crop_mode:
            active_rect = self._layer_rects.get(self._selected_index)
            if active_rect:
                if self._hit_test_handle(self._crop_rect.left() + self._crop_rect.width() // 2, self._crop_rect.top(), pos):
                    self.setCursor(Qt.CursorShape.SizeVerCursor)
                elif self._hit_test_handle(self._crop_rect.left() + self._crop_rect.width() // 2, self._crop_rect.bottom(), pos):
                    self.setCursor(Qt.CursorShape.SizeVerCursor)
                elif self._hit_test_handle(self._crop_rect.left(), self._crop_rect.top() + self._crop_rect.height() // 2, pos):
                    self.setCursor(Qt.CursorShape.SizeHorCursor)
                elif self._hit_test_handle(self._crop_rect.right(), self._crop_rect.top() + self._crop_rect.height() // 2, pos):
                    self.setCursor(Qt.CursorShape.SizeHorCursor)
                elif self._crop_rect.contains(pos):
                    self.setCursor(Qt.CursorShape.SizeAllCursor)
                else:
                    self.setCursor(Qt.CursorShape.ArrowCursor)
            return

        active_rect = self._layer_rects.get(self._selected_index)
        if active_rect:
            if (self._hit_test_handle(active_rect.left(), active_rect.top(), pos) or
                self._hit_test_handle(active_rect.right(), active_rect.bottom(), pos)):
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
                return
            elif (self._hit_test_handle(active_rect.right(), active_rect.top(), pos) or
                  self._hit_test_handle(active_rect.left(), active_rect.bottom(), pos)):
                self.setCursor(Qt.CursorShape.SizeBDiagCursor)
                return
            elif (self._hit_test_handle(active_rect.left() + active_rect.width() // 2, active_rect.top(), pos) or
                  self._hit_test_handle(active_rect.left() + active_rect.width() // 2, active_rect.bottom(), pos)):
                self.setCursor(Qt.CursorShape.SizeVerCursor)
                return
            elif (self._hit_test_handle(active_rect.left(), active_rect.top() + active_rect.height() // 2, pos) or
                  self._hit_test_handle(active_rect.right(), active_rect.top() + active_rect.height() // 2, pos)):
                self.setCursor(Qt.CursorShape.SizeHorCursor)
                return

        for rect in self._layer_rects.values():
            if rect.contains(pos):
                self.setCursor(Qt.CursorShape.SizeAllCursor)
                return

        self.setCursor(Qt.CursorShape.ArrowCursor)

    def _draw_logo(self, p: QPainter, vx: int, vy: int, vw: int, vh: int, scale_factor: float):
        if not hasattr(self, "_logo_layers") or not self._logo_layers:
            return
            
        self._layer_rects.clear()
        self._uncropped_layer_rects.clear()
        
        colors = {
            1: (QColor(37, 99, 235), QColor(96, 165, 250), "L1"),
            2: (QColor(16, 185, 129), QColor(52, 211, 153), "L2"),
            3: (QColor(217, 70, 239), QColor(240, 171, 252), "L3"),
            4: (QColor(245, 158, 11), QColor(251, 191, 36), "L4"),
            5: (QColor(99, 102, 241), QColor(129, 140, 248), "L5")
        }
        
        p.save()
        
        for idx in range(1, 6):
            if idx > len(self._logo_layers):
                continue
            layer = self._logo_layers[idx - 1]
            if not layer.enabled or not layer.path:
                continue
                
            orig_img = self._logo_images.get(layer.path)
            if not orig_img or orig_img.isNull():
                continue
                
            rect = self._get_layer_rect(idx, vx, vy, vw, vh)
            if rect.isEmpty():
                continue
                
            bg_color, border_color, name = colors[idx]
            
            crop_t = getattr(layer, "crop_t", 0)
            crop_b = getattr(layer, "crop_b", 0)
            crop_l = getattr(layer, "crop_l", 0)
            crop_r = getattr(layer, "crop_r", 0)
            
            scale_x = vw / float(self._ws_w) if self._ws_w > 0 else 1.0
            scale_y = vh / float(self._ws_h) if self._ws_h > 0 else 1.0
            rl = int(crop_l * scale_x)
            rr = int(crop_r * scale_x)
            rt = int(crop_t * scale_y)
            rb = int(crop_b * scale_y)
            
            cropped_rect = QRect(
                rect.left() + rl,
                rect.top() + rt,
                rect.width() - rl - rr,
                rect.height() - rt - rb
            )
            
            self._uncropped_layer_rects[idx] = rect
            self._layer_rects[idx] = cropped_rect
            
            p.save()
            if self._is_crop_mode and idx == self._selected_index:
                p.setPen(QPen(QColor(border_color.red(), border_color.green(), border_color.blue(), 80), 1, Qt.PenStyle.DotLine))
                p.setBrush(QBrush(QColor(bg_color.red(), bg_color.green(), bg_color.blue(), 15)))
                p.drawRect(rect)
                
            img = self._get_processed_logo(idx, orig_img, layer)
            if img and not img.isNull():
                p.save()
                p.setOpacity(layer.opacity)
                p.drawImage(cropped_rect, img)
                p.restore()
                
                if idx == self._selected_index:
                    p.fillRect(cropped_rect, QColor(bg_color.red(), bg_color.green(), bg_color.blue(), 25))
            
            p.setPen(QPen(border_color, 2 if idx == self._selected_index else 1))
            if idx == self._selected_index:
                p.setPen(QPen(border_color, 2, Qt.PenStyle.DashLine))
            p.drawRect(cropped_rect)
            
            p.setPen(QPen(QColor("#000000")))
            p.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
            p.drawText(cropped_rect.translated(1, 1), Qt.AlignmentFlag.AlignCenter, name)
            p.setPen(QPen(QColor("#FFFFFF")))
            p.drawText(cropped_rect, Qt.AlignmentFlag.AlignCenter, name)
            p.restore()
            
        active_rect = self._layer_rects.get(self._selected_index)
        if active_rect and not active_rect.isEmpty() and not self._is_crop_mode:
            p.save()
            border_color = colors[self._selected_index][1]
            p.setBrush(QBrush(border_color))
            p.setPen(QPen(QColor("#FFFFFF"), 1))
            
            p.drawRect(active_rect.left() - 3, active_rect.top() - 3, 6, 6)
            p.drawRect(active_rect.right() - 3, active_rect.top() - 3, 6, 6)
            p.drawRect(active_rect.left() - 3, active_rect.bottom() - 3, 6, 6)
            p.drawRect(active_rect.right() - 3, active_rect.bottom() - 3, 6, 6)
            p.drawRect(active_rect.left() + active_rect.width() // 2 - 3, active_rect.top() - 3, 6, 6)
            p.drawRect(active_rect.left() + active_rect.width() // 2 - 3, active_rect.bottom() - 3, 6, 6)
            p.drawRect(active_rect.left() - 3, active_rect.top() + active_rect.height() // 2 - 3, 6, 6)
            p.drawRect(active_rect.right() - 3, active_rect.top() + active_rect.height() // 2 - 3, 6, 6)
            p.restore()
            
        uncropped_rect = self._uncropped_layer_rects.get(self._selected_index)
        if self._is_crop_mode and uncropped_rect:
            p.save()
            layer = self._logo_layers[self._selected_index - 1]
            scale_x = vw / float(self._ws_w) if self._ws_w > 0 else 1.0
            scale_y = vh / float(self._ws_h) if self._ws_h > 0 else 1.0
            rl = int(layer.crop_l * scale_x)
            rr = int(layer.crop_r * scale_x)
            rt = int(layer.crop_t * scale_y)
            rb = int(layer.crop_b * scale_y)
            
            self._crop_rect = QRect(
                uncropped_rect.left() + rl,
                uncropped_rect.top() + rt,
                uncropped_rect.width() - rl - rr,
                uncropped_rect.height() - rt - rb
            )
            
            p.setClipRect(uncropped_rect)
            p.fillRect(uncropped_rect, QColor(0, 0, 0, 100))
            p.setClipping(False)
            
            p.setPen(QPen(QColor("#f59e0b"), 2, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(self._crop_rect)
            
            p.setBrush(QBrush(QColor("#f59e0b")))
            p.setPen(QPen(QColor("#FFFFFF"), 1))
            
            p.drawRect(self._crop_rect.left() + self._crop_rect.width() // 2 - 3, self._crop_rect.top() - 3, 6, 6)
            p.drawRect(self._crop_rect.left() + self._crop_rect.width() // 2 - 3, self._crop_rect.bottom() - 3, 6, 6)
            p.drawRect(self._crop_rect.left() - 3, self._crop_rect.top() + self._crop_rect.height() // 2 - 3, 6, 6)
            p.drawRect(self._crop_rect.right() - 3, self._crop_rect.top() + self._crop_rect.height() // 2 - 3, 6, 6)
            p.restore()
        p.restore()


    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cw = self.width()
        ch = self.height()

        p.fillRect(0, 0, cw, ch, QColor("#0A0A0A"))

        # Base workspace coordinates on the target resolution (self._ws_w and self._ws_h)
        target_w = self._ws_w
        target_h = self._ws_h
        
        scale_factor = min(cw / float(target_w), ch / float(target_h))
        vw = int(target_w * scale_factor)
        vh = int(target_h * scale_factor)
        vx = (cw - vw) // 2
        vy = (ch - vh) // 2

        self._ws_x = vx
        self._ws_y = vy
        self._ws_w_rendered = vw
        self._ws_h_rendered = vh

        # Draw workspace background (simulates output video canvas area)
        p.fillRect(vx, vy, vw, vh, QColor("#1e293b"))

        # Draw frame image letterboxed/pillarboxed inside the target workspace if available
        if self._frame_img and not self._frame_img.isNull():
            img_w = self._frame_img.width()
            img_h = self._frame_img.height()
            img_scale = min(vw / float(img_w), vh / float(img_h)) if img_w > 0 and img_h > 0 else 1.0
            zoom = getattr(self, "_bg_zoom", 100.0) / 100.0
            draw_w = int(img_w * img_scale * zoom)
            draw_h = int(img_h * img_scale * zoom)
            draw_x = vx + (vw - draw_w) // 2
            draw_y = vy + (vh - draw_h) // 2

            p.save()
            p.setClipRect(vx, vy, vw, vh)
            p.drawImage(QRect(draw_x, draw_y, draw_w, draw_h), self._frame_img)
            p.restore()

        # Vignette overlay (optional, only within workspace)
        vignette = QRadialGradient(cw / 2, ch / 2, max(cw, ch) * 0.7)
        vignette.setColorAt(0.0, QColor(0, 0, 0, 0))
        vignette.setColorAt(1.0, QColor(0, 0, 0, 60))
        
        p.save()
        p.setClipRect(vx, vy, vw, vh)
        p.fillRect(vx, vy, vw, vh, vignette)
        p.restore()

        # Draw logo layers (using the target resolution's coordinates)
        self._draw_logo(p, vx, vy, vw, vh, scale_factor)

        # Paint subtitles
        p.save()
        p.translate(vx, vy)
        self._paint_subtitle(p, vw, vh, target_w, target_h)
        p.restore()


# ---------------------------------------------------------------------------
# Appearance Panel — collapsible sections for Fill / Stroke / BG / Shadow
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Toggle switch (replaces checkbox for on/off)
# ---------------------------------------------------------------------------

class ToggleSwitch(QWidget):
    """A compact iOS-style toggle switch."""

    toggled = pyqtSignal(bool)

    def __init__(self, initial: bool = False, parent=None):
        super().__init__(parent)
        self._on = initial
        self.setFixedSize(36, 20)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Bật hoặc tắt nhóm")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(self._ss())
        self.toggled.connect

    def isChecked(self) -> bool:
        return self._on

    def setChecked(self, on: bool):
        if self._on == on:
            return
        self._on = on
        self.setStyleSheet(self._ss())
        self.toggled.emit(on)

    def _ss(self) -> str:
        track = C_ACCENT if self._on else C_BORDER
        thumb = C_TEXT if self._on else C_TEXT_MUTED
        pos = "right: 2px" if self._on else "left: 2px"
        return (
            f"QWidget {{ background: transparent; }}"
            f"QWidget QLabel {{ background: {track}; border-radius: 9px; "
            f"border: none; spacing: 0; padding: 0; }}"
            f"QWidget::item {{ background: {track}; border-radius: 9px; }}"
        )

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        # Track
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(C_ACCENT if self._on else C_BORDER))
        p.drawRoundedRect(0, 0, 36, 20, 10, 10)
        # Thumb
        thumb_x = 18 if self._on else 2
        p.setBrush(QColor(C_TEXT if self._on else C_TEXT_MUTED))
        p.drawEllipse(thumb_x, 2, 16, 16)

    def mousePressEvent(self, event):
        self.setChecked(not self._on)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.setChecked(not self._on)
            event.accept()
            return
        super().keyPressEvent(event)

    def changeEvent(self, event):
        if event.type() == event.Type.EnabledChange:
            opacity = "1.0" if self.isEnabled() else "0.4"
            self.setStyleSheet(f"QWidget {{ opacity: {opacity}; }}")


# ---------------------------------------------------------------------------
# Subtitle Style Editor — redesigned professional panel
# ---------------------------------------------------------------------------

class SubtitleStyleEditor(QWidget):
    """
    Professional subtitle style editor with:
      - Compact 3-section layout: Text | Appearance | Layout
      - Visual 3x3 alignment grid
      - Toggle switches instead of checkboxes
      - 40x20 px colour swatches
      - Grid-aligned rows
      - Preset bar: Save / Load / Delete / Defaults
      - Live preview canvas on the right
    """

    style_changed = pyqtSignal(object)

    FONTS = [
        "Arial", "Roboto", "Montserrat", "Open Sans", "Inter",
        "Be Vietnam Pro", "Noto Sans", "Helvetica", "Calibri",
        "Impact", "Lexend", "Oswald", "Quicksand", "Segoe UI",
        "Verdana", "Tahoma", "Georgia", "Times New Roman",
    ]

    PRESETS_BUILTIN = {
        "Classic": SubtitleStylePreset(
            name="Classic",
            font_name="Arial", font_size=36,
            font_color="#FFFFFF",
            stroke_color="#000000", stroke_width=2.0, stroke_enabled=True,
            bg_color="#000000", bg_opacity=0.7, bg_padding_x=12, bg_padding_y=6,
            bg_corner_radius=4, bg_enabled=True,
            shadow_color="#000000", shadow_opacity=0, shadow_angle=45,
            shadow_distance=0, shadow_blur=0, shadow_enabled=False,
            alignment=2, margin_v=50, margin_l=20, margin_r=20,
        ),
        "Cinematic": SubtitleStylePreset(
            name="Cinematic",
            font_name="Montserrat", font_size=32,
            font_color="#F5F5F5",
            stroke_color="#000000", stroke_width=3.0, stroke_enabled=True,
            bg_color="#1a1a1a", bg_opacity=0.85, bg_padding_x=20, bg_padding_y=8,
            bg_corner_radius=0, bg_enabled=True,
            shadow_color="#000000", shadow_opacity=0.5, shadow_angle=315,
            shadow_distance=4, shadow_blur=8, shadow_enabled=True,
            alignment=2, margin_v=60, margin_l=40, margin_r=40,
        ),
        "Clean": SubtitleStylePreset(
            name="Clean",
            font_name="Open Sans", font_size=38,
            font_color="#FFFFFF",
            stroke_color="#000000", stroke_width=1.5, stroke_enabled=True,
            bg_color="#000000", bg_opacity=0.6, bg_padding_x=16, bg_padding_y=6,
            bg_corner_radius=8, bg_enabled=True,
            shadow_color="#000000", shadow_opacity=0, shadow_angle=45,
            shadow_distance=0, shadow_blur=0, shadow_enabled=False,
            alignment=2, margin_v=50, margin_l=30, margin_r=30,
        ),
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self._preset_name = "Classic"
        self._presets = {}  # user-saved presets
        self._build_ui()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_style(self) -> SubtitleStylePreset:
        return SubtitleStylePreset(
            name=self._preset_name,
            font_name=self._cmb_font.currentText(),
            font_size=self._spn_size.value(),
            font_color=self._btn_font_color.color(),
            stroke_color=self._btn_stroke_color.color(),
            stroke_width=self._spn_stroke_width.value(),
            stroke_enabled=self._sw_stroke.isChecked(),
            bg_color=self._btn_bg_color.color(),
            bg_opacity=self._spn_bg_opacity.value() / 100.0,
            bg_padding_x=self._spn_bg_pad_x.value(),
            bg_padding_y=self._spn_bg_pad_y.value(),
            bg_corner_radius=self._spn_bg_radius.value(),
            bg_enabled=self._sw_bg.isChecked(),
            shadow_color=self._btn_shadow_color.color(),
            shadow_opacity=self._spn_shadow_opacity.value() / 100.0,
            shadow_angle=float(self._spn_shadow_angle.value()),
            shadow_distance=float(self._spn_shadow_dist.value()),
            shadow_blur=float(self._spn_shadow_blur.value()),
            shadow_enabled=self._sw_shadow.isChecked(),
            alignment=self._current_alignment(),
            margin_v=self._spn_margin_v.value(),
            margin_l=self._spn_margin_l.value(),
            margin_r=self._spn_margin_r.value(),
        )

    def set_frame(self, frame: QImage | QPixmap | None):
        """Set the background video/image frame for the live preview."""
        self._preview.set_frame(frame)

    def reload_srt_entries(self, srt_file: str | None):
        """Reload SRT entries from disk and refresh preview.

        Called after external timing changes so the live preview
        always shows up-to-date data.
        """
        self._preview.reload_srt(srt_file)

    def load_from_style(self, style: SubtitleStylePreset):
        self._preset_name = style.name
        idx = self._cmb_font.findText(style.font_name)
        if idx >= 0:
            self._cmb_font.setCurrentIndex(idx)
        self._spn_size.setValue(style.font_size)
        self._btn_font_color.set_color(style.font_color)
        self._btn_stroke_color.set_color(style.stroke_color)
        self._spn_stroke_width.setValue(style.stroke_width)
        self._sw_stroke.setChecked(style.stroke_enabled)
        self._btn_bg_color.set_color(style.bg_color)
        self._spn_bg_opacity.setValue(int(style.bg_opacity * 100))
        self._spn_bg_pad_x.setValue(style.bg_padding_x)
        self._spn_bg_pad_y.setValue(style.bg_padding_y)
        self._spn_bg_radius.setValue(style.bg_corner_radius)
        self._sw_bg.setChecked(style.bg_enabled)
        self._btn_shadow_color.set_color(style.shadow_color)
        self._spn_shadow_opacity.setValue(int(style.shadow_opacity * 100))
        self._spn_shadow_angle.setValue(int(style.shadow_angle))
        self._spn_shadow_dist.setValue(int(style.shadow_distance))
        self._spn_shadow_blur.setValue(int(style.shadow_blur))
        self._sw_shadow.setChecked(style.shadow_enabled)
        self._set_alignment_button(style.alignment)
        self._spn_margin_v.setValue(style.margin_v)
        self._spn_margin_l.setValue(style.margin_l)
        self._spn_margin_r.setValue(style.margin_r)
        self._refresh_preview()

    # ------------------------------------------------------------------
    # UI builder
    # ------------------------------------------------------------------

    def _build_ui(self):
        self.setStyleSheet(f"background: {C_BG};")
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 4, 0, 4)
        root.setSpacing(10)

        # Left: controls panel
        self._ctrl = QWidget()
        # Keep the inspector wide enough for labels, spinbox text and arrow buttons.
        self._ctrl.setMinimumWidth(0)
        self._ctrl.setStyleSheet(f"background: {C_BG};")
        ctrlLay = QVBoxLayout(self._ctrl)
        ctrlLay.setContentsMargins(0, 0, 0, 0)
        ctrlLay.setSpacing(6)

        # Add preset bar on top
        self._preset_bar = self._build_preset_bar()
        ctrlLay.addWidget(self._preset_bar)

        # Create a QScrollArea for VERTICAL scrolling of sections
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setStyleSheet(f"""
            QScrollArea {{
                border: none;
                background-color: transparent;
            }}
        """)

        # Container widget for sections arranged VERTICALLY
        scroll_widget = QWidget()
        scroll_widget.setMinimumWidth(0)
        scroll_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        scroll_widget.setStyleSheet("background-color: transparent;")
        scroll_layout = QVBoxLayout(scroll_widget)
        scroll_layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        scroll_layout.setContentsMargins(0, 4, 0, 28)
        scroll_layout.setSpacing(10)

        # Build and add sections VERTICALLY
        scroll_layout.addWidget(self._build_text_section())
        scroll_layout.addWidget(self._build_appearance_section())
        scroll_layout.addWidget(self._build_layout_section())
        scroll_layout.addStretch()

        scroll.setWidget(scroll_widget)
        ctrlLay.addWidget(scroll, 1)

        # Right: live preview
        self._preview = LiveFramePreview()
        self._preview.setMinimumWidth(320)
        self._preview.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        root.addWidget(self._ctrl, 1)
        root.addWidget(self._preview, 1)

        self._set_alignment_button(2)

    def hide_preset_bar(self):
        if hasattr(self, "_preset_bar"):
            self._preset_bar.setVisible(False)


    def reload_srt(self, srt_path: str):
        if hasattr(self, "_preview"):
            self._preview.reload_srt(srt_path)

    # ---- Preset bar ----

    def _build_preset_bar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("subtitlePresetBar")
        bar.setFixedHeight(32)
        bar.setStyleSheet(
            f"QFrame#subtitlePresetBar {{ background: {C_SECTION_BG}; border-radius: 5px; border: 1px solid {C_BORDER}; }}"
        )
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(8, 0, 8, 0)
        lay.setSpacing(6)

        title = QLabel("Mẫu")
        title.setStyleSheet(f"color: {C_TEXT}; font-size: 11px; font-weight: 600;")
        lay.addWidget(title)

        lay.addSpacing(4)

        self._cmb_preset = QComboBox()
        self._cmb_preset.addItems(list(self.PRESETS_BUILTIN.keys()))
        self._cmb_preset.setFixedWidth(110)
        self._cmb_preset.currentIndexChanged.connect(self._on_preset_selected)
        self._cmb_preset.setStyleSheet(self._cmb_style(28))
        lay.addWidget(self._cmb_preset)

        for icon, tip, handler in [
            ("💾", "Lưu mẫu", self._save_preset),
            ("🗑", "Xóa mẫu", self._delete_preset),
            ("↺", "Khôi phục mặc định", self._reset_defaults),
        ]:
            btn = QPushButton(icon)
            btn.setFixedSize(28, 22)
            btn.setToolTip(tip)
            btn.setAccessibleName(tip)
            btn.setStyleSheet(self._icon_btn_style())
            btn.clicked.connect(handler)
            lay.addWidget(btn)

        lay.addStretch()
        return bar

    # ---- TEXT section ----

    def _build_text_section(self) -> QWidget:
        sec = QFrame()
        sec.setObjectName("subtitleTextSection")
        sec.setStyleSheet(
            f"QFrame#subtitleTextSection {{ background: {C_SECTION_BG}; border-radius: 5px; border: 1px solid {C_BORDER}; }}"
        )
        lay = QGridLayout(sec)
        lay.setContentsMargins(6, 8, 6, 8)
        lay.setHorizontalSpacing(8)
        lay.setVerticalSpacing(6)
        lay.setColumnStretch(1, 1)

        # Row 0: Font | Size
        lay.addWidget(QLabel("Phông chữ"), 0, 0)
        self._cmb_font = QComboBox()
        
        # Lọc danh sách FONTS để chỉ hiển thị những font chữ thực sự đã cài trên hệ thống
        from PyQt6.QtGui import QFontDatabase
        system_fonts = QFontDatabase.families()
        available_fonts = [f for f in self.FONTS if f in system_fonts]
        if not available_fonts:
            available_fonts = ["Arial"]
            
        self._cmb_font.addItems(available_fonts)
        self._cmb_font.setStyleSheet(self._cmb_style(26))
        self._cmb_font.currentIndexChanged.connect(self._on_changed)
        lay.addWidget(self._cmb_font, 0, 1)

        lay.addWidget(QLabel("Cỡ"), 1, 0)
        self._spn_size = self._spin(14, 120, 36, 2, "", 60)
        self._spn_size.valueChanged.connect(self._on_changed)
        lay.addWidget(self._spn_size, 1, 1)

        # Row 1: Color | Fill color
        lay.addWidget(QLabel("Màu"), 2, 0)
        self._btn_font_color = ColorPickerButton("#FFFFFF")
        self._btn_font_color.color_changed.connect(self._on_changed)
        lay.addWidget(self._btn_font_color, 2, 1)

        compact_flow = FlowWidget()
        compact_flow.add_field("Cỡ:", self._spn_size)
        compact_flow.add_field("Màu:", self._btn_font_color)
        lay.addWidget(compact_flow, 1, 0, 2, 2)
        for label in sec.findChildren(QLabel, options=Qt.FindChildOption.FindDirectChildrenOnly):
            if label.text() in {"Cỡ", "Màu"}:
                label.hide()

        for w in sec.findChildren(QLabel):
            w.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
            w.setStyleSheet(f"color: {C_TEXT_MUTED}; font-size: 11px; border: none; background: transparent;")
            if not w.toolTip():
                w.setToolTip(w.text())
        return sec

    # ---- APPEARANCE section ----

    def _build_appearance_section(self) -> QWidget:
        sec = QFrame()
        sec.setObjectName("subtitleAppearanceSection")
        sec.setStyleSheet(
            f"QFrame#subtitleAppearanceSection {{ background: {C_SECTION_BG}; border-radius: 5px; border: 1px solid {C_BORDER}; }}"
        )
        lay = QGridLayout(sec)
        lay.setContentsMargins(6, 8, 6, 8)
        lay.setHorizontalSpacing(8)
        lay.setVerticalSpacing(6)
        lay.setColumnStretch(1, 1)

        # Stroke row
        lay.addWidget(QLabel("Stroke"), 0, 0)
        self._sw_stroke = ToggleSwitch(True)
        self._sw_stroke.toggled.connect(self._on_changed)
        lay.addWidget(self._sw_stroke, 0, 1, alignment=Qt.AlignmentFlag.AlignLeft)

        lay.addWidget(QLabel("Color"), 1, 0)
        self._btn_stroke_color = ColorPickerButton("#000000")
        self._btn_stroke_color.color_changed.connect(self._on_changed)
        lay.addWidget(self._btn_stroke_color, 1, 1)

        lay.addWidget(QLabel("Width"), 2, 0)
        self._spn_stroke_width = self._spin(0, 12, 2.0, 0.5, "px", 60, dbl=True)
        self._spn_stroke_width.valueChanged.connect(self._on_changed)
        lay.addWidget(self._spn_stroke_width, 2, 1)

        # Background row
        lay.addWidget(QLabel("BG"), 3, 0)
        self._sw_bg = ToggleSwitch(True)
        self._sw_bg.toggled.connect(self._on_changed)
        lay.addWidget(self._sw_bg, 3, 1, alignment=Qt.AlignmentFlag.AlignLeft)

        lay.addWidget(QLabel("Color"), 4, 0)
        self._btn_bg_color = ColorPickerButton("#000000")
        self._btn_bg_color.color_changed.connect(self._on_changed)
        lay.addWidget(self._btn_bg_color, 4, 1)

        lay.addWidget(QLabel("Opacity"), 5, 0)
        self._spn_bg_opacity = self._spin(0, 100, 70, 5, "%", 60)
        self._spn_bg_opacity.valueChanged.connect(self._on_changed)
        lay.addWidget(self._spn_bg_opacity, 5, 1)

        # Padding row
        lay.addWidget(QLabel("Đệm ngang"), 6, 0)
        self._spn_bg_pad_x = self._spin(0, 80, 12, 1, "px", 60)
        self._spn_bg_pad_x.valueChanged.connect(self._on_changed)
        lay.addWidget(self._spn_bg_pad_x, 6, 1)

        lay.addWidget(QLabel("Đệm dọc"), 7, 0)
        self._spn_bg_pad_y = self._spin(0, 40, 6, 1, "px", 60)
        self._spn_bg_pad_y.valueChanged.connect(self._on_changed)
        lay.addWidget(self._spn_bg_pad_y, 7, 1)

        lay.addWidget(QLabel("Radius"), 8, 0)
        self._spn_bg_radius = self._spin(0, 40, 4, 1, "px", 60)
        self._spn_bg_radius.valueChanged.connect(self._on_changed)
        lay.addWidget(self._spn_bg_radius, 8, 1)

        # Shadow row
        lay.addWidget(QLabel("Shadow"), 9, 0)
        self._sw_shadow = ToggleSwitch(False)
        self._sw_shadow.toggled.connect(self._on_changed)
        lay.addWidget(self._sw_shadow, 9, 1, alignment=Qt.AlignmentFlag.AlignLeft)

        lay.addWidget(QLabel("Color"), 10, 0)
        self._btn_shadow_color = ColorPickerButton("#000000")
        self._btn_shadow_color.color_changed.connect(self._on_changed)
        lay.addWidget(self._btn_shadow_color, 10, 1)

        lay.addWidget(QLabel("Opacity"), 11, 0)
        self._spn_shadow_opacity = self._spin(0, 100, 80, 5, "%", 60)
        self._spn_shadow_opacity.valueChanged.connect(self._on_changed)
        lay.addWidget(self._spn_shadow_opacity, 11, 1)

        # Shadow angle/dist/blur row
        lay.addWidget(QLabel("Angle"), 12, 0)
        self._spn_shadow_angle = self._spin(0, 360, 45, 5, "°", 72)
        self._spn_shadow_angle.valueChanged.connect(self._on_changed)
        lay.addWidget(self._spn_shadow_angle, 12, 1)

        lay.addWidget(QLabel("Dist"), 13, 0)
        self._spn_shadow_dist = self._spin(0, 30, 4, 1, "px", 60)
        self._spn_shadow_dist.valueChanged.connect(self._on_changed)
        lay.addWidget(self._spn_shadow_dist, 13, 1)

        lay.addWidget(QLabel("Blur"), 14, 0)
        self._spn_shadow_blur = self._spin(0, 20, 3, 1, "px", 60)
        self._spn_shadow_blur.valueChanged.connect(self._on_changed)
        lay.addWidget(self._spn_shadow_blur, 14, 1)

        def add_group(row, title, toggle, fields):
            group = QFrame(sec)
            group_name = f"subtitleGroup_{row}"
            group.setObjectName(group_name)
            top_border = f"border-top: 1px solid {C_BORDER};" if row > 0 else "border-top: none;"
            group.setStyleSheet(
                f"QFrame#{group_name} {{ border: none; {top_border} border-radius: 0px; background: transparent; }}"
            )
            group_lay = QVBoxLayout(group)
            group_lay.setContentsMargins(2, 7, 2, 4)
            group_lay.setSpacing(6)
            header = QHBoxLayout()
            header.setContentsMargins(0, 0, 0, 0)
            title_label = QLabel(title)
            title_label.setStyleSheet(
                f"font-size: 11px; font-weight: 600; color: {C_TEXT}; border: none; background: transparent;"
            )
            header.addWidget(title_label)
            header.addStretch(1)
            toggle.setAccessibleName(f"Bật hoặc tắt {title.lower()}")
            header.addWidget(toggle)
            group_lay.addLayout(header)
            flow = FlowWidget()
            controls = []
            for field_label, control, field_width in fields:
                flow.add_field(field_label, control, input_width=field_width)
                controls.append(control)
            group_lay.addWidget(flow)

            def sync_enabled(on):
                flow.setEnabled(on)
                flow.setGraphicsEffect(None)
                flow.setStyleSheet("opacity: 1;" if on else "color: #777b86;")

            toggle.toggled.connect(sync_enabled)
            sync_enabled(toggle.isChecked())
            lay.addWidget(group, row, 0, 1, 2)

        add_group(0, "Viền", self._sw_stroke, (
            ("Màu", self._btn_stroke_color, 92),
            ("Rộng", self._spn_stroke_width, 112),
        ))
        add_group(1, "Nền", self._sw_bg, (
            ("Màu", self._btn_bg_color, 92),
            ("Độ mờ", self._spn_bg_opacity, 80),
            ("Đệm ngang", self._spn_bg_pad_x, 80),
            ("Đệm dọc", self._spn_bg_pad_y, 80),
            ("Bo góc", self._spn_bg_radius, 80),
        ))
        add_group(2, "Bóng", self._sw_shadow, (
            ("Màu", self._btn_shadow_color, 92),
            ("Độ mờ", self._spn_shadow_opacity, 80),
            ("Góc", self._spn_shadow_angle, 80),
            ("Khoảng cách", self._spn_shadow_dist, 80),
            ("Độ nhòe", self._spn_shadow_blur, 80),
        ))
        for label in sec.findChildren(QLabel, options=Qt.FindChildOption.FindDirectChildrenOnly):
            label.hide()

        for w in sec.findChildren(QLabel):
            w.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
            if w.font().weight() < QFont.Weight.DemiBold:
                w.setStyleSheet(f"color: {C_TEXT_MUTED}; font-size: 11px; border: none; background: transparent;")
            if not w.toolTip():
                w.setToolTip(w.text())
        return sec

    # ---- LAYOUT section ----

    def _build_layout_section(self) -> QWidget:
        sec = QFrame()
        sec.setObjectName("subtitleLayoutSection")
        sec.setStyleSheet(
            f"QFrame#subtitleLayoutSection {{ background: {C_SECTION_BG}; border-radius: 5px; border: 1px solid {C_BORDER}; }}"
        )
        lay = QGridLayout(sec)
        lay.setContentsMargins(6, 8, 6, 8)
        lay.setHorizontalSpacing(8)
        lay.setVerticalSpacing(6)
        lay.setColumnStretch(0, 0)
        lay.setColumnStretch(1, 1)

        # Alignment label
        lbl_align = QLabel("Vị trí")
        lbl_align.setStyleSheet(f"color: {C_TEXT_MUTED}; font-size: 11px; border: none; background: transparent;")
        lay.addWidget(lbl_align, 0, 0, 1, 2)

        # 3x3 alignment grid
        grid = QWidget()
        grid.setStyleSheet("background: transparent; border: none;")
        gridLay = QGridLayout(grid)
        gridLay.setContentsMargins(0, 0, 0, 0)
        gridLay.setSpacing(2)

        # (h_code, v_code) — h: 1=left, 5=center, 9=right, v: 1=top, 5=middle, 9=bottom
        # SSA alignment = h + v
        self._align_buttons: list[QPushButton] = []
        # SSA alignment keypad: 7=LT,8=CT,9=RT / 4=LM,5=CM,6=RM / 1=LB,2=CB,3=RB
        configs = [
            # row 0: top
            (("↖", 7),  ("↑", 8),  ("↗", 9)),
            # row 1: middle
            (("←", 4),  ("•", 5),  ("→", 6)),
            # row 2: bottom
            (("↙", 1),  ("↓", 2),  ("↘", 3)),
        ]
        for r, row in enumerate(configs):
            for c, (icon, code) in enumerate(row):
                btn = QPushButton(icon)
                btn.setFixedSize(30, 28)
                btn.setAccessibleName(f"Chọn vị trí phụ đề {code}")
                btn.setToolTip(f"Vị trí phụ đề {code}")
                btn.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                btn.setStyleSheet(self._align_btn_style(False))
                btn.clicked.connect(lambda _, b=btn: self._on_align_clicked(b))
                gridLay.addWidget(btn, r, c)
                self._align_buttons.append(btn)

        lay.addWidget(grid, 1, 0, 1, 2)

        # Margins row
        lbl_vm = QLabel("Lề dọc")
        lbl_vm.setStyleSheet(f"color: {C_TEXT_MUTED}; font-size: 11px;")
        lay.addWidget(lbl_vm, 2, 0)
        self._spn_margin_v = self._spin(0, 500, 50, 5, "px", 60)
        self._spn_margin_v.valueChanged.connect(self._on_changed)
        lay.addWidget(self._spn_margin_v, 2, 1)

        lbl_lm = QLabel("Lề trái")
        lbl_lm.setStyleSheet(f"color: {C_TEXT_MUTED}; font-size: 11px;")
        lay.addWidget(lbl_lm, 3, 0)
        self._spn_margin_l = self._spin(0, 200, 20, 5, "px", 60)
        self._spn_margin_l.valueChanged.connect(self._on_changed)
        lay.addWidget(self._spn_margin_l, 3, 1)

        lbl_rm = QLabel("Lề phải")
        lbl_rm.setStyleSheet(f"color: {C_TEXT_MUTED}; font-size: 11px;")
        lay.addWidget(lbl_rm, 4, 0)
        self._spn_margin_r = self._spin(0, 200, 20, 5, "px", 60)
        self._spn_margin_r.valueChanged.connect(self._on_changed)
        lay.addWidget(self._spn_margin_r, 4, 1)

        margin_flow = FlowWidget()
        margin_flow.add_field("Lề dọc", self._spn_margin_v)
        margin_flow.add_field("Lề trái", self._spn_margin_l)
        margin_flow.add_field("Lề phải", self._spn_margin_r)
        lay.addWidget(margin_flow, 2, 0, 3, 2)
        for label in (lbl_vm, lbl_lm, lbl_rm):
            label.hide()

        for w in sec.findChildren(QLabel):
            w.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
            w.setStyleSheet(f"color: {C_TEXT_MUTED}; font-size: 11px; border: none; background: transparent;")
            if not w.toolTip():
                w.setToolTip(w.text())

        return sec

    # ------------------------------------------------------------------
    # Style helpers
    # ------------------------------------------------------------------

    def _spin(self, min_v, max_v, val, step=1, suffix="", width=70, dbl=False):
        cls = QDoubleSpinBox if dbl else QSpinBox
        s = cls()
        if dbl:
            s.setDecimals(1)
        s.setRange(min_v, max_v)
        s.setValue(val)
        s.setSingleStep(step)
        if suffix in {"px", "%"}:
            suffix = f" {suffix}"
        s.setSuffix(suffix)
        # Reserve room for four digits, suffix and the native up/down buttons.
        # Let grid columns expand when there is additional inspector width.
        s.setMinimumWidth(max(84, width))
        s.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        s.setFixedHeight(28)
        s.setAlignment(Qt.AlignmentFlag.AlignRight)
        spin_font = s.font()
        spin_font.setPixelSize(11)
        s.setFont(spin_font)
        s.setStyleSheet(
            f"QSpinBox, QDoubleSpinBox {{ background: {C_ELEVATED_BG}; color: {C_TEXT}; "
            f"border: 1px solid {C_BORDER}; border-radius: 4px; "
            f"padding: 0px 4px 0px 6px; font-size: 11px; }}"
            + spinbox_arrows_qss(
                button_width=18,
                button_height=13,
                button_bg=C_HOVER,
                border_color=C_BORDER,
                divider_color=C_BORDER,
                hover_bg=None,
                radius=4,
                include_double=True,
            )
        )
        return s

    def _cmb_style(self, height=26) -> str:
        return (
            f"QComboBox {{ background: {C_ELEVATED_BG}; color: {C_TEXT}; "
            f"border: 1px solid {C_BORDER}; border-radius: 4px; "
            f"padding: 0px 8px; font-size: 11px; height: {height}px; }}"
            f"QComboBox:hover {{ border-color: {C_ACCENT}; }}"
            f"QComboBox::drop-down {{ border: none; width: 18px; }}"
            f"QComboBox::down-arrow {{ image: none; "
            f"border-left: 3px solid transparent; border-right: 3px solid transparent; "
            f"border-top: 4px solid {C_TEXT_MUTED}; }}"
            f"QComboBox QAbstractItemView {{ background: {C_ELEVATED_BG}; "
            f"color: {C_TEXT}; border: 1px solid {C_BORDER}; "
            f"selection-background-color: {C_ACCENT}; font-size: 11px; }}"
        )

    def _icon_btn_style(self) -> str:
        return (
            f"QPushButton {{ background: {C_ELEVATED_BG}; color: {C_TEXT}; "
            f"border: 1px solid {C_BORDER}; border-radius: 4px; "
            f"font-size: 12px; padding: 0; }}"
            f"QPushButton:hover {{ background: {C_HOVER}; border-color: {C_ACCENT}; }}"
            f"QPushButton:focus {{ border: 2px solid {C_ACCENT}; }}"
            f"QPushButton:disabled {{ color: #777b86; background: #191c26; border-color: #343845; }}"
        )

    def _align_btn_style(self, active: bool) -> str:
        bg = C_ACCENT if active else C_ELEVATED_BG
        color = C_TEXT if active else C_TEXT_MUTED
        border = C_ACCENT if active else C_BORDER
        return (
            f"QPushButton {{ background: {bg}; color: {color}; "
            f"border: 1px solid {border}; border-radius: 4px; "
            f"font-size: 12px; font-weight: {'bold' if active else 'normal'}; "
            f"padding: 0; }}"
            f"QPushButton:hover {{ background: {C_HOVER}; border-color: {C_ACCENT}; }}"
            f"QPushButton:focus {{ border: 2px solid {C_ACCENT}; }}"
            f"QPushButton:disabled {{ color: #777b86; background: #191c26; border-color: #343845; }}"
        )

    # ------------------------------------------------------------------
    # Alignment helpers
    # ------------------------------------------------------------------

    # SSA alignment: units = h(1L/2C/3R), tens = v(0T/1M/2B)
    # e.g. 10 = bottom-center, 1 = top-left, 9 = bottom-right
    _BUTTON_FROM_SSA = {  # SSA code -> btn grid index (0-8, row*3+col)
        # SSA keypad layout: 7-8-9=Top, 4-5-6=Mid, 1-2-3=Bottom
        7: 0, 8: 1, 9: 2,  # top row    (L/T, C/T, R/T)
        4: 3, 5: 4, 6: 5,  # middle row (L/M, C/M, R/M)
        1: 6, 2: 7, 3: 8,  # bottom row (L/B, C/B, R/B)
    }
    _SSA_FROM_BUTTON = {v: k for k, v in _BUTTON_FROM_SSA.items()}
    _ALIGN_ICONS = [
        "↖", "↑", "↗",   # top row
        "←", "•", "→",   # middle row
        "↙", "↓", "↘",   # bottom row
    ]

    def _current_alignment(self) -> int:
        checked = next((b for b in self._align_buttons if b.property("_active")), None)
        if checked:
            idx = self._align_buttons.index(checked)
            return self._SSA_FROM_BUTTON.get(idx, 10)
        return 10

    def _set_alignment_button(self, code: int):
        target_idx = self._BUTTON_FROM_SSA.get(code, 7)  # default: bottom-center
        for i, b in enumerate(self._align_buttons):
            active = (i == target_idx)
            b.setProperty("_active", active)
            b.setStyleSheet(self._align_btn_style(active))

    def _on_align_clicked(self, btn: QPushButton):
        for b in self._align_buttons:
            b.setProperty("_active", b is btn)
            b.setStyleSheet(self._align_btn_style(b is btn))
        self._on_changed()

    # ------------------------------------------------------------------
    # Preset handlers
    # ------------------------------------------------------------------

    def _on_preset_selected(self, idx: int):
        name = self._cmb_preset.currentText()
        preset = self.PRESETS_BUILTIN.get(name) or self._presets.get(name)
        if preset:
            self.load_from_style(preset)

    def _save_preset(self):
        from PyQt6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self, "Save Preset", "Preset name:")
        if ok and name.strip():
            name = name.strip()
            style = self.get_style()
            style.name = name
            self._presets[name] = style
            if name not in [self._cmb_preset.itemText(i) for i in range(self._cmb_preset.count())]:
                self._cmb_preset.addItem(name)
            idx = self._cmb_preset.findText(name)
            if idx >= 0:
                self._cmb_preset.setCurrentIndex(idx)

    def _delete_preset(self):
        name = self._cmb_preset.currentText()
        if name in self._presets:
            del self._presets[name]
            idx = self._cmb_preset.currentIndex()
            self._cmb_preset.removeItem(idx)
            self._cmb_preset.setCurrentIndex(max(0, idx - 1))
        elif name in self.PRESETS_BUILTIN:
            pass  # cannot delete built-in

    def _reset_defaults(self):
        self.load_from_style(self.PRESETS_BUILTIN["Classic"])

    # ------------------------------------------------------------------
    # Change signal
    # ------------------------------------------------------------------

    def _on_changed(self):
        self._refresh_preview()
        self.style_changed.emit(self.get_style())

    def _refresh_preview(self):
        style = self.get_style()
        self._preview.set_style(style)
        self._preview.set_sample_text("Day la phu de mau\nDay la dong thu hai")
