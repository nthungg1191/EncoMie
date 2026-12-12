"""
Plan entitlements enforcement (Phase 2 / P2).

Two plans: free and pro. No watermark is ever applied to rendered output on
either plan. Feature limits come from the *signed* license token
(``LicenseInfo.features``), not from a single "is licensed" boolean. This means
patching ``is_valid`` to True is not enough to unlock Pro output: with no valid
token the features dict is empty, the app is treated as ``free`` and GPU /
extra layers are withheld, and the daily render quota applies.
"""

from dataclasses import dataclass
from typing import Any, Dict

# Fallback used when there is no valid token (e.g. a patched client).
_FREE_FEATURES: Dict[str, Any] = {
    "gpu": False,
    "max_videos": 50,   # per day
    "max_layers": 2,
    "color_grade": False,
    "one_word_caption": False,
    "priority_support": False,
}


@dataclass
class Entitlements:
    gpu: bool = False
    max_videos: int = 50  # -1 = unlimited; otherwise a per-day quota
    max_layers: int = 2
    color_grade: bool = False
    one_word_caption: bool = False

    @classmethod
    def from_license(cls, info) -> "Entitlements":
        feats = {}
        if info is not None and getattr(info, "is_valid", False):
            feats = getattr(info, "features", None) or {}
        merged = {**_FREE_FEATURES, **feats}
        color_grade = bool(merged.get("color_grade", False))
        # Backward-compatible with existing Pro tokens that carry color_grade=True
        # without an explicit one_word_caption key yet.
        one_word = bool(
            feats["one_word_caption"] if "one_word_caption" in feats else color_grade
        )
        raw_max_videos = merged.get("max_videos")
        if raw_max_videos is None:
            max_videos = 50
        else:
            try:
                max_videos = int(raw_max_videos)
            except (TypeError, ValueError):
                max_videos = 50
        raw_max_layers = merged.get("max_layers")
        if raw_max_layers is None:
            max_layers = 2
        else:
            try:
                max_layers = int(raw_max_layers)
            except (TypeError, ValueError):
                max_layers = 2
        return cls(
            gpu=bool(merged.get("gpu", False)),
            max_videos=max_videos,
            max_layers=max_layers,
            color_grade=color_grade,
            one_word_caption=one_word,
        )


def apply_to_render_config(config, info) -> Entitlements:
    """
    Clamp a RenderConfig in place to what the license actually permits and
    return the resolved Entitlements (so the UI / pipeline can act on them).
    """
    ent = Entitlements.from_license(info)

    # GPU / Hardware encoder gating (NVENC / QSV / AMF) ------------------
    if not ent.gpu:
        config.use_gpu = False
        codec = str(getattr(config, "codec", "") or "").lower()
        if any(tag in codec for tag in ("nvenc", "_qsv", "_amf")):
            # Forced onto CPU by the licence -> use x264 (much faster than CPU
            # HEVC/AV1). An explicit libx265 pick is left untouched.
            config.codec = "libx264"

    # Background & per-layer colour grade gating (Pro) ------------------
    if not ent.color_grade:
        bg_cg = getattr(config, "bg_color_grade", None)
        if bg_cg is not None:
            if hasattr(bg_cg, "enabled"):
                bg_cg.enabled = False
            elif isinstance(bg_cg, dict):
                bg_cg["enabled"] = False
            else:
                config.bg_color_grade = None
        for layer in (getattr(config, "layers", None) or []):
            cg = getattr(layer, "color_grade", None)
            if cg is not None:
                if hasattr(cg, "enabled"):
                    cg.enabled = False
                elif isinstance(cg, dict):
                    cg["enabled"] = False
                else:
                    layer.color_grade = None

    # One-Word / Word-by-Word Caption gating (Pro) ----------------------
    if not ent.one_word_caption:
        sub_style = getattr(config, "subtitle_style", None)
        if sub_style is not None:
            if getattr(sub_style, "one_word_enabled", False):
                sub_style.one_word_enabled = False
            if hasattr(sub_style, "word_caption_mode"):
                sub_style.word_caption_mode = "one_word"
            if hasattr(sub_style, "word_highlight_bg_enabled"):
                sub_style.word_highlight_bg_enabled = False

    # Layer count gating ----------------------------------------------------
    layers = getattr(config, "layers", None)
    if layers and ent.max_layers >= 0:
        enabled_seen = 0
        for layer in layers:
            if getattr(layer, "enabled", False):
                enabled_seen += 1
                if enabled_seen > ent.max_layers:
                    layer.enabled = False
    if ent.max_layers == 0:
        config.logo_path = None

    return ent
