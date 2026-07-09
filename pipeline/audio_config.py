"""pipeline/audio_config.py — 2-layer audio analysis config cascade.

Precedence (low → high):
  1. config/defaults.yaml["audio_analysis"]  — engine-wide defaults
  2. brand.json["pipeline_defaults"]["audio_analysis"]  — brand-level overrides (optional)

No project-level override for audio analysis — these are signal-processing constants,
not per-project creative choices. Use the brand layer if an artist's track characteristics
require different thresholds (e.g. a drum-heavy genre may tolerate a lower drop_energy_threshold).

Public API:
    load_audio_config(brand_dir) -> AudioAnalysisConfig

Pattern mirrors pipeline/compose/config.py exactly.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import yaml

log = logging.getLogger(__name__)

# Repo root is two levels up from this file:
#   pipeline/audio_config.py → pipeline/ → repo root
_REPO_ROOT = Path(__file__).resolve().parent.parent
_DEFAULTS_PATH = _REPO_ROOT / "config" / "defaults.yaml"


# ---------------------------------------------------------------------------
# Typed config
# ---------------------------------------------------------------------------


@dataclass
class AudioAnalysisConfig:
    """Fully-resolved audio analysis config after cascade merge.

    All previously-hardcoded threshold values now live in config/defaults.yaml
    and must match the prior hardcoded values exactly so production behaviour is
    bit-for-bit identical after this refactor.
    """
    bpm_ceiling: int             # halve detected BPM if > this value
    drop_energy_threshold: float # RMS rise fraction required to flag an energy drop


# ---------------------------------------------------------------------------
# Public loader
# ---------------------------------------------------------------------------


def load_audio_config(brand_dir: Optional[Path]) -> AudioAnalysisConfig:
    """Load the 2-layer cascade and return a resolved AudioAnalysisConfig.

    Layer 1: config/defaults.yaml["audio_analysis"] (engine defaults)
    Layer 2: brand.json["pipeline_defaults"]["audio_analysis"] (brand overrides)

    Args:
        brand_dir: Path to the brand directory (contains brand.json).
                   Pass None to use engine defaults only.
    """
    # --- Layer 1: engine defaults ---
    try:
        raw_defaults = yaml.safe_load(_DEFAULTS_PATH.read_text(encoding="utf-8"))
        audio_defaults: dict = raw_defaults.get("audio_analysis", {})
    except (OSError, yaml.YAMLError) as exc:
        log.warning(
            "audio_config: could not load config/defaults.yaml (%s) — using hardcoded fallbacks",
            exc,
        )
        audio_defaults = {}

    merged = dict(audio_defaults)

    # --- Layer 2: brand.json["pipeline_defaults"]["audio_analysis"] ---
    if brand_dir is not None:
        brand_path = brand_dir / "brand.json"
        if brand_path.exists():
            try:
                brand_data = json.loads(brand_path.read_text(encoding="utf-8"))
                brand_audio = (
                    brand_data
                    .get("pipeline_defaults", {})
                    .get("audio_analysis", {})
                )
                if brand_audio:
                    merged.update(brand_audio)
                    log.debug(
                        "audio_config: brand audio_analysis overrides applied (keys: %s)",
                        list(brand_audio.keys()),
                    )
            except (OSError, json.JSONDecodeError) as exc:
                log.warning(
                    "audio_config: brand.json unreadable (%s) — skipping brand layer", exc
                )

    # --- Build typed config (hardcoded fallbacks match prior constants exactly) ---
    return AudioAnalysisConfig(
        bpm_ceiling=int(merged.get("bpm_ceiling", 130)),
        drop_energy_threshold=float(merged.get("drop_energy_threshold", 0.40)),
    )
