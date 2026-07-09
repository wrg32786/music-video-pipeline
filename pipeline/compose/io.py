"""pipeline/compose/io.py — file I/O helpers: probe, load, cleanup.

Extracted verbatim from pipeline/compose.py (R1.1 un-monolith).
No logic changes — pure extraction.
"""
from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path
from typing import Optional

from .types import ClipSpec, ComposeError

log = logging.getLogger(__name__)


def _ffprobe_size(path: Path) -> str:
    """Return 'WxH' string for a video file using ffprobe.

    Falls back to '1280x720' with a warning if probing fails.
    """
    result = subprocess.run(
        ["ffprobe", "-v", "error",
         "-select_streams", "v:0",
         "-show_entries", "stream=width,height",
         "-of", "csv=s=x:p=0",
         str(path)],
        capture_output=True, text=True,
    )
    size = result.stdout.strip()
    if result.returncode != 0 or not size or "x" not in size:
        log.warning(
            "compose: ffprobe size failed for %s (rc=%d, out=%r) — using 1280x720 fallback",
            path.name, result.returncode, size,
        )
        return "1280x720"
    return size


def _ffprobe_duration(path: Path) -> float:
    """Return duration of a media file in seconds using ffprobe."""
    result = subprocess.run(
        ["ffprobe", "-v", "error",
         "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1",
         str(path)],
        capture_output=True, text=True, check=True,
    )
    return float(result.stdout.strip())


def _is_up_to_date(output_path: Path, inputs: list[Path]) -> bool:
    """Return True if output_path exists and is newer than every input file."""
    if not output_path.exists():
        return False
    out_mtime = output_path.stat().st_mtime
    return all(p.stat().st_mtime < out_mtime for p in inputs if p.exists())


def _cleanup_dir(work_dir: Path) -> None:
    """Remove all files in work_dir then the directory itself. Best-effort; logs on error."""
    try:
        for f in work_dir.iterdir():
            try:
                f.unlink()
            except OSError as exc:
                log.debug("compose: could not remove temp file %s: %s", f, exc)
        work_dir.rmdir()
        log.debug("compose: cleaned up effects work dir: %s", work_dir)
    except OSError as exc:
        log.warning("compose: could not clean up effects work dir %s: %s", work_dir, exc)


def _load_compose_config(project_dir: Path) -> dict:
    """Load projects/<x>/compose.config.json if it exists, else return empty dict.

    Returns a plain dict; callers fall back to module-level constants when keys
    are absent.  No exceptions are raised for missing files — absence is normal.
    Malformed JSON logs a warning and returns empty dict (safe fallback).
    """
    path = project_dir / "compose.config.json"
    if not path.exists():
        log.info("compose: no compose.config.json found — using pipeline defaults")
        return {}
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
        log.info("compose: loaded compose.config.json (keys: %s)", list(cfg.keys()))
        return cfg
    except (json.JSONDecodeError, OSError) as exc:
        log.warning("compose: compose.config.json unreadable (%s) — using pipeline defaults", exc)
        return {}


def _load_enriched_storyboard(
    project_dir: Path,
    enriched_filename: str = "storyboard-enriched.json",
) -> Optional[list[dict]]:
    """Load storyboard-enriched.json and return its scenes list, or None if not present.

    Returns None if the file does not exist — callers skip all effects-layer work.
    Returns None if the file exists but cannot be parsed — logs warning and falls back.
    """
    path = project_dir / enriched_filename
    if not path.exists():
        log.info("compose: no storyboard-enriched.json found — effects layer skipped")
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        scenes = data.get("scenes", [])
        log.info(
            "compose: loaded storyboard-enriched.json (%d scenes, effects_summary=%s)",
            len(scenes),
            data.get("effects_summary", {}),
        )
        return scenes
    except (json.JSONDecodeError, OSError) as exc:
        log.warning(
            "compose: storyboard-enriched.json unreadable (%s) — effects layer skipped", exc
        )
        return None


def _match_scene_for_clip(
    clip_spec: ClipSpec,
    enriched_scenes: list[dict],
) -> Optional[dict]:
    """Return the enriched scene whose lyric_anchor.start matches clip_spec.start_s.

    Matching tolerance: 0.1s. Returns None if no scene matches (clip gets no effects).
    The ClipSpec.start_s corresponds to lyric_anchor.start in the storyboard.
    """
    for scene in enriched_scenes:
        anchor_start = float(scene.get("lyric_anchor", {}).get("start", -9999.0))
        if abs(anchor_start - clip_spec.start_s) < 0.1:
            return scene
    return None
