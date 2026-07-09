"""pipeline/regen_guard.py — Per-scene regen count tracker and circuit breaker.

Tracks how many times each scene has been regenerated per stage. When a scene
hits the configured limit, the pipeline pauses and surfaces a human decision
prompt instead of spending another API call.

Regen counts are stored in the per-stage manifest.json under each scene entry:
    {"scene_id": 5, "regen_count": {"video_gen": 3, "seed_images": 1}, ...}

Backwards compatibility: scenes without a "regen_count" field are treated as 0.
Old manifests never break — the count is initialized lazily.

Usage (inside a stage's per-scene loop)::

    from pipeline.regen_guard import check_regen_limit, increment_regen_count

    ok, count = check_regen_limit(scene_id, stage_name, manifest_path, limit)
    if not ok:
        # print the decision prompt and return paused
        ...
    # proceed with generation
    new_count = increment_regen_count(scene_id, stage_name, manifest_path)
"""
from __future__ import annotations

import json
from pathlib import Path


# ---------------------------------------------------------------------------
# Manifest I/O helpers (self-contained so this module has no stage imports)
# ---------------------------------------------------------------------------

def _load_manifest(path: Path) -> dict:
    """Load manifest.json, returning the legacy list-dict format for internal use.

    Delegates I/O to pipeline.manifest.load_manifest (dedup on load, B1 fix).
    Returns {"scenes": [...]} to preserve the calling contract used by
    _find_or_create_scene and the public API functions in this module.
    """
    from pipeline.manifest import load_manifest as _canon_load, _scene_key as _sk
    scenes_by_id = _canon_load(path)
    result: dict = {"scenes": list(scenes_by_id.values())}
    # Preserve any existing top-level summary key (present in stage manifests)
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if "summary" in raw:
                result["summary"] = raw["summary"]
        except (json.JSONDecodeError, OSError):
            pass
    return result


def _save_manifest(path: Path, manifest: dict) -> None:
    """Save manifest atomically via pipeline.manifest.save_manifest (B1 fix)."""
    from pipeline.manifest import save_manifest as _canon_save, _scene_key as _sk
    scenes_by_id: dict = {}
    for s in manifest.get("scenes", []):
        try:
            scenes_by_id[_sk(s)] = s
        except (KeyError, TypeError, ValueError):
            pass
    _canon_save(path, scenes_by_id, summary=manifest.get("summary"))


def _find_or_create_scene(manifest: dict, scene_id: int) -> dict:
    """Return the scene entry for scene_id, creating it if absent."""
    for entry in manifest.setdefault("scenes", []):
        if entry.get("scene_id") == scene_id:
            return entry
    # Not found — create a minimal stub so regen_count can be written
    entry: dict = {"scene_id": scene_id}
    manifest["scenes"].append(entry)
    return entry


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def get_regen_count(scene_id: int, stage_name: str, manifest_path: Path) -> int:
    """Return current regen count for scene_id at stage_name.

    Returns 0 if the manifest doesn't exist, the scene is absent, or the
    regen_count field is missing (full backwards compat for old manifests).
    """
    manifest = _load_manifest(manifest_path)
    for entry in manifest.get("scenes", []):
        if entry.get("scene_id") == scene_id:
            return int(entry.get("regen_count", {}).get(stage_name, 0))
    return 0


def increment_regen_count(scene_id: int, stage_name: str, manifest_path: Path) -> int:
    """Increment the regen count for scene_id at stage_name and persist to manifest.

    Creates the manifest or the scene entry if either is absent.
    Returns the new count after increment.
    """
    manifest = _load_manifest(manifest_path)
    entry = _find_or_create_scene(manifest, scene_id)
    regen_counts: dict = entry.setdefault("regen_count", {})
    new_count = int(regen_counts.get(stage_name, 0)) + 1
    regen_counts[stage_name] = new_count
    entry["regen_count"] = regen_counts
    _save_manifest(manifest_path, manifest)
    return new_count


def reset_regen_count(scene_id: int, stage_name: str, manifest_path: Path) -> None:
    """Reset regen count to 0 for scene_id at stage_name.

    Used by --force-scene to allow a bypassed regen without triggering the guard
    immediately on the next non-forced run.
    """
    manifest = _load_manifest(manifest_path)
    entry = _find_or_create_scene(manifest, scene_id)
    entry.setdefault("regen_count", {})[stage_name] = 0
    _save_manifest(manifest_path, manifest)


def check_regen_limit(
    scene_id: int,
    stage_name: str,
    manifest_path: Path,
    limit: int,
) -> tuple[bool, int]:
    """Check whether scene_id has reached the regen limit for stage_name.

    Args:
        scene_id:      The scene ID (integer, e.g. 17).
        stage_name:    The pipeline stage name (e.g. "video_gen").
        manifest_path: Absolute path to the stage's manifest.json.
        limit:         Maximum allowed regens (from config regen_guard.max_regen_per_scene).

    Returns:
        (True, current_count)  — under limit, safe to generate.
        (False, current_count) — limit reached, pipeline should pause.

    Callers are responsible for printing the decision prompt and returning a
    paused StageResult when this returns (False, count).
    """
    count = get_regen_count(scene_id, stage_name, manifest_path)
    return count < limit, count


def format_decision_prompt(scene_id: int, stage_name: str, count: int, limit: int) -> str:
    """Return the human-facing decision prompt when a regen limit is hit.

    This is the canonical text — stages call this rather than formatting inline.
    """
    return (
        f"[regen_guard] Scene {scene_id:02d} ({stage_name}) has hit the regen limit "
        f"({count}/{limit}).\n"
        f"  Options:\n"
        f"    (1) Force another regen — re-run with --force-scene {scene_id}\n"
        f"    (2) Accept current output — re-run without this scene in --smoke-scenes\n"
        f"    (3) Rewrite the prompt — edit storyboard.json motion_prompt and retry\n"
        f"Pipeline pausing. Exit code 0 (not an error — human decision required)."
    )
