"""pipeline/manifest.py — Canonical manifest I/O for all pipeline stages.

Single source of truth for reading and writing manifest.json files.  Replaces
the three copies of _load_manifest/_save_manifest that lived inline in
seed_images.py, video_gen.py, and regen_guard.py.

Schema on disk::

    {
      "scenes": [
        {"id": 5, ...scene fields...},
        ...
      ],
      "summary": {...}   # optional, written by each stage at the end
    }

Note: older manifests (written by seed_images/video_gen before this module)
used "scene_id" as the key field instead of "id".  load_manifest() transparently
normalises both forms: a scene dict is keyed by whichever of "id" or "scene_id"
is present (int coercion applied).  The last entry wins when duplicates exist.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import warnings
from pathlib import Path

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _scene_key(scene: dict) -> int:
    """Return the integer scene ID regardless of whether the dict uses 'id' or 'scene_id'."""
    if "id" in scene:
        return int(scene["id"])
    if "scene_id" in scene:
        return int(scene["scene_id"])
    raise KeyError(f"Scene dict has neither 'id' nor 'scene_id': {scene!r}")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def load_manifest(manifest_path: Path) -> dict[int, dict]:
    """Load manifest.json and return a dict keyed by scene ID.

    If the file does not exist, returns an empty dict.
    If duplicates exist (legacy data from append-on-write bug), the LAST entry
    wins (newer = correct) and a WARNING is emitted per duplicated scene.

    Args:
        manifest_path: Absolute path to manifest.json.

    Returns:
        Dict mapping scene_id (int) → scene_dict.  The top-level "summary"
        key is NOT included in the returned dict — it is a side-channel stored
        on disk only.  See save_manifest() for how summary is preserved.
    """
    if not manifest_path.exists():
        return {}

    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        log.warning("manifest: could not read %s (%s) — returning empty", manifest_path, exc)
        return {}

    scenes_by_id: dict[int, dict] = {}
    for scene in raw.get("scenes", []):
        try:
            sid = _scene_key(scene)
        except (KeyError, TypeError, ValueError) as exc:
            log.warning("manifest: skipping scene with bad id field: %s (%s)", scene, exc)
            continue

        if sid in scenes_by_id:
            warnings.warn(
                f"manifest: duplicate scene_id={sid} in {manifest_path} — last entry wins (legacy data)",
                stacklevel=2,
            )
            log.warning("manifest: duplicate scene_id=%d in %s — last entry wins", sid, manifest_path)

        scenes_by_id[sid] = scene

    return scenes_by_id


def save_manifest(
    manifest_path: Path,
    scenes_by_id: dict[int, dict],
    summary: dict | None = None,
) -> None:
    """Write manifest.json atomically (tmpfile + os.replace).

    Args:
        manifest_path: Absolute path to manifest.json.
        scenes_by_id:  Dict mapping scene_id → scene_dict (as returned by load_manifest).
        summary:       Optional top-level summary dict.  If None, any existing summary
                       on disk is NOT preserved (caller should read it first if needed).

    The scenes list is sorted by scene ID for human readability.
    """
    scenes_sorted = sorted(scenes_by_id.values(), key=_scene_key)
    payload: dict = {"scenes": scenes_sorted}
    if summary is not None:
        payload["summary"] = summary

    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    # Atomic write: write to sibling tmpfile then os.replace (POSIX-atomic on same fs)
    fd, tmp_path = tempfile.mkstemp(
        dir=str(manifest_path.parent),
        prefix=".manifest_tmp_",
        suffix=".json",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
        os.replace(tmp_path, str(manifest_path))
    except Exception:
        # Clean up the tmpfile on failure so we don't litter
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def upsert_scene(manifest_path: Path, scene: dict) -> None:
    """Convenience: load → update one scene by id → save.

    The 'id' or 'scene_id' key must be present in `scene`.

    This is the correct way for a stage to write a single scene result without
    risking duplicate entries.  Existing summary on disk is preserved by
    loading the full manifest file first.
    """
    sid = _scene_key(scene)

    # Load existing scenes
    scenes_by_id = load_manifest(manifest_path)
    scenes_by_id[sid] = scene

    # Preserve existing summary if present
    summary: dict | None = None
    if manifest_path.exists():
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
            summary = raw.get("summary")
        except (json.JSONDecodeError, OSError):
            pass

    save_manifest(manifest_path, scenes_by_id, summary=summary)
