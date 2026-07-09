"""pipeline/compose/concat.py — scene-ordered concat.txt + concat.mp4 builder.

Extracted verbatim from pipeline/compose.py (R1.1 un-monolith).
No logic changes — pure extraction.
"""
from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path
from typing import Optional

from .types import ComposeError

log = logging.getLogger(__name__)


def _build_concat_from_scene_order(
    project_dir: Path,
    clips_dir: Path,
    work_dir: Path,
    trimslow_processed: dict[int, Path],
    xfade_results: dict[tuple[int, int], Path],
    xfade_pairs_cfg: list[dict],
    storyboard_processed: Optional[dict[int, Path]] = None,
    ffmpeg_path: str = "ffmpeg",
    scene_effects_processed: Optional[dict[int, Path]] = None,
    fade_black_results: Optional[dict[tuple[int, int], Path]] = None,
    fade_black_cfg: Optional[list[dict]] = None,
    fps: int = 30,
    preset: str = "fast",
    crf: int = 20,
    video_track_timescale: int = 30,
    scene_filename_pattern: str = "scene-{sid:02d}.mp4",
) -> Path:
    """Build concat.txt + concat.mp4 from storyboard.json scene order.

    Applies the same substitution logic as _build_final_v4.py:
      - trimslow_processed clips replace originals where applicable
      - xfade segments replace their two constituent clips
      - fade_black_results segments replace their two constituent clips (priority over xfade)
      - scene_effects_processed (pre-applied by _preprocess_scene_effects) provides
        effected clips for all scenes including those inside xfade/fade_black pairs.
      - Output: work_dir/concat.mp4 (silent, stitched video)

    Clip resolution order for non-transition scenes (highest priority first):
        scene_effects_processed > trimslow > storyboard_processed > raw clips_dir
    """
    fade_black_results = fade_black_results or {}
    fade_black_cfg = fade_black_cfg or []

    # Build fade_black pair map (checked BEFORE xfade)
    fade_black_pair_map: dict[int, int] = {}   # from_sid → to_sid
    fade_black_skip: set[int] = set()           # to_sids absorbed into fade_black segment
    for pair in fade_black_cfg:
        from_sid = int(pair["from_scene"])
        to_sid = int(pair["to_scene"])
        if (from_sid, to_sid) in fade_black_results:
            fade_black_pair_map[from_sid] = to_sid
            fade_black_skip.add(to_sid)

    # Build set of xfade "consume" pairs — scenes consumed as the "to" in an xfade.
    xfade_pair_map: dict[int, int] = {}   # from_sid → to_sid
    xfade_skip: set[int] = set()          # scene IDs that get absorbed into xfade segment
    for pair in xfade_pairs_cfg:
        from_sid = int(pair["from_scene"])
        to_sid = int(pair["to_scene"])
        if (from_sid, to_sid) in xfade_results:
            xfade_pair_map[from_sid] = to_sid
            xfade_skip.add(to_sid)

    # Load storyboard for scene ID ordering.
    sb_path = project_dir / "storyboard.json"
    if not sb_path.exists():
        raise ComposeError(f"storyboard.json not found at {sb_path} — cannot build concat")

    sb = json.loads(sb_path.read_text(encoding="utf-8"))
    scenes_sorted = sorted(s["id"] for s in sb.get("scenes", []))

    lines: list[str] = []
    skip_next_sid: Optional[int] = None

    for sid in scenes_sorted:
        if sid == skip_next_sid:
            skip_next_sid = None
            continue

        # Fade-to-black transitions are checked BEFORE xfade (higher priority)
        if sid in fade_black_pair_map:
            to_sid = fade_black_pair_map[sid]
            seg_path = fade_black_results[(sid, to_sid)]
            lines.append(f"file '{seg_path.resolve().as_posix()}'")
            skip_next_sid = to_sid
            log.info("compose: fade_black segment %d→%d inserted", sid, to_sid)
            continue

        if sid in xfade_pair_map:
            # Replace from_scene+to_scene with the xfade segment
            to_sid = xfade_pair_map[sid]
            seg_path = xfade_results[(sid, to_sid)]
            lines.append(f"file '{seg_path.resolve().as_posix()}'")
            skip_next_sid = to_sid
            continue

        # Priority: scene_effects_processed > trimslow > storyboard_processed > raw clips_dir
        # scene_effects_processed was built by _preprocess_scene_effects before transitions
        # were rendered, so xfade/fade_black segments already used the effected clips.
        # Non-transition scenes that also have scene_effects also get the pre-effected clip.
        if scene_effects_processed and sid in scene_effects_processed:
            clip_path = scene_effects_processed[sid]
        elif sid in trimslow_processed:
            clip_path = trimslow_processed[sid]
        elif storyboard_processed and sid in storyboard_processed:
            clip_path = storyboard_processed[sid]
        else:
            clip_path = clips_dir / scene_filename_pattern.format(sid=sid)
        if not clip_path.exists():
            log.warning("compose: missing scene-%02d.mp4 — skipped in concat", sid)
            continue

        lines.append(f"file '{clip_path.resolve().as_posix()}'")

    concat_txt = work_dir / "concat.txt"
    concat_txt.write_text("\n".join(lines), encoding="utf-8")
    log.info(
        "compose: concat.txt: %d entries (trimslow: %d, xfade pairs: %d, fade_black: %d)",
        len(lines), len(trimslow_processed), len(xfade_results), len(fade_black_results),
    )

    concat_mp4 = work_dir / "concat.mp4"
    r = subprocess.run([
        ffmpeg_path, "-y",
        "-f", "concat", "-safe", "0", "-i", str(concat_txt),
        "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p",
        "-preset", preset, "-crf", str(crf),
        "-r", str(fps), "-video_track_timescale", str(video_track_timescale),
        "-an",
        str(concat_mp4),
    ], capture_output=True, text=True)

    if r.returncode != 0:
        raise ComposeError(f"compose: concat failed:\n{r.stderr[-1500:]}")

    size_mb = concat_mp4.stat().st_size // (1024 * 1024)
    log.info("compose: concat.mp4 ready: %d MB", size_mb)
    return concat_mp4
