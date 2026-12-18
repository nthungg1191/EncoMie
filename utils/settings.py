"""Persist user settings to a JSON file (portable when writable, %APPDATA% fallback)."""

import json
import logging
import sys
from pathlib import Path

from core.app_paths import atomic_write_json, file_lock, is_frozen_build, resolve_writable_data_file

logger = logging.getLogger(__name__)

_LEGACY_DIR = (
    Path(sys.executable).parent
    if is_frozen_build()
    else Path(__file__).resolve().parent.parent
)
SETTINGS_PATH = resolve_writable_data_file("settings.json", legacy_dir=_LEGACY_DIR)

DEFAULTS = {
    "bg_folder": "",
    "audio_folder": "",
    "srt_folder": "",
    "output_folder": "",
    "font_name": "Arial",
    "font_size": 40,
    "slow_min": 35.0,
    "slow_max": 45.0,
    "codec": "hevc_nvenc",
    "use_gpu": True,
    "subtitle_alignment": 2,
    "logo_enabled_1": False,
    "logo_path_1": "",
    "logo_position_1": 2,
    "logo_size_1": 100,
    "logo_opacity_1": 90,
    "logo_margin_t_1": 20,
    "logo_margin_b_1": 20,
    "logo_margin_l_1": 20,
    "logo_margin_r_1": 20,

    "logo_enabled_2": False,
    "logo_path_2": "",
    "logo_position_2": 0,
    "logo_size_2": 100,
    "logo_opacity_2": 90,
    "logo_margin_t_2": 20,
    "logo_margin_b_2": 20,
    "logo_margin_l_2": 20,
    "logo_margin_r_2": 20,

    "logo_enabled_3": False,
    "logo_path_3": "",
    "logo_position_3": 1,
    "logo_size_3": 100,
    "logo_opacity_3": 90,
    "logo_margin_t_3": 20,
    "logo_margin_b_3": 20,
    "logo_margin_l_3": 20,
    "logo_margin_r_3": 20,

    "logo_enabled_4": False,
    "logo_path_4": "",
    "logo_position_4": 3,
    "logo_size_4": 100,
    "logo_opacity_4": 90,
    "logo_margin_t_4": 20,
    "logo_margin_b_4": 20,
    "logo_margin_l_4": 20,
    "logo_margin_r_4": 20,

    "logo_enabled_5": False,
    "logo_path_5": "",
    "logo_position_5": 4,
    "logo_size_5": 100,
    "logo_opacity_5": 90,
    "logo_margin_t_5": 20,
    "logo_margin_b_5": 20,
    "logo_margin_l_5": 20,
    "logo_margin_r_5": 20,

    "audio_files": [],
    "srt_files": [],
    "vid_src_files": [],
    "vid_bg_files": [],
    "unchecked_audio_files": [],
    "unchecked_video_files": [],
    "active_tab_mode": "sub",
    "active_preset_name": "",
    "selected_audio_row": -1,
    "selected_video_row": -1,
    "active_logo_tab": 0,
    "active_video_tab": 0,
    "active_inspector_tab": 0,
    "ui_theme": "dark",
    "auto_check_updates": True,
    "update_last_check_ts": 0,
    "update_skipped_version": "",
    "ultra_turbo": False,
    "telemetry_enabled": True,
}


def load() -> dict:
    if SETTINGS_PATH.exists():
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                logger.warning("[Settings] Settings file %s does not contain a JSON object; using defaults.", SETTINGS_PATH)
                return dict(DEFAULTS)
            # Merge with defaults so new keys always exist
            merged = {**DEFAULTS, **data}
            return merged
        except Exception as e:
            logger.warning("[Settings] Failed to load %s (%s); using defaults.", SETTINGS_PATH, e)
    return dict(DEFAULTS)


def save(settings: dict):
    try:
        with file_lock(SETTINGS_PATH.with_suffix(".lock"), timeout_s=3.0):
            atomic_write_json(SETTINGS_PATH, settings, indent=2)
    except Exception as e:
        logger.warning("[Settings] Cannot save %s: %s", SETTINGS_PATH, e)