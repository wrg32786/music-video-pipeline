"""pipeline/effects_planner.py — Beat-aware effect injection stage.

Stage: effects_planner
Reads:  project_dir/storyboard.json         — structured scene list (M3 storyboard output)
        project_dir/beat-grid.json          — tempo, beats[], drops[], energy_curve
        brand_dir/brand.json                — effects_palette, trance_motifs, avoid

Writes: project_dir/storyboard-enriched.json — storyboard copy with effect_events per scene
                                               plus top-level effects_summary block

This stage is pure synthesis — no API calls, no model loading, fully deterministic
given the same inputs. All logic is JSON in / JSON out.

storyboard-enriched.json adds to each scene:

    "effect_events": [
        {"type": "drop",       "at_time": 47.2, "intensity": 0.78},
        {"type": "speed_ramp", "at_time": 46.7, "target_speed": 0.4, "ramp_duration": 0.5},
        {"type": "overlay",    "effect_name": "anamorphic_flare_blue",
                               "at_time": 47.2, "duration": 1.2},
        {"type": "extended_hold", "at_time": 61.0, "reason": "instrumental_pocket"},
        ...
    ]

And a top-level block:

    "effects_summary": {
        "drops_landed": 3,
        "slow_mo_ramps_inserted": 3,
        "extended_holds_inserted": 2,
        "overlays_inserted": 8
    }

Effect injection rules (applied per scene in this order):

1. DROP EVENTS
   If any beat-grid drop falls within [scene.lyric_anchor.start, scene.lyric_anchor.end),
   inject {"type": "drop", "at_time": drop.time, "intensity": drop.intensity}.

2. SPEED RAMP
   If a drop landed in the scene AND brand effects_palette contains "slow-motion":
   inject {"type": "speed_ramp", "at_time": drop.time - 0.5, "target_speed": 0.4,
           "ramp_duration": 0.5}.
   The ramp begins 0.5s before the drop to create an anticipation pull.

3. EXTENDED HOLD
   If the scene is an instrumental pocket (no lyric for >3s inside the window)
   AND brand has any trance_motifs: inject {"type": "extended_hold", "at_time": window_start,
   "reason": "instrumental_pocket"}.

4. EFFECT OVERLAYS
   Pick from brand effects_palette based on scene position in track:
   - First 25% of track (intro/verse):    particle systems, subtle film grain
   - Middle 50% (chorus/build/drop):      anamorphic flare, chromatic aberration,
                                           slow-motion, double exposure
   - Bridge region (scene shot_type ATMOSPHERE or lyric < 35 chars):
                                           kaleidoscopic mirror fragmentation,
                                           reverse-time motion, double exposure
   - Outro (last 10% of track):           smoke/fog, mirror reflections, extreme bokeh
   Limit: max 2 overlay effects per scene to avoid clutter.

Config keys consumed:
    (none — effects planner is fully config-free; parameters come from brand.json)
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from pipeline.stage import PipelineStage, StageResult

# Thresholds — not config-driven (deterministic pipeline)
_INSTRUMENTAL_GAP_SECONDS = 3.0   # gap with no lyric content to qualify as instrumental pocket
_SPEED_RAMP_TARGET = 0.4          # slow-mo playback speed (40% of normal)
_SPEED_RAMP_ANTICIPATION = 0.5    # seconds before drop to begin speed ramp
_SPEED_RAMP_DURATION = 0.5        # duration of the ramp-down transition
_OVERLAY_DEFAULT_DURATION = 1.2   # seconds an overlay effect persists (default)

# Brand palette keyword → canonical effect name mapping
# Used to normalise the freeform brand effects_palette strings into stable identifiers.
_EFFECT_KEYWORD_MAP: dict[str, str] = {
    "slow-motion": "slow_motion",
    "double exposure": "double_exposure",
    "mirror reflections": "mirror_reflections",
    "anamorphic": "anamorphic_flare_blue",
    "particle systems": "particle_systems",
    "smoke": "smoke_fog_roll",
    "fog": "smoke_fog_roll",
    "shallow depth-of-field": "extreme_shallow_dof",
    "bokeh": "extreme_shallow_dof",
    "color shift": "chromatic_aberration",
    "chromatic aberration": "chromatic_aberration",
    "kaleidoscopic": "kaleidoscopic_mirror_fragmentation",
    "film grain": "subtle_film_grain",
    "lens distortion": "lens_distortion_breathing",
    "reverse-time": "reverse_time_motion",
    "tracking match-cuts": "tracking_match_cuts",
}

# Section-position → preferred effects (keys must match _EFFECT_KEYWORD_MAP values)
_SECTION_OVERLAY_PREFS: dict[str, list[str]] = {
    "intro_verse":  ["particle_systems", "subtle_film_grain"],
    "chorus_drop":  ["anamorphic_flare_blue", "chromatic_aberration", "double_exposure"],
    "bridge":       ["kaleidoscopic_mirror_fragmentation", "reverse_time_motion", "double_exposure"],
    "outro":        ["smoke_fog_roll", "mirror_reflections", "extreme_shallow_dof"],
}


class EffectsPlannerStage(PipelineStage):
    """Inject beat-anchored effect events into a storyboard.

    Reads `storyboard.json` and `beat-grid.json`, enriches each scene with
    `effect_events` based on drop detection, brand effects_palette,
    and scene position within the track.

    Pure Python — no API calls, no model loading, fully deterministic.

    Reads:
        storyboard.json         — scene list from StoryboardStage
        beat-grid.json          — tempo, drops[], beats[]
        brand_dir/brand.json    — effects_palette, trance_motifs

    Writes:
        storyboard-enriched.json — storyboard copy + effect_events per scene
                                   + top-level effects_summary
    """

    name = "effects_planner"
    inputs = ("storyboard.json", "beat-grid.json")
    outputs = ("storyboard-enriched.json",)

    def run(self, project_dir: Path, brand_dir: Path, config: dict) -> StageResult:
        if self.is_complete(project_dir):
            return StageResult(
                stage=self.name,
                status="skipped",
                outputs=list(self.outputs),
                duration_seconds=0.0,
            )

        t0 = time.monotonic()

        # --- load inputs ---
        try:
            storyboard = _load_json(project_dir / "storyboard.json")
            beat_grid = _load_json(project_dir / "beat-grid.json")
            brand = _load_json(brand_dir / "brand.json")
        except (FileNotFoundError, json.JSONDecodeError) as exc:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=str(exc),
            )

        # --- validate storyboard has scenes ---
        scenes: list[dict] = storyboard.get("scenes", [])
        if not scenes:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error="storyboard.json has no 'scenes' array — cannot plan effects.",
            )

        duration: float = storyboard.get("duration_seconds", beat_grid.get("duration_seconds", 0.0))
        drops: list[dict] = beat_grid.get("drops", [])

        # Pre-compute brand capability flags
        effects_palette: list[str] = brand.get("effects_palette", [])
        trance_motifs: list[str] = brand.get("trance_motifs", [])
        normalised_palette = _normalise_palette(effects_palette)

        has_slow_mo = "slow_motion" in normalised_palette
        has_trance = len(trance_motifs) > 0

        # --- enrich each scene ---
        enriched_scenes: list[dict] = []
        summary_drops = 0
        summary_ramps = 0
        summary_holds = 0
        summary_overlays = 0

        for scene in scenes:
            anchor = scene.get("lyric_anchor", {})
            scene_start: float = float(anchor.get("start", 0.0))
            scene_end: float = float(anchor.get("end", scene_start + scene.get("duration_target_seconds", 8.0)))

            effect_events: list[dict] = []

            # --- rule 1: drop events ---
            drops_in_window = [
                d for d in drops
                if scene_start <= d["time"] < scene_end
            ]
            for drop in drops_in_window:
                effect_events.append({
                    "type": "drop",
                    "at_time": drop["time"],
                    "intensity": drop["intensity"],
                })
                summary_drops += 1

                # --- rule 2: speed ramp (one per drop) ---
                if has_slow_mo:
                    ramp_start = max(scene_start, drop["time"] - _SPEED_RAMP_ANTICIPATION)
                    effect_events.append({
                        "type": "speed_ramp",
                        "at_time": round(ramp_start, 3),
                        "target_speed": _SPEED_RAMP_TARGET,
                        "ramp_duration": _SPEED_RAMP_DURATION,
                    })
                    summary_ramps += 1

            # --- rule 3: extended hold (instrumental pocket) ---
            if has_trance and _is_instrumental_pocket(scene_start, scene_end, scenes):
                effect_events.append({
                    "type": "extended_hold",
                    "at_time": round(scene_start, 3),
                    "reason": "instrumental_pocket",
                })
                summary_holds += 1

            # --- rule 4: overlay effects ---
            section = _classify_section(scene, scenes, duration)
            overlay_pool = _SECTION_OVERLAY_PREFS.get(section, [])
            # Filter to effects actually in brand palette
            available_overlays = [e for e in overlay_pool if e in normalised_palette]
            # Limit to 2 per scene
            chosen_overlays = available_overlays[:2]

            # Anchor overlay at drop time if one exists, else at scene start
            overlay_anchor = drops_in_window[0]["time"] if drops_in_window else scene_start
            for effect_name in chosen_overlays:
                effect_events.append({
                    "type": "overlay",
                    "effect_name": effect_name,
                    "at_time": round(overlay_anchor, 3),
                    "duration": _OVERLAY_DEFAULT_DURATION,
                })
                summary_overlays += 1

            enriched_scene = dict(scene)
            enriched_scene["effect_events"] = effect_events
            enriched_scenes.append(enriched_scene)

        # --- build enriched storyboard ---
        enriched = dict(storyboard)
        enriched["scenes"] = enriched_scenes
        enriched["effects_summary"] = {
            "drops_landed": summary_drops,
            "slow_mo_ramps_inserted": summary_ramps,
            "extended_holds_inserted": summary_holds,
            "overlays_inserted": summary_overlays,
        }

        out_path = project_dir / "storyboard-enriched.json"
        out_path.write_text(json.dumps(enriched, indent=2, ensure_ascii=False), encoding="utf-8")

        return StageResult(
            stage=self.name,
            status="completed",
            outputs=["storyboard-enriched.json"],
            duration_seconds=time.monotonic() - t0,
            cost_usd=0.0,
            metadata={
                "scene_count": len(enriched_scenes),
                "effects_summary": enriched["effects_summary"],
            },
        )


# ---------------------------------------------------------------------------
# Pure helpers — separated from the stage wrapper for testability
# ---------------------------------------------------------------------------


def _normalise_palette(effects_palette: list[str]) -> set[str]:
    """Map freeform brand effects_palette strings to canonical effect identifiers.

    Matching is case-insensitive substring search. Multiple keywords in a single
    palette entry may match multiple canonical names.

    Returns a set of canonical effect names present in the brand palette.
    """
    canonical: set[str] = set()
    for entry in effects_palette:
        entry_lower = entry.lower()
        for keyword, name in _EFFECT_KEYWORD_MAP.items():
            if keyword in entry_lower:
                canonical.add(name)
    return canonical


def _is_instrumental_pocket(
    scene_start: float,
    scene_end: float,
    all_scenes: list[dict],
) -> bool:
    """Return True if this scene window contains no lyric content for >3 consecutive seconds.

    A scene qualifies as an instrumental pocket when its lyric_anchor text is very
    short (likely just a breath or pickup) or when there is a gap of > _INSTRUMENTAL_GAP_SECONDS
    between the previous scene's end and this scene's start.

    Heuristic: use the scene's own lyric text length as a proxy.
    Short lyric (<= 10 chars or empty) AND scene duration >= threshold → pocket.
    """
    anchor = {}
    for s in all_scenes:
        a = s.get("lyric_anchor", {})
        if float(a.get("start", -1)) == scene_start:
            anchor = a
            break

    lyric_text = anchor.get("text", "").strip()
    scene_duration = scene_end - scene_start

    # An instrumental pocket is a scene where lyric content is absent or negligible
    # AND the window is long enough to hold an extended shot
    short_lyric = len(lyric_text) <= 10
    long_enough = scene_duration >= _INSTRUMENTAL_GAP_SECONDS

    return short_lyric and long_enough


def _filter_drops_by_intensity(drops: list, min_intensity: float = 0.85) -> list:
    """Filter raw drop candidates from audio_analysis to only high-intensity events.

    The librosa heuristic returns hundreds of low-intensity 'drops' that are
    actually continuous high-energy sections, not real drops. Real musical drops
    are sparse and intense. Default threshold 0.85 yields ~10-20 events for a
    typical 5-min track — appropriate for scene-level effect anchoring.
    """
    return [d for d in drops if d.get("intensity", 0) >= min_intensity]


def _classify_section(
    scene: dict,
    all_scenes: list[dict],
    total_duration: float,
) -> str:
    """Classify a scene's track position for overlay selection.

    Returns one of: "intro_verse", "chorus_drop", "bridge", "outro"

    Classification is positional (based on scene start as fraction of total duration)
    with a bridge override for ATMOSPHERE shot types or very short lyric anchors
    (a reliable heuristic for whispered/bridge sections).
    """
    anchor = scene.get("lyric_anchor", {})
    scene_start: float = float(anchor.get("start", 0.0))
    lyric_text: str = anchor.get("text", "")
    shot_type: str = scene.get("shot_type", "")

    if total_duration <= 0:
        return "intro_verse"

    position = scene_start / total_duration

    # Bridge override: ATMOSPHERE shot type or very short lyric (whispered lines)
    if shot_type == "ATMOSPHERE" or (0 < len(lyric_text) <= 35):
        # Only flag as bridge if we're in the middle-to-late section
        if 0.35 < position < 0.85:
            return "bridge"

    if position < 0.25:
        return "intro_verse"
    if position >= 0.90:
        return "outro"
    return "chorus_drop"


def _load_json(path: Path) -> dict[str, Any]:
    """Load and parse a JSON file. Raises FileNotFoundError or json.JSONDecodeError."""
    if not path.exists():
        raise FileNotFoundError(f"Required input not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))
