"""pipeline/compose/config.py — 4-layer compose config cascade.

Precedence (low → high):
  1. config/defaults.yaml          — engine-wide defaults
  2. brand.json["compose_defaults"] — artist-level overrides (optional namespace)
  3. compose.config.json           — project-level overrides
  4. cli_overrides dict            — one-shot CLI flag overrides

Callers: ComposeStage.run() and any function that previously read hardcoded values.
All previously-hardcoded values live in config/defaults.yaml and must match exactly
so that prior productions re-compose bit-for-bit identical after this refactor.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml

log = logging.getLogger(__name__)

# Repo root is three levels up from this file:
#   pipeline/compose/config.py → pipeline/compose/ → pipeline/ → repo root
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_DEFAULTS_PATH = _REPO_ROOT / "config" / "defaults.yaml"


# ---------------------------------------------------------------------------
# Typed sub-configs
# ---------------------------------------------------------------------------

@dataclass
class FontsConfig:
    title: str


@dataclass
class CodecDefaults:
    fps: int
    preset: str
    crf: int
    video_track_timescale: int
    audio_codec: str
    audio_bitrate: str


@dataclass
class TitleOverlayConfig:
    drawtext_size_ratio: float
    drawtext_y_anchor: str


@dataclass
class IntroTitleConfig:
    font_size_ratio: float
    letter_spacing_ratio: float
    reveal_interval_seconds: float
    reveal_mode: str


@dataclass
class AudioConfig:
    fade_out_seconds: float


@dataclass
class ComposeConfig:
    """Fully-resolved compose configuration after all 4 cascade layers are merged.

    project_extras holds legacy compose.config.json keys that are consumed
    directly by orchestrator.run() (trim_slow_scenes, xfade_pairs, etc.).
    They are preserved verbatim so no call-site changes are needed for those keys.
    """
    fonts: FontsConfig
    codec_defaults: CodecDefaults
    title_overlay: TitleOverlayConfig
    intro_title: IntroTitleConfig
    audio: AudioConfig
    scene_filename_pattern: str
    approval_sentinel_name: str
    # Legacy project keys — passed through unchanged for orchestrator consumption
    project_extras: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Deep merge helper
# ---------------------------------------------------------------------------

def _deep_merge(base: dict, override: dict) -> dict:
    """Return a new dict with override merged into base (deep, non-mutating).

    Nested dicts are merged recursively; scalar values in override win.
    Lists in override replace lists in base (no concatenation).
    """
    result = dict(base)
    for key, val in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(val, dict):
            result[key] = _deep_merge(result[key], val)
        else:
            result[key] = val
    return result


# ---------------------------------------------------------------------------
# Public loader
# ---------------------------------------------------------------------------

def load_compose_config(
    brand_dir: Path,
    project_dir: Path,
    cli_overrides: Optional[dict] = None,
) -> ComposeConfig:
    """Load the 4-layer cascade and return a resolved ComposeConfig.

    Layer 1: config/defaults.yaml (engine defaults)
    Layer 2: brand.json["compose_defaults"] (optional brand namespace)
    Layer 3: compose.config.json top-level keys (project overrides)
    Layer 4: cli_overrides dict (one-shot CLI flag overrides)
    """
    # --- Layer 1: engine defaults ---
    try:
        raw_defaults = yaml.safe_load(_DEFAULTS_PATH.read_text(encoding="utf-8"))
        compose_defaults: dict[str, Any] = raw_defaults.get("compose", {})
    except (OSError, yaml.YAMLError) as exc:
        log.warning("compose: could not load config/defaults.yaml (%s) — using empty defaults", exc)
        compose_defaults = {}

    merged = compose_defaults

    # --- Layer 2: brand.json["compose_defaults"] ---
    brand_path = brand_dir / "brand.json"
    if brand_path.exists():
        try:
            brand_data = json.loads(brand_path.read_text(encoding="utf-8"))
            brand_compose = brand_data.get("compose_defaults", {})
            if brand_compose:
                merged = _deep_merge(merged, brand_compose)
                log.debug("compose: brand compose_defaults applied (keys: %s)", list(brand_compose.keys()))
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("compose: brand.json unreadable (%s) — skipping brand layer", exc)

    # --- Layer 3: project compose.config.json ---
    proj_path = project_dir / "compose.config.json"
    project_extras: dict = {}
    if proj_path.exists():
        try:
            proj_data = json.loads(proj_path.read_text(encoding="utf-8"))
            # Separate the new cascade keys from the legacy project-extras keys.
            # New cascade keys mirror the defaults.yaml compose sub-structure.
            _CASCADE_KEYS = {
                "fonts", "codec_defaults", "title_overlay",
                "intro_title", "audio", "scene_filename_pattern",
                "approval_sentinel_name",
            }
            proj_cascade = {k: v for k, v in proj_data.items() if k in _CASCADE_KEYS}
            project_extras = {k: v for k, v in proj_data.items() if k not in _CASCADE_KEYS}
            if proj_cascade:
                merged = _deep_merge(merged, proj_cascade)
                log.debug(
                    "compose: project compose.config.json cascade keys applied: %s",
                    list(proj_cascade.keys()),
                )
            log.info(
                "compose: loaded compose.config.json (cascade=%s, extras=%s)",
                list(proj_cascade.keys()), list(project_extras.keys()),
            )
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("compose: compose.config.json unreadable (%s) — skipping project layer", exc)

    # --- Layer 4: CLI overrides ---
    if cli_overrides:
        merged = _deep_merge(merged, cli_overrides)
        log.debug("compose: CLI overrides applied (keys: %s)", list(cli_overrides.keys()))

    # --- Build typed ComposeConfig ---
    # Null values from project JSON (e.g. "title_overlay": null) must not override
    # the engine-default dicts — treat None as "not set" (fall back to {}).
    fonts_raw = merged.get("fonts") or {}
    codec_raw = merged.get("codec_defaults") or {}
    title_overlay_raw = merged.get("title_overlay") or {}
    intro_title_raw = merged.get("intro_title") or {}
    audio_raw = merged.get("audio") or {}

    return ComposeConfig(
        fonts=FontsConfig(
            title=str(fonts_raw.get("title", "C:/Windows/Fonts/arial.ttf")),
        ),
        codec_defaults=CodecDefaults(
            fps=int(codec_raw.get("fps", 30)),
            preset=str(codec_raw.get("preset", "fast")),
            crf=int(codec_raw.get("crf", 20)),
            video_track_timescale=int(codec_raw.get("video_track_timescale", 30)),
            audio_codec=str(codec_raw.get("audio_codec", "aac")),
            audio_bitrate=str(codec_raw.get("audio_bitrate", "192k")),
        ),
        title_overlay=TitleOverlayConfig(
            drawtext_size_ratio=float(title_overlay_raw.get("drawtext_size_ratio", 0.0926)),
            drawtext_y_anchor=str(title_overlay_raw.get("drawtext_y_anchor", "top-third")),
        ),
        intro_title=IntroTitleConfig(
            font_size_ratio=float(intro_title_raw.get("font_size_ratio", 0.1111)),
            letter_spacing_ratio=float(intro_title_raw.get("letter_spacing_ratio", 0.0521)),
            reveal_interval_seconds=float(intro_title_raw.get("reveal_interval_seconds", 0.3)),
            reveal_mode=str(intro_title_raw.get("reveal_mode", "cascade")),
        ),
        audio=AudioConfig(
            fade_out_seconds=float(audio_raw.get("fade_out_seconds", 3.0)),
        ),
        scene_filename_pattern=str(merged.get("scene_filename_pattern", "scene-{sid:02d}.mp4")),
        approval_sentinel_name=str(merged.get("approval_sentinel_name", "clips.approved")),
        project_extras=project_extras,
    )
