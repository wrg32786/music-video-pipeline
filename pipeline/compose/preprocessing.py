"""pipeline/compose/preprocessing.py — storyboard clip preprocessing (trim+slow, offsets, scene effects).

Extracted verbatim from pipeline/compose.py (R1.1 un-monolith).
No logic changes — pure extraction.
"""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Optional

from .io import _ffprobe_duration
from pipeline.scene_effects import apply_scene_effects_from_config

log = logging.getLogger(__name__)


def _preprocess_trim_slow(
    clips_dir: Path,
    work_dir: Path,
    trim_slow_scenes: list[dict],
    ffmpeg_path: str = "ffmpeg",
    fps: int = 30,
    preset: str = "fast",
    crf: int = 20,
    video_track_timescale: int = 30,
    scene_filename_pattern: str = "scene-{sid:02d}.mp4",
) -> dict[int, Path]:
    """Pre-process trim+slow scenes as specified in compose.config.json.

    For each entry in trim_slow_scenes:
      - Trim the first `trim_intro_seconds` from the source clip.
      - Slow the remainder back to the original duration using setpts (no audio).
      - Output to work_dir/trimslow-NN.mp4.

    The speed factor is computed dynamically as d / (d - trim_intro_seconds),
    matching the exact approach in _build_final_v4.py.  A fixed speed_factor
    field in the config is intentionally not supported — dynamic computation
    avoids rounding errors that would cause A/V drift.

    Returns a dict mapping scene_id → processed Path (or original if trim failed).
    """
    processed: dict[int, Path] = {}
    for entry in trim_slow_scenes:
        sid = int(entry["scene_id"])
        trim_s = float(entry.get("trim_intro_seconds", 1.0))

        src = clips_dir / scene_filename_pattern.format(sid=sid)
        if not src.exists():
            log.warning("compose: trim_slow scene %d — source not found: %s", sid, src)
            continue

        out = work_dir / f"trimslow-{sid:02d}.mp4"
        try:
            d = _ffprobe_duration(src)
        except Exception as exc:  # noqa: BLE001
            log.warning("compose: trim_slow scene %d — duration probe failed: %s", sid, exc)
            processed[sid] = src
            continue

        if d <= trim_s:
            log.warning(
                "compose: trim_slow scene %d — clip too short (%.2fs ≤ %.2fs trim), skipping",
                sid, d, trim_s,
            )
            processed[sid] = src
            continue

        factor = d / (d - trim_s)
        r = subprocess.run([
            ffmpeg_path, "-y",
            "-ss", str(trim_s), "-i", str(src),
            "-filter:v", f"setpts={factor:.4f}*PTS",
            "-an",
            "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-r", str(fps), "-video_track_timescale", str(video_track_timescale),
            "-preset", preset, "-crf", str(crf),
            str(out),
        ], capture_output=True, text=True)

        if r.returncode != 0:
            log.warning(
                "compose: trim_slow scene %d — ffmpeg failed, using original:\n%s",
                sid, r.stderr[-500:],
            )
            processed[sid] = src
        else:
            try:
                out_dur = _ffprobe_duration(out)
            except Exception:  # noqa: BLE001
                out_dur = 0.0
            log.info(
                "compose: trim_slow scene %d: %.2fs → trim+slow (%.3fx) → %.2fs",
                sid, d, factor, out_dur,
            )
            processed[sid] = out

    return processed


def _preprocess_storyboard_clips(
    clips_dir: Path,
    work_dir: Path,
    storyboard_scenes: list[dict],
    ffmpeg_path: str = "ffmpeg",
    fps: int = 30,
    preset: str = "fast",
    crf: int = 20,
    video_track_timescale: int = 30,
    scene_filename_pattern: str = "scene-{sid:02d}.mp4",
) -> dict[int, Path]:
    """Apply clip_start_offset_seconds and playback_speed from storyboard scenes.

    For each scene that has either field set to a non-default value:
      - clip_start_offset_seconds > 0: -ss seek before input
      - playback_speed != 1.0: setpts=PTS/{speed} video filter

    Returns a dict mapping scene_id → processed Path.
    Scenes with no transforms are not included (caller falls back to clips_dir).
    """
    processed: dict[int, Path] = {}
    for scene in storyboard_scenes:
        sid = int(scene.get("id", -1))
        if sid < 0:
            continue
        offset = float(scene.get("clip_start_offset_seconds", 0.0))
        end_offset = float(scene.get("clip_end_offset_seconds", 0.0))
        speed = float(scene.get("playback_speed", 1.0))
        has_offset = offset > 0.001
        has_end_offset = end_offset > 0.001
        has_speed = abs(speed - 1.0) > 0.01

        if not has_offset and not has_end_offset and not has_speed:
            continue

        src = clips_dir / scene_filename_pattern.format(sid=sid)
        if not src.exists():
            log.warning(
                "compose: storyboard_clips scene %d — source not found: %s", sid, src
            )
            continue

        out = work_dir / f"storyboard-{sid:02d}.mp4"
        cmd = [ffmpeg_path, "-y"]
        if has_offset:
            cmd += ["-ss", f"{offset:.3f}"]
            log.info("compose: scene %d clip_start_offset=%.2fs", sid, offset)
        cmd += ["-i", str(src)]

        # clip_end_offset_seconds: trim END via -t (applied after -i / -ss)
        if has_end_offset:
            try:
                src_dur = _ffprobe_duration(src)
                trim_dur = max(0.1, src_dur - end_offset)
                cmd += ["-t", f"{trim_dur:.3f}"]
                log.info(
                    "compose: scene %d clip_end_offset=%.2fs (src=%.2fs → trimmed to %.2fs)",
                    sid, end_offset, src_dur, trim_dur,
                )
            except Exception as exc:  # noqa: BLE001
                log.warning(
                    "compose: scene %d clip_end_offset — duration probe failed (%s), offset skipped",
                    sid, exc,
                )

        vf_parts = []
        if has_speed:
            if speed <= 0.0 or speed > 8.0:
                log.warning(
                    "compose: scene %d playback_speed=%.3f out of range — skipped", sid, speed
                )
            else:
                vf_parts.append(f"setpts=PTS/{speed:.4f}")
                log.info("compose: scene %d playback_speed=%.3fx", sid, speed)

        if vf_parts:
            cmd += ["-vf", ",".join(vf_parts)]

        cmd += [
            "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-r", str(fps), "-video_track_timescale", str(video_track_timescale),
            "-preset", preset, "-crf", str(crf),
            "-an",
            str(out),
        ]

        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            log.warning(
                "compose: storyboard_clips scene %d — ffmpeg failed, using original:\n%s",
                sid, r.stderr[-500:],
            )
            processed[sid] = src
        else:
            try:
                out_dur = _ffprobe_duration(out)
            except Exception:  # noqa: BLE001
                out_dur = 0.0
            log.info(
                "compose: storyboard_clips scene %d: start_offset=%.2fs end_offset=%.2fs speed=%.3fx → %.2fs",
                sid, offset, end_offset, speed, out_dur,
            )
            processed[sid] = out

    return processed


def _preprocess_scene_effects(
    clips_dir: Path,
    work_dir: Path,
    scene_effects_config: dict,
    trimslow_processed: dict[int, Path],
    storyboard_processed: Optional[dict[int, Path]],
    ffmpeg_path: str = "ffmpeg",
    scene_filename_pattern: str = "scene-{sid:02d}.mp4",
) -> dict[int, Path]:
    """Pre-apply per-scene visual effects from compose.config.json["scene_effects"].

    Must run BEFORE xfade/fade_black preprocessing so that transition segments
    receive effected clips as their inputs — effects propagate through transitions
    naturally rather than being skipped for xfade/fade_black scenes.

    Clip resolution order (highest priority first):
        trimslow_processed > storyboard_processed > raw clips_dir

    For each scene_id in scene_effects_config:
        - Resolves the best available source clip.
        - Calls apply_scene_effects_from_config() → scenefx-NN.mp4 in work_dir.
        - Returns input_clip_path unchanged when no effects are configured (safe no-op).

    Returns dict mapping scene_id → effected clip path.
    Only scenes with configured effects appear in the dict; callers fall back
    to trimslow/storyboard/raw for unlisted scenes.
    """
    processed: dict[int, Path] = {}
    if not scene_effects_config:
        return processed

    # Collect all scene IDs that have at least one effect configured.
    scene_ids_with_effects: list[int] = [
        int(k) for k, v in scene_effects_config.items() if v
    ]
    if not scene_ids_with_effects:
        return processed

    log.info(
        "compose: pre-processing scene_effects for %d scene(s): %s",
        len(scene_ids_with_effects),
        scene_ids_with_effects,
    )

    for sid in scene_ids_with_effects:
        # Resolve best source clip using same priority chain as concat loop.
        if sid in trimslow_processed:
            src = trimslow_processed[sid]
        elif storyboard_processed and sid in storyboard_processed:
            src = storyboard_processed[sid]
        else:
            src = clips_dir / scene_filename_pattern.format(sid=sid)

        if not src.exists():
            log.warning(
                "compose: scene_effects scene %d — source not found: %s (skipped)", sid, src
            )
            continue

        fx_out = work_dir / f"scenefx-{sid:02d}.mp4"
        result = apply_scene_effects_from_config(
            input_clip_path=src,
            output_clip_path=fx_out,
            scene_id=sid,
            scene_effects_config=scene_effects_config,
            ffmpeg_path=ffmpeg_path,
        )
        # apply_scene_effects_from_config returns src unchanged if no effects configured.
        # That case is already filtered above, but guard defensively.
        if result != src:
            processed[sid] = result
        else:
            log.warning(
                "compose: scene_effects scene %d — no effects applied, using source", sid
            )
            processed[sid] = src

    return processed
