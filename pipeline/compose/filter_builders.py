"""pipeline/compose/filter_builders.py — FFmpeg filter graph builders.

Extracted verbatim from pipeline/compose.py (R1.1 un-monolith).
No logic changes — pure extraction.
"""
from __future__ import annotations

import logging
from typing import Optional

from .types import ClipSpec

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Module-level constants (same defaults as v1 spike)
# ---------------------------------------------------------------------------

CROSSFADE: float = 0.75   # seconds of overlap for same-mode xfade transitions
INTRO_FADE: float = 1.2   # fade from black at start
OUTRO_FADE: float = 2.5   # fade to black at end
AUDIO_FADE_OUT: float = 3.0  # audio fade-out duration at end (engine default; overridable via cascade)

# Maximum clip duration that Veo (and similar video-gen APIs) will produce.
CLIP_MAX_SECONDS: float = 8.0

# ---------------------------------------------------------------------------
# Effects layer — FFmpeg-only overlay effects
# ---------------------------------------------------------------------------

_NOT_SUPPORTED_OVERLAYS: frozenset[str] = frozenset({
    "anamorphic_flare_blue",
    "particle_systems",
    "kaleidoscopic_mirror_fragmentation",
    "double_exposure",
    "smoke_fog_roll",
    "mirror_reflections",
    "extreme_shallow_dof",
    "lens_distortion_breathing",
    "tracking_match_cuts",
})

# Canonical alias: effects_planner uses "subtle_film_grain" but the filter is the same
_EFFECT_ALIASES: dict[str, str] = {
    "subtle_film_grain": "film_grain",
}


def _build_overlay_vf(effect_name: str) -> Optional[str]:
    """Return an FFmpeg -vf filter string for a supported overlay effect, or None.

    Returns None for unsupported effects (caller logs and skips).
    The returned string is a complete -vf argument (no -af; audio is unchanged).

    FFmpeg filter quirks noted inline:
    - chromatic_aberration: uses split+lutrgb+pad+blend chain; requires re-encode.
      Pad adds 4px width; a subsequent crop=1920:1080 trims it back.
    - film_grain: noise=alls=8:allf=t adds temporal noise (t flag = time-variant).
    - vignette: PI/4 ≈ 45° angle gives a moderate natural vignette.
    - color_flash: eq filter boosts brightness; applied globally for simplicity (v1).
    - reverse_time_motion: 'reverse' filter buffers entire clip in RAM — feasible for
      8s clips at 1080p30 (~7.4GB theoretical max, but codec frame sizes are ~50KB each
      so real RAM cost is ~12MB per 8s clip). Safe for the clip lengths in this project.
    """
    name = _EFFECT_ALIASES.get(effect_name, effect_name)

    if name == "chromatic_aberration":
        # rgbashift: shifts R right 2px and B left 2px — resolution-independent.
        # Previous pad/blend approach was hardcoded to 1920x1080 and broke on 1280x720.
        return "rgbashift=rh=2:rv=0:bh=-2:bv=0"

    if name == "color_flash":
        # Modest brightness + saturation boost simulating a photographic flash.
        return "eq=brightness=0.15:saturation=0.6"

    if name == "film_grain":
        # Time-variant noise, strength 8 — light grain layer.
        return "noise=alls=8:allf=t"

    if name == "vignette":
        # Natural vignette at ~45° angle.
        return "vignette=PI/4"

    if name == "reverse_time_motion":
        # Reverse the clip. Audio is excluded from per-clip processing
        # (audio comes entirely from master mix in the stitch step).
        return "reverse"

    if name in _NOT_SUPPORTED_OVERLAYS:
        log.warning("compose: overlay '%s' not supported yet — skipped", effect_name)
        return None

    log.warning("compose: unknown overlay effect '%s' — skipped", effect_name)
    return None


def _derive_durations(clips: list[ClipSpec], end_s: float) -> list[float]:
    """Compute raw clip durations from anchor start times.

    Preserves v1 anchor math verbatim — see ffmpeg_compose.py lines 75-95:

        dur[0]   = anchors[1] - anchors[0]             (first clip, no incoming xfade)
        dur[i]   = anchors[i+1] - anchors[i] + CF      (middle clips, absorb CF on fade-in)
        dur[-1]  = end_s - anchors[-1] + CF             (last clip closes out to end_s)

    For mode-switch (hard-cut) boundaries the formula still produces the correct
    independent clip duration because there is no overlap — the xfade is simply
    omitted in the filter graph.  The +CF term on non-first clips makes them slightly
    longer than the visible gap so they have tail material to overlap during xfade;
    at a hard-cut that extra tail is trimmed to duration anyway, so it is harmless.
    """
    n = len(clips)
    if n == 0:
        return []
    anchors = [c.start_s for c in clips]
    durations: list[float] = []
    for i in range(n):
        if i == 0:
            nxt = anchors[1] if n > 1 else end_s
            durations.append(nxt - anchors[0])
        elif i == n - 1:
            durations.append(end_s - anchors[i] + CROSSFADE)
        else:
            durations.append(anchors[i + 1] - anchors[i] + CROSSFADE)
    return durations


def _mode_switch(clips: list[ClipSpec], i: int) -> bool:
    """Return True if the boundary between clip i and clip i+1 is a mode-switch."""
    return clips[i].mode != clips[i + 1].mode


def _build_filter_complex(
    clips: list[ClipSpec],
    durations: list[float],
    audio_input_idx: int,
    total_duration: float,
    intro_fade: float = INTRO_FADE,
    outro_fade: float = OUTRO_FADE,
    actual_durations: Optional[list[float]] = None,
    audio_fade_out: float = AUDIO_FADE_OUT,
) -> str:
    """Build the ffmpeg filter_complex string.

    Normalisation chain per clip:
        scale=1920:1080:force_original_aspect_ratio=increase,
        crop=1920:1080,fps=30,settb=AVTB,setpts=1.0000*PTS,
        trim=duration=<dur>,setpts=PTS-STARTPTS,format=yuv420p[vN]

    Timing is clip-driven: each scene plays its native clip duration (after any
    playback_speed or clip_start_offset_seconds transforms applied upstream in
    _apply_per_clip_effects). No freeze-frame extension is applied here.

    Transition chain:
        Same mode  -> xfade (CROSSFADE duration)
        Mode switch -> hard concat (no overlap)

    Audio chain (v1 verbatim):
        atrim -> asetpts -> afade out

    v3: intro_fade and outro_fade are now parameters (default to module constants).
    When effects are pre-baked into clips, caller passes intro_fade=0 and outro_fade=0
    to suppress the filter graph fades and avoid double-fading.
    If both are 0, the [vout_raw]copy[vout] passthrough is used instead of fade filters.

    actual_durations: Optional list of actual clip file durations (from ffprobe).
    When provided, clips shorter than their target slot get a tpad freeze-extension
    inserted in the normalization chain so the trim always has enough material.
    """
    n = len(clips)

    # --- Normalisation filters ---
    norm_parts: list[str] = []
    for i, dur in enumerate(durations):
        # settb=AVTB normalizes the timebase before xfade — required when clips have
        # mixed timebases (e.g. 1/15360 from H.264 vs 1/1000000 from lavfi color source).
        # No tpad: timing is clip-driven. Each clip plays its native duration.
        # actual_durations is still probed for logging but not used for freeze extension.
        if actual_durations is not None and i < len(actual_durations):
            gap = dur - actual_durations[i]
            if gap > 0.5:
                log.info(
                    "compose: clip %d actual=%.3fs target=%.3fs gap=%.3fs "
                    "(clip shorter than derived slot — audio may have brief silence at end)",
                    i, actual_durations[i], dur, gap,
                )

        norm_parts.append(
            f"[{i}:v]scale=1920:1080:force_original_aspect_ratio=increase,"
            f"crop=1920:1080,fps=30,settb=AVTB,setpts=1.0000*PTS,"
            f"trim=duration={dur:.3f},setpts=PTS-STARTPTS,format=yuv420p[v{i}]"
        )

    # --- Transition chain ---
    transition_parts: list[str] = []

    if n == 1:
        transition_parts.append("[v0]copy[vout_raw]")
    else:
        prev_tag = "v0"
        # Track cumulative timeline offset for xfade positioning.
        # For a hard-cut boundary the offset still advances by the full clip duration
        # (no overlap), so the accumulator uses conditional step sizes.
        offset = durations[0] - CROSSFADE  # position of first xfade transition

        for i in range(1, n):
            is_last = i == n - 1
            out_tag = "vout_raw" if is_last else f"m{i}"

            if _mode_switch(clips, i - 1):
                # Hard cut: use concat instead of xfade.
                transition_parts.append(
                    f"[{prev_tag}][v{i}]concat=n=2:v=1:a=0[{out_tag}]"
                )
                # After a hard cut the offset jumps by the full clip duration (no overlap).
                # The offset variable is only consumed by xfade calls, but we must keep
                # it tracking the real timeline position for subsequent xfade offsets.
                offset += durations[i]
            else:
                # Same-mode xfade.
                transition_parts.append(
                    f"[{prev_tag}][v{i}]xfade=transition=fade:"
                    f"duration={CROSSFADE}:offset={offset:.3f}[{out_tag}]"
                )
                offset += durations[i] - CROSSFADE

            prev_tag = out_tag

    # --- Final fades ---
    # When intro_fade and outro_fade are both 0 (effects pre-baked), use a passthrough.
    # Otherwise apply the v1 filter graph fade filters.
    if intro_fade <= 0.0 and outro_fade <= 0.0:
        vout = "[vout_raw]copy[vout]"
    elif intro_fade <= 0.0:
        vout = (
            f"[vout_raw]"
            f"fade=t=out:st={total_duration - outro_fade:.3f}:d={outro_fade}:color=black[vout]"
        )
    elif outro_fade <= 0.0:
        vout = f"[vout_raw]fade=t=in:st=0:d={intro_fade}:color=black[vout]"
    else:
        vout = (
            f"[vout_raw]fade=t=in:st=0:d={intro_fade}:color=black,"
            f"fade=t=out:st={total_duration - outro_fade:.3f}:d={outro_fade}:color=black[vout]"
        )

    # --- Audio chain (v1 verbatim) ---
    audio_fade_start = total_duration - audio_fade_out
    aout = (
        f"[{audio_input_idx}:a]atrim=0:{total_duration:.3f},asetpts=PTS-STARTPTS,"
        f"afade=t=out:st={audio_fade_start:.3f}:d={audio_fade_out}[aout]"
    )

    return ";".join(norm_parts + transition_parts + [vout, aout])
