"""
Style Preset Service — Phase 3.

Manages saving, loading, and applying subtitle style presets
to/from JSON files alongside the project.
"""

import json
import logging
import sys
from pathlib import Path
from typing import Optional

from core.app_paths import (
    atomic_write_json,
    file_lock,
    get_resource_path,
    is_frozen_build,
    resolve_writable_data_file,
)
from core.subtitle_model import SubtitleStylePreset

logger = logging.getLogger(__name__)

_LEGACY_ROOT = (
    Path(sys.executable).parent
    if is_frozen_build()
    else Path(__file__).resolve().parent.parent
)
PRESETS_FILE = resolve_writable_data_file("presets/subtitle_presets.json", legacy_dir=_LEGACY_ROOT)
PRESETS_DIR = PRESETS_FILE.parent

DEFAULT_PRESETS = [
    SubtitleStylePreset(
        name="Mac dinh — Box den mo",
        font_name="Arial",
        font_size=40,
        font_color="#FFFFFF",
        stroke_color="#000000",
        stroke_width=2.0,
        stroke_enabled=True,
        bg_color="#000000",
        bg_opacity=0.6,
        bg_padding_x=12,
        bg_padding_y=4,
        bg_corner_radius=4,
        bg_enabled=True,
        alignment=2,
        margin_v=50,
        margin_l=20,
        margin_r=20,
    ),
    SubtitleStylePreset(
        name="Sang — Text dam",
        font_name="Arial",
        font_size=36,
        font_color="#FFFF00",
        stroke_color="#000000",
        stroke_width=1.5,
        stroke_enabled=True,
        bg_color="#000000",
        bg_opacity=0.8,
        bg_padding_x=4,
        bg_padding_y=4,
        bg_corner_radius=4,
        bg_enabled=True,
        alignment=2,
        margin_v=80,
        margin_l=20,
        margin_r=20,
    ),
    SubtitleStylePreset(
        name="To — Hieu ung kich thuoc lon",
        font_name="Arial",
        font_size=60,
        font_color="#FFFFFF",
        stroke_color="#000000",
        stroke_width=2.5,
        stroke_enabled=True,
        bg_color="#000000",
        bg_opacity=0.7,
        bg_padding_x=16,
        bg_padding_y=6,
        bg_corner_radius=6,
        bg_enabled=True,
        alignment=2,
        margin_v=60,
        margin_l=30,
        margin_r=30,
    ),
    SubtitleStylePreset(
        name="One-Word Impact (Pro)",
        font_name="Anton",
        font_size=88,
        font_bold=True,
        font_italic=False,
        font_color="#FFFFFF",
        stroke_color="#000000",
        stroke_width=8.0,
        stroke_enabled=True,
        bg_color="#000000",
        bg_opacity=0.0,
        bg_padding_x=0,
        bg_padding_y=0,
        bg_corner_radius=0,
        bg_enabled=False,
        shadow_enabled=False,
        alignment=5,
        margin_v=40,
        margin_l=40,
        margin_r=40,
        one_word_enabled=True,
        one_word_max_words=1,
        one_word_uppercase=True,
        one_word_strip_punct=True,
        one_word_audio_sync=True,
        word_caption_mode="one_word",
    ),
    SubtitleStylePreset(
        name="Highlight Hormozi (Pro)",
        font_name="Montserrat Black",
        font_size=54,
        font_bold=True,
        font_italic=False,
        font_color="#FFFFFF",
        stroke_color="#000000",
        stroke_width=5.0,
        stroke_enabled=True,
        bg_color="#000000",
        bg_opacity=0.0,
        bg_padding_x=0,
        bg_padding_y=0,
        bg_corner_radius=0,
        bg_enabled=False,
        shadow_enabled=False,
        alignment=2,
        margin_v=60,
        margin_l=40,
        margin_r=40,
        one_word_enabled=True,
        one_word_uppercase=True,
        one_word_strip_punct=True,
        one_word_audio_sync=True,
        word_caption_mode="highlight",
        word_group_max_words=6,
        word_highlight_color="#FFE600",
        word_highlight_bg_enabled=False,
        word_dim_unspoken=False,
    ),
    SubtitleStylePreset(
        name="Highlight Cam Dim (Pro)",
        font_name="Poppins Black",
        font_size=48,
        font_bold=True,
        font_italic=False,
        font_color="#FFFFFF",
        stroke_color="#000000",
        stroke_width=4.0,
        stroke_enabled=True,
        bg_color="#000000",
        bg_opacity=0.0,
        bg_padding_x=0,
        bg_padding_y=0,
        bg_corner_radius=0,
        bg_enabled=False,
        shadow_enabled=False,
        alignment=2,
        margin_v=58,
        margin_l=36,
        margin_r=36,
        one_word_enabled=True,
        one_word_uppercase=False,
        one_word_strip_punct=False,
        one_word_audio_sync=True,
        word_caption_mode="highlight",
        word_group_max_words=6,
        word_highlight_color="#FF9F1C",
        word_highlight_bg_enabled=False,
        word_dim_unspoken=True,
    ),
    SubtitleStylePreset(
        name="Highlight Kinh Di Mint (Pro)",
        font_name="Oswald",
        font_size=50,
        font_bold=True,
        font_italic=True,
        font_color="#D6DDE4",
        stroke_color="#000000",
        stroke_width=3.5,
        stroke_enabled=True,
        bg_color="#000000",
        bg_opacity=0.0,
        bg_padding_x=0,
        bg_padding_y=0,
        bg_corner_radius=0,
        bg_enabled=False,
        shadow_enabled=False,
        alignment=2,
        margin_v=52,
        margin_l=36,
        margin_r=36,
        one_word_enabled=True,
        one_word_uppercase=False,
        one_word_strip_punct=False,
        one_word_audio_sync=True,
        word_caption_mode="highlight",
        word_group_max_words=0,
        word_highlight_color="#45F59A",
        word_highlight_bg_enabled=False,
        word_dim_unspoken=False,
    ),
    SubtitleStylePreset(
        name="Hien Dan Ke Chuyen (Pro)",
        font_name="Montserrat Black",
        font_size=46,
        font_bold=True,
        font_italic=False,
        font_color="#FFFFFF",
        stroke_color="#000000",
        stroke_width=3.0,
        stroke_enabled=True,
        bg_color="#000000",
        bg_opacity=0.6,
        bg_padding_x=14,
        bg_padding_y=6,
        bg_corner_radius=8,
        bg_enabled=True,
        shadow_enabled=False,
        alignment=2,
        margin_v=54,
        margin_l=36,
        margin_r=36,
        one_word_enabled=True,
        one_word_uppercase=False,
        one_word_strip_punct=False,
        one_word_audio_sync=True,
        word_caption_mode="accumulate",
        word_group_max_words=0,
        word_highlight_color="#FFE600",
        word_highlight_latest=True,
        word_accumulate_fixed_pos=False,
    ),
    SubtitleStylePreset(
        name="Hien Dan Kinh Di (Pro)",
        font_name="Oswald",
        font_size=48,
        font_bold=True,
        font_italic=True,
        font_color="#45F59A",
        stroke_color="#000000",
        stroke_width=3.5,
        stroke_enabled=True,
        bg_color="#000000",
        bg_opacity=0.0,
        bg_padding_x=0,
        bg_padding_y=0,
        bg_corner_radius=0,
        bg_enabled=False,
        shadow_enabled=False,
        alignment=2,
        margin_v=52,
        margin_l=36,
        margin_r=36,
        one_word_enabled=True,
        one_word_uppercase=False,
        one_word_strip_punct=False,
        one_word_audio_sync=True,
        word_caption_mode="accumulate",
        word_group_max_words=0,
        word_highlight_color="#FFFFFF",
        word_highlight_latest=True,
        word_accumulate_fixed_pos=True,
    ),
]


class StylePresetService:

    @staticmethod
    def ensure_presets_dir():
        PRESETS_FILE.parent.mkdir(parents=True, exist_ok=True)

    # -------------------------------------------------------------------------
    # Load / save
    # -------------------------------------------------------------------------

    @classmethod
    def load_all(cls) -> list[SubtitleStylePreset]:
        cls.ensure_presets_dir()
        if not PRESETS_FILE.exists():
            # Seed from bundled presets if available (e.g. PyInstaller _MEIPASS or install dir)
            bundled_presets = get_resource_path("presets/subtitle_presets.json")
            if bundled_presets.is_file():
                try:
                    with open(bundled_presets, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, list):
                        presets = [SubtitleStylePreset.from_dict(p) for p in data]
                        if bundled_presets.resolve() != PRESETS_FILE.resolve():
                            atomic_write_json(PRESETS_FILE, data, indent=2)
                        return presets
                    logger.warning(
                        "[StylePresetService] Bundled presets %s is not a JSON list; using defaults.",
                        bundled_presets,
                    )
                except Exception as e:
                    logger.warning(
                        "[StylePresetService] Failed to load bundled seed presets %s (%s); using defaults.",
                        bundled_presets,
                        e,
                    )
            cls._write_default_presets()
            return list(DEFAULT_PRESETS)

        try:
            with open(PRESETS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, list):
                logger.warning(
                    "[StylePresetService] Presets file %s is not a JSON list; using defaults.",
                    PRESETS_FILE,
                )
                return list(DEFAULT_PRESETS)
            presets = [SubtitleStylePreset.from_dict(p) for p in data]
            return presets
        except Exception as e:
            logger.warning(
                "[StylePresetService] Failed to load presets %s (%s); using defaults.",
                PRESETS_FILE,
                e,
            )
            return list(DEFAULT_PRESETS)

    @classmethod
    def _presets_lock_path(cls) -> Path:
        return PRESETS_FILE.with_suffix(".lock")

    @classmethod
    def _load_all_unlocked(cls) -> list[SubtitleStylePreset]:
        cls.ensure_presets_dir()
        if not PRESETS_FILE.exists():
            cls._write_default_presets()
            return list(DEFAULT_PRESETS)
        try:
            with open(PRESETS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, list):
                logger.warning(
                    "[StylePresetService] Presets file %s does not contain a JSON list; using defaults.",
                    PRESETS_FILE,
                )
                return list(DEFAULT_PRESETS)
            return [SubtitleStylePreset.from_dict(p) for p in data]
        except Exception as e:
            logger.warning(
                "[StylePresetService] Failed to load presets %s (%s); using defaults.",
                PRESETS_FILE,
                e,
            )
            return list(DEFAULT_PRESETS)

    @classmethod
    def _save_all_unlocked(cls, presets: list[SubtitleStylePreset]):
        cls.ensure_presets_dir()
        data = [p.to_dict() for p in presets]
        atomic_write_json(PRESETS_FILE, data, indent=2)

    @classmethod
    def save_all(cls, presets: list[SubtitleStylePreset]):
        with file_lock(cls._presets_lock_path(), timeout_s=3.0):
            cls._save_all_unlocked(presets)

    @classmethod
    def add_preset(cls, preset: SubtitleStylePreset) -> list[SubtitleStylePreset]:
        with file_lock(cls._presets_lock_path(), timeout_s=3.0):
            presets = cls._load_all_unlocked()
            presets.append(preset)
            cls._save_all_unlocked(presets)
            return presets

    @classmethod
    def delete_preset(cls, name: str) -> list[SubtitleStylePreset]:
        with file_lock(cls._presets_lock_path(), timeout_s=3.0):
            presets = [p for p in cls._load_all_unlocked() if p.name != name]
            cls._save_all_unlocked(presets)
            return presets

    @classmethod
    def find_preset(cls, name: str) -> Optional[SubtitleStylePreset]:
        for p in cls.load_all():
            if p.name == name:
                return p
        return None

    # -------------------------------------------------------------------------
    # Export / import to JSON file (for sharing / project)
    # -------------------------------------------------------------------------

    @staticmethod
    def export_preset(preset: SubtitleStylePreset, path: str):
        atomic_write_json(Path(path), preset.to_dict(), indent=2)

    @staticmethod
    def import_preset(path: str) -> SubtitleStylePreset:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return SubtitleStylePreset.from_dict(data)

    # -------------------------------------------------------------------------
    # Internal
    # -------------------------------------------------------------------------

    @classmethod
    def _write_default_presets(cls):
        cls.ensure_presets_dir()
        data = [p.to_dict() for p in DEFAULT_PRESETS]
        atomic_write_json(PRESETS_FILE, data, indent=2)
