"""pipeline/compose/per_clip_effects.py — per-clip FFmpeg effects: speed ramps, overlays.

Extracted verbatim from pipeline/compose.py (R1.1 un-monolith).
No logic changes — pure extraction.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

from .types import ComposeError
from .io import _ffprobe_duration
from .filter_builders import _build_overlay_vf, _EFFECT_ALIASES

log = logging.getLogger(__name__)


def _run_ffmpeg_clip(
    cmd: list[str],
    ffmpeg_path: str,
    label: str,
) -> None:
    """Run an FFmpeg command for a single clip transform. Raises ComposeError on failure."""
    import subprocess  # noqa: PLC0415
    full_cmd = [ffmpeg_path, "-y"] + cmd
    log.debug("effects ffmpeg [%s]: %s", label, " ".join(full_cmd))
    result = subprocess.run(full_cmd, capture_output=True)
    if result.returncode != 0:
        raise ComposeError(
            f"ffmpeg effects pass failed [{label}]:\n"
            + result.stderr.decode("utf-8", errors="replace")
        )


def _atempo_chain(speed: float) -> str:
    """Build an atempo filter chain for the given playback speed.

    atempo is clamped to [0.5, 2.0] per filter, so sub-0.5 speeds need chaining.
    For speed ramps: target_speed < 0.5 → atempo=0.5,atempo=<speed/0.5>.
    """
    if speed <= 0.0:
        raise ValueError(f"speed must be > 0, got {speed}")
    if speed >= 0.5:
        return f"atempo={speed:.4f}"
    # Two-stage chain: first atempo=0.5, then remainder
    inner = speed / 0.5
    return f"atempo=0.5000,atempo={inner:.4f}"


def _apply_per_clip_effects(
    clip_path: Path,
    scene: dict,
    work_dir: Path,
    ffmpeg_path: str = "ffmpeg",
    apply_speed_ramps: bool = True,
    apply_overlays: bool = True,
) -> Path:
    """Apply per-clip effects (speed ramps + overlay effects) to a single clip.

    Returns the path of the processed clip. If no effects apply, returns clip_path
    unchanged (no FFmpeg call, no temp file written).

    clip_start_offset_seconds (storyboard field, default 0):
        When > 0, the clip is fast-seeked to that offset before processing.
        E.g. offset=2.0 extracts from t=2s onward, giving 6s of visible content
        from an 8s source clip. Implemented via -ss {offset} before -i.

    playback_speed (storyboard field, default 1.0):
        When != 1.0, applies setpts=PTS/{speed} to the clip.
        speed > 1.0: clip plays faster (shorter slot).
        speed < 1.0: clip plays slower (longer slot).
        Distinct from effect_events speed_ramp — this field drives timeline
        slot duration, not an artistic effect on a normally-timed clip.

    Speed ramps (effect_events type="speed_ramp"):
        Applied via setpts=1/speed (video) + atempo chain (audio) for scenes
        where a genuine artistic speed change is requested by the storyboard.

    Overlay effects (effect_events type="overlay"):
        Multiple overlays are composed as a sequential -vf filter chain.
        chromatic_aberration uses a split/blend graph and is passed via -filter_complex
        to avoid -vf/-filter_complex conflict; other effects use -vf directly.

    Audio note: per-clip audio processing (atempo for speed ramps) is applied here
    but will be discarded at stitch time — the stitch always uses the master audio.wav.
    The atempo call is included for correctness (prevents FFmpeg from failing with
    mismatched a/v duration) but the audio stream in the output file is unused.

    Args:
        clip_path:          Source clip MP4.
        scene:              Scene dict from storyboard-enriched.json (may lack effect_events).
        work_dir:           Directory for temp output files.
        ffmpeg_path:        Path to ffmpeg binary.
        apply_speed_ramps:  If False, skip speed_ramp events.
        apply_overlays:     If False, skip overlay events.

    Returns:
        Path to the (possibly transformed) clip.
    """
    effect_events: list[dict] = scene.get("effect_events", [])
    scene_id = scene.get("id", "unknown")

    # --- clip_start_offset_seconds: fast-seek into the source clip ---
    clip_offset = float(scene.get("clip_start_offset_seconds", 0.0))

    # --- clip_end_offset_seconds: trim seconds off the END of the clip ---
    # Implemented via -t {probed_duration - offset} after input.
    # Parallel to clip_start_offset_seconds (which trims the start).
    clip_end_offset = float(scene.get("clip_end_offset_seconds", 0.0))

    # --- playback_speed: timeline slot duration control ---
    # Distinct from speed_ramp effect_events — this is an authoring-level field
    # that directly controls how fast the clip plays back in the final timeline.
    playback_speed = float(scene.get("playback_speed", 1.0))
    has_playback_speed = abs(playback_speed - 1.0) > 0.01

    # --- Collect effect_events effects ---
    speed_ramp_event: Optional[dict] = None
    overlay_effects: list[str] = []

    if apply_speed_ramps:
        for ev in effect_events:
            if ev.get("type") == "speed_ramp" and speed_ramp_event is None:
                speed_ramp_event = ev  # first speed_ramp wins

    if apply_overlays:
        for ev in effect_events:
            if ev.get("type") == "overlay":
                overlay_effects.append(ev.get("effect_name", ""))

    # No effects of any kind → return original clip unchanged.
    if (
        clip_offset <= 0.001
        and clip_end_offset <= 0.001
        and not has_playback_speed
        and speed_ramp_event is None
        and not overlay_effects
    ):
        return clip_path

    out_path = work_dir / f"fx_{scene_id}_{clip_path.stem}.mp4"

    # --- Build input args: apply -ss seek before -i for fast seek ---
    input_args: list[str] = []
    if clip_offset > 0.001:
        input_args += ["-ss", f"{clip_offset:.3f}"]
        log.info("compose: scene %s clip_start_offset=%.2fs", scene_id, clip_offset)
    input_args += ["-i", str(clip_path)]

    # --- clip_end_offset_seconds: probe duration then apply -t to trim END ---
    if clip_end_offset > 0.001:
        try:
            src_dur = _ffprobe_duration(clip_path)
            trim_dur = max(0.1, src_dur - clip_end_offset)
            input_args += ["-t", f"{trim_dur:.3f}"]
            log.info(
                "compose: scene %s clip_end_offset=%.2fs (src=%.2fs → trimmed to %.2fs)",
                scene_id, clip_end_offset, src_dur, trim_dur,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "compose: scene %s clip_end_offset — duration probe failed (%s), offset skipped",
                scene_id, exc,
            )

    encode_args = [
        "-c:v", "libx264",
        "-preset", "fast",  # per-clip intermediate: fast preset matches pipeline default
        "-crf", "18",       # per-clip intermediate: crf=18 (higher quality than final crf=20)
                            # intentionally different from codec_defaults.crf — these clips are
                            # re-encoded once more at stitch time; the extra quality prevents
                            # generational loss from the double encode.
        "-c:a", "aac",
        "-b:a", "192k",
        str(out_path),
    ]

    # --- Build video filter chain ---
    vf_parts: list[str] = []
    has_complex_overlay = False  # chromatic_aberration needs -filter_complex

    # playback_speed: setpts=PTS/{speed} speeds up or slows down the clip.
    if has_playback_speed:
        if playback_speed <= 0.0 or playback_speed > 8.0:
            log.warning(
                "compose: scene %s playback_speed=%.3f out of range (0, 8], ignoring",
                scene_id, playback_speed,
            )
        else:
            vf_parts.append(f"setpts=PTS/{playback_speed:.4f}")
            log.info("compose: scene %s playback_speed=%.3fx applied", scene_id, playback_speed)

    if speed_ramp_event is not None:
        target_speed = float(speed_ramp_event.get("target_speed", 1.0))
        if target_speed <= 0.0 or target_speed > 4.0:
            log.warning(
                "compose: scene %s speed_ramp target_speed=%s out of range, skipping",
                scene_id, target_speed,
            )
            speed_ramp_event = None
        else:
            # setpts=1/speed stretches PTS (slower playback)
            pts_factor = 1.0 / target_speed
            vf_parts.append(f"setpts={pts_factor:.4f}*PTS")
            log.info("compose: scene %s speed ramp %.2fx applied", scene_id, target_speed)

    for effect_name in overlay_effects:
        vf_str = _build_overlay_vf(effect_name)
        if vf_str is None:
            continue
        if effect_name in ("chromatic_aberration",) or _EFFECT_ALIASES.get(effect_name) == "chromatic_aberration":
            has_complex_overlay = True
        else:
            vf_parts.append(vf_str)

    # Early-return: if all speed events were invalidated and no overlays survived,
    # but offset was applied (already baked into input_args), we still need to run.
    if not vf_parts and not has_complex_overlay and clip_offset <= 0.001:
        return clip_path

    # --- Build FFmpeg command ---
    if has_complex_overlay and vf_parts:
        intermediate = work_dir / f"fx_{scene_id}_{clip_path.stem}_pre.mp4"
        try:
            _run_ffmpeg_clip(
                input_args + ["-vf", ",".join(vf_parts)] + encode_args[:-1] + [str(intermediate)],
                ffmpeg_path,
                label=f"scene{scene_id}_vf",
            )
            ca_filter = (
                "[0:v]split=3[cr][cg][cb];"
                "[cr]lutrgb=g=0:b=0,pad=iw+4:ih:2:0:black[ro];"
                "[cg]lutrgb=r=0:b=0[go];"
                "[cb]lutrgb=r=0:g=0,pad=iw+4:ih:0:0:black[bo];"
                "[ro][go]blend=all_mode=screen[rg];"
                "[rg][bo]blend=all_mode=screen,crop=1920:1080[out]"
            )
            _run_ffmpeg_clip(
                ["-i", str(intermediate), "-filter_complex", ca_filter,
                 "-map", "[out]", "-map", "0:a"]
                + encode_args,
                ffmpeg_path,
                label=f"scene{scene_id}_ca",
            )
        finally:
            if intermediate.exists():
                intermediate.unlink(missing_ok=True)

    elif has_complex_overlay:
        ca_filter = (
            "[0:v]split=3[cr][cg][cb];"
            "[cr]lutrgb=g=0:b=0,pad=iw+4:ih:2:0:black[ro];"
            "[cg]lutrgb=r=0:b=0[go];"
            "[cb]lutrgb=r=0:g=0,pad=iw+4:ih:0:0:black[bo];"
            "[ro][go]blend=all_mode=screen[rg];"
            "[rg][bo]blend=all_mode=screen,crop=1920:1080[out]"
        )
        audio_args: list[str] = []
        if speed_ramp_event is not None:
            target_speed = float(speed_ramp_event["target_speed"])
            audio_args = ["-af", _atempo_chain(target_speed)]
        _run_ffmpeg_clip(
            input_args
            + ["-filter_complex", ca_filter, "-map", "[out]", "-map", "0:a"]
            + audio_args
            + encode_args,
            ffmpeg_path,
            label=f"scene{scene_id}_ca_only",
        )

    else:
        # Simple -vf chain (or offset-only with no filters).
        audio_args: list[str] = []
        if has_playback_speed and playback_speed > 0.0:
            # Match audio speed to video speed so a/v stay in sync for the
            # intermediate clip (audio is discarded at stitch time anyway).
            audio_args = ["-af", _atempo_chain(playback_speed)]
        elif speed_ramp_event is not None:
            target_speed = float(speed_ramp_event["target_speed"])
            audio_args = ["-af", _atempo_chain(target_speed)]

        ffmpeg_args = input_args
        if vf_parts:
            ffmpeg_args = ffmpeg_args + ["-vf", ",".join(vf_parts)]
        ffmpeg_args = ffmpeg_args + audio_args + encode_args
        _run_ffmpeg_clip(
            ffmpeg_args,
            ffmpeg_path,
            label=f"scene{scene_id}_vf",
        )

    return out_path
