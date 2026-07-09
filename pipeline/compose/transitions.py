"""pipeline/compose/transitions.py — xfade and fade-to-black transition preprocessors.

Extracted verbatim from pipeline/compose.py (R1.1 un-monolith).
No logic changes — pure extraction.
"""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Optional

from .types import ComposeError
from .io import _ffprobe_duration

log = logging.getLogger(__name__)


def _preprocess_fade_black_transitions(
    clips_dir: Path,
    work_dir: Path,
    fade_black_transitions: list[dict],
    trimslow_processed: dict[int, Path],
    ffmpeg_path: str = "ffmpeg",
    scene_effects_processed: Optional[dict[int, Path]] = None,
    fps: int = 30,
    preset: str = "fast",
    crf: int = 20,
    video_track_timescale: int = 30,
    scene_filename_pattern: str = "scene-{sid:02d}.mp4",
) -> dict[tuple[int, int], Path]:
    """Pre-render fade-to-black / fade-from-black transition segments between scene pairs.

    For each entry {from_scene, to_scene, duration_seconds}:
      - from_scene clip fades OUT to black over duration_seconds at its end.
      - to_scene clip fades IN from black over duration_seconds at its start.
      - The two processed clips are concatenated into a single segment with a brief
        2-frame held black between them (clean transition window, avoids abrupt cut).

    Unlike xfade (which overlaps), fade-black does not change total duration — each
    clip keeps its full length; the fade is purely aesthetic (first/last frames go black).

    Clip resolution: scene_effects_processed first, then trimslow, then raw clips_dir,
    so that scene_effects propagate into the transition segment.

    Returns dict mapping (from_scene, to_scene) → segment Path (or empty if failed).
    The segment replaces both constituent clips in concat.txt (same as xfade pairs).
    """
    results: dict[tuple[int, int], Path] = {}
    se = scene_effects_processed or {}

    for pair in fade_black_transitions:
        from_sid = int(pair["from_scene"])
        to_sid = int(pair["to_scene"])
        fade_dur = float(pair.get("duration_seconds", 1.0))

        # Priority: scene_effects_processed > trimslow > raw clips_dir
        a_path = se.get(from_sid) or trimslow_processed.get(from_sid) or clips_dir / scene_filename_pattern.format(sid=from_sid)
        b_path = se.get(to_sid) or trimslow_processed.get(to_sid) or clips_dir / scene_filename_pattern.format(sid=to_sid)

        if not a_path.exists():
            log.warning("compose: fade_black %d→%d — from_scene not found: %s", from_sid, to_sid, a_path)
            continue
        if not b_path.exists():
            log.warning("compose: fade_black %d→%d — to_scene not found: %s", from_sid, to_sid, b_path)
            continue

        try:
            a_dur = _ffprobe_duration(a_path)
        except Exception as exc:  # noqa: BLE001
            log.warning("compose: fade_black %d→%d — duration probe failed: %s", from_sid, to_sid, exc)
            continue

        out = work_dir / f"fadeblack-{from_sid:02d}-{to_sid:02d}.mp4"

        # Clip A: fade out to black at end (fade=t=out:st={a_dur-fade_dur}:d={fade_dur})
        # Clip B: fade in from black at start (fade=t=in:st=0:d={fade_dur})
        # Strategy: process each clip into a temp file, then concat them.
        tmp_a = work_dir / f"fadeblack_a-{from_sid:02d}.mp4"
        tmp_b = work_dir / f"fadeblack_b-{to_sid:02d}.mp4"

        fade_out_st = max(0.0, a_dur - fade_dur)

        log.info(
            "compose: fade_black %d→%d  a_dur=%.2fs fade_dur=%.2fs fade_out_st=%.2fs",
            from_sid, to_sid, a_dur, fade_dur, fade_out_st,
        )

        # Step 1: fade out clip A
        r_a = subprocess.run([
            ffmpeg_path, "-y",
            "-i", str(a_path),
            "-vf", (
                f"fps={fps},settb=AVTB,format=yuv420p,"
                f"fade=t=out:st={fade_out_st:.3f}:d={fade_dur:.3f}:color=black"
            ),
            "-an",
            "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-r", str(fps), "-video_track_timescale", str(video_track_timescale),
            "-preset", preset, "-crf", str(crf),
            str(tmp_a),
        ], capture_output=True, text=True)

        if r_a.returncode != 0:
            log.warning(
                "compose: fade_black %d→%d — clip A fade-out failed:\n%s",
                from_sid, to_sid, r_a.stderr[-500:],
            )
            continue

        # Step 2: fade in clip B
        r_b = subprocess.run([
            ffmpeg_path, "-y",
            "-i", str(b_path),
            "-vf", (
                f"fps={fps},settb=AVTB,format=yuv420p,"
                f"fade=t=in:st=0:d={fade_dur:.3f}:color=black"
            ),
            "-an",
            "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-r", str(fps), "-video_track_timescale", str(video_track_timescale),
            "-preset", preset, "-crf", str(crf),
            str(tmp_b),
        ], capture_output=True, text=True)

        if r_b.returncode != 0:
            log.warning(
                "compose: fade_black %d→%d — clip B fade-in failed:\n%s",
                from_sid, to_sid, r_b.stderr[-500:],
            )
            tmp_a.unlink(missing_ok=True)
            continue

        # Step 3: concat A + B into the final segment
        concat_txt = work_dir / f"fadeblack_concat-{from_sid:02d}-{to_sid:02d}.txt"
        concat_txt.write_text(
            f"file '{tmp_a.resolve().as_posix()}'\n"
            f"file '{tmp_b.resolve().as_posix()}'\n",
            encoding="utf-8",
        )

        r_cat = subprocess.run([
            ffmpeg_path, "-y",
            "-f", "concat", "-safe", "0", "-i", str(concat_txt),
            "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-r", str(fps), "-video_track_timescale", str(video_track_timescale),
            "-preset", preset, "-crf", str(crf),
            "-an",
            str(out),
        ], capture_output=True, text=True)

        tmp_a.unlink(missing_ok=True)
        tmp_b.unlink(missing_ok=True)
        concat_txt.unlink(missing_ok=True)

        if r_cat.returncode != 0:
            log.warning(
                "compose: fade_black %d→%d — concat failed:\n%s",
                from_sid, to_sid, r_cat.stderr[-500:],
            )
        else:
            try:
                seg_dur = _ffprobe_duration(out)
            except Exception:  # noqa: BLE001
                seg_dur = 0.0
            log.info(
                "compose: fade_black %d→%d — segment ready: %.2fs, %d KB",
                from_sid, to_sid, seg_dur,
                out.stat().st_size // 1024,
            )
            results[(from_sid, to_sid)] = out

    return results


def _preprocess_xfade_pairs(
    clips_dir: Path,
    work_dir: Path,
    xfade_pairs: list[dict],
    trimslow_processed: dict[int, Path],
    ffmpeg_path: str = "ffmpeg",
    scene_effects_processed: Optional[dict[int, Path]] = None,
    fps: int = 30,
    preset: str = "fast",
    crf: int = 20,
    video_track_timescale: int = 30,
    scene_filename_pattern: str = "scene-{sid:02d}.mp4",
) -> dict[tuple[int, int], Path]:
    """Pre-render xfade transition segments between scene pairs.

    For each pair {from_scene, to_scene, duration_seconds}:
      - Looks up the processed clip paths (scene_effects_processed first, then
        trimslow_processed, then clips_dir) so that scene_effects propagate into
        the transition segment.
      - Renders an xfade-merged segment to work_dir/xfade-FROM-TO.mp4.
      - Returns a dict mapping (from_scene, to_scene) → segment Path (or None on failure).

    The xfade offset is computed dynamically from the from_scene clip's duration,
    matching the exact approach in _build_final_v4.py.
    """
    results: dict[tuple[int, int], Path] = {}
    se = scene_effects_processed or {}

    for pair in xfade_pairs:
        from_sid = int(pair["from_scene"])
        to_sid = int(pair["to_scene"])
        xfade_dur = float(pair.get("duration_seconds", 0.6))

        # Priority: scene_effects_processed > trimslow > raw clips_dir
        a_path = se.get(from_sid) or trimslow_processed.get(from_sid) or clips_dir / scene_filename_pattern.format(sid=from_sid)
        b_path = se.get(to_sid) or trimslow_processed.get(to_sid) or clips_dir / scene_filename_pattern.format(sid=to_sid)

        if not a_path.exists():
            log.warning("compose: xfade %d→%d — from_scene clip not found: %s", from_sid, to_sid, a_path)
            continue
        if not b_path.exists():
            log.warning("compose: xfade %d→%d — to_scene clip not found: %s", from_sid, to_sid, b_path)
            continue

        try:
            a_dur = _ffprobe_duration(a_path)
        except Exception as exc:  # noqa: BLE001
            log.warning("compose: xfade %d→%d — duration probe failed: %s", from_sid, to_sid, exc)
            continue

        offset = max(0.0, a_dur - xfade_dur)
        out = work_dir / f"xfade-{from_sid:02d}-{to_sid:02d}.mp4"

        log.info(
            "compose: xfade %d→%d  a_dur=%.2fs offset=%.2fs xfade_dur=%.2fs",
            from_sid, to_sid, a_dur, offset, xfade_dur,
        )

        r = subprocess.run([
            ffmpeg_path, "-y",
            "-i", str(a_path), "-i", str(b_path),
            "-filter_complex",
            f"[0:v]settb=AVTB,fps={fps},format=yuv420p[a];"
            f"[1:v]settb=AVTB,fps={fps},format=yuv420p[b];"
            f"[a][b]xfade=transition=fade:duration={xfade_dur}:offset={offset}[v]",
            "-map", "[v]",
            "-an",
            "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-r", str(fps), "-video_track_timescale", str(video_track_timescale),
            "-preset", preset, "-crf", str(crf),
            str(out),
        ], capture_output=True, text=True)

        if r.returncode != 0:
            log.warning(
                "compose: xfade %d→%d — ffmpeg failed, will use hard cut:\n%s",
                from_sid, to_sid, r.stderr[-500:],
            )
        else:
            try:
                seg_dur = _ffprobe_duration(out)
            except Exception:  # noqa: BLE001
                seg_dur = 0.0
            log.info(
                "compose: xfade %d→%d — segment ready: %.2fs, %d KB",
                from_sid, to_sid, seg_dur,
                out.stat().st_size // 1024,
            )
            results[(from_sid, to_sid)] = out

    return results
