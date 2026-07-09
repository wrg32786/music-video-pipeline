"""scene_effects.py — declarative per-scene FFmpeg effects framework.

# B4 decision (2026-05-26): vhs_glitch variants REMOVED
# Phase 1 stubbed 'tracking_roll' and 'rgb_burst' styles with silent fall-through to tape_tear.
# Decision: remove both variants.
# Rationale: (1) vhs_glitch base (tape_tear) + vhs_tracking_error already cover the VHS
# effect space with distinct, visible output; (2) silent no-op stubs are worse than no
# option at all; (3) implementing geq-based RGB-split and full-frame vertical-roll chains
# exceeds the 4-hour risk threshold in the sprint register.
# Palette contracts now accept only style="tape_tear" (or omit style — default is tape_tear).

Usage in compose.config.json:
    "scene_effects": {
        "3":  [{"type": "vignette", "intensity": 0.6}],
        "17": [{"type": "chromatic_aberration", "px_shift": 3}],
        "26": [{"type": "vhs_glitch", "time_seconds": 4.0, "duration_frames": 3}],
        "32": [
            {"type": "grain", "intensity": 0.5},
            {"type": "light_leak", "overlay": "overlays/leak-warm.mov", "blend": "screen"}
        ]
    }

Public API:
    apply_scene_effects(input_path, output_path, effects_list) -> Path
        Runs ffmpeg on input_path with the composed filter chain, writes output_path.
        Returns output_path on success. Raises SceneEffectError on failure.

    build_filter_chain(effects_list) -> str
        Returns the composed -vf filter string without running ffmpeg.
        Useful for inspection and testing.

    validate_effects(effects_list) -> None
        Raises SceneEffectError on the first invalid effect spec.

Effect registry:
    EFFECT_REGISTRY maps effect type names to builder functions.
    Each builder accepts the effect dict and returns an FFmpeg filter string.
    Builders raise SceneEffectError for invalid params.

Notes on filter compatibility:
    - All effects in the starter set use -vf (simple filtergraph), EXCEPT:
        * chromatic_aberration  — uses split/lutrgb/blend graph; needs -filter_complex
        * light_leak            — needs -filter_complex for overlay input
        * vhs_glitch            — uses geq with time expressions; -vf is fine
    - When chromatic_aberration or light_leak appear in the same effects_list as
      other filters, apply_scene_effects runs a two-pass strategy: first -vf pass
      for simple filters, then -filter_complex pass for complex ones.
    - speed_ramp within a scene requires segment trimming + concat; it is handled
      via the standard _apply_per_clip_effects speed_ramp path in compose.py.
      The scene_effects speed_ramp here is a SEGMENT ramp (artistic), distinct from
      the whole-scene playback_speed field.
"""
from __future__ import annotations

import logging
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class SceneEffectError(Exception):
    """Raised on invalid effect config or FFmpeg failure during scene effects pass."""


# ---------------------------------------------------------------------------
# Effect builder functions
# ---------------------------------------------------------------------------
# Each builder accepts the raw effect dict and returns an FFmpeg filter string.
# Builders validate their own params and raise SceneEffectError on bad input.
#
# Convention: builder name = _<type>_filter(effect_dict) -> str
#   They are called exclusively via EFFECT_REGISTRY — do not call directly.
# ---------------------------------------------------------------------------


def _grain_filter(effect: dict) -> str:
    """Film grain via temporal + uniform noise.

    Params:
        intensity (float, 0.0-1.0, default 0.3): grain strength.
            Maps to noise strength 0-30 (allf=t for temporal, u for uniform blended).

    FFmpeg: noise=alls=N:allf=t+u
    """
    intensity = float(effect.get("intensity", 0.3))
    if not 0.0 <= intensity <= 1.0:
        raise SceneEffectError(
            f"grain: intensity must be 0.0-1.0, got {intensity}"
        )
    strength = int(intensity * 30)
    return f"noise=alls={strength}:allf=t+u"


def _vignette_filter(effect: dict) -> str:
    """Dark vignette around frame edges.

    Params:
        intensity  (float, 0.0-1.0, default 0.5): vignette darkness strength.
        angle_pi   (float, default 0.5): angle parameter in units of PI.
            0.0 = no vignette, 1.0 = aggressive diamond, 0.5 = natural circular.

    FFmpeg: vignette=PI*{angle_pi}:eval=init
    Note: intensity modulates the midpoint angle so 0.0 intensity → angle near 0
    (invisible), 1.0 → angle=PI (full frame darkened).
    """
    intensity = float(effect.get("intensity", 0.5))
    if not 0.0 <= intensity <= 1.0:
        raise SceneEffectError(
            f"vignette: intensity must be 0.0-1.0, got {intensity}"
        )
    # Map intensity → effective angle: intensity=0 → PI*0.1 (barely visible),
    # intensity=1.0 → PI*1.0 (heavy vignette).
    effective_angle = 0.1 + intensity * 0.9
    return f"vignette=PI*{effective_angle:.3f}:eval=init"


def _chromatic_aberration_filter(effect: dict) -> str:
    """RGB channel offset producing retro chromatic aberration.

    Params:
        px_shift  (int, 1-10, default 2): horizontal pixel offset between R and B channels.
        channels  (str, "rb" default, "rg", "gb"): which channel pair to split.

    FFmpeg: rgbashift filter — shifts R channel right by px_shift, B channel left.
    Result: red fringe on right edge, blue fringe on left (classic lens aberration look).

    Note: This effect REQUIRES -filter_complex (uses split/lutrgb/pad/blend graph).
    apply_scene_effects handles this automatically via the two-pass strategy.
    """
    px_shift = int(effect.get("px_shift", 2))
    if not 1 <= px_shift <= 10:
        raise SceneEffectError(
            f"chromatic_aberration: px_shift must be 1-10, got {px_shift}"
        )
    channels = str(effect.get("channels", "rb")).lower()
    if channels not in ("rb", "rg", "gb"):
        raise SceneEffectError(
            f"chromatic_aberration: channels must be 'rb', 'rg', or 'gb', got '{channels}'"
        )

    # rgbashift: positive rh shifts R right, negative bh shifts B left
    if channels == "rb":
        return f"rgbashift=rh={px_shift}:rv=0:bh=-{px_shift}:bv=0"
    elif channels == "rg":
        return f"rgbashift=rh={px_shift}:rv=0:gh=-{px_shift}:gv=0"
    else:  # gb
        return f"rgbashift=gh={px_shift}:gv=0:bh=-{px_shift}:bv=0"


def _vhs_glitch_filter(effect: dict) -> str:
    """VHS tape glitch — procedural horizontal pixel shift in a time window.

    Params:
        time_seconds    (float, required): when the glitch fires within the clip.
        duration_frames (int, default 3): how many frames the glitch lasts.
        style           (str): only "tape_tear" is accepted. Omit or set to
                        "tape_tear". tracking_roll and rgb_burst were removed
                        in B4 (see module docstring).

    FFmpeg: geq filter that applies a horizontal Y-offset for a narrow time window.
    The glitch displaces pixels in the top third of the frame sideways by ~8px,
    simulating a tape-read error band.

    Note: For glitch at t=T with duration D frames at 30fps:
        Window = [T, T + D/30]
    """
    time_seconds = effect.get("time_seconds")
    if time_seconds is None:
        raise SceneEffectError("vhs_glitch: 'time_seconds' is required")
    time_seconds = float(time_seconds)
    if time_seconds < 0:
        raise SceneEffectError(
            f"vhs_glitch: time_seconds must be >= 0, got {time_seconds}"
        )

    duration_frames = int(effect.get("duration_frames", 3))
    if duration_frames < 1:
        raise SceneEffectError(
            f"vhs_glitch: duration_frames must be >= 1, got {duration_frames}"
        )

    style = str(effect.get("style", "tape_tear"))
    if style != "tape_tear":
        raise SceneEffectError(
            f"vhs_glitch: only style='tape_tear' is supported (got '{style}'). "
            "tracking_roll and rgb_burst were removed in B4 — use vhs_tracking_error instead."
        )

    glitch_end = time_seconds + duration_frames / 30.0

    # geq luma expression: within the glitch window AND in the top third of the frame,
    # offset X by 8 pixels (wrapping via mod to avoid black bars).
    # Outside the window: normal lum(X, Y). Cb/Cr pass through unchanged (no color shift).
    # Note: geq uses T (capital) for time in FFmpeg 7+. Commas inside function calls
    # must be escaped as \, to avoid FFmpeg parsing them as filter separators.
    lum_expr = (
        f"if(between(T\\,{time_seconds:.3f}\\,{glitch_end:.3f})*lt(Y\\,H/3)\\,"
        f"lum(mod(X+8\\,W)\\,Y)\\,"
        f"lum(X\\,Y))"
    )
    return f"geq=lum='{lum_expr}':cb='cb(X\\,Y)':cr='cr(X\\,Y)'"


def _letterbox_43_filter(effect: dict) -> str:  # noqa: ARG001
    """4:3-windowed look within a 16:9 frame using pillarbox blacks.

    Params: none (toggle effect — just add {"type": "letterbox_43"}).

    Behavior: crops the center 75% width of the 16:9 frame to produce a 4:3 image,
    then re-pads back to 1920x1080 with black bars on the sides (pillarbox).
    The visible content area is 1440x1080 inside a 1920x1080 frame.

    Resulting aspect: the viewer sees a 4:3 window (1440x1080) centered in the
    1920x1080 output frame. Both bars are 240px wide.

    FFmpeg: crop=iw*3/4:ih:iw/8:0, pad=iw*4/3:ih:(ow-iw)/2:0:black
    After crop=iw*3/4, new iw is 3/4 of original. pad=iw*4/3 recovers original
    width: (3/4)*orig_iw * (4/3) = orig_iw. Resolution-independent.
    """
    # Crop center 75% of width (removes 12.5% from each side), then re-pad to
    # original width using iw (computed at filter-graph time — resolution-independent).
    return "crop=iw*3/4:ih:iw/8:0,pad=iw*4/3:ih:(ow-iw)/2:0:black"


def _light_leak_filter(effect: dict) -> str:
    """Overlay a light-leak asset (warm flare, lens bloom, etc.).

    Params:
        overlay  (str, REQUIRED): path to overlay .mov/.mp4 file.
                 The file should ideally have an alpha channel (qtrle or prores4444).
                 Plain video without alpha also works — the blend mode handles mixing.
        blend    (str, "screen" default, "lighten", "overlay"): blend mode.
        opacity  (float, 0.0-1.0, default 0.6): overlay mix strength.

    Note: This effect REQUIRES -filter_complex (needs a second input source).
    apply_scene_effects handles this via the two-pass strategy.

    The overlay loops over the clip duration so short assets don't cut early.
    Overlay is scaled to match the main clip size before blending.

    FFmpeg (via filter_complex):
        [1:v]loop=-1:1:0,scale=iw:ih[leak];
        [0:v][leak]blend=all_mode={blend}:all_opacity={opacity}[out]

    User contract: the overlay file must exist at the specified path before compose runs.
    Missing overlay → SceneEffectError raised at validation time (not at ffmpeg time).
    """
    overlay_path = effect.get("overlay")
    if not overlay_path:
        raise SceneEffectError("light_leak: 'overlay' path is required")
    overlay_path = str(overlay_path)

    # Validate overlay exists at construction time for a clear error message.
    p = Path(overlay_path)
    if not p.is_absolute():
        # Relative paths are resolved relative to CWD at runtime — just warn.
        log.warning(
            "scene_effects: light_leak overlay '%s' is a relative path — "
            "ensure it resolves correctly from the CWD at compose time", overlay_path
        )
    elif not p.exists():
        raise SceneEffectError(
            f"light_leak: overlay file not found: {overlay_path}\n"
            "Place a .mov or .mp4 light-leak asset at that path, "
            "or check the overlays/ convention in scene_effects_README.md."
        )

    blend = str(effect.get("blend", "screen")).lower()
    if blend not in ("screen", "lighten", "overlay"):
        raise SceneEffectError(
            f"light_leak: blend must be 'screen', 'lighten', or 'overlay', got '{blend}'"
        )

    opacity = float(effect.get("opacity", 0.6))
    if not 0.0 <= opacity <= 1.0:
        raise SceneEffectError(
            f"light_leak: opacity must be 0.0-1.0, got {opacity}"
        )

    # Return a marker string — actual filter_complex is built in apply_scene_effects
    # because it needs a second -i input. The marker carries the config.
    return f"__light_leak__:overlay={overlay_path}:blend={blend}:opacity={opacity}"


def _lut_filter(effect: dict) -> str:
    """Apply a 3D color grading LUT (.cube file).

    Params:
        file   (str, REQUIRED): path to a .cube LUT file.
        interp (str, "tetrahedral" default, "trilinear", "nearest"): interpolation method.
               Tetrahedral is the industry standard (Resolve, Premiere default).

    FFmpeg: lut3d=file='{file}':interp={interp}
    """
    lut_file = effect.get("file")
    if not lut_file:
        raise SceneEffectError("lut: 'file' path is required")
    lut_file = str(lut_file)

    p = Path(lut_file)
    if p.is_absolute() and not p.exists():
        raise SceneEffectError(
            f"lut: .cube file not found: {lut_file}"
        )

    interp = str(effect.get("interp", "tetrahedral")).lower()
    if interp not in ("tetrahedral", "trilinear", "nearest"):
        raise SceneEffectError(
            f"lut: interp must be 'tetrahedral', 'trilinear', or 'nearest', got '{interp}'"
        )

    # Escape path for FFmpeg filter syntax (colons must be escaped on Windows)
    escaped_path = lut_file.replace("\\", "/").replace(":", "\\:")
    return f"lut3d=file='{escaped_path}':interp={interp}"


def _scan_lines_filter(effect: dict) -> str:
    """CRT/TV scan-line overlay via geq procedural generation.

    Params:
        opacity      (float, 0.0-1.0, default 0.3): darkness of the scan lines.
        line_density (int, default 4): pixels between each dark line (4 = every 4th row dark).

    FFmpeg: geq modulates luma on even rows (mod(Y, density) == 0).
    The darkening amount = 1.0 - opacity (opacity=0 → no effect, 1.0 → full black lines).
    Cb/Cr channels pass through unchanged (no color shift).
    """
    opacity = float(effect.get("opacity", 0.3))
    if not 0.0 <= opacity <= 1.0:
        raise SceneEffectError(
            f"scan_lines: opacity must be 0.0-1.0, got {opacity}"
        )

    line_density = int(effect.get("line_density", 4))
    if line_density < 1:
        raise SceneEffectError(
            f"scan_lines: line_density must be >= 1, got {line_density}"
        )

    # Darken every Nth row: on mod(Y, density)==0 rows, multiply luma by (1-opacity)
    darken_factor = 1.0 - opacity
    lum_expr = (
        f"if(eq(mod(Y\\,{line_density})\\,0)\\,"
        f"lum(X\\,Y)*{darken_factor:.3f}\\,"
        f"lum(X\\,Y))"
    )
    return f"geq=lum='{lum_expr}':cb='cb(X\\,Y)':cr='cr(X\\,Y)'"


def _speed_ramp_filter(effect: dict) -> str:
    """Segment speed ramp within a scene (artistic, not whole-scene playback_speed).

    Params:
        factor        (float, > 0, required): speed multiplier.
                      0.5 = half speed (slow-mo), 2.0 = double speed.
        start_seconds (float, default 0): segment start within clip.
        end_seconds   (float, default -1 = clip end): segment end within clip.

    Note: This applies setpts=PTS/{factor} to the FULL clip when start/end are at
    defaults. For true mid-clip segment ramping, the clip must be split, ramped,
    and concat'd — that requires a more complex graph. This starter implementation
    ramps the full clip at the given factor.

    Whole-scene speed is controlled by the storyboard playback_speed field, which
    is applied upstream in compose.py. Use this effect for artistic ramps where
    the creative intent is to change speed (e.g., 0.5x slow-motion chorus moments).

    FFmpeg: setpts={1/factor}*PTS
    """
    factor = effect.get("factor")
    if factor is None:
        raise SceneEffectError("speed_ramp: 'factor' is required")
    factor = float(factor)
    if factor <= 0.0:
        raise SceneEffectError(
            f"speed_ramp: factor must be > 0, got {factor}"
        )
    if factor > 8.0:
        raise SceneEffectError(
            f"speed_ramp: factor > 8.0 is not supported (got {factor})"
        )

    pts_factor = 1.0 / factor
    return f"setpts={pts_factor:.4f}*PTS"


def _shake_filter(effect: dict) -> str:
    """Camera shake / earthquake effect using time-varying perspective offsets.

    Params:
        intensity    (float, 0.0-1.0, default 0.3): shake amplitude.
                     Maps to max pixel offset: 0.0 → 0px, 1.0 → 20px.
        frequency_hz (float, default 8): shake oscillation frequency in Hz.

    FFmpeg: crop+setpts with a time-varying dx/dy using sin expressions.
    Implemented as a crop with offset that oscillates at frequency_hz:
        dx = amplitude * sin(2π * freq * t)
        dy = amplitude * sin(2π * freq * t + π/2)  (90° phase for 2-axis motion)
    The scale adds margin (iw+2*margin : ih+2*margin) then crop removes it,
    so output dimensions match input — resolution-independent.
    """
    intensity = float(effect.get("intensity", 0.3))
    if not 0.0 <= intensity <= 1.0:
        raise SceneEffectError(
            f"shake: intensity must be 0.0-1.0, got {intensity}"
        )

    frequency_hz = float(effect.get("frequency_hz", 8.0))
    if frequency_hz <= 0:
        raise SceneEffectError(
            f"shake: frequency_hz must be > 0, got {frequency_hz}"
        )

    max_offset = int(intensity * 20)  # max px shift = 20 at intensity=1.0

    if max_offset == 0:
        # No shake at intensity 0 — return a no-op filter
        return "copy"

    # Shake margin: pad input so crop offsets don't go out of bounds.
    # Strategy: scale up to (1920 + 2*margin) x (1080 + 2*margin), then crop back.
    margin = max_offset + 2
    freq = frequency_hz

    # scale → oversized; crop with oscillating offset back to 1920x1080
    # FFmpeg `t` variable in crop is available since ~4.3.
    x_expr = f"{margin}+{max_offset}*sin(2*PI*{freq:.2f}*t)"
    y_expr = f"{margin}+{max_offset}*sin(2*PI*{freq:.2f}*t+PI/2)"

    # Scale up to (iw+2*margin)x(ih+2*margin) using iw/ih expressions so the
    # filter is resolution-independent (works at 720p, 1080p, 4K, etc.).
    return (
        f"scale=iw+{2*margin}:ih+{2*margin},"
        f"crop=iw-{2*margin}:ih-{2*margin}:'{x_expr}':'{y_expr}'"
    )


# ---------------------------------------------------------------------------
# Color/grading effects
# ---------------------------------------------------------------------------


def _monochrome_filter(effect: dict) -> str:  # noqa: ARG001
    """Pure black and white conversion via hue saturation desaturation.

    Params: none (toggle effect).

    FFmpeg: hue=s=0
    """
    return "hue=s=0"


def _sepia_filter(effect: dict) -> str:
    """Sepia tone — warm brownish classic photograph look.

    Params:
        strength (float, 0.0-1.0, default 1.0): sepia intensity.
            1.0 = full sepia, 0.0 = no change (greyscale first, then tint).

    FFmpeg: colorchannelmixer blends channels to produce warm amber tones.
    """
    strength = float(effect.get("strength", 1.0))
    if not 0.0 <= strength <= 1.0:
        raise SceneEffectError(
            f"sepia: strength must be 0.0-1.0, got {strength}"
        )
    # Blend from identity (no sepia) toward full sepia colorchannelmixer values.
    # Full sepia matrix: R = 0.393R+0.769G+0.189B, G = 0.349R+0.686G+0.168B,
    # B = 0.272R+0.534G+0.131B
    s = strength
    i = 1.0 - strength  # identity contribution
    rr = i + s * 0.393; rg = s * 0.769; rb = s * 0.189  # noqa: E702
    gr = s * 0.349; gg = i + s * 0.686; gb = s * 0.168  # noqa: E702
    br = s * 0.272; bg = s * 0.534; bb = i + s * 0.131  # noqa: E702
    return (
        f"colorchannelmixer="
        f"rr={rr:.4f}:rg={rg:.4f}:rb={rb:.4f}:"
        f"gr={gr:.4f}:gg={gg:.4f}:gb={gb:.4f}:"
        f"br={br:.4f}:bg={bg:.4f}:bb={bb:.4f}"
    )


def _teal_orange_filter(effect: dict) -> str:
    """Cinema teal-and-orange grade — cool shadows, warm highlights.

    Params:
        strength (float, 0.0-1.0, default 0.6): grade intensity.

    FFmpeg: curves filter pushing shadows blue/teal and highlights orange/warm.
    """
    strength = float(effect.get("strength", 0.6))
    if not 0.0 <= strength <= 1.0:
        raise SceneEffectError(
            f"teal_orange: strength must be 0.0-1.0, got {strength}"
        )
    # Push red channel: shadows down, highlights up → warm highlights
    # Push blue channel: shadows up, highlights down → teal shadows
    s = strength * 0.15
    r_shadow = max(0, -s)
    r_highlight = min(1.0, 1.0 + s)
    b_shadow = min(1.0, s)
    b_highlight = max(0, 1.0 - s)
    return (
        f"curves="
        f"r='0/0 0.3/{0.3 + s:.3f} 1/{r_highlight:.3f}':"
        f"b='0/{b_shadow:.3f} 0.7/{0.7 - s:.3f} 1/{b_highlight:.3f}'"
    )


def _bleach_bypass_filter(effect: dict) -> str:
    """Bleach bypass — desaturated high-contrast film look.

    Params:
        strength (float, 0.0-1.0, default 0.7): effect intensity.
            Blends between normal and full bleach bypass (reduced saturation + lifted contrast).

    FFmpeg: hue (reduce saturation) + eq (increase contrast + slight shadow lift).
    """
    strength = float(effect.get("strength", 0.7))
    if not 0.0 <= strength <= 1.0:
        raise SceneEffectError(
            f"bleach_bypass: strength must be 0.0-1.0, got {strength}"
        )
    # Desaturate proportionally to strength (full = s=0.3, no sat reduction at s=0)
    sat = 1.0 - (strength * 0.65)
    contrast = 1.0 + (strength * 0.4)
    brightness = -(strength * 0.05)
    return f"hue=s={sat:.3f},eq=contrast={contrast:.3f}:brightness={brightness:.3f}:gamma=1.05"


def _warm_tint_filter(effect: dict) -> str:
    """Warm color temperature shift — orange/amber cast.

    Params:
        warmth (float, 0.0-1.0, default 0.4): warmth intensity.

    FFmpeg: colortemperature filter (available FFmpeg 5+).
    """
    warmth = float(effect.get("warmth", 0.4))
    if not 0.0 <= warmth <= 1.0:
        raise SceneEffectError(
            f"warm_tint: warmth must be 0.0-1.0, got {warmth}"
        )
    # colortemperature: 6500K is neutral, lower = warmer, higher = cooler
    # warmth=0 → 6500K (neutral), warmth=1.0 → 3500K (very warm)
    temp_k = int(6500 - (warmth * 3000))
    return f"colortemperature=temperature={temp_k}"


def _cool_tint_filter(effect: dict) -> str:
    """Cool color temperature shift — blue/teal cast.

    Params:
        coolness (float, 0.0-1.0, default 0.4): coolness intensity.

    FFmpeg: colortemperature filter.
    """
    coolness = float(effect.get("coolness", 0.4))
    if not 0.0 <= coolness <= 1.0:
        raise SceneEffectError(
            f"cool_tint: coolness must be 0.0-1.0, got {coolness}"
        )
    # coolness=0 → 6500K, coolness=1.0 → 10000K (very blue)
    temp_k = int(6500 + (coolness * 3500))
    return f"colortemperature=temperature={temp_k}"


def _cross_process_filter(effect: dict) -> str:
    """Film cross-processing look — wild color shifts from wrong-chemistry development.

    Params:
        strength (float, 0.0-1.0, default 0.8): intensity of the cross-process effect.

    FFmpeg: curves filter pushing R up in shadows, G up in midtones, B crushed in highlights.
    Simulates E-6 slide film processed in C-41 chemistry: lifted shadows (warm), crushed blacks.
    """
    strength = float(effect.get("strength", 0.8))
    if not 0.0 <= strength <= 1.0:
        raise SceneEffectError(
            f"cross_process: strength must be 0.0-1.0, got {strength}"
        )
    s = strength
    # R: lift shadows + boost highlights (warm)
    # G: push midtones up (acid green)
    # B: crush highlights + boost shadows (complementary)
    return (
        f"curves="
        f"r='0/{0.05*s:.3f} 0.5/{0.5 + 0.1*s:.3f} 1/1':"
        f"g='0/0 0.5/{0.5 + 0.15*s:.3f} 1/{1 - 0.1*s:.3f}':"
        f"b='0/{0.1*s:.3f} 0.5/{0.5 - 0.1*s:.3f} 1/{1 - 0.2*s:.3f}'"
    )


def _crushed_blacks_filter(effect: dict) -> str:
    """Deep shadow crush — very dark blacks with lifted midtones for cinematic feel.

    Params:
        crush (float, 0.0-1.0, default 0.5): shadow crush amount.
            0.0 = no change, 1.0 = extreme black crush (all shadows to black).

    FFmpeg: curves filter pulling shadow anchor point up and toe toward black.
    """
    crush = float(effect.get("crush", 0.5))
    if not 0.0 <= crush <= 1.0:
        raise SceneEffectError(
            f"crushed_blacks: crush must be 0.0-1.0, got {crush}"
        )
    # Push the black point up so shadows become deep black
    # Lift midtones slightly to compensate (filmic S-curve)
    black_lift = crush * 0.08
    mid_dip = crush * 0.06
    return (
        f"curves=all='0/0 {0.2 - black_lift:.3f}/0 0.5/{0.5 - mid_dip:.3f} 1/1'"
    )


# ---------------------------------------------------------------------------
# Glitch family
# ---------------------------------------------------------------------------


def _tape_static_filter(effect: dict) -> str:
    """Random static burst — VHS tape noise/static overlay for a brief window.

    Params:
        time_seconds    (float, required): when static fires within the clip.
        duration_frames (int, default 4): number of frames of static.
        intensity       (float, 0.0-1.0, default 0.5): static strength.

    FFmpeg: noise filter at high strength during time window, normal otherwise.
    Uses geq to mix heavy noise within the time window only.
    """
    time_seconds = effect.get("time_seconds")
    if time_seconds is None:
        raise SceneEffectError("tape_static: 'time_seconds' is required")
    time_seconds = float(time_seconds)
    if time_seconds < 0:
        raise SceneEffectError(
            f"tape_static: time_seconds must be >= 0, got {time_seconds}"
        )

    duration_frames = int(effect.get("duration_frames", 4))
    if duration_frames < 1:
        raise SceneEffectError(
            f"tape_static: duration_frames must be >= 1, got {duration_frames}"
        )

    intensity = float(effect.get("intensity", 0.5))
    if not 0.0 <= intensity <= 1.0:
        raise SceneEffectError(
            f"tape_static: intensity must be 0.0-1.0, got {intensity}"
        )

    noise_strength = int(intensity * 80)
    end_t = time_seconds + duration_frames / 30.0

    # Within the window: add heavy noise. Outside: pass through.
    # Note: geq uses T (capital) for time. Commas in function calls must be escaped as \,
    lum_expr = (
        f"if(between(T\\,{time_seconds:.3f}\\,{end_t:.3f})\\,"
        f"lum(X\\,Y)+{noise_strength}*(random(Y)-0.5)*2\\,"
        f"lum(X\\,Y))"
    )
    return f"geq=lum='{lum_expr}':cb='cb(X\\,Y)':cr='cr(X\\,Y)'"


def _vhs_tracking_error_filter(effect: dict) -> str:
    """VHS horizontal tracking error — sync band that scrolls up the frame.

    Params:
        time_seconds    (float, required): when tracking error fires.
        duration_frames (int, default 6): frame duration of the error.
        band_height     (int, default 40): height in pixels of the shifted band.
        shift_px        (int, default 20): horizontal pixel shift of the band.

    FFmpeg: geq that shifts a horizontal band sideways during the time window.
    """
    time_seconds = effect.get("time_seconds")
    if time_seconds is None:
        raise SceneEffectError("vhs_tracking_error: 'time_seconds' is required")
    time_seconds = float(time_seconds)
    if time_seconds < 0:
        raise SceneEffectError(
            f"vhs_tracking_error: time_seconds must be >= 0, got {time_seconds}"
        )

    duration_frames = int(effect.get("duration_frames", 6))
    if duration_frames < 1:
        raise SceneEffectError(
            f"vhs_tracking_error: duration_frames must be >= 1, got {duration_frames}"
        )

    band_height = int(effect.get("band_height", 40))
    shift_px = int(effect.get("shift_px", 20))

    end_t = time_seconds + duration_frames / 30.0

    # Band located at 60% height mark, shifts to the right by shift_px
    # Note: geq uses T (capital) for time. Commas in function calls escaped as \,
    band_start = "H*0.6"
    band_end = f"H*0.6+{band_height}"
    lum_expr = (
        f"if(between(T\\,{time_seconds:.3f}\\,{end_t:.3f})*between(Y\\,{band_start}\\,{band_end})\\,"
        f"lum(mod(X+{shift_px}\\,W)\\,Y)\\,"
        f"lum(X\\,Y))"
    )
    return f"geq=lum='{lum_expr}':cb='cb(X\\,Y)':cr='cr(X\\,Y)'"


def _frame_drop_filter(effect: dict) -> str:
    """Strategic frame drop — drops frames at regular intervals for stuttered look.

    Params:
        drop_every (int, default 3): keep N-1 frames, drop 1 (every Nth frame dropped).
            drop_every=2 = aggressive stutter (half frames dropped).
            drop_every=4 = subtle.

    FFmpeg: select filter that skips every Nth frame, then setpts to fix timestamps.
    """
    drop_every = int(effect.get("drop_every", 3))
    if drop_every < 2:
        raise SceneEffectError(
            f"frame_drop: drop_every must be >= 2, got {drop_every}"
        )

    # Keep frames where frame count mod drop_every != 0 (drops every Nth)
    return f"select='not(mod(n\\,{drop_every}))',setpts=N/FRAME_RATE/TB"


# ---------------------------------------------------------------------------
# Distortion effects
# ---------------------------------------------------------------------------


def _barrel_distort_filter(effect: dict) -> str:
    """Fisheye / barrel distortion via lenscorrection filter.

    Params:
        strength (float, 0.0-1.0, default 0.3): distortion amount.
            0.1-0.3 = subtle lens, 0.5-1.0 = heavy fisheye.

    FFmpeg: lenscorrection=k1=-{k}:k2=0
    """
    strength = float(effect.get("strength", 0.3))
    if not 0.0 <= strength <= 1.0:
        raise SceneEffectError(
            f"barrel_distort: strength must be 0.0-1.0, got {strength}"
        )
    # k1 negative → barrel distortion (outward bulge). Range ~0 to -0.5.
    k1 = -(strength * 0.5)
    return f"lenscorrection=k1={k1:.4f}:k2=0"


def _wave_horizontal_filter(effect: dict) -> str:
    """Horizontal wave distortion — ripple effect across the frame.

    Params:
        amplitude (float, 1.0-30.0, default 8.0): wave height in pixels.
        frequency (float, 1.0-10.0, default 3.0): cycles across the frame height.
        speed     (float, 0.1-5.0, default 1.0): animation speed multiplier.

    FFmpeg: geq with sin-based X displacement that varies with Y and t.
    """
    amplitude = float(effect.get("amplitude", 8.0))
    if not 1.0 <= amplitude <= 30.0:
        raise SceneEffectError(
            f"wave_horizontal: amplitude must be 1.0-30.0, got {amplitude}"
        )

    frequency = float(effect.get("frequency", 3.0))
    if not 1.0 <= frequency <= 10.0:
        raise SceneEffectError(
            f"wave_horizontal: frequency must be 1.0-10.0, got {frequency}"
        )

    speed = float(effect.get("speed", 1.0))
    if not 0.1 <= speed <= 5.0:
        raise SceneEffectError(
            f"wave_horizontal: speed must be 0.1-5.0, got {speed}"
        )

    # X offset = amplitude * sin(2π * frequency * Y/H + 2π * speed * T)
    # Note: geq uses T (capital) for time. Commas in function calls escaped as \,
    lum_expr = (
        f"lum(mod(X+{amplitude:.1f}*sin(2*PI*{frequency:.1f}*Y/H+2*PI*{speed:.1f}*T)\\,W)\\,Y)"
    )
    cb_expr = (
        f"cb(mod(X+{amplitude:.1f}*sin(2*PI*{frequency:.1f}*Y/H+2*PI*{speed:.1f}*T)\\,W)\\,Y)"
    )
    cr_expr = (
        f"cr(mod(X+{amplitude:.1f}*sin(2*PI*{frequency:.1f}*Y/H+2*PI*{speed:.1f}*T)\\,W)\\,Y)"
    )
    return f"geq=lum='{lum_expr}':cb='{cb_expr}':cr='{cr_expr}'"


# ---------------------------------------------------------------------------
# Time/motion effects
# ---------------------------------------------------------------------------


def _motion_blur_filter(effect: dict) -> str:
    """Additive motion blur via temporal frame blending.

    Params:
        frames   (int, 2-8, default 3): number of frames to blend together.
                 More frames = more blur, but may smear fast-moving content heavily.
        strength (float, 0.0-1.0, default 0.5): blend strength.
            Maps to the mix weight of neighbouring frames.

    FFmpeg: tblend=all_mode=average blends consecutive frames.
    Note: tblend runs as a -vf filter (no -filter_complex needed).
    """
    frames = int(effect.get("frames", 3))
    if not 2 <= frames <= 8:
        raise SceneEffectError(
            f"motion_blur: frames must be 2-8, got {frames}"
        )

    strength = float(effect.get("strength", 0.5))
    if not 0.0 <= strength <= 1.0:
        raise SceneEffectError(
            f"motion_blur: strength must be 0.0-1.0, got {strength}"
        )

    # tblend blends previous frame into current. c0_weight = main, c1_weight = ghost.
    # strength=0 → 100% current, strength=1.0 → 50% blend.
    main_w = 1.0 - (strength * 0.5)
    ghost_w = strength * 0.5
    return f"tblend=all_mode=average:c0_opacity={main_w:.3f}:c1_opacity={ghost_w:.3f}"


def _echo_trail_filter(effect: dict) -> str:
    """Ghost/echo trail — blends multiple past frames for a motion-echo look.

    Params:
        frames  (int, 2-9, default 4): how many past frames to mix in.
        opacity (float, 0.0-1.0, default 0.4): echo transparency.

    FFmpeg: tmix filter averages N consecutive frames with custom weights.
    """
    frames = int(effect.get("frames", 4))
    if not 2 <= frames <= 9:
        raise SceneEffectError(
            f"echo_trail: frames must be 2-9, got {frames}"
        )

    opacity = float(effect.get("opacity", 0.4))
    if not 0.0 <= opacity <= 1.0:
        raise SceneEffectError(
            f"echo_trail: opacity must be 0.0-1.0, got {opacity}"
        )

    # Weights: current frame = 1.0 - opacity, past frames share opacity equally
    current_w = 1.0 - opacity
    past_w = opacity / (frames - 1)
    # tmix weights string: space-separated, first = oldest, last = current
    weights = " ".join([f"{past_w:.4f}"] * (frames - 1) + [f"{current_w:.4f}"])
    return f"tmix=frames={frames}:weights='{weights}'"


def _interlace_filter(effect: dict) -> str:
    """Interlaced video look — CRT/broadcast interlacing simulation.

    Params:
        mode (str, "interleave_top" default, "interleave_bottom"): field order.

    FFmpeg: tinterlace filter.
    """
    mode = str(effect.get("mode", "interleave_top")).lower()
    valid_modes = ("interleave_top", "interleave_bottom")
    if mode not in valid_modes:
        raise SceneEffectError(
            f"interlace: mode must be one of {valid_modes}, got '{mode}'"
        )
    return f"tinterlace={mode}"


# ---------------------------------------------------------------------------
# Light/exposure effects
# ---------------------------------------------------------------------------


def _flicker_filter(effect: dict) -> str:
    """Brightness flicker — irregular light pulsing via eq with sin(t).

    Params:
        intensity   (float, 0.0-1.0, default 0.3): flicker amplitude.
        frequency_hz (float, 1.0-30.0, default 8.0): base flicker rate.

    FFmpeg: eq filter with dynamic brightness expression using sin(t).
    Note: eq eval=frame for per-frame evaluation.
    """
    intensity = float(effect.get("intensity", 0.3))
    if not 0.0 <= intensity <= 1.0:
        raise SceneEffectError(
            f"flicker: intensity must be 0.0-1.0, got {intensity}"
        )

    frequency_hz = float(effect.get("frequency_hz", 8.0))
    if not 1.0 <= frequency_hz <= 30.0:
        raise SceneEffectError(
            f"flicker: frequency_hz must be 1.0-30.0, got {frequency_hz}"
        )

    amp = intensity * 0.3  # Max brightness swing ±0.3
    return (
        f"eq=brightness='sin(2*PI*{frequency_hz:.1f}*t)*{amp:.3f}':eval=frame"
    )


def _strobe_filter(effect: dict) -> str:
    """Strobe flash effect — alternates between full brightness and black.

    Params:
        rate_hz  (float, 1.0-15.0, default 4.0): flashes per second.
        duty     (float, 0.0-1.0, default 0.5): fraction of cycle that's bright.
            0.5 = equal on/off. Lower values = shorter bright flash.

    FFmpeg: select filter keeps only frames in the "on" phase, pads with black on "off".
    Implementation: eq brightness expression that snaps between normal and -1 (black).
    """
    rate_hz = float(effect.get("rate_hz", 4.0))
    if not 1.0 <= rate_hz <= 15.0:
        raise SceneEffectError(
            f"strobe: rate_hz must be 1.0-15.0, got {rate_hz}"
        )

    duty = float(effect.get("duty", 0.5))
    if not 0.0 < duty <= 1.0:
        raise SceneEffectError(
            f"strobe: duty must be in (0.0, 1.0], got {duty}"
        )

    # Use eq brightness: when sin > threshold → normal, else → -1 (black)
    # threshold maps duty: duty=0.5 → threshold=0 (half cycle), duty=0.3 → threshold=0.4
    threshold = 1.0 - (duty * 2)
    return (
        f"eq=brightness='if(gt(sin(2*PI*{rate_hz:.1f}*t)\\,{threshold:.3f})\\,0\\,-1)':eval=frame"
    )


def _glow_bloom_filter(effect: dict) -> str:
    """Soft glow/bloom — highlights bleed outward via blur + lighten blend.

    Params:
        sigma   (float, 2.0-30.0, default 10.0): bloom spread in pixels (gblur sigma).
        strength (float, 0.0-1.0, default 0.5): bloom opacity (blend weight).

    FFmpeg: split → gblur on one branch → blend=lighten back with original.
    This uses -vf only (no extra inputs needed). The split/blend chain is
    self-contained in the filter graph.
    """
    sigma = float(effect.get("sigma", 10.0))
    if not 2.0 <= sigma <= 30.0:
        raise SceneEffectError(
            f"glow_bloom: sigma must be 2.0-30.0, got {sigma}"
        )

    strength = float(effect.get("strength", 0.5))
    if not 0.0 <= strength <= 1.0:
        raise SceneEffectError(
            f"glow_bloom: strength must be 0.0-1.0, got {strength}"
        )

    # Achieved via split → gblur → blend with original in -filter_complex style.
    # Since this requires split/blend, it must return a marker for the complex path.
    # For simplicity, implement as a direct chain: blur then overlay.
    # gblur alone doesn't bloom — we use unsharp to add glow via negative sharpen.
    # Actual bloom: use eq gamma lift + gblur overlay (two-step composition).
    # Implementation: use curves to lift, then gblur, then blend.
    # Simpler portable path: gblur applied to whole frame, blended back.
    return f"__glow_bloom__:sigma={sigma}:strength={strength}"


def _posterize_filter(effect: dict) -> str:
    """Color posterization — reduces color depth for bold, graphic look.

    Params:
        levels (int, 2-64, default 16): number of color clusters (codebook size).
            2 = very aggressive (binary-ish), 16 = moderate, 64 = subtle.

    FFmpeg: elbg (ELBG posterize algorithm) — the FFmpeg posterization filter.
    Note: The standalone 'posterize' filter was removed; elbg is the maintained path.
    """
    levels = int(effect.get("levels", 16))
    if not 2 <= levels <= 64:
        raise SceneEffectError(
            f"posterize: levels must be 2-64, got {levels}"
        )
    return f"elbg=codebook_length={levels}"


def _pixelate_filter(effect: dict) -> str:
    """Pixel-art / mosaic look — downscale then upscale for visible pixels.

    Params:
        block_size (int, 2-64, default 8): pixel block size in output pixels.
            2 = fine pixels, 32-64 = coarse mosaic.

    FFmpeg: scale down to iw/block_size:ih/block_size, then scale back to iw:ih.
    Uses iw/ih expressions — resolution-independent at any input resolution.
    trunc(...)*2 forces even dimensions required by H.264.
    """
    block_size = int(effect.get("block_size", 8))
    if not 2 <= block_size <= 64:
        raise SceneEffectError(
            f"pixelate: block_size must be 2-64, got {block_size}"
        )
    # Scale to 1/block_size of input dimensions (force even), then back to original.
    # iw/block_size and ih/block_size are resolution-independent expressions.
    return (
        f"scale=trunc(iw/{block_size}/2)*2:trunc(ih/{block_size}/2)*2:flags=neighbor,"
        f"scale=iw*{block_size}:ih*{block_size}:flags=neighbor"
    )


def _edge_outline_filter(effect: dict) -> str:
    """Edge detection outline — extracts edges and overlays on original.

    Params:
        strength (float, 0.0-1.0, default 0.5): edge overlay opacity.
        invert   (bool, default False): if True, shows light edges on dark background.

    FFmpeg: edgedetect filter (built-in, FFmpeg 3+).
    """
    strength = float(effect.get("strength", 0.5))
    if not 0.0 <= strength <= 1.0:
        raise SceneEffectError(
            f"edge_outline: strength must be 0.0-1.0, got {strength}"
        )

    invert = bool(effect.get("invert", False))
    mode = "colormix" if not invert else "wires"
    return f"edgedetect=mode={mode}:high={strength:.3f}"


# ---------------------------------------------------------------------------
# Aspect/framing effects
# ---------------------------------------------------------------------------


def _aspect_1_1_filter(effect: dict) -> str:  # noqa: ARG001
    """Square 1:1 crop — crops center square from the 16:9 frame.

    Params: none (toggle effect).

    Behavior: crops ih×ih from center, then pads back to the 16:9 envelope.
    Resolution-independent: no hardcoded pixel counts.

    FFmpeg: crop=ih:ih:(iw-ih)/2:0, pad=iw*16/9:ih:(ow-iw)/2:0:black
    After crop=ih:ih the stream is square (new iw == original ih). The pad
    target iw*16/9 = ih_orig * 16/9 = original frame width for any 16:9 input.
    """
    # After crop=ih:ih, iw == ih == original height.
    # iw*16/9 restores the 16:9 frame width at any resolution (720p, 1080p, 4K).
    return "crop=ih:ih:(iw-ih)/2:0,pad=iw*16/9:ih:(ow-iw)/2:0:black"


def _aspect_cinemascope_filter(effect: dict) -> str:  # noqa: ARG001
    """2.35:1 Cinemascope letterbox within any 16:9 frame.

    Params: none (toggle effect).

    Behavior: adds horizontal black bars to produce 2.35:1 aspect ratio.
    Content height = iw/2.35, bar height = (ih - content_h) / 2.

    FFmpeg: crop the center iw/2.35 height from the frame, pad back to original size.
    Uses scale2ref-style relative expressions so it works at any input resolution.
    """
    # crop to 2.35:1 height (expressed as iw/2.35 ≈ iw*100/235)
    # then pad back to original dimensions
    return (
        "crop=iw:trunc(iw/2.35/2)*2:0:(ih-trunc(iw/2.35/2)*2)/2,"
        "pad=iw:ih:0:(oh-ih)/2:black"
    )


def _pillarbox_filter(effect: dict) -> str:
    """Pillarbox — adds vertical black bars for portrait/narrow content in 16:9.

    Params:
        width_ratio (float, 0.3-0.8, default 0.5625): fraction of frame width for content.
            0.5625 = 9:16 portrait in landscape. Resolution-independent.

    Behavior: crops center (iw*width_ratio) from frame, pads back to original iw.
    No hardcoded pixel literals — works at 720p, 1080p, 4K.

    FFmpeg: crop=trunc(iw*ratio/2)*2:ih:..., pad=iw/ratio:ih:(ow-iw)/2:0:black
    trunc(...)*2 enforces even pixel count (H.264 requirement).
    After crop, new iw = content_w. pad target iw/ratio recovers original iw:
        content_w / ratio = (orig_iw * ratio) / ratio = orig_iw.
    """
    width_ratio = float(effect.get("width_ratio", 0.5625))
    if not 0.3 <= width_ratio <= 0.8:
        raise SceneEffectError(
            f"pillarbox: width_ratio must be 0.3-0.8, got {width_ratio}"
        )
    # Content width = iw*ratio, forced even for H.264.
    # Pad target = content_w/ratio = original iw (resolution-independent).
    ratio_str = f"{width_ratio:.6f}"
    content_expr = f"trunc(iw*{ratio_str}/2)*2"
    pad_w_expr = f"iw/{ratio_str}"
    return (
        f"crop={content_expr}:ih:(iw-{content_expr})/2:0,"
        f"pad={pad_w_expr}:ih:(ow-iw)/2:0:black"
    )


# ---------------------------------------------------------------------------
# Effect registry — maps type name → builder function
# ---------------------------------------------------------------------------

EFFECT_REGISTRY: dict[str, callable] = {
    # --- Original 10 ---
    "grain":                 _grain_filter,
    "vignette":              _vignette_filter,
    "chromatic_aberration":  _chromatic_aberration_filter,
    "vhs_glitch":            _vhs_glitch_filter,
    "letterbox_43":          _letterbox_43_filter,
    "light_leak":            _light_leak_filter,
    "lut":                   _lut_filter,
    "scan_lines":            _scan_lines_filter,
    "speed_ramp":            _speed_ramp_filter,
    "shake":                 _shake_filter,
    # --- Color/grading (8 new) ---
    "monochrome":            _monochrome_filter,
    "sepia":                 _sepia_filter,
    "teal_orange":           _teal_orange_filter,
    "bleach_bypass":         _bleach_bypass_filter,
    "warm_tint":             _warm_tint_filter,
    "cool_tint":             _cool_tint_filter,
    "cross_process":         _cross_process_filter,
    "crushed_blacks":        _crushed_blacks_filter,
    # --- Glitch family (3 new) ---
    "tape_static":           _tape_static_filter,
    "vhs_tracking_error":    _vhs_tracking_error_filter,
    "frame_drop":            _frame_drop_filter,
    # --- Distortion (2 new) ---
    "barrel_distort":        _barrel_distort_filter,
    "wave_horizontal":       _wave_horizontal_filter,
    # --- Time/motion (3 new) ---
    "motion_blur":           _motion_blur_filter,
    "echo_trail":            _echo_trail_filter,
    "interlace":             _interlace_filter,
    # --- Light/exposure (4 new) ---
    "flicker":               _flicker_filter,
    "strobe":                _strobe_filter,
    "glow_bloom":            _glow_bloom_filter,
    "posterize":             _posterize_filter,
    # --- Stylization (2 new) ---
    "pixelate":              _pixelate_filter,
    "edge_outline":          _edge_outline_filter,
    # --- Aspect/framing (3 new) ---
    "aspect_1_1":            _aspect_1_1_filter,
    "aspect_cinemascope":    _aspect_cinemascope_filter,
    "pillarbox":             _pillarbox_filter,
}

# Effects that require -filter_complex (multi-input or split/blend graphs)
_COMPLEX_EFFECTS: frozenset[str] = frozenset({
    "chromatic_aberration",
    "light_leak",
    "glow_bloom",
})


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def validate_effects(effects_list: list[dict]) -> None:
    """Validate a list of effect dicts. Raises SceneEffectError on the first error.

    Checks:
        - Each effect has a 'type' field.
        - The type is registered in EFFECT_REGISTRY.
        - Each effect's params are valid (calls the builder in dry-run mode).

    This is called by apply_scene_effects before any FFmpeg subprocess is spawned,
    so errors surface immediately with actionable messages.
    """
    if not isinstance(effects_list, list):
        raise SceneEffectError(
            f"effects_list must be a list, got {type(effects_list).__name__}"
        )

    for i, effect in enumerate(effects_list):
        if not isinstance(effect, dict):
            raise SceneEffectError(
                f"Effect #{i}: expected a dict, got {type(effect).__name__}"
            )

        effect_type = effect.get("type")
        if not effect_type:
            raise SceneEffectError(
                f"Effect #{i}: missing required 'type' field. "
                f"Known types: {sorted(EFFECT_REGISTRY)}"
            )

        if effect_type not in EFFECT_REGISTRY:
            raise SceneEffectError(
                f"Effect #{i}: unknown effect type '{effect_type}'. "
                f"Known types: {sorted(EFFECT_REGISTRY)}"
            )

        # Dry-run: call builder to catch param errors before FFmpeg
        try:
            EFFECT_REGISTRY[effect_type](effect)
        except SceneEffectError:
            raise  # re-raise with full context
        except Exception as exc:  # noqa: BLE001
            raise SceneEffectError(
                f"Effect #{i} ('{effect_type}'): unexpected error during validation: {exc}"
            ) from exc


# ---------------------------------------------------------------------------
# Filter chain builder
# ---------------------------------------------------------------------------


def build_filter_chain(effects_list: list[dict]) -> str:
    """Build the composed FFmpeg -vf filter string for a list of effects.

    Returns a comma-joined filter string suitable for -vf.
    Raises SceneEffectError on unknown types or invalid params.

    Note: chromatic_aberration and light_leak return their filter strings here
    but apply_scene_effects handles them differently (via -filter_complex).
    Call this function for inspection; use apply_scene_effects for actual encoding.
    """
    validate_effects(effects_list)
    parts: list[str] = []
    for effect in effects_list:
        effect_type = effect["type"]
        filter_str = EFFECT_REGISTRY[effect_type](effect)
        parts.append(filter_str)
    return ",".join(parts)


# ---------------------------------------------------------------------------
# FFmpeg runner helpers
# ---------------------------------------------------------------------------


def _run_ffmpeg(cmd: list[str], label: str, ffmpeg_path: str = "ffmpeg") -> None:
    """Run an FFmpeg command. Raises SceneEffectError on non-zero exit."""
    full_cmd = [ffmpeg_path, "-y"] + cmd
    log.debug("scene_effects [%s]: %s", label, " ".join(full_cmd))
    result = subprocess.run(full_cmd, capture_output=True)
    if result.returncode != 0:
        raise SceneEffectError(
            f"ffmpeg failed [{label}]:\n"
            + result.stderr.decode("utf-8", errors="replace")
        )


def _probe_duration(clip_path: Path, ffmpeg_path: str = "ffmpeg") -> float:
    """Return clip duration in seconds via ffprobe. Returns 0.0 on failure."""
    ffprobe_path = ffmpeg_path.replace("ffmpeg", "ffprobe")
    result = subprocess.run(
        [ffprobe_path, "-v", "error",
         "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1",
         str(clip_path)],
        capture_output=True,
    )
    if result.returncode != 0:
        return 0.0
    try:
        return float(result.stdout.decode("utf-8", errors="replace").strip())
    except ValueError:
        return 0.0


def _build_ca_filter_complex(
    vf_parts_before: list[str],
    px_shift: int,
    vf_parts_after: list[str],
) -> str:
    """Build a -filter_complex string for chromatic_aberration using rgbashift.

    If vf_parts_before or vf_parts_after are non-empty, they are applied as
    pre/post chains around the CA filter.

    Uses rgbashift which offsets R and B channels without changing frame dimensions —
    resolution-independent and safe for any input size (1280x720, 1920x1080, etc.).
    Previous pad/blend approach was hardcoded to 1920x1080 and broke on 1280x720 clips.
    """
    pre = ",".join(vf_parts_before) + "," if vf_parts_before else ""
    post = "," + ",".join(vf_parts_after) if vf_parts_after else ""
    # rgbashift: shift R right by px_shift, B left by px_shift — no dimension change
    return f"[0:v]{pre}rgbashift=rh={px_shift}:rv=0:bh=-{px_shift}:bv=0{post}[out]"


# ---------------------------------------------------------------------------
# Public API: apply_scene_effects
# ---------------------------------------------------------------------------


def apply_scene_effects(
    input_clip_path: Path,
    output_clip_path: Path,
    effects_list: list[dict],
    ffmpeg_path: str = "ffmpeg",
) -> Path:
    """Apply a declarative list of effects to a clip via FFmpeg.

    Args:
        input_clip_path:   Source MP4/MOV clip. Not modified.
        output_clip_path:  Destination path for the processed clip.
        effects_list:      List of effect dicts (each with 'type' + params).
        ffmpeg_path:       Path to ffmpeg binary (default: 'ffmpeg' from PATH).

    Returns:
        output_clip_path on success.

    Raises:
        SceneEffectError: on invalid effect config or FFmpeg failure.
        FileNotFoundError: if input_clip_path does not exist.

    Strategy:
        1. Validate all effects upfront (fail fast).
        2. Partition effects into simple (-vf) vs complex (-filter_complex).
        3. If no complex effects: single -vf pass.
        4. If chromatic_aberration only: single -filter_complex pass.
        5. If light_leak only: single -filter_complex pass with second input.
        6. If both simple and complex: two-pass (simple first to temp, then complex).

    Audio: passed through copy (-c:a copy) — per-clip audio is discarded at stitch
    time, but we preserve it here for correctness (avoids FFmpeg a/v mismatch errors).
    """
    if not input_clip_path.exists():
        raise FileNotFoundError(f"scene_effects: input clip not found: {input_clip_path}")

    if not effects_list:
        # Nothing to do — write output by copying input
        log.debug("scene_effects: no effects for %s — copying to output", input_clip_path.name)
        _run_ffmpeg(
            ["-i", str(input_clip_path), "-c", "copy", str(output_clip_path)],
            label="copy",
            ffmpeg_path=ffmpeg_path,
        )
        return output_clip_path

    # --- Step 1: validate all effects upfront ---
    validate_effects(effects_list)

    # --- Step 2: partition effects ---
    simple_effects: list[dict] = []
    ca_effects: list[dict] = []      # chromatic_aberration
    leak_effects: list[dict] = []    # light_leak
    bloom_effects: list[dict] = []   # glow_bloom

    for effect in effects_list:
        etype = effect["type"]
        if etype == "chromatic_aberration":
            ca_effects.append(effect)
        elif etype == "light_leak":
            leak_effects.append(effect)
        elif etype == "glow_bloom":
            bloom_effects.append(effect)
        else:
            simple_effects.append(effect)

    has_complex = bool(ca_effects or leak_effects or bloom_effects)

    encode_args = [
        "-c:v", "libx264",
        "-profile:v", "high",
        "-pix_fmt", "yuv420p",
        "-r", "30",
        "-video_track_timescale", "30",
        "-preset", "fast",
        "-crf", "18",
        "-c:a", "copy",
    ]

    # --- Simple-only path ---
    if not has_complex:
        vf_parts = [EFFECT_REGISTRY[e["type"]](e) for e in simple_effects]
        _run_ffmpeg(
            ["-i", str(input_clip_path),
             "-vf", ",".join(vf_parts)]
            + encode_args
            + [str(output_clip_path)],
            label=f"vf:{','.join(e['type'] for e in simple_effects)}",
            ffmpeg_path=ffmpeg_path,
        )
        log.info(
            "scene_effects: applied [%s] -> %s",
            ",".join(e["type"] for e in effects_list),
            output_clip_path.name,
        )
        return output_clip_path

    # --- Complex path: may need a temp file for two-pass ---
    # Determine whether we need two passes (simple effects before complex).
    need_two_pass = bool(simple_effects) and has_complex

    with tempfile.TemporaryDirectory(prefix="scene_fx_") as tmp_dir:
        tmp_path = Path(tmp_dir) / f"pre_{input_clip_path.stem}.mp4"

        if need_two_pass:
            # Pass 1: simple -vf effects → temp file
            vf_parts = [EFFECT_REGISTRY[e["type"]](e) for e in simple_effects]
            _run_ffmpeg(
                ["-i", str(input_clip_path),
                 "-vf", ",".join(vf_parts)]
                + encode_args
                + [str(tmp_path)],
                label="pass1_vf",
                ffmpeg_path=ffmpeg_path,
            )
            complex_input = tmp_path
        else:
            complex_input = input_clip_path

        # Pass 2 (or single complex pass): handle chromatic_aberration, light_leak, glow_bloom.
        # Priority order: bloom runs first (in-graph), then CA, then light_leak.
        # Multiple of the same complex type: only first applied (log warning).
        if len(ca_effects) > 1:
            log.warning(
                "scene_effects: multiple chromatic_aberration effects — only first applied"
            )
        if len(leak_effects) > 1:
            log.warning(
                "scene_effects: multiple light_leak effects — only first applied"
            )
        if len(bloom_effects) > 1:
            log.warning(
                "scene_effects: multiple glow_bloom effects — only first applied"
            )

        # --- glow_bloom only (no CA or leak) ---
        if bloom_effects and not ca_effects and not leak_effects:
            bloom = bloom_effects[0]
            marker = _glow_bloom_filter(bloom)  # "bloom:sigma=N:strength=M"
            parts = dict(p.split("=", 1) for p in marker.split(":")[1:])
            sigma = float(parts.get("sigma", 10.0))
            strength = float(parts.get("strength", 0.5))
            # filter_complex: split → gblur on one branch → blend=lighten with original
            fc = (
                f"[0:v]split=2[orig][blurred];"
                f"[blurred]gblur=sigma={sigma:.1f}[glow];"
                f"[orig][glow]blend=all_mode=lighten:all_opacity={strength:.3f}[out]"
            )
            _run_ffmpeg(
                ["-i", str(complex_input),
                 "-filter_complex", fc,
                 "-map", "[out]", "-map", "0:a?"]   # "?" = optional audio stream
                + encode_args
                + [str(output_clip_path)],
                label="glow_bloom",
                ffmpeg_path=ffmpeg_path,
            )

        elif ca_effects and not leak_effects and not bloom_effects:
            # Single -filter_complex CA pass
            px_shift = int(ca_effects[0].get("px_shift", 2))
            fc = _build_ca_filter_complex([], px_shift, [])
            _run_ffmpeg(
                ["-i", str(complex_input),
                 "-filter_complex", fc,
                 "-map", "[out]", "-map", "0:a?"]
                + encode_args
                + [str(output_clip_path)],
                label="ca",
                ffmpeg_path=ffmpeg_path,
            )

        elif leak_effects and not ca_effects:
            # Single -filter_complex light_leak pass
            leak = leak_effects[0]
            overlay_path = leak["overlay"]
            blend = str(leak.get("blend", "screen")).lower()
            opacity = float(leak.get("opacity", 0.6))

            # Probe main clip duration so we can limit output with -t.
            # -stream_loop -1 on the overlay input loops it infinitely.
            # Without -t, FFmpeg would encode forever when the overlay is looped.
            # -shortest does NOT work reliably with filter_complex + stream_loop in FFmpeg 8.
            # Probing and using -t is the reliable termination strategy.
            main_dur = _probe_duration(complex_input, ffmpeg_path)

            # scale=iw:ih — overlay must match main clip dimensions for blend to succeed.
            # Overlay file should be the same resolution as the main clip.
            fc = (
                f"[1:v]scale=iw:ih[leak];"
                f"[0:v][leak]blend=all_mode={blend}:all_opacity={opacity}[out]"
            )
            duration_args = ["-t", f"{main_dur:.6f}"] if main_dur > 0 else []
            _run_ffmpeg(
                ["-i", str(complex_input),
                 "-stream_loop", "-1", "-i", str(overlay_path),
                 "-filter_complex", fc,
                 "-map", "[out]", "-map", "0:a?"]
                + duration_args
                + encode_args
                + [str(output_clip_path)],
                label="light_leak",
                ffmpeg_path=ffmpeg_path,
            )

        else:
            # Both CA and light_leak: CA → light_leak chained in one graph
            px_shift = int(ca_effects[0].get("px_shift", 2))
            leak = leak_effects[0]
            overlay_path = leak["overlay"]
            blend = str(leak.get("blend", "screen")).lower()
            opacity = float(leak.get("opacity", 0.6))

            # CA graph outputs [ca_out], then blended with light_leak.
            # Uses rgbashift (resolution-independent) — no pad/crop needed.
            # -stream_loop -1 on overlay + -t duration: reliable termination
            # (see light_leak-only path above for the rationale).
            main_dur = _probe_duration(complex_input, ffmpeg_path)
            ca_graph = (
                f"[0:v]rgbashift=rh={px_shift}:rv=0:bh=-{px_shift}:bv=0[ca_out];"
                f"[1:v]scale=iw:ih[leak];"
                f"[ca_out][leak]blend=all_mode={blend}:all_opacity={opacity}[out]"
            )
            duration_args = ["-t", f"{main_dur:.6f}"] if main_dur > 0 else []
            _run_ffmpeg(
                ["-i", str(complex_input),
                 "-stream_loop", "-1", "-i", str(overlay_path),
                 "-filter_complex", ca_graph,
                 "-map", "[out]", "-map", "0:a?"]
                + duration_args
                + encode_args
                + [str(output_clip_path)],
                label="ca+light_leak",
                ffmpeg_path=ffmpeg_path,
            )

    log.info(
        "scene_effects: applied [%s] -> %s",
        ",".join(e["type"] for e in effects_list),
        output_clip_path.name,
    )
    return output_clip_path


# ---------------------------------------------------------------------------
# Convenience: apply_scene_effects_from_config
# ---------------------------------------------------------------------------


def apply_scene_effects_from_config(
    input_clip_path: Path,
    output_clip_path: Path,
    scene_id: int,
    scene_effects_config: dict,
    ffmpeg_path: str = "ffmpeg",
) -> Path:
    """Apply scene_effects from a compose.config.json scene_effects dict.

    scene_effects_config: the full "scene_effects" dict from compose.config.json.
    scene_id: the integer scene ID to look up (config keys are strings).

    Returns output_clip_path if effects applied, input_clip_path if no effects
    configured for this scene (no copy pass, original path returned).
    """
    key = str(scene_id)
    effects_list = scene_effects_config.get(key, [])
    if not effects_list:
        return input_clip_path

    log.info(
        "scene_effects: scene %d has %d effect(s): %s",
        scene_id,
        len(effects_list),
        [e.get("type") for e in effects_list],
    )
    return apply_scene_effects(
        input_clip_path=input_clip_path,
        output_clip_path=output_clip_path,
        effects_list=effects_list,
        ffmpeg_path=ffmpeg_path,
    )
