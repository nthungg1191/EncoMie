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
    translate_qss_for_theme,
)

from collections import OrderedDict
import math

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QComboBox, QSpinBox, QDoubleSpinBox, QCheckBox,
    QPushButton, QFrame, QSizePolicy,
    QLineEdit, QSlider, QDialog, QScrollArea, QLayout, QButtonGroup,
)
from PyQt6.QtCore import Qt, QRect, QRectF, QSize, pyqtSignal, QPoint
from PyQt6.QtGui import (
    QPainter, QColor, QFont, QPen, QBrush,
    QPainterPath, QImage, QPixmap,
    QMouseEvent,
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
        font.setPixelSize(max(6, int(style.font_size)))
        font.setBold(bool(getattr(style, "font_bold", False)))
        font.setItalic(bool(getattr(style, "font_italic", False)))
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

    def _draw_word_styled_lines(
        self,
        p: QPainter,
        word_lines: list[list[tuple[int, str]]],
        active_idx: int,
        mode: str,
        x: float,
        y: float,
        txt_w: float,
        h_anchor: float,
        style: SubtitleStylePreset,
        fm,
    ):
        """Draw word-level styled lines for `highlight` and `accumulate` modes."""
        font = QFont(style.font_name)
        px_size = max(6, int(style.font_size))
        font.setPixelSize(px_size)
        font.setBold(bool(getattr(style, "font_bold", False)))
        font.setItalic(bool(getattr(style, "font_italic", False)))
        p.setFont(font)

        line_h = fm.height()
        spacing = int(line_h * 0.15)
        ascent = fm.ascent()

        base_col = QColor(style.font_color)
        hl_col = QColor(getattr(style, "word_highlight_color", "#FFE600"))
        if not hl_col.isValid():
            hl_col = QColor("#FFE600")
        dim_unspoken = mode == "highlight" and bool(getattr(style, "word_dim_unspoken", False))
        hl_latest = mode == "accumulate" and bool(getattr(style, "word_highlight_latest", True))

        # Precompute word positions (wx, top_y, baseline_y, ww, w_idx, w_txt)
        positioned: list[tuple[float, float, float, float, int, str]] = []
        for li, w_ln in enumerate(word_lines):
            plain = " ".join(wt for _, wt in w_ln)
            line_w = fm.horizontalAdvance(plain)
            if h_anchor == 0.0:
                lx = x
            elif h_anchor == 0.5:
                lx = x + (txt_w - line_w) / 2.0
            else:
                lx = x + (txt_w - line_w)
            top_y = y - ascent + li * (line_h + spacing)
            base_y = y + li * (line_h + spacing)
            prefix: list[str] = []
            for w_idx, w_txt in w_ln:
                pre_str = (" ".join(prefix) + " ") if prefix else ""
                wx = lx + fm.horizontalAdvance(pre_str)
                ww = fm.horizontalAdvance(w_txt)
                positioned.append((wx, top_y, base_y, ww, w_idx, w_txt))
                prefix.append(w_txt)

        def _word_alpha(w_idx: int) -> float:
            if mode == "accumulate" and w_idx > active_idx:
                return 0.0
            if dim_unspoken and w_idx > active_idx:
                return 0.45
            return 1.0

        # 1. Text Shadow (when shadow is on and bg box is off)
        if style.shadow_enabled and not style.bg_enabled:
            rad = math.radians(style.shadow_angle)
            dx = style.shadow_distance * math.cos(rad)
            dy = style.shadow_distance * math.sin(rad)
            p.save()
            p.setPen(Qt.PenStyle.NoPen)
            for wx, _ty, base_y, _ww, w_idx, w_txt in positioned:
                a = _word_alpha(w_idx)
                if a <= 0.0:
                    continue
                sh = QColor(style.shadow_color)
                sh.setAlphaF(style.shadow_opacity * a)
                p.setBrush(sh)
                path = QPainterPath()
                path.addText(wx + dx, base_y + dy, font, w_txt)
                p.drawPath(path)
            p.restore()

        # 2. Stroke / Outline
        if style.stroke_enabled and style.stroke_width > 0:
            p.save()
            p.setBrush(Qt.BrushStyle.NoBrush)
            for wx, _ty, base_y, _ww, w_idx, w_txt in positioned:
                a = _word_alpha(w_idx)
                if a <= 0.0:
                    continue
                sc = QColor(style.stroke_color)
                sc.setAlphaF(a)
                pen_stroke = QPen(sc)
                pen_stroke.setWidthF(style.stroke_width * 2)
                pen_stroke.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                p.setPen(pen_stroke)
                path = QPainterPath()
                path.addText(wx, base_y, font, w_txt)
                p.drawPath(path)
            p.restore()

        # 3. Fill
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        for wx, _ty, base_y, _ww, w_idx, w_txt in positioned:
            a = _word_alpha(w_idx)
            if a <= 0.0:
                continue
            is_hl = (mode == "highlight" and w_idx == active_idx) or (
                mode == "accumulate" and w_idx == active_idx and hl_latest
            )
            fc = QColor(hl_col if is_hl else base_col)
            fc.setAlphaF(a)
            p.setBrush(fc)
            path = QPainterPath()
            path.addText(wx, base_y, font, w_txt)
            p.drawPath(path)
        p.restore()

    # ------------------------------------------------------------------
    # Shared paint pipeline
    # ------------------------------------------------------------------

    def _paint_subtitle(self, p: QPainter, cw: int, ch: int, video_w: int = 1280, video_h: int = 720):
        """Render subtitles in the height-normalized authoring space (matching ASS PlayResX x PlayResY)
        and scale smoothly onto (cw x ch) so font size, stroke width, padding, and
        line wrapping match export proportions across 720p, 1080p, and 9:16 vertical."""
        from core.video_processor import compute_subtitle_ref_res
        ref_w_i, ref_h_i = compute_subtitle_ref_res(int(video_w), int(video_h))
        ref_w = float(ref_w_i)
        ref_h = float(ref_h_i)
        scale_x = cw / ref_w if ref_w > 0 else 1.0
        scale_y = ch / ref_h if ref_h > 0 else 1.0
        if scale_x <= 0 or scale_y <= 0:
            return

        style = self._style
        margin_l = style.margin_l
        margin_r = style.margin_r
        margin_v = style.margin_v

        p.save()
        p.setClipRect(0, 0, cw, ch)
        p.scale(scale_x, scale_y)

        font = QFont(style.font_name)
        font.setPixelSize(max(6, int(style.font_size)))
        font.setBold(bool(getattr(style, "font_bold", False)))
        font.setItalic(bool(getattr(style, "font_italic", False)))
        p.setFont(font)
        fm = p.fontMetrics()

        # Show live playback override cue/text if playing 60s preview;
        # otherwise show first SRT entry (formatted according to Word-by-Word mode).
        override_cue = getattr(self, "_override_cue", None)
        override_text = getattr(self, "_override_text", None)
        wbw_render_words: list[tuple[int, str]] | None = None
        wbw_active_idx: int = 0
        wbw_render_mode: str = ""
        raw_text = ""

        if override_cue is not None:
            words_list = override_cue.get("words") or []
            if not words_list:
                p.restore()
                return
            wbw_render_mode = str(override_cue.get("mode") or "highlight")
            wbw_active_idx = max(0, min(len(words_list) - 1, int(override_cue.get("active_idx", 0))))
            fixed_pos = bool(getattr(style, "word_accumulate_fixed_pos", False))
            if wbw_render_mode == "accumulate" and not fixed_pos:
                wbw_render_words = [(i, w) for i, w in enumerate(words_list[: wbw_active_idx + 1])]
            else:
                wbw_render_words = [(i, w) for i, w in enumerate(words_list)]
        elif override_text is not None:
            raw_text = override_text
            if not raw_text:
                p.restore()
                return
        else:
            if self._entries:
                raw_text = self._entries[0].text
            else:
                raw_text = self._sample_text
            if getattr(style, "one_word_enabled", False):
                from core.word_aligner import format_caption_text, tokenize_entry
                mode = str(getattr(style, "word_caption_mode", "one_word") or "one_word")
                toks = tokenize_entry(raw_text)
                if mode in ("highlight", "accumulate") and toks:
                    gmax = int(getattr(style, "word_group_max_words", 0) or 0)
                    cap = gmax if gmax > 0 else 14
                    # If SRT is word-level (1 word/entry), join first several entries so static preview shows a phrase
                    if len(toks) == 1 and len(self._entries) > 1:
                        joined_toks: list[str] = []
                        for ent in self._entries[: max(cap, 6)]:
                            joined_toks.extend(tokenize_entry(ent.text))
                            if len(joined_toks) >= cap:
                                break
                        toks = joined_toks
                    sample_toks = toks[:cap]
                    upper = bool(getattr(style, "one_word_uppercase", False))
                    strip = bool(getattr(style, "one_word_strip_punct", False))
                    fmt_toks = [
                        ft for ft in (
                            format_caption_text(t, uppercase=upper, strip_punct=strip)
                            for t in sample_toks
                        )
                        if ft
                    ]
                    if not fmt_toks:
                        p.restore()
                        return
                    wbw_render_mode = mode
                    if mode == "highlight":
                        wbw_active_idx = min(1, len(fmt_toks) - 1)
                        wbw_render_words = [(i, w) for i, w in enumerate(fmt_toks)]
                    else:
                        wbw_active_idx = max(0, (len(fmt_toks) * 2) // 3 - 1)
                        if bool(getattr(style, "word_accumulate_fixed_pos", False)):
                            wbw_render_words = [(i, w) for i, w in enumerate(fmt_toks)]
                        else:
                            wbw_render_words = [(i, w) for i, w in enumerate(fmt_toks[: wbw_active_idx + 1])]
                else:
                    max_w = max(1, min(3, int(getattr(style, "one_word_max_words", 1))))
                    sample_chunk = " ".join(toks[:max_w]) if toks else raw_text
                    raw_text = format_caption_text(
                        sample_chunk,
                        uppercase=bool(getattr(style, "one_word_uppercase", True)),
                        strip_punct=bool(getattr(style, "one_word_strip_punct", True)),
                    )
                    if not raw_text:
                        p.restore()
                        return

        # Compute max text width allowed inside the logical video canvas
        max_allowed_w = max(20, int(ref_w) - margin_l - margin_r - 2 * style.bg_padding_x)
        word_lines_wrapped: list[list[tuple[int, str]]] | None = None
        if wbw_render_words is not None:
            from core.video_processor import _wrap_indexed_words
            word_lines_wrapped = _wrap_indexed_words(wbw_render_words, fm, max_allowed_w)
            lines = [" ".join(wt for _, wt in ln) for ln in word_lines_wrapped]
        else:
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
            int(ref_w), int(ref_h), inner_rect.width(), inner_rect.height(),
            h_a, v_a, margin_l, margin_r, margin_v,
        )

        inner_rect.translate(bx, by)
        self._sub_logical_rect = QRect(inner_rect)
        self._sub_ref_w = ref_w
        self._sub_ref_h = ref_h
        self._sub_scale_x = scale_x
        self._sub_scale_y = scale_y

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
        if word_lines_wrapped is not None:
            self._draw_word_styled_lines(
                p, word_lines_wrapped, wbw_active_idx, wbw_render_mode,
                txt_x, txt_y, txt_w, h_a, style, fm,
            )
        else:
            self._draw_text_with_stroke(p, lines, txt_x, txt_y, txt_w, h_a, style, fm)
        p.restore()

    # ------------------------------------------------------------------
    # Main paint
    # ------------------------------------------------------------------

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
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
    layerMaskChanged = pyqtSignal(int, float, float, float, float)
    bgZoomChanged = pyqtSignal(float)
    subtitleMoved = pyqtSignal(int, int, int, int)  # (alignment, margin_v, margin_l, margin_r)

    _LOGO_IMAGES_MAX = 16

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self._frame_img: QImage | None = None
        self._bg_zoom: float = 100.0
        self._bg_blur: float = 0.0
        self._bg_blur_cache = None
        self._bg_color_grade = None
        self._bg_grade_cache = None
        self._bg_before_after: bool = False
        self._logo_img: QImage | None = None
        self._logo_path: str | None = None
        self._logo_position: int = 0
        self._logo_size: int = 100
        self._logo_opacity: float = 0.8
        self._logo_layers = []
        self._logo_images: OrderedDict[str, QImage] = OrderedDict()
        self._keyed_logos_cache: dict = {}
        self._blurred_logos_cache: dict = {}
        self._graded_logos_cache: dict = {}
        
        self._selected_index = 1
        self._is_crop_mode = False
        self._is_mask_mode = False
        self._mask_handle = None
        self._mask_start_geom = None
        self._show_guides = True
        self._override_text: str | None = None
        self._override_cue: dict | None = None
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
        self._subtitle_rect = QRect()
        self._sub_logical_rect = QRect()
        self._sub_ref_w = 1280.0
        self._sub_ref_h = 720.0
        self._sub_scale_x = 1.0
        self._sub_scale_y = 1.0
        self._sub_hovered = False
        self._subtitle_drag_enabled = True
        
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

    def set_bg_blur(self, sigma: float):
        """Set background Gaussian blur sigma (0.0..25.0)."""
        self._bg_blur = max(0.0, float(sigma))
        self.update()

    def set_bg_color_grade(self, cg):
        """Set background Lumetri ColorGrade (Pro) and refresh preview."""
        self._bg_color_grade = cg
        self.update()

    def set_bg_before_after(self, enabled: bool):
        """Toggle side-by-side Before/After split on the background preview."""
        self._bg_before_after = bool(enabled)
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
        """Set the logo layers, load missing static images, and prune stale caches."""
        self._logo_layers = []
        active_paths: set[str] = set()
        for idx, layer in enumerate(layers, start=1):
            self._logo_layers.append(layer)
            path = getattr(layer, "path", "") or ""
            enabled = bool(getattr(layer, "enabled", False))
            if enabled and path:
                active_paths.add(path)
                if path in self._logo_images:
                    if isinstance(self._logo_images, OrderedDict):
                        self._logo_images.move_to_end(path)
                elif os.path.exists(path):
                    lower_path = path.lower()
                    if any(lower_path.endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".bmp", ".webp")):
                        self._logo_images[path] = QImage(path)
            else:
                self._clear_layer_effect_caches(idx)

        # Prune caches for removed layer indices
        max_idx = len(self._logo_layers)
        for cache in (self._keyed_logos_cache, self._blurred_logos_cache, self._graded_logos_cache):
            for k in [k for k in cache.keys() if k > max_idx]:
                cache.pop(k, None)

        # Prune inactive paths and enforce bounded LRU cap on _logo_images
        for p in [p for p in list(self._logo_images.keys()) if p not in active_paths]:
            self._logo_images.pop(p, None)
        while len(self._logo_images) > self._LOGO_IMAGES_MAX:
            if isinstance(self._logo_images, OrderedDict):
                self._logo_images.popitem(last=False)
            else:
                self._logo_images.pop(next(iter(self._logo_images)), None)

        self.update()

    def _clear_layer_effect_caches(self, index: int):
        self._keyed_logos_cache.pop(index, None)
        self._blurred_logos_cache.pop(index, None)
        self._graded_logos_cache.pop(index, None)

    def select_layer(self, index: int | None):
        if index is None or (1 <= index <= 5):
            self._selected_index = index
            self.layerSelected.emit(index if index is not None else 0)
            self.update()

    def set_crop_mode(self, enabled: bool):
        self._is_crop_mode = enabled
        if enabled:
            self._is_mask_mode = False
        self._active_drag = None
        self.update()

    def set_mask_mode(self, enabled: bool):
        self._is_mask_mode = bool(enabled)
        if self._is_mask_mode:
            self._is_crop_mode = False
        self._active_drag = None
        self.update()

    def set_show_guides(self, show: bool):
        """Show or hide layer borders, labels, and resize handles (hidden on Export tab)."""
        show = bool(show)
        if self._show_guides != show:
            self._show_guides = show
            self.update()

    def set_override_text(self, text: str | None):
        """Override displayed subtitle text during real-time 60s preview playback.
        Pass None to return to normal static preview; pass '' during speech pauses."""
        if self._override_text != text or self._override_cue is not None:
            self._override_cue = None
            self._override_text = text
            self.update()

    def set_override_cue(self, cue: dict | None):
        """Override displayed subtitle with a structured word-level cue
        (`{'words': list[str], 'active_idx': int, 'mode': 'highlight'|'accumulate'}`
        or `{}` for pause, or `None` to return to normal static preview)."""
        if self._override_cue != cue or (cue is not None and self._override_text is not None):
            self._override_text = None
            self._override_cue = cue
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

    def _get_keyed_logo(self, index: int, img: QImage, layer) -> QImage:
        """Stage 1: chroma-key or luma-key (mutually exclusive), independent of size/crop."""
        if img.isNull():
            return img
        chroma_enabled = bool(getattr(layer, "chroma_key_enabled", False))
        luma_enabled = bool(getattr(layer, "luma_key_enabled", False))

        if chroma_enabled:
            sim = getattr(layer, "chroma_key_similarity", 0.38)
            blend = getattr(layer, "chroma_key_blend", 0.08)
            color = getattr(layer, "chroma_key_color", "#00FF00")
            spill = getattr(layer, "chroma_key_spill", 0.0)
            sig = ("chroma", img.cacheKey(), sim, blend, color, spill)
            cached = self._keyed_logos_cache.get(index)
            if cached and cached[0] == sig:
                return cached[1]
            out = self._apply_chroma_key(img, sim, blend, color, spill)
            self._keyed_logos_cache[index] = (sig, out)
            return out

        if luma_enabled:
            luma_t = getattr(layer, "luma_key_threshold", 0.10)
            luma_o = getattr(layer, "luma_key_tolerance", 0.05)
            luma_s = getattr(layer, "luma_key_softness", 0.05)
            sig = ("luma", img.cacheKey(), luma_t, luma_o, luma_s)
            cached = self._keyed_logos_cache.get(index)
            if cached and cached[0] == sig:
                return cached[1]
            from ui.layer_canvas_utils import apply_luma_key
            out = apply_luma_key(img, luma_t, luma_o, luma_s)
            self._keyed_logos_cache[index] = (sig, out)
            return out

        self._keyed_logos_cache.pop(index, None)
        return img

    def _get_blurred_logo(self, index: int, img: QImage, layer, orig_w: int = 0) -> QImage:
        """Stage 2: Gaussian blur scaled proportionally if keyed image was downscaled, independent of size/crop."""
        blur_sigma = float(getattr(layer, "blur", 0.0) or 0.0)
        if blur_sigma <= 0.05 or img.isNull():
            self._blurred_logos_cache.pop(index, None)
            return img

        if orig_w > 0 and img.width() < orig_w:
            eff_sigma = max(0.2, blur_sigma * (img.width() / float(orig_w)))
        else:
            eff_sigma = blur_sigma

        sig = (img.cacheKey(), round(eff_sigma, 4))
        cached = self._blurred_logos_cache.get(index)
        if cached and cached[0] == sig:
            return cached[1]
        from ui.layer_canvas_utils import apply_blur
        out = apply_blur(img, eff_sigma)
        self._blurred_logos_cache[index] = (sig, out)
        return out

    def _get_graded_logo(self, index: int, img: QImage, layer) -> QImage:
        """Stage 3: Tone curves grading, independent of size/crop."""
        cg = getattr(layer, "color_grade", None)
        if cg is None or not getattr(cg, "is_active", lambda: False)() or img.isNull():
            self._graded_logos_cache.pop(index, None)
            return img

        sig = (
            img.cacheKey(),
            tuple(tuple(p) for p in cg.curve_m),
            tuple(tuple(p) for p in cg.curve_r),
            tuple(tuple(p) for p in cg.curve_g),
            tuple(tuple(p) for p in cg.curve_b),
        )
        from core.color_preview import grade_cache_key, grade_qimage
        sig = (img.cacheKey(), grade_cache_key(cg))
        cached = self._graded_logos_cache.get(index)
        if cached and cached[0] == sig:
            return cached[1]
        try:
            from core.color_preview import grade_qimage
            out = grade_qimage(img, cg)
        except Exception:
            out = img
        self._graded_logos_cache[index] = (sig, out)
        return out

    def _get_processed_logo(self, index: int, img: QImage, layer) -> QImage:
        """Run split cached stages: keyed -> blurred -> graded (crop applied at paint time)."""
        if img.isNull():
            return img
        orig_w = img.width()
        out = self._get_keyed_logo(index, img, layer)
        out = self._get_blurred_logo(index, out, layer, orig_w=orig_w)
        out = self._get_graded_logo(index, out, layer)
        return out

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

        # 0. Check Mask Edit Mode click interaction
        if self._is_mask_mode:
            active_rect = self._layer_rects.get(self._selected_index)
            if active_rect and 1 <= self._selected_index <= len(self._logo_layers):
                cfg = self._logo_layers[self._selected_index - 1]
                lmask = getattr(cfg, "mask", None)
                if lmask is not None and lmask.is_active():
                    from ui.mask_preview_utils import hit_test_mask_handle
                    mh = hit_test_mask_handle(pos, active_rect, lmask)
                    if mh:
                        self._active_drag = "mask"
                        self._mask_handle = mh
                        self._start_mouse = pos
                        self._mask_start_geom = (lmask.cx, lmask.cy, lmask.rx, lmask.ry)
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

        # Click inside subtitle box (subtitles render above logo layers)
        if (
            self._subtitle_drag_enabled
            and self._show_guides
            and not self._subtitle_rect.isEmpty()
            and self._subtitle_rect.adjusted(-6, -4, 6, 4).contains(pos)
        ):
            self._active_drag = "subtitle"
            self._start_mouse = pos
            self._start_sub_align = int(getattr(self._style, "alignment", 2))
            self._start_sub_mv = int(getattr(self._style, "margin_v", 50))
            self._start_sub_ml = int(getattr(self._style, "margin_l", 20))
            self._start_sub_mr = int(getattr(self._style, "margin_r", 20))
            self._start_sub_box_x = self._sub_logical_rect.x()
            self._start_sub_box_y = self._sub_logical_rect.y()
            self._start_sub_box_w = self._sub_logical_rect.width()
            self._start_sub_box_h = self._sub_logical_rect.height()
            self._sub_snap_x = False
            self._sub_snap_y = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.update()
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

        # 0. Dragging subtitle freely in 2D on preview (all 9 ASS anchors + magnetic center snap)
        if self._active_drag == "subtitle":
            sub_sx = self._sub_scale_x if self._sub_scale_x > 0 else 1.0
            sub_sy = self._sub_scale_y if self._sub_scale_y > 0 else 1.0
            log_dx = int(round(dx / sub_sx))
            log_dy = int(round(dy / sub_sy))

            ref_w = max(1, int(round(self._sub_ref_w)))
            ref_h = max(1, int(round(self._sub_ref_h)))
            box_w = max(0, int(self._start_sub_box_w))
            box_h = max(0, int(self._start_sub_box_h))
            max_x = max(0, ref_w - box_w)
            max_y = max(0, ref_h - box_h)

            target_x = max(0, min(max_x, self._start_sub_box_x + log_dx))
            target_y = max(0, min(max_y, self._start_sub_box_y + log_dy))

            # Horizontal band with magnetic snap to exact center
            center_x = max_x / 2.0
            snap_x_thresh = 14.0
            if abs(target_x - center_x) <= snap_x_thresh:
                h_col = 1  # Center (2, 5, 8)
                ml = 20
                mr = 20
                self._sub_snap_x = True
            elif target_x < center_x:
                h_col = 0  # Left (1, 4, 7)
                ml = max(0, min(1200, int(round(target_x))))
                mr = 20
                self._sub_snap_x = False
            else:
                h_col = 2  # Right (3, 6, 9)
                ml = 20
                mr = max(0, min(1200, int(round(max_x - target_x))))
                self._sub_snap_x = False

            # Vertical band with magnetic snap to exact middle (zero 500px ceiling anywhere)
            center_y = max_y / 2.0
            snap_y_thresh = 12.0
            if abs(target_y - center_y) <= snap_y_thresh:
                v_row = 1  # Middle (4, 5, 6)
                mv = 0
                self._sub_snap_y = True
            elif target_y < center_y:
                v_row = 0  # Top (7, 8, 9)
                mv = max(0, min(1200, int(round(target_y))))
                self._sub_snap_y = False
            else:
                v_row = 2  # Bottom (1, 2, 3)
                mv = max(0, min(1200, int(round(max_y - target_y))))
                self._sub_snap_y = False

            # Map (v_row, h_col) -> ASS numpad alignment 1..9
            align_table = (
                (7, 8, 9),  # Top: Left, Center, Right
                (4, 5, 6),  # Middle: Left, Center, Right
                (1, 2, 3),  # Bottom: Left, Center, Right
            )
            align = align_table[v_row][h_col]

            self._style.alignment = align
            self._style.margin_v = mv
            self._style.margin_l = ml
            self._style.margin_r = mr
            self.subtitleMoved.emit(align, mv, ml, mr)
            self.update()
            return

        scale_x = self._ws_w_rendered / float(self._ws_w) if self._ws_w_rendered > 0 else 1.0
        scale_y = self._ws_h_rendered / float(self._ws_h) if self._ws_h_rendered > 0 else 1.0

        ws_dx = int(dx / scale_x)
        ws_dy = int(dy / scale_y)

        if self._selected_index is None or not (1 <= self._selected_index <= len(self._logo_layers)):
            return

        # 1. Moving layer position
        if self._active_drag == 'move':
            cfg = self._logo_layers[self._selected_index - 1]
            if cfg.position == 0:  # BR
                cfg.margin_r = max(-4000, min(4000, self._start_margin_r - ws_dx))
                cfg.margin_b = max(-4000, min(4000, self._start_margin_b - ws_dy))
            elif cfg.position == 1:  # BL
                cfg.margin_l = max(-4000, min(4000, self._start_margin_l + ws_dx))
                cfg.margin_b = max(-4000, min(4000, self._start_margin_b - ws_dy))
            elif cfg.position == 2:  # TR
                cfg.margin_r = max(-4000, min(4000, self._start_margin_r - ws_dx))
                cfg.margin_t = max(-4000, min(4000, self._start_margin_t + ws_dy))
            elif cfg.position == 3:  # TL
                cfg.margin_l = max(-4000, min(4000, self._start_margin_l + ws_dx))
                cfg.margin_t = max(-4000, min(4000, self._start_margin_t + ws_dy))
            else:  # Center (4) — 1:1 cursor tracking since _get_layer_rect uses (ml - mr) // 2
                net_x = (self._start_margin_l - self._start_margin_r) + 2 * ws_dx
                net_y = (self._start_margin_t - self._start_margin_b) + 2 * ws_dy
                cfg.margin_l = max(0, min(4000, net_x))
                cfg.margin_r = max(0, min(4000, -net_x))
                cfg.margin_t = max(0, min(4000, net_y))
                cfg.margin_b = max(0, min(4000, -net_y))

            self.layerMoved.emit(self._selected_index, cfg.margin_t, cfg.margin_b, cfg.margin_l, cfg.margin_r)
            self.update()

        # 2. Resizing layer (scale ws_dx/ws_dy into 10..150% range matching spn_size)
        elif self._active_drag == 'resize':
            cfg = self._logo_layers[self._selected_index - 1]
            pct_dx = int(round(ws_dx * 100.0 / max(1.0, float(self._ws_w))))
            pct_dy = int(round(ws_dy * 100.0 / max(1.0, float(self._ws_h))))
            if self._resize_handle in ('se', 'ne', 'e'):
                new_size = max(10, min(150, self._start_size + pct_dx))
            elif self._resize_handle in ('sw', 'nw', 'w'):
                new_size = max(10, min(150, self._start_size - pct_dx))
            elif self._resize_handle == 's':
                new_size = max(10, min(150, self._start_size + pct_dy))
            else: # 'n'
                new_size = max(10, min(150, self._start_size - pct_dy))
                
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
        elif self._active_drag == "mask" and self._mask_handle and self._mask_start_geom is not None:
            active_rect = self._layer_rects.get(self._selected_index)
            if active_rect and 1 <= self._selected_index <= len(self._logo_layers):
                cfg = self._logo_layers[self._selected_index - 1]
                lmask = getattr(cfg, "mask", None)
                if lmask is not None:
                    from ui.mask_preview_utils import compute_dragged_mask_geometry
                    dx_px = pos.x() - self._start_mouse.x()
                    dy_px = pos.y() - self._start_mouse.y()
                    cx, cy, rx, ry = compute_dragged_mask_geometry(
                        self._mask_handle, dx_px, dy_px, active_rect, self._mask_start_geom
                    )
                    lmask.cx, lmask.cy, lmask.rx, lmask.ry = cx, cy, rx, ry
                    self.layerMaskChanged.emit(self._selected_index, cx, cy, rx, ry)
                    self.update()

    def mouseReleaseEvent(self, event):
        was_sub = self._active_drag == "subtitle"
        self._active_drag = None
        self._resize_handle = None
        self._crop_handle = None
        self._mask_handle = None
        self._mask_start_geom = None
        self.setCursor(Qt.CursorShape.ArrowCursor)
        if was_sub:
            self.update()

    def leaveEvent(self, event):
        if getattr(self, "_sub_hovered", False):
            self._sub_hovered = False
            self.update()
        super().leaveEvent(event)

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

        if self._is_mask_mode:
            active_rect = self._layer_rects.get(self._selected_index)
            if active_rect and 1 <= self._selected_index <= len(self._logo_layers):
                cfg = self._logo_layers[self._selected_index - 1]
                lmask = getattr(cfg, "mask", None)
                if lmask is not None and lmask.is_active():
                    from ui.mask_preview_utils import cursor_for_mask_handle, hit_test_mask_handle
                    self.setCursor(cursor_for_mask_handle(hit_test_mask_handle(pos, active_rect, lmask)))
                else:
                    self.setCursor(Qt.CursorShape.ArrowCursor)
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

        sub_hit = (
            self._subtitle_drag_enabled
            and self._show_guides
            and not self._subtitle_rect.isEmpty()
            and self._subtitle_rect.adjusted(-6, -4, 6, 4).contains(pos)
        )
        if sub_hit != self._sub_hovered:
            self._sub_hovered = sub_hit
            self.update()
        if sub_hit:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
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
            if not layer.enabled:
                continue
                
            orig_img = self._logo_images.get(layer.path) if layer.path else None
            has_img = bool(orig_img and not orig_img.isNull())
                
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

            layer_w_virt = rect.width() / scale_x if scale_x > 0 else 1.0
            layer_h_virt = rect.height() / scale_y if scale_y > 0 else 1.0

            frac_l = min(1.0, max(0.0, crop_l / float(layer_w_virt))) if layer_w_virt > 0 else 0.0
            frac_r = min(1.0, max(0.0, crop_r / float(layer_w_virt))) if layer_w_virt > 0 else 0.0
            frac_t = min(1.0, max(0.0, crop_t / float(layer_h_virt))) if layer_h_virt > 0 else 0.0
            frac_b = min(1.0, max(0.0, crop_b / float(layer_h_virt))) if layer_h_virt > 0 else 0.0

            if frac_l + frac_r > 0.9:
                total = frac_l + frac_r
                frac_l = (frac_l / total) * 0.9
                frac_r = (frac_r / total) * 0.9
            if frac_t + frac_b > 0.9:
                total = frac_t + frac_b
                frac_t = (frac_t / total) * 0.9
                frac_b = (frac_b / total) * 0.9

            rl = int(rect.width() * frac_l)
            rr = int(rect.width() * frac_r)
            rt = int(rect.height() * frac_t)
            rb = int(rect.height() * frac_b)

            cropped_rect = QRect(
                rect.left() + rl,
                rect.top() + rt,
                max(10, rect.width() - rl - rr),
                max(10, rect.height() - rt - rb),
            )

            self._uncropped_layer_rects[idx] = rect
            self._layer_rects[idx] = cropped_rect

            p.save()
            if self._is_crop_mode and idx == self._selected_index:
                p.setPen(QPen(QColor(border_color.red(), border_color.green(), border_color.blue(), 80), 1, Qt.PenStyle.DotLine))
                p.setBrush(QBrush(QColor(bg_color.red(), bg_color.green(), bg_color.blue(), 15)))
                p.drawRect(rect)

            if has_img:
                img = self._get_processed_logo(idx, orig_img, layer)
                if img and not img.isNull():
                    p.save()
                    p.setOpacity(layer.opacity)
                    lw = img.width()
                    lh = img.height()
                    src_l = int(lw * frac_l)
                    src_r = int(lw * frac_r)
                    src_t = int(lh * frac_t)
                    src_b = int(lh * frac_b)
                    if lw > 10:
                        src_l = max(0, min(lw - 10, src_l))
                        src_r = max(0, min(lw - src_l - 10, src_r))
                    else:
                        src_l = src_r = 0
                    if lh > 10:
                        src_t = max(0, min(lh - 10, src_t))
                        src_b = max(0, min(lh - src_t - 10, src_b))
                    else:
                        src_t = src_b = 0
                    source_rect = QRect(src_l, src_t, max(1, lw - src_l - src_r), max(1, lh - src_t - src_b))
                    layer_mask = getattr(layer, "mask", None)
                    if layer_mask is not None and hasattr(layer_mask, "is_active") and layer_mask.is_active():
                        from ui.mask_preview_utils import apply_mask_to_qimage

                        _th = float(getattr(self, "_ws_h", 720) or 720)
                        _layer_th = max(2.0, _th * (cropped_rect.height() / max(1.0, float(vh))))
                        masked_img = apply_mask_to_qimage(
                            img, layer_mask, source_rect=source_rect, target_layer_h=_layer_th
                        )
                        p.drawImage(cropped_rect, masked_img)
                    else:
                        p.drawImage(cropped_rect, img, source_rect)
                    p.restore()
            else:
                p.fillRect(
                    cropped_rect,
                    QColor(bg_color.red(), bg_color.green(), bg_color.blue(), int(60 * layer.opacity)),
                )
            
            if self._show_guides or self._is_crop_mode or not has_img:
                p.setPen(QPen(border_color, 2 if idx == self._selected_index else 1))
                if idx == self._selected_index:
                    p.setPen(QPen(border_color, 2, Qt.PenStyle.DashLine))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(cropped_rect)
                
                p.setPen(QPen(QColor("#000000")))
                p.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
                p.drawText(cropped_rect.translated(1, 1), Qt.AlignmentFlag.AlignCenter, name)
                p.setPen(QPen(QColor("#FFFFFF")))
                p.drawText(cropped_rect, Qt.AlignmentFlag.AlignCenter, name)
            p.restore()
            
        active_rect = self._layer_rects.get(self._selected_index)
        if self._show_guides and active_rect and not active_rect.isEmpty() and not self._is_crop_mode and not self._is_mask_mode:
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
            
        if self._show_guides and self._is_mask_mode and active_rect and not active_rect.isEmpty() and 1 <= self._selected_index <= len(self._logo_layers):
            _lmask = getattr(self._logo_layers[self._selected_index - 1], "mask", None)
            if _lmask is not None and hasattr(_lmask, "is_active") and _lmask.is_active():
                from ui.mask_preview_utils import draw_mask_overlay
                draw_mask_overlay(p, active_rect, _lmask)

        uncropped_rect = self._uncropped_layer_rects.get(self._selected_index)
        if self._is_crop_mode and uncropped_rect:
            p.save()
            self._crop_rect = QRect(self._layer_rects.get(self._selected_index, uncropped_rect))
            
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
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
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
            bg_img = self._frame_img
            img_w = bg_img.width()
            img_h = bg_img.height()
            if self._bg_blur > 0.001 and img_w > 0:
                eff_sigma = max(0.2, self._bg_blur * (img_w / float(target_w))) if img_w < target_w else self._bg_blur
                ck = (bg_img.cacheKey(), round(eff_sigma, 2))
                if self._bg_blur_cache and self._bg_blur_cache[0] == ck:
                    bg_img = self._bg_blur_cache[1]
            orig_bg = self._frame_img
            bg_img = orig_bg
            bg_cg = getattr(self, "_bg_color_grade", None)
            cg_active = bg_cg is not None and getattr(bg_cg, "is_active", lambda: False)()
            if cg_active:
                from core.color_preview import grade_cache_key, grade_qimage
                gck = (orig_bg.cacheKey(), grade_cache_key(bg_cg))
                if self._bg_grade_cache and self._bg_grade_cache[0] == gck:
                    bg_img = self._bg_grade_cache[1]
                else:
                    bg_img = grade_qimage(orig_bg, bg_cg, max_dim=960)
                    self._bg_grade_cache = (gck, bg_img)

            def _maybe_blur(img_in: QImage) -> QImage:
                iw = img_in.width()
                if self._bg_blur > 0.001 and iw > 0:
                    eff_sigma = max(0.2, self._bg_blur * (iw / float(target_w))) if iw < target_w else self._bg_blur
                    ck = (img_in.cacheKey(), round(eff_sigma, 2))
                    if self._bg_blur_cache and self._bg_blur_cache[0] == ck:
                        return self._bg_blur_cache[1]
                    from ui.layer_canvas_utils import apply_blur
                    blurred = apply_blur(img_in, eff_sigma)
                    self._bg_blur_cache = (ck, blurred)
                    return blurred
                return img_in

            bg_img = _maybe_blur(bg_img)
            img_w = bg_img.width()
            img_h = bg_img.height()

            img_scale = min(vw / float(img_w), vh / float(img_h)) if img_w > 0 and img_h > 0 else 1.0
            zoom = getattr(self, "_bg_zoom", 100.0) / 100.0
            draw_w = int(img_w * img_scale * zoom)
            draw_h = int(img_h * img_scale * zoom)
            draw_x = vx + (vw - draw_w) // 2
            draw_y = vy + (vh - draw_h) // 2
            draw_rect = QRect(draw_x, draw_y, draw_w, draw_h)
            ws_rect = QRect(vx, vy, vw, vh)

            p.save()
            p.setClipRect(vx, vy, vw, vh)
            p.drawImage(QRect(draw_x, draw_y, draw_w, draw_h), bg_img)
            p.restore()
            if self._bg_before_after and cg_active:
                split_x = vx + vw // 2
                # Left half: original ungraded background
                p.save()
                p.setClipRect(QRect(vx, vy, split_x - vx, vh))
                p.drawImage(draw_rect, orig_bg)
                p.restore()
                # Right half: graded background + vignette
                p.save()
                p.setClipRect(QRect(split_x, vy, vx + vw - split_x, vh))
                p.drawImage(draw_rect, bg_img)
                from core.color_preview import paint_vignette
                paint_vignette(p, ws_rect, bg_cg)
                p.restore()
                # Split divider
                p.save()
                p.setPen(QPen(QColor("#e5993e"), 2))
                p.drawLine(split_x, vy, split_x, vy + vh)
                p.restore()
            else:
                p.save()
                p.setClipRect(ws_rect)
                p.drawImage(draw_rect, bg_img)
                if cg_active:
                    from core.color_preview import paint_vignette
                    paint_vignette(p, ws_rect, bg_cg)
                p.restore()

        # Draw logo layers (using the target resolution's coordinates)
        self._draw_logo(p, vx, vy, vw, vh, scale_factor)

        # Paint subtitles
        self._sub_logical_rect = QRect()
        p.save()
        p.translate(vx, vy)
        self._paint_subtitle(p, vw, vh, target_w, target_h)
        p.restore()

        if not self._sub_logical_rect.isEmpty():
            self._subtitle_rect = QRect(
                int(vx + self._sub_logical_rect.x() * self._sub_scale_x),
                int(vy + self._sub_logical_rect.y() * self._sub_scale_y),
                max(24, int(self._sub_logical_rect.width() * self._sub_scale_x)),
                max(20, int(self._sub_logical_rect.height() * self._sub_scale_y)),
            )
        else:
            self._subtitle_rect = QRect()

        # Subtle interactive drag guide around subtitle when hovered or dragging
        if self._show_guides and not self._subtitle_rect.isEmpty() and (
            self._sub_hovered or self._active_drag == "subtitle"
        ):
            p.save()
            guide_rect = self._subtitle_rect.adjusted(-4, -3, 4, 3)
            pen = QPen(QColor("#e5993e"), 1.5, Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(guide_rect, 4, 4)
            if self._active_drag == "subtitle":
                # Magnetic snap crosshair lines when centered horizontally / vertically
                snap_pen = QPen(QColor(6, 182, 212, 180), 1.0, Qt.PenStyle.DashLine)
                if getattr(self, "_sub_snap_x", False):
                    p.setPen(snap_pen)
                    cx_line = vx + vw // 2
                    p.drawLine(cx_line, vy, cx_line, vy + vh)
                if getattr(self, "_sub_snap_y", False):
                    p.setPen(snap_pen)
                    cy_line = vy + vh // 2
                    p.drawLine(vx, cy_line, vx + vw, cy_line)

                mv = int(getattr(self._style, "margin_v", 0))
                al = int(getattr(self._style, "alignment", 2))
                v_label = "Trên" if al in (7, 8, 9) else ("Giữa" if al in (4, 5, 6) else "Dưới")
                if al in (1, 4, 7):
                    h_label = f"Trái {int(getattr(self._style, 'margin_l', 0))}px"
                elif al in (3, 6, 9):
                    h_label = f"Phải {int(getattr(self._style, 'margin_r', 0))}px"
                else:
                    h_label = "Giữa"
                badge_txt = f"{v_label} {mv}px • {h_label}" if al not in (4, 5, 6) else f"Giữa dọc • {h_label}"
                bf = QFont("Segoe UI", 9)
                bf.setBold(True)
                p.setFont(bf)
                bfm = p.fontMetrics()
                bw = bfm.horizontalAdvance(badge_txt) + 12
                bh = bfm.height() + 6
                bx_b = max(vx + 4, min(vx + vw - bw - 4, guide_rect.center().x() - bw // 2))
                by_b = guide_rect.top() - bh - 4
                if by_b < vy + 4:
                    by_b = guide_rect.bottom() + 4
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(18, 18, 22, 220))
                p.drawRoundedRect(QRect(bx_b, by_b, bw, bh), 4, 4)
                p.setPen(QColor("#f5c27b"))
                p.drawText(QRect(bx_b, by_b, bw, bh), Qt.AlignmentFlag.AlignCenter, badge_txt)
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
        import ui.theme as _theme
        track = _theme.C_ACCENT if self._on else _theme.C_CONTROL_BORDER
        return (
            f"QWidget {{ background: transparent; }}"
            f"QWidget QLabel {{ background: {track}; border-radius: 9px; "
            f"border: none; spacing: 0; padding: 0; }}"
            f"QWidget::item {{ background: {track}; border-radius: 9px; }}"
        )

    def paintEvent(self, event):
        super().paintEvent(event)
        import ui.theme as _theme
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        # Track
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(_theme.C_ACCENT if self._on else _theme.C_CONTROL_BORDER))
        p.drawRoundedRect(0, 0, 36, 20, 10, 10)
        # Thumb
        thumb_x = 18 if self._on else 2
        thumb_color = "#ffffff" if self._on else (_theme.C_ELEVATED_BG if _theme.is_light_theme() else _theme.C_TEXT_MUTED)
        p.setBrush(QColor(thumb_color))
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
        "Arial", "Arial Black", "Impact", "Montserrat", "Roboto",
        "Be Vietnam Pro", "Inter", "Poppins", "Oswald", "Bebas Neue",
        "Anton", "Bangers", "Lexend", "Nunito", "Open Sans", "Lato",
        "Quicksand", "Bahnschrift", "Franklin Gothic Heavy", "Segoe UI",
        "Segoe UI Black", "Trebuchet MS", "Verdana", "Tahoma", "Calibri",
        "Cambria", "Georgia", "Times New Roman", "Comic Sans MS", "Consolas",
        "Noto Sans", "Noto Sans KR", "Malgun Gothic", "Yu Gothic", "Helvetica",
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
        self._one_word_locked = True  # unlocked when Pro license is confirmed
        self._pending_one_word_enabled = False
        self._last_word_mode = "one_word"
        self._loading = False
        self._build_ui()

    def set_one_word_locked(self, locked: bool):
        """Lock/unlock One-Word Caption controls based on Pro entitlement."""
        self._one_word_locked = bool(locked)
        if not hasattr(self, "_sw_one_word"):
            return
        if self._one_word_locked:
            self._sw_one_word.setChecked(False)
            self._sw_one_word.setEnabled(False)
            self._btn_one_word_preset.setEnabled(False)
            self._one_word_body.setEnabled(False)
            self._one_word_body.setVisible(False)
            self._lbl_ow_badge.setText("PRO")
            self._lbl_ow_badge.setStyleSheet(translate_qss_for_theme(
                "font-size: 9.5px; font-weight: 700; color: #e5993e; background: #382c1e; "
                "border: 1px solid #5a4224; border-radius: 3px; padding: 1px 6px;"
            ))
            self._lbl_ow_badge.setVisible(True)
            self._sec_one_word.setToolTip("Phụ đề theo từ chỉ có ở gói Pro")
        else:
            self._sw_one_word.setEnabled(True)
            self._btn_one_word_preset.setEnabled(True)
            self._one_word_body.setEnabled(True)
            self._sec_one_word.setToolTip("")
            if self._pending_one_word_enabled:
                self._pending_one_word_enabled = False
                self._sw_one_word.setChecked(True)
                self._sync_one_word_ui()
                self._on_changed()
                return
            self._sync_one_word_ui()

    def _current_word_mode(self) -> str:
        if hasattr(self, "_btn_mode_highlight") and self._btn_mode_highlight.isChecked():
            return "highlight"
        if hasattr(self, "_btn_mode_accumulate") and self._btn_mode_accumulate.isChecked():
            return "accumulate"
        return "one_word"

    def _set_word_mode_button(self, mode: str):
        m = mode if mode in ("one_word", "highlight", "accumulate") else "one_word"
        self._last_word_mode = m
        if hasattr(self, "_btn_mode_one_word"):
            self._btn_mode_one_word.setChecked(m == "one_word")
            self._btn_mode_highlight.setChecked(m == "highlight")
            self._btn_mode_accumulate.setChecked(m == "accumulate")

    def _on_word_mode_changed(self, mode: str):
        if self._loading:
            return
        prev = getattr(self, "_last_word_mode", "one_word")
        if mode == prev:
            return
        self._last_word_mode = mode
        self._loading = True
        try:
            # Only apply default case/punct tweaks when crossing between One-Word and sentence modes
            if mode == "one_word" and prev != "one_word":
                self._chk_one_word_upper.setChecked(True)
                self._chk_one_word_strip.setChecked(True)
            elif mode != "one_word" and prev == "one_word":
                self._chk_one_word_upper.setChecked(False)
                self._chk_one_word_strip.setChecked(False)
            self._sync_one_word_ui()
        finally:
            self._loading = False
        self._on_changed()

    def _sync_one_word_ui(self):
        if not hasattr(self, "_one_word_body"):
            return
        active = self._sw_one_word.isChecked() and not self._one_word_locked
        self._one_word_body.setVisible(active)
        if active and hasattr(self, "_ow_mode_container"):
            mode = self._current_word_mode()
            self._ow_mode_container.setVisible(mode == "one_word")
            self._wbw_group_container.setVisible(mode in ("highlight", "accumulate"))
            self._wbw_highlight_opts.setVisible(mode == "highlight")
            self._wbw_accumulate_opts.setVisible(mode == "accumulate")
        if not self._one_word_locked:
            if active:
                self._lbl_ow_badge.setText("BẬT")
                self._lbl_ow_badge.setStyleSheet(translate_qss_for_theme(
                    "font-size: 9.5px; font-weight: 700; color: #4ea87a; background: #1c2e26; "
                    "border: 1px solid #2b4739; border-radius: 3px; padding: 1px 6px;"
                ))
                self._lbl_ow_badge.setVisible(True)
            else:
                self._lbl_ow_badge.setVisible(False)

    def _apply_wbw_quick_preset(self, preset_key: str):
        """1-click apply a curated Highlight or Accumulate visual preset."""
        if self._one_word_locked:
            return
        from core.style_preset_service import DEFAULT_PRESETS
        name_map = {
            "hormozi": "Highlight Hormozi (Pro)",
            "orange_dim": "Highlight Cam Dim (Pro)",
            "horror_mint": "Highlight Kinh Di Mint (Pro)",
            "story_acc": "Hien Dan Ke Chuyen (Pro)",
            "horror_acc": "Hien Dan Kinh Di (Pro)",
        }
        target_name = name_map.get(preset_key)
        match = next((p for p in DEFAULT_PRESETS if p.name == target_name), None)
        if match is not None:
            self.load_from_style(match)

    def _apply_one_word_impact_style(self):
        """1-click apply the Reddit-style One-Word Impact visual preset."""
        if self._one_word_locked:
            return
        self._loading = True
        try:
            self._select_font_family("Anton")
            self._spn_size.setValue(88)
            if hasattr(self, "_btn_bold"):
                self._btn_bold.setChecked(True)
            if hasattr(self, "_btn_italic"):
                self._btn_italic.setChecked(False)
            self._btn_font_color.set_color("#FFFFFF")
            self._btn_stroke_color.set_color("#000000")
            self._spn_stroke_width.setValue(8.0)
            self._sw_stroke.setChecked(True)
            self._sw_bg.setChecked(False)
            self._sw_shadow.setChecked(False)
            self._set_alignment_button(5)
            self._spn_margin_v.setValue(40)
            self._set_word_mode_button("one_word")
            self._sw_one_word.setChecked(True)
            self._sync_one_word_ui()
        finally:
            self._loading = False
        self._on_changed()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_style(self) -> SubtitleStylePreset:
        one_word_on = (
            hasattr(self, "_sw_one_word")
            and self._sw_one_word.isChecked()
            and not self._one_word_locked
        )
        max_w = int(self._cmb_one_word_max.currentData() or 1) if hasattr(self, "_cmb_one_word_max") else 1
        return SubtitleStylePreset(
            name=self._preset_name,
            font_name=self._selected_font_family(),
            font_size=self._spn_size.value(),
            font_bold=self._btn_bold.isChecked() if hasattr(self, "_btn_bold") else False,
            font_italic=self._btn_italic.isChecked() if hasattr(self, "_btn_italic") else False,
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
            one_word_enabled=one_word_on,
            one_word_max_words=max_w,
            one_word_uppercase=self._chk_one_word_upper.isChecked() if hasattr(self, "_chk_one_word_upper") else True,
            one_word_strip_punct=self._chk_one_word_strip.isChecked() if hasattr(self, "_chk_one_word_strip") else True,
            one_word_audio_sync=self._chk_one_word_sync.isChecked() if hasattr(self, "_chk_one_word_sync") else True,
            word_caption_mode=self._current_word_mode(),
            word_group_max_words=int(self._cmb_word_group_max.currentData() or 0) if hasattr(self, "_cmb_word_group_max") else 0,
            word_highlight_color=self._btn_word_hl_color.color() if hasattr(self, "_btn_word_hl_color") else "#FFE600",
            word_highlight_bg_enabled=False,
            word_highlight_bg_color="#E5993E",
            word_dim_unspoken=self._chk_word_dim.isChecked() if hasattr(self, "_chk_word_dim") else False,
            word_highlight_latest=self._chk_word_hl_latest.isChecked() if hasattr(self, "_chk_word_hl_latest") else True,
            word_accumulate_fixed_pos=self._chk_word_fixed_pos.isChecked() if hasattr(self, "_chk_word_fixed_pos") else False,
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
        self._loading = True
        try:
            self._preset_name = style.name
            self._select_font_family(style.font_name)
            self._spn_size.setValue(style.font_size)
            if hasattr(self, "_btn_bold"):
                self._btn_bold.setChecked(bool(getattr(style, "font_bold", False)))
            if hasattr(self, "_btn_italic"):
                self._btn_italic.setChecked(bool(getattr(style, "font_italic", False)))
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
            if hasattr(self, "_sw_one_word"):
                want_ow = bool(getattr(style, "one_word_enabled", False))
                self._pending_one_word_enabled = want_ow if self._one_word_locked else False
                self._sw_one_word.setChecked(want_ow and not self._one_word_locked)
                max_w = max(1, min(3, int(getattr(style, "one_word_max_words", 1))))
                c_idx = self._cmb_one_word_max.findData(max_w)
                if c_idx >= 0:
                    self._cmb_one_word_max.setCurrentIndex(c_idx)
                self._chk_one_word_upper.setChecked(bool(getattr(style, "one_word_uppercase", True)))
                self._chk_one_word_strip.setChecked(bool(getattr(style, "one_word_strip_punct", True)))
                self._chk_one_word_sync.setChecked(bool(getattr(style, "one_word_audio_sync", True)))
                self._set_word_mode_button(str(getattr(style, "word_caption_mode", "one_word") or "one_word"))
                if hasattr(self, "_cmb_word_group_max"):
                    gmax = int(getattr(style, "word_group_max_words", 0) or 0)
                    g_idx = self._cmb_word_group_max.findData(gmax)
                    self._cmb_word_group_max.setCurrentIndex(g_idx if g_idx >= 0 else 0)
                if hasattr(self, "_btn_word_hl_color"):
                    self._btn_word_hl_color.set_color(str(getattr(style, "word_highlight_color", "#FFE600") or "#FFE600"))
                if hasattr(self, "_chk_word_dim"):
                    self._chk_word_dim.setChecked(bool(getattr(style, "word_dim_unspoken", False)))
                if hasattr(self, "_chk_word_hl_latest"):
                    self._chk_word_hl_latest.setChecked(bool(getattr(style, "word_highlight_latest", True)))
                if hasattr(self, "_chk_word_fixed_pos"):
                    self._chk_word_fixed_pos.setChecked(bool(getattr(style, "word_accumulate_fixed_pos", False)))
                self._sync_one_word_ui()
        finally:
            self._loading = False
        self._refresh_preview()
        self.style_changed.emit(self.get_style())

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
        scroll_layout.addWidget(self._build_one_word_section())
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
        self._preview.subtitleMoved.connect(self._on_preview_subtitle_moved)

        root.addWidget(self._ctrl, 1)
        root.addWidget(self._preview, 1)

        self._set_alignment_button(2)

    def _on_preview_subtitle_moved(self, alignment: int, margin_v: int, margin_l: int, margin_r: int):
        """Sync Layout spinboxes and alignment grid when user drags subtitle directly on preview."""
        if self._loading:
            return
        self._loading = True
        try:
            self._set_alignment_button(alignment)
            self._spn_margin_v.setValue(int(margin_v))
            self._spn_margin_l.setValue(int(margin_l))
            self._spn_margin_r.setValue(int(margin_r))
        finally:
            self._loading = False
        self._on_changed()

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

    # ---- ONE-WORD CAPTION section (Pro) ----

    def _build_one_word_section(self) -> QWidget:
        sec = QFrame()
        sec.setObjectName("subtitleOneWordSection")
        sec.setStyleSheet(
            f"QFrame#subtitleOneWordSection {{ background: {C_SECTION_BG}; "
            f"border-radius: 5px; border: 1px solid {C_BORDER}; }}"
        )
        self._sec_one_word = sec
        lay = QVBoxLayout(sec)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        # Header row: Title + Pro/BẬT badge + ToggleSwitch
        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(6)
        lbl_title = QLabel("Phụ đề theo từ")
        lbl_title.setToolTip("Phụ đề theo từ: Từng từ (One-Word), Highlight từng từ trên câu, hoặc Hiện dần từng từ khớp giọng đọc")
        lbl_title.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        lbl_title.setStyleSheet(
            f"font-size: 11px; font-weight: 600; color: {C_TEXT}; border: none; background: transparent;"
        )
        lbl_title.setMinimumWidth(lbl_title.sizeHint().width() + 14)
        hdr.addWidget(lbl_title)

        self._lbl_ow_badge = QLabel("PRO")
        self._lbl_ow_badge.setStyleSheet(
            "font-size: 9.5px; font-weight: 700; color: #e5993e; background: #382c1e; "
            "border: 1px solid #5a4224; border-radius: 3px; padding: 1px 6px;"
        )
        hdr.addWidget(self._lbl_ow_badge)
        hdr.addStretch(1)

        self._sw_one_word = ToggleSwitch(False)
        self._sw_one_word.setAccessibleName("Bật hoặc tắt Phụ đề theo từ")
        self._sw_one_word.toggled.connect(lambda _on: (self._sync_one_word_ui(), self._on_changed()))
        hdr.addWidget(self._sw_one_word)
        lay.addLayout(hdr)

        # Expandable body (shown when enabled & unlocked)
        self._one_word_body = QWidget()
        self._one_word_body.setStyleSheet("background: transparent; border: none;")
        body_lay = QVBoxLayout(self._one_word_body)
        body_lay.setContentsMargins(0, 2, 0, 0)
        body_lay.setSpacing(6)

        # Row 0: 3-mode selector (Từng từ | Highlight câu | Hiện dần từ)
        mode_bar = QFrame()
        mode_bar.setStyleSheet(
            f"QFrame {{ background: {C_ELEVATED_BG}; border: 1px solid {C_BORDER}; border-radius: 4px; }}"
        )
        mode_lay = QHBoxLayout(mode_bar)
        mode_lay.setContentsMargins(2, 2, 2, 2)
        mode_lay.setSpacing(2)
        self._word_mode_group = QButtonGroup(self)
        self._word_mode_group.setExclusive(True)
        _mode_btn_qss = (
            "QPushButton { font-size: 10px; font-weight: 600; border: none; border-radius: 3px;"
            f" background: transparent; color: {C_TEXT_MUTED}; padding: 3px 4px; }}"
            f"QPushButton:hover {{ color: {C_TEXT}; }}"
            f"QPushButton:checked {{ background: {C_ACCENT}; color: #111214; font-weight: 700; }}"
        )
        self._btn_mode_one_word = QPushButton("Từng từ")
        self._btn_mode_highlight = QPushButton("Highlight câu")
        self._btn_mode_accumulate = QPushButton("Hiện dần từ")
        for btn, mkey in (
            (self._btn_mode_one_word, "one_word"),
            (self._btn_mode_highlight, "highlight"),
            (self._btn_mode_accumulate, "accumulate"),
        ):
            btn.setCheckable(True)
            btn.setFixedHeight(22)
            btn.setStyleSheet(_mode_btn_qss)
            btn.clicked.connect(lambda _c, mk=mkey: self._on_word_mode_changed(mk))
            self._word_mode_group.addButton(btn)
            mode_lay.addWidget(btn, 1)
        self._btn_mode_one_word.setChecked(True)
        body_lay.addWidget(mode_bar)

        # Row 1A (One-Word mode): Words per cue + 1-click Impact style button
        self._ow_mode_container = QWidget()
        self._ow_mode_container.setStyleSheet("background: transparent; border: none;")
        row1 = QHBoxLayout(self._ow_mode_container)
        row1.setContentsMargins(0, 0, 0, 0)
        row1.setSpacing(6)
        lbl_max = QLabel("Số từ:")
        lbl_max.setStyleSheet(f"color: {C_TEXT_MUTED}; font-size: 11px; border: none; background: transparent;")
        row1.addWidget(lbl_max)

        self._cmb_one_word_max = QComboBox()
        self._cmb_one_word_max.addItem("1 từ", 1)
        self._cmb_one_word_max.addItem("2 từ", 2)
        self._cmb_one_word_max.addItem("3 từ", 3)
        self._cmb_one_word_max.setMinimumWidth(82)
        self._cmb_one_word_max.setStyleSheet(self._cmb_style(26))
        self._cmb_one_word_max.currentIndexChanged.connect(self._on_changed)
        row1.addWidget(self._cmb_one_word_max)

        self._btn_one_word_preset = QPushButton("Style mẫu")
        self._btn_one_word_preset.setToolTip("Áp nhanh kiểu One-Word Impact (chữ trắng đậm, viền đen dày, căn giữa)")
        self._btn_one_word_preset.setStyleSheet(
            f"QPushButton {{ background: #212328; color: {C_TEXT}; border: 1px solid #31343d; "
            f"border-radius: 4px; font-size: 10.5px; padding: 3px 8px; min-height: 22px; }}"
            f"QPushButton:hover {{ background: #2a2d34; border-color: {C_ACCENT}; color: {C_ACCENT}; }}"
        )
        self._btn_one_word_preset.clicked.connect(self._apply_one_word_impact_style)
        row1.addWidget(self._btn_one_word_preset, 1)
        body_lay.addWidget(self._ow_mode_container)

        # Row 1B (Highlight / Accumulate modes): Group length + custom colors + mode options + quick presets
        self._wbw_group_container = QWidget()
        self._wbw_group_container.setStyleSheet("background: transparent; border: none;")
        wbw_lay = QVBoxLayout(self._wbw_group_container)
        wbw_lay.setContentsMargins(0, 0, 0, 0)
        wbw_lay.setSpacing(6)

        grp_row = QHBoxLayout()
        grp_row.setContentsMargins(0, 0, 0, 0)
        grp_row.setSpacing(6)
        lbl_gmax = QLabel("Cụm:")
        lbl_gmax.setStyleSheet(f"color: {C_TEXT_MUTED}; font-size: 11px; border: none; background: transparent;")
        grp_row.addWidget(lbl_gmax)

        self._cmb_word_group_max = QComboBox()
        self._cmb_word_group_max.addItem("Cả câu", 0)
        self._cmb_word_group_max.addItem("4 từ", 4)
        self._cmb_word_group_max.addItem("6 từ", 6)
        self._cmb_word_group_max.addItem("8 từ", 8)
        self._cmb_word_group_max.setMinimumWidth(82)
        self._cmb_word_group_max.setStyleSheet(self._cmb_style(26))
        self._cmb_word_group_max.currentIndexChanged.connect(self._on_changed)
        grp_row.addWidget(self._cmb_word_group_max)

        self._cmb_wbw_preset = QComboBox()
        self._cmb_wbw_preset.addItem("Preset mẫu...", "")
        self._cmb_wbw_preset.addItem("Highlight: Hormozi Vàng", "hormozi")
        self._cmb_wbw_preset.addItem("Highlight: Cam Nổi (Dim)", "orange_dim")
        self._cmb_wbw_preset.addItem("Highlight: Kinh Dị Mint", "horror_mint")
        self._cmb_wbw_preset.addItem("Hiện dần: Kể Chuyện", "story_acc")
        self._cmb_wbw_preset.addItem("Hiện dần: Kinh Dị", "horror_acc")
        self._cmb_wbw_preset.setStyleSheet(self._cmb_style(26))
        def _on_wbw_preset_pick(_idx):
            key = self._cmb_wbw_preset.currentData()
            if key:
                self._cmb_wbw_preset.blockSignals(True)
                self._cmb_wbw_preset.setCurrentIndex(0)
                self._cmb_wbw_preset.blockSignals(False)
                self._apply_wbw_quick_preset(key)
        self._cmb_wbw_preset.currentIndexChanged.connect(_on_wbw_preset_pick)
        grp_row.addWidget(self._cmb_wbw_preset, 1)
        wbw_lay.addLayout(grp_row)

        # Highlight text color picker (freely customizable!)
        hl_col_row = QHBoxLayout()
        hl_col_row.setContentsMargins(0, 0, 0, 0)
        hl_col_row.setSpacing(6)
        lbl_hl = QLabel("Màu từ đọc:")
        lbl_hl.setStyleSheet(f"color: {C_TEXT_MUTED}; font-size: 11px; border: none; background: transparent;")
        hl_col_row.addWidget(lbl_hl)
        self._btn_word_hl_color = ColorPickerButton("#FFE600")
        self._btn_word_hl_color.color_changed.connect(self._on_changed)
        hl_col_row.addWidget(self._btn_word_hl_color, 1)
        wbw_lay.addLayout(hl_col_row)

        # Highlight-specific options: dim unspoken words (pure text color highlight, no per-word box)
        self._wbw_highlight_opts = QWidget()
        self._wbw_highlight_opts.setStyleSheet("background: transparent; border: none;")
        hl_opt_lay = QVBoxLayout(self._wbw_highlight_opts)
        hl_opt_lay.setContentsMargins(0, 0, 0, 0)
        hl_opt_lay.setSpacing(4)

        self._chk_word_dim = QCheckBox("Làm mờ từ chưa đọc tới")
        self._chk_word_dim.setStyleSheet("font-size: 11px;")
        self._chk_word_dim.stateChanged.connect(self._on_changed)
        hl_opt_lay.addWidget(self._chk_word_dim)
        wbw_lay.addWidget(self._wbw_highlight_opts)

        # Accumulate-specific options: highlight latest word + fixed position
        self._wbw_accumulate_opts = QWidget()
        self._wbw_accumulate_opts.setStyleSheet("background: transparent; border: none;")
        acc_opt_lay = QVBoxLayout(self._wbw_accumulate_opts)
        acc_opt_lay.setContentsMargins(0, 0, 0, 0)
        acc_opt_lay.setSpacing(4)

        self._chk_word_hl_latest = QCheckBox("Tô màu nổi từ vừa xuất hiện")
        self._chk_word_hl_latest.setChecked(True)
        self._chk_word_hl_latest.setStyleSheet("font-size: 11px;")
        self._chk_word_hl_latest.stateChanged.connect(self._on_changed)
        acc_opt_lay.addWidget(self._chk_word_hl_latest)

        self._chk_word_fixed_pos = QCheckBox("Cố định vị trí dòng (không giật ngang)")
        self._chk_word_fixed_pos.setChecked(False)
        self._chk_word_fixed_pos.setStyleSheet("font-size: 11px;")
        self._chk_word_fixed_pos.stateChanged.connect(self._on_changed)
        acc_opt_lay.addWidget(self._chk_word_fixed_pos)
        wbw_lay.addWidget(self._wbw_accumulate_opts)

        self._wbw_group_container.setVisible(False)
        body_lay.addWidget(self._wbw_group_container)

        # Row 2: Uppercase + Strip soft punctuation
        row2 = QHBoxLayout()
        row2.setContentsMargins(0, 0, 0, 0)
        row2.setSpacing(10)
        self._chk_one_word_upper = QCheckBox("VIẾT HOA")
        self._chk_one_word_upper.setChecked(True)
        self._chk_one_word_upper.setStyleSheet("font-size: 11px;")
        self._chk_one_word_upper.stateChanged.connect(self._on_changed)
        row2.addWidget(self._chk_one_word_upper)

        self._chk_one_word_strip = QCheckBox("Ẩn dấu câu")
        self._chk_one_word_strip.setChecked(True)
        self._chk_one_word_strip.setToolTip("Ẩn dấu phẩy, chấm cuối từ (giữ ! ? $ %)")
        self._chk_one_word_strip.setStyleSheet("font-size: 11px;")
        self._chk_one_word_strip.stateChanged.connect(self._on_changed)
        row2.addWidget(self._chk_one_word_strip)
        row2.addStretch(1)
        body_lay.addLayout(row2)

        # Row 3: Waveform audio sync toggle
        self._chk_one_word_sync = QCheckBox("Đồng bộ sóng âm (Audio Sync)")
        self._chk_one_word_sync.setChecked(True)
        self._chk_one_word_sync.setToolTip(
            "Phân tích sóng âm 4kHz cắt khoảng lặng & bắt nhịp từ (~1s/10 phút). Tự giữ nguyên nếu SRT đã tách sẵn từng từ."
        )
        self._chk_one_word_sync.setStyleSheet("font-size: 11px;")
        self._chk_one_word_sync.stateChanged.connect(self._on_changed)
        body_lay.addWidget(self._chk_one_word_sync)

        lay.addWidget(self._one_word_body)
        self.set_one_word_locked(self._one_word_locked)
        return sec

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

        # Row 0: Font combo + Custom font import button
        lay.addWidget(QLabel("Phông chữ"), 0, 0)
        font_row = QHBoxLayout()
        font_row.setContentsMargins(0, 0, 0, 0)
        font_row.setSpacing(4)

        self._cmb_font = QComboBox()
        self._cmb_font.setMaxVisibleItems(16)
        self._cmb_font.setMinimumWidth(110)
        self._cmb_font.setStyleSheet(self._cmb_style(26))
        self._populate_font_combo()
        self._cmb_font.currentIndexChanged.connect(self._on_changed)
        font_row.addWidget(self._cmb_font, 1)

        self._btn_add_font = QPushButton("+ Font")
        self._btn_add_font.setToolTip("Thêm font chữ tùy chỉnh (.ttf, .otf, .ttc) dùng cho cả Preview và FFmpeg")
        self._btn_add_font.setFixedHeight(26)
        self._btn_add_font.setStyleSheet(
            f"QPushButton {{ background: #212328; color: {C_TEXT}; border: 1px solid #31343d; "
            f"border-radius: 4px; font-size: 10.5px; padding: 0 7px; }}"
            f"QPushButton:hover {{ background: #2a2d34; border-color: {C_ACCENT}; color: {C_ACCENT}; }}"
        )
        self._btn_add_font.clicked.connect(self._on_import_custom_font)
        font_row.addWidget(self._btn_add_font, 0)
        lay.addLayout(font_row, 0, 1)

        lay.addWidget(QLabel("Cỡ"), 1, 0)
        self._spn_size = self._spin(14, 120, 36, 2, "", 60)
        self._spn_size.valueChanged.connect(self._on_changed)
        lay.addWidget(self._spn_size, 1, 1)

        # Row 1: Color | Fill color
        lay.addWidget(QLabel("Màu"), 2, 0)
        self._btn_font_color = ColorPickerButton("#FFFFFF")
        self._btn_font_color.color_changed.connect(self._on_changed)
        lay.addWidget(self._btn_font_color, 2, 1)

        # Bold & Italic toggle buttons
        bi_wrap = QWidget()
        bi_wrap.setStyleSheet("background: transparent; border: none;")
        bi_lay = QHBoxLayout(bi_wrap)
        bi_lay.setContentsMargins(0, 0, 0, 0)
        bi_lay.setSpacing(4)
        bi_qss = (
            f"QPushButton {{ background: {C_ELEVATED_BG}; color: {C_TEXT_MUTED}; "
            f"border: 1px solid {C_BORDER}; border-radius: 4px; font-size: 12px; padding: 0; }}"
            f"QPushButton:hover {{ background: {C_HOVER}; border-color: {C_ACCENT}; color: {C_TEXT}; }}"
            f"QPushButton:checked {{ background: {C_ACCENT}; color: #111214; border-color: {C_ACCENT}; }}"
        )
        self._btn_bold = QPushButton("B")
        self._btn_bold.setCheckable(True)
        self._btn_bold.setFixedSize(28, 28)
        self._btn_bold.setToolTip("In đậm (Bold)")
        self._btn_bold.setAccessibleName("In đậm")
        b_font = self._btn_bold.font()
        b_font.setBold(True)
        self._btn_bold.setFont(b_font)
        self._btn_bold.setStyleSheet(bi_qss)
        self._btn_bold.toggled.connect(self._on_changed)
        bi_lay.addWidget(self._btn_bold)

        self._btn_italic = QPushButton("I")
        self._btn_italic.setCheckable(True)
        self._btn_italic.setFixedSize(28, 28)
        self._btn_italic.setToolTip("In nghiêng (Italic)")
        self._btn_italic.setAccessibleName("In nghiêng")
        i_font = self._btn_italic.font()
        i_font.setItalic(True)
        self._btn_italic.setFont(i_font)
        self._btn_italic.setStyleSheet(bi_qss)
        self._btn_italic.toggled.connect(self._on_changed)
        bi_lay.addWidget(self._btn_italic)
        bi_lay.addStretch(1)

        compact_flow = FlowWidget()
        compact_flow.add_field("Cỡ:", self._spn_size)
        compact_flow.add_field("Màu:", self._btn_font_color)
        compact_flow.add_field("Kiểu:", bi_wrap, input_width=64)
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

    def _selected_font_family(self) -> str:
        """Return the real font family name for the currently selected combo item."""
        data = self._cmb_font.currentData()
        return str(data) if data else self._cmb_font.currentText()

    def _select_font_family(self, font_name: str):
        """Select a font in `_cmb_font` by real family name (UserRole) or display label."""
        if not font_name:
            return
        idx = self._cmb_font.findData(font_name)
        if idx < 0:
            idx = self._cmb_font.findText(font_name)
        if idx >= 0:
            self._cmb_font.setCurrentIndex(idx)

    def _populate_font_combo(self, select_font: str | None = None):
        """Populate font picker in priority order:
        1. Bundled Reddit Story fonts pinned at top as `Font Reddit 1` .. `Font Reddit 6`,
        2. User-imported custom fonts (%APPDATA%\\EncoMie\\fonts),
        3. Curated popular video/caption fonts installed on the system,
        4. All remaining installed system fonts (alphabetical, excluding @-vertical aliases).
        """
        from PyQt6.QtGui import QFontDatabase
        from core.app_paths import BUNDLED_REDDIT_FONTS, ensure_bundled_fonts_synced, list_custom_font_files

        if not hasattr(self, "_loaded_custom_font_paths"):
            self._loaded_custom_font_paths: set[str] = set()
        if not hasattr(self, "_custom_font_families"):
            self._custom_font_families: list[str] = []

        fonts_dir = ensure_bundled_fonts_synced()
        bundled_filenames = {fname for _, fname, _, _ in BUNDLED_REDDIT_FONTS}

        # 1. Register bundled Reddit fonts in exact order (Font Reddit 1..6)
        reddit_entries: list[tuple[str, str, str]] = []  # (alias, real_family, tooltip)
        reddit_families: set[str] = set()
        for alias, fname, preferred_fam, desc in BUNDLED_REDDIT_FONTS:
            fpath = fonts_dir / fname
            real_fam = preferred_fam
            if fpath.is_file():
                key = str(fpath.resolve())
                if key not in self._loaded_custom_font_paths:
                    fid = QFontDatabase.addApplicationFont(str(fpath))
                    if fid >= 0:
                        self._loaded_custom_font_paths.add(key)
                        fams = QFontDatabase.applicationFontFamilies(fid)
                        if preferred_fam in fams:
                            real_fam = preferred_fam
                        elif fams:
                            real_fam = fams[-1]
                reddit_entries.append((alias, real_fam, f"{alias} ({desc})"))
                reddit_families.add(real_fam)

        # 2. Register any additional user-imported custom fonts
        for font_path in list_custom_font_files():
            if font_path.name in bundled_filenames:
                continue
            key = str(font_path.resolve())
            if key not in self._loaded_custom_font_paths:
                fid = QFontDatabase.addApplicationFont(str(font_path))
                if fid >= 0:
                    self._loaded_custom_font_paths.add(key)
                    for fam in QFontDatabase.applicationFontFamilies(fid):
                        if fam and fam not in self._custom_font_families:
                            self._custom_font_families.append(fam)

        system_fonts = [
            f for f in QFontDatabase.families()
            if f and not f.startswith("@")
        ]
        system_set = set(system_fonts)

        items: list[tuple[str, str, str]] = []  # (display_label, real_family, tooltip)
        seen_families: set[str] = set()

        for alias, real_fam, tip in reddit_entries:
            items.append((alias, real_fam, tip))
            seen_families.add(real_fam)

        for fam in self._custom_font_families:
            if fam not in seen_families:
                items.append((fam, fam, f"{fam} (Font tùy chỉnh)"))
                seen_families.add(fam)

        for fam in self.FONTS:
            if (not system_set or fam in system_set) and fam not in seen_families:
                items.append((fam, fam, fam))
                seen_families.add(fam)

        for fam in sorted(system_fonts, key=str.lower):
            if fam not in seen_families:
                items.append((fam, fam, fam))
                seen_families.add(fam)

        if not items:
            items = [(fam, fam, fam) for fam in self.FONTS]

        prev = select_font or (self._selected_font_family() if self._cmb_font.count() else "")
        self._cmb_font.blockSignals(True)
        self._cmb_font.clear()
        for label, real_fam, tip in items:
            self._cmb_font.addItem(label, real_fam)
            self._cmb_font.setItemData(self._cmb_font.count() - 1, tip, Qt.ItemDataRole.ToolTipRole)
        if prev:
            self._select_font_family(prev)
        self._cmb_font.blockSignals(False)

    def _on_import_custom_font(self):
        """Import one or more .ttf/.otf/.ttc fonts into EncoMie's custom fonts folder."""
        import shutil
        from pathlib import Path
        from PyQt6.QtGui import QFontDatabase
        from PyQt6.QtWidgets import QFileDialog, QMessageBox
        from core.app_paths import FONT_EXTENSIONS, get_custom_fonts_dir

        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Chọn file font chữ tùy chỉnh",
            "",
            "Font files (*.ttf *.otf *.ttc)",
        )
        if not files:
            return

        fonts_dir = get_custom_fonts_dir()
        first_new_family = None
        imported_count = 0
        for src in files:
            src_path = Path(src)
            if not src_path.is_file() or src_path.suffix.lower() not in FONT_EXTENSIONS:
                QMessageBox.warning(self, "Thêm font", f"File '{src_path.name}' không phải định dạng font (.ttf/.otf/.ttc).")
                continue
            dst_path = fonts_dir / src_path.name
            copied_new = False
            try:
                if src_path.resolve() != dst_path.resolve():
                    shutil.copy2(src_path, dst_path)
                    copied_new = True
                fid = QFontDatabase.addApplicationFont(str(dst_path))
                if fid < 0:
                    if copied_new and dst_path.exists():
                        dst_path.unlink(missing_ok=True)
                    QMessageBox.warning(self, "Thêm font", f"File font '{src_path.name}' không hợp lệ hoặc bị hỏng.")
                    continue
                self._loaded_custom_font_paths.add(str(dst_path.resolve()))
                fams = QFontDatabase.applicationFontFamilies(fid)
                for fam in fams:
                    if fam and fam not in self._custom_font_families:
                        self._custom_font_families.append(fam)
                    if fam and first_new_family is None:
                        first_new_family = fam
                imported_count += 1
            except Exception as exc:
                if copied_new and dst_path.exists():
                    dst_path.unlink(missing_ok=True)
                QMessageBox.warning(self, "Thêm font", f"Không thể nạp font '{src_path.name}': {exc}")

        if imported_count > 0:
            self._populate_font_combo(select_font=first_new_family)
            self._on_changed()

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
        self._spn_margin_v = self._spin(0, 1200, 50, 5, "px", 60)
        self._spn_margin_v.valueChanged.connect(self._on_changed)
        lay.addWidget(self._spn_margin_v, 2, 1)

        lbl_lm = QLabel("Lề trái")
        lbl_lm.setStyleSheet(f"color: {C_TEXT_MUTED}; font-size: 11px;")
        lay.addWidget(lbl_lm, 3, 0)
        self._spn_margin_l = self._spin(0, 1200, 20, 5, "px", 60)
        self._spn_margin_l.valueChanged.connect(self._on_changed)
        lay.addWidget(self._spn_margin_l, 3, 1)

        lbl_rm = QLabel("Lề phải")
        lbl_rm.setStyleSheet(f"color: {C_TEXT_MUTED}; font-size: 11px;")
        lay.addWidget(lbl_rm, 4, 0)
        self._spn_margin_r = self._spin(0, 1200, 20, 5, "px", 60)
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
        return translate_qss_for_theme(
            f"QComboBox {{ background: {C_ELEVATED_BG}; color: {C_TEXT}; "
            f"border: 1px solid {C_BORDER}; border-radius: 4px; "
            f"padding: 0px 8px; font-size: 11px; height: {height}px; }}"
            f"QComboBox:hover {{ border-color: {C_ACCENT}; }}"
            f"QComboBox::drop-down {{ border: none; width: 18px; }}"
            f"QComboBox::down-arrow {{ image: none; width: 0px; height: 0px; "
            f"border-left: 4px solid transparent; border-right: 4px solid transparent; "
            f"border-top: 5px solid {C_TEXT_MUTED}; }}"
            f"QComboBox QAbstractItemView {{ background: {C_ELEVATED_BG}; "
            f"color: {C_TEXT}; border: 1px solid {C_BORDER}; "
            f"selection-background-color: {C_ACCENT}; font-size: 11px; }}"
        )

    def _icon_btn_style(self) -> str:
        return translate_qss_for_theme(
            f"QPushButton {{ background: {C_ELEVATED_BG}; color: {C_TEXT}; "
            f"border: 1px solid {C_BORDER}; border-radius: 4px; "
            f"font-size: 12px; padding: 0; }}"
            f"QPushButton:hover {{ background: {C_HOVER}; border-color: {C_ACCENT}; }}"
            f"QPushButton:focus {{ border: 2px solid {C_ACCENT}; }}"
            f"QPushButton:disabled {{ color: #777b86; background: #191c26; border-color: #343845; }}"
        )

    def _align_btn_style(self, active: bool) -> str:
        import ui.theme as _theme
        bg = _theme.C_ACCENT if active else _theme.C_ELEVATED_BG
        color = _theme.C_ACCENT_TEXT if active else _theme.C_TEXT_MUTED
        border = _theme.C_ACCENT if active else _theme.C_BORDER
        return (
            f"QPushButton {{ background: {bg}; color: {color}; "
            f"border: 1px solid {border}; border-radius: 4px; "
            f"font-size: 12px; font-weight: {'bold' if active else 'normal'}; "
            f"padding: 0; }}"
            f"QPushButton:hover {{ background: {_theme.C_HOVER}; border-color: {_theme.C_ACCENT}; color: {_theme.C_TEXT}; }}"
            f"QPushButton:focus {{ border: 2px solid {_theme.C_ACCENT}; }}"
            f"QPushButton:disabled {{ color: {_theme.C_TEXT_DIM}; background: {_theme.C_DISABLED_BG}; border-color: {_theme.C_BORDER}; }}"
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
        if getattr(self, "_loading", False):
            return
        self._refresh_preview()
        self.style_changed.emit(self.get_style())

    def _refresh_preview(self):
        style = self.get_style()
        self._preview.set_style(style)
        self._preview.set_sample_text("Day la phu de mau\nDay la dong thu hai")
