"""pipeline/seed_images.py — Scene image generation via pluggable image backend.

Stage: seed_images
Reads:  project_dir/storyboard.json           — 41-scene storyboard (M3 output)
        brand_dir/character-sheet/turnaround.png  — canonical character lock image
        brand_dir/brand.json                  — aesthetic_prompts, avoid list, image_backend
        brand_dir/source-refs/                — optional extra seeds (if augment_with_source_refs=True)

Writes: project_dir/images/scene-{id:02d}.png — one PNG per scene
        project_dir/images/manifest.json       — per-scene cost/status log

Backend dispatch:
    brand.json["image_backend"] selects the generation backend (default: "openai").
    Available: "openai" (gpt-image-2), "imagen" (stub), "flux" (stub).
    Add new backends by implementing ImageBackend and registering in backends/image/registry.py.

Cost:   $0.35 / image (gpt-image-2 high quality).  41 scenes = $14.35 if all run.
        Always gate with config["seed_images.smoke_test_scenes"] = [1, 11, 19] for first run.

Per-scene resumability:
    If scene-{id:02d}.png exists AND manifest has a successful entry for that scene, skip it.
    This means a partial run (e.g. interrupted after scene 15) can be resumed safely.

is_complete() contract:
    Returns True only when ALL scenes in storyboard.json have a corresponding PNG in images/.
    Returns False if storyboard.json doesn't exist yet, or if any scene PNG is missing.
    The orchestrator can therefore safely skip this stage when all 41 images are present.

Moderation rejections:
    The image backend returns status="rejected" on content policy blocks.
    These are logged to the manifest as status="rejected" and the loop continues.
    the operator reviews the manifest and decides which scenes to retry with softened prompts.
    A rejection does NOT crash the stage.

Error handling:
    Per-scene errors are logged to the manifest as status="error" and the loop continues.
    The final StageResult status reflects overall success:
        "completed"  — all scenes have output files
        "partial"    — some scenes failed or were rejected (at least 1 succeeded)
        "failed"     — zero scenes succeeded
"""
from __future__ import annotations

import html as _html_mod
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backends.image.base import BackendError, ImageBackend
from backends.image.registry import get_image_backend
from pipeline.regen_guard import (
    check_regen_limit,
    format_decision_prompt,
    increment_regen_count,
    reset_regen_count,
)
from pipeline.stage import PipelineStage, StageResult


# ---------------------------------------------------------------------------
# SeedImagesStage
# ---------------------------------------------------------------------------


class SeedImagesStage(PipelineStage):
    """Generate one scene image per storyboard entry via a pluggable image backend.

    The artist's turnaround.png (character sheet) is the primary image seed for every
    scene. The model is prompted to maintain exact character likeness while applying
    the scene's visual direction. Additional source-refs augment character lock.

    Config keys:
        seed_images.size (str):
            Output image dimensions. Default "1536x1024" (3:2 landscape).
        seed_images.quality (str):
            Image quality tier (backend-specific). Default "high".
        seed_images.smoke_test_scenes (list[int] | None):
            If set, only generate these scene IDs. CRITICAL cost gate.
            Example: [1, 11, 19] — 3 images, ~$1.05.
            Leave unset (None) only when ready for the full 41-scene run.
        seed_images.augment_with_source_refs (bool):
            If True, append up to N source-ref PNGs from brand_dir/source-refs/
            as additional image seeds. Default True.
        seed_images.augment_count (int):
            Number of source-refs to include (default 3).
        seed_images.max_parallel (int):
            Number of parallel requests. Default 1 (serial). Parallelism is an
            optimization deferred to a later milestone.
    """

    name = "seed_images"
    inputs = ("storyboard.json",)
    outputs = ("images/", "images/manifest.json")

    def is_complete(self, project_dir: Path) -> bool:
        """Return True only when every scene in storyboard.json has an image file.

        This is stricter than the base class implementation (which just checks that
        the images/ directory and manifest.json exist). Partial runs are not complete.

        Returns False if storyboard.json is missing — the stage can't be considered
        done without knowing how many scenes to expect.
        """
        storyboard_path = project_dir / "storyboard.json"
        if not storyboard_path.exists():
            return False
        try:
            storyboard = json.loads(storyboard_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return False

        scenes = storyboard.get("scenes", [])
        if not scenes:
            return False

        images_dir = project_dir / "images"
        if not images_dir.exists():
            return False

        for scene in scenes:
            scene_id = scene["id"]
            out_path = images_dir / f"scene-{scene_id:02d}.png"
            if not out_path.exists() or out_path.stat().st_size == 0:
                return False

        return True

    def run(self, project_dir: Path, brand_dir: Path, config: dict) -> StageResult:
        """Generate scene images. Serial by default. Per-scene resumable."""
        if self.is_complete(project_dir):
            return StageResult(
                stage=self.name,
                status="skipped",
                outputs=list(self.outputs),
                duration_seconds=0.0,
            )

        t0 = time.monotonic()

        # --- load storyboard ---
        storyboard_path = project_dir / "storyboard.json"
        try:
            storyboard = json.loads(storyboard_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError) as exc:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=f"Could not load storyboard.json: {exc}",
            )

        scenes: list[dict[str, Any]] = storyboard.get("scenes", [])
        if not scenes:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error="storyboard.json contains no scenes.",
            )

        # --- load brand.json ---
        brand_path = brand_dir / "brand.json"
        try:
            brand = json.loads(brand_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError) as exc:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=f"Could not load brand.json: {exc}",
            )

        # --- resolve character sheet ---
        # Per-project sheet (Stage 3 output) takes precedence over brand-level sheet.
        # Brand-level sheet is HISTORICAL ONLY but retained for legacy production
        # backwards compatibility — any project that pre-dates Stage 3 still works.
        character_sheet_path = _resolve_character_sheet(project_dir, brand_dir)
        if character_sheet_path is None:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=(
                    "No character sheet found. "
                    f"Run character_sheet stage first (outputs to {project_dir / 'character-sheet' / 'turnaround.png'}). "
                    f"Legacy brand-level sheet also checked: {brand_dir / 'character-sheet' / 'turnaround.png'}."
                ),
            )

        # --- resolve settings sheet (A1) ---
        # Resolved once here as the "main" fallback for per-scene resolution (A2).
        # Per-scene sheet_id resolution happens inside the loop via
        # _resolve_settings_sheet_for_scene / _resolve_character_sheet_for_scene.
        # Not a hard failure — B-roll falls back to source-refs only if absent.
        settings_sheet_path = _resolve_settings_sheet(project_dir)

        # --- load config ---
        size: str = config.get("seed_images.size", "1536x1024")
        quality: str = config.get("seed_images.quality", "high")
        smoke_test_scenes: list[int] | None = config.get("seed_images.smoke_test_scenes", None)
        augment_with_refs: bool = config.get("seed_images.augment_with_source_refs", True)
        augment_count: int = int(config.get("seed_images.augment_count", 3))
        # Regen guard: max regens per scene before pausing for human decision.
        regen_limit: int = int(config.get("regen_guard.max_regen_per_scene", 3))
        # --force-scene <sid,sid,...> bypasses the regen guard for listed scene IDs only.
        force_scene_ids: set[int] = set(config.get("seed_images.force_scene_ids", []) or [])

        # --- instantiate image backend ---
        backend_name: str = brand.get("image_backend", "openai")
        try:
            backend: ImageBackend = get_image_backend(backend_name)
        except (ValueError, BackendError) as exc:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=f"Could not instantiate image backend {backend_name!r}: {exc}",
            )

        # --- source-ref seeds for tighter character lock ---
        extra_seed_paths: list[Path] = []
        if augment_with_refs:
            source_refs_dir = brand_dir / "source-refs"
            if source_refs_dir.exists():
                # Take up to N PNGs alphabetically — deterministic, cheap.
                # turnaround + N source-refs = N+1 total seeds.
                extra_seed_paths = sorted(source_refs_dir.glob("*.png"))[:augment_count]

        # --- ensure output directory ---
        images_dir = project_dir / "images"
        images_dir.mkdir(parents=True, exist_ok=True)

        # --- load existing manifest for resumability ---
        manifest_path = images_dir / "manifest.json"
        manifest = _load_manifest(manifest_path)

        already_done: set[int] = {
            entry["scene_id"]
            for entry in manifest.get("scenes", [])
            if entry.get("status") == "ok"
        }

        # --- filter scenes by smoke_test_scenes if set ---
        if smoke_test_scenes is not None:
            scenes_to_run = [s for s in scenes if s["id"] in smoke_test_scenes]
        else:
            scenes_to_run = scenes

        # --- counters ---
        n_generated = 0
        n_skipped = 0
        n_rejected = 0
        n_errored = 0
        total_cost = 0.0

        # Reference paths are now resolved per-scene (A2) via
        # _resolve_character_sheet_for_scene / _resolve_settings_sheet_for_scene.
        # The per-scene resolvers fall back to the main-sheet paths computed above,
        # so single-sheet projects are unaffected.

        # --- per-scene loop ---
        for scene in scenes_to_run:
            scene_id: int = scene["id"]
            out_path = images_dir / f"scene-{scene_id:02d}.png"

            # Resumability check: skip if file exists and manifest has a success entry
            if out_path.exists() and out_path.stat().st_size > 0 and scene_id in already_done:
                n_skipped += 1
                continue

            # --- regen guard ---
            # If --force-scene includes this scene, reset the count and bypass the check.
            if scene_id in force_scene_ids:
                reset_regen_count(scene_id, self.name, manifest_path)
            else:
                guard_ok, current_count = check_regen_limit(
                    scene_id, self.name, manifest_path, regen_limit
                )
                if not guard_ok:
                    prompt_text = format_decision_prompt(
                        scene_id, self.name, current_count, regen_limit
                    )
                    print(prompt_text, flush=True)
                    # Persist manifest before pausing so counts survive the stop.
                    _save_manifest(manifest_path, manifest)
                    return StageResult(
                        stage=self.name,
                        status="paused",
                        outputs=["images/", "images/manifest.json"],
                        duration_seconds=time.monotonic() - t0,
                        metadata={
                            "reason": "regen_limit_reached",
                            "scene_id": scene_id,
                            "regen_count": current_count,
                            "regen_limit": regen_limit,
                            "generated": n_generated,
                            "skipped": n_skipped,
                            "errored": n_errored,
                        },
                    )

            # character_lock defaults true for backwards compat (field absent on old storyboards).
            # A2: character_sheet_id and settings_sheet_id are resolved per-scene so
            # different scenes can reference different sheets. Falls back to the main
            # sheet (legacy turnaround.png / settings-sheet.png) when id == "main" or
            # when the named file doesn't exist.
            character_lock: bool = scene.get("character_lock", True)
            if character_lock:
                scene_char_sheet = _resolve_character_sheet_for_scene(
                    scene_id, scene, project_dir, brand_dir
                )
                if scene_char_sheet is None:
                    # Should not happen — outer check already validated main sheet exists.
                    # Defensive: fall back to the resolved main sheet.
                    scene_char_sheet = character_sheet_path
                reference_paths = [scene_char_sheet] + extra_seed_paths
            else:
                scene_settings_sheet = _resolve_settings_sheet_for_scene(
                    scene_id, scene, project_dir
                )
                if scene_settings_sheet is not None:
                    reference_paths = [scene_settings_sheet] + extra_seed_paths
                    env_anchor = scene_settings_sheet.name
                else:
                    reference_paths = extra_seed_paths
                    env_anchor = "source-refs only (no settings sheet)"
                print(
                    f"[seed_images] Scene {scene_id}: character_lock=false, "
                    f"B-roll using environment anchor: {env_anchor}",
                    flush=True,
                )

            prompt = _build_scene_prompt(scene, brand)

            # Delegate to backend — no API code in the stage
            result = backend.generate(
                prompt=prompt,
                references=reference_paths,
                size=size,
                quality=quality,
            )

            if result.status == "rejected":
                _append_manifest_entry(manifest, {
                    "scene_id": scene_id,
                    "output_path": str(out_path.relative_to(project_dir)),
                    "prompt": prompt,
                    "status": "rejected",
                    "rejection_reason": result.error,
                    "cost_usd": 0.0,
                    "timestamp": _now_iso(),
                    "backend": backend_name,
                })
                n_rejected += 1
                _save_manifest(manifest_path, manifest)
                continue

            if result.status == "error" or result.image_bytes is None:
                _append_manifest_entry(manifest, {
                    "scene_id": scene_id,
                    "output_path": str(out_path.relative_to(project_dir)),
                    "prompt": prompt,
                    "status": "error",
                    "error": result.error,
                    "cost_usd": 0.0,
                    "timestamp": _now_iso(),
                    "backend": backend_name,
                })
                n_errored += 1
                _save_manifest(manifest_path, manifest)
                continue

            # --- success: write image ---
            try:
                out_path.write_bytes(result.image_bytes)
            except OSError as exc:
                _append_manifest_entry(manifest, {
                    "scene_id": scene_id,
                    "output_path": str(out_path.relative_to(project_dir)),
                    "prompt": prompt,
                    "status": "error",
                    "error": f"Failed to write image to disk: {exc}",
                    "cost_usd": 0.0,
                    "timestamp": _now_iso(),
                    "backend": backend_name,
                })
                n_errored += 1
                _save_manifest(manifest_path, manifest)
                continue

            # Increment regen count on success so the guard tracks cumulative attempts.
            increment_regen_count(scene_id, self.name, manifest_path)

            seeds_used = [p.name for p in reference_paths]
            _append_manifest_entry(manifest, {
                "scene_id": scene_id,
                "output_path": str(out_path.relative_to(project_dir)),
                "prompt": prompt,
                "status": "ok",
                "cost_usd": result.cost_usd,
                "timestamp": _now_iso(),
                "seeds_used": seeds_used,
                "size": size,
                "quality": quality,
                "backend": backend_name,
                **result.metadata,
            })
            total_cost += result.cost_usd
            n_generated += 1
            already_done.add(scene_id)

            # Persist after every successful generation — crash-safe resumability
            _save_manifest(manifest_path, manifest)

        # --- final manifest write ---
        manifest["summary"] = {
            "generated": n_generated,
            "skipped": n_skipped,
            "rejected": n_rejected,
            "errored": n_errored,
            "total_cost_usd": round(total_cost, 4),
            "backend": backend_name,
        }
        _save_manifest(manifest_path, manifest)

        # --- generate storyboard HTML (approval gate viewer) ---
        # Failures are non-fatal — a missing HTML doesn't block video_gen.
        try:
            _write_storyboard_html(project_dir, storyboard)
        except Exception as _html_exc:  # noqa: BLE001
            print(
                f"[seed_images] WARNING: could not write storyboard.html: {_html_exc}",
                flush=True,
            )

        # --- determine overall status ---
        total_attempted = n_generated + n_rejected + n_errored
        if n_generated == 0 and total_attempted > 0:
            overall_status = "failed"
        elif n_generated == 0 and total_attempted == 0:
            # Happens when smoke_test_scenes=[] or all scenes already done
            overall_status = "completed"
        elif n_rejected > 0 or n_errored > 0:
            overall_status = "partial"
        else:
            overall_status = "completed"

        return StageResult(
            stage=self.name,
            status=overall_status,
            outputs=["images/", "images/manifest.json", "storyboard.html"],
            duration_seconds=time.monotonic() - t0,
            cost_usd=total_cost,
            metadata={
                "generated": n_generated,
                "skipped": n_skipped,
                "rejected": n_rejected,
                "errored": n_errored,
                "total_cost_usd": round(total_cost, 4),
                "backend": backend_name,
            },
        )


# ---------------------------------------------------------------------------
# Sheet resolution helpers
# ---------------------------------------------------------------------------


def _resolve_settings_sheet(project_dir: Path) -> Path | None:
    """Return the settings sheet path if it exists, or None.

    The settings sheet is always per-project (Stage 2a output). There is no
    brand-level fallback — it is generated fresh for each song.

    Returns None on projects pre-dating A1 (no settings sheet generated yet).
    A None return is not an error: B-roll scenes fall back to source-refs only.
    """
    sheet = project_dir / "settings-sheet" / "settings-sheet.png"
    if sheet.exists() and sheet.stat().st_size > 0:
        return sheet
    return None


def _resolve_character_sheet(project_dir: Path, brand_dir: Path) -> Path | None:
    """Return the best available character sheet path, or None if neither exists.

    Priority:
        1. projects/<song>/character-sheet/turnaround.png  — per-project (Stage 3 output)
        2. brands/<artist>/character-sheet/turnaround.png  — historical / legacy production

    The brand-level fallback ensures that projects created before Stage 3 (e.g.
    early productions) continue to work without re-running the character sheet stage.
    """
    per_project = project_dir / "character-sheet" / "turnaround.png"
    if per_project.exists() and per_project.stat().st_size > 0:
        return per_project

    brand_level = brand_dir / "character-sheet" / "turnaround.png"
    if brand_level.exists() and brand_level.stat().st_size > 0:
        return brand_level

    return None


def _resolve_character_sheet_for_scene(
    scene_id: int,
    scene: dict,
    project_dir: Path,
    brand_dir: Path,
) -> Path | None:
    """Resolve the character sheet for a single scene (A2 — per-scene multi-sheet).

    Resolution order:
        1. If scene["character_sheet_id"] == "main" (or absent): delegate to
           _resolve_character_sheet for legacy path.
        2. Otherwise look for projects/<song>/character_sheets/<id>.png.
        3. If the named file doesn't exist: fall back to _resolve_character_sheet
           and log a warning. Never silently return None for character scenes.
    """
    sheet_id: str = scene.get("character_sheet_id", "main")
    if sheet_id == "main":
        return _resolve_character_sheet(project_dir, brand_dir)

    multi = project_dir / "character_sheets" / f"{sheet_id}.png"
    if multi.exists() and multi.stat().st_size > 0:
        return multi

    # Named sheet not found — fall back to main so generation can still proceed.
    print(
        f"[seed_images] Scene {scene_id}: character_sheet_id={sheet_id!r} not found at "
        f"{multi}; falling back to main sheet.",
        flush=True,
    )
    return _resolve_character_sheet(project_dir, brand_dir)


def _resolve_settings_sheet_for_scene(
    scene_id: int,
    scene: dict,
    project_dir: Path,
) -> Path | None:
    """Resolve the settings sheet for a single scene (A2 — per-scene multi-sheet).

    Resolution order:
        1. If scene["settings_sheet_id"] == "main" (or absent): delegate to
           _resolve_settings_sheet for legacy path.
        2. Otherwise look for projects/<song>/settings_sheets/<id>.png.
        3. If the named file doesn't exist: fall back to _resolve_settings_sheet.
           Returns None if neither exists (pre-A1 project; not a hard failure).
    """
    sheet_id: str = scene.get("settings_sheet_id", "main")
    if sheet_id == "main":
        return _resolve_settings_sheet(project_dir)

    multi = project_dir / "settings_sheets" / f"{sheet_id}.png"
    if multi.exists() and multi.stat().st_size > 0:
        return multi

    # Named sheet not found — fall back to main.
    print(
        f"[seed_images] Scene {scene_id}: settings_sheet_id={sheet_id!r} not found at "
        f"{multi}; falling back to main sheet.",
        flush=True,
    )
    return _resolve_settings_sheet(project_dir)


# ---------------------------------------------------------------------------
# Prompt composition
# ---------------------------------------------------------------------------


def _build_scene_prompt(scene: dict[str, Any], brand: dict[str, Any]) -> str:
    """Compose the full generation prompt for one scene.

    Structure (character_lock=True):
        SCENE: {seed_prompt}
        STYLE: {aesthetic scene/color_grade/texture}
        CHARACTER: match the reference image exactly
        AVOID: {brand avoid list}

    Structure (character_lock=False — B-roll / abstract):
        SCENE: {seed_prompt}
        STYLE: {aesthetic scene/color_grade/texture}
        AVOID: {brand avoid list}

    The CHARACTER block is OMITTED for character_lock=False scenes.
    Portrait reference seeds are also withheld at the call site (run()) for these scenes.
    This prevents gpt-image-2 from hallucinating the character into pure-environment shots.

    This is prompt logic — NOT backend logic. It belongs in the stage.
    """
    # character_lock defaults True for backwards compat (field absent on old storyboards)
    character_lock: bool = scene.get("character_lock", True)

    aesthetic = brand.get("aesthetic_prompts", {})
    avoid_items: list[str] = brand.get("avoid", [])

    style_parts = [
        aesthetic.get("scene", ""),
        aesthetic.get("color_grade", ""),
        aesthetic.get("texture", ""),
    ]
    style_str = ", ".join(p for p in style_parts if p)

    avoid_str = " | ".join(avoid_items) if avoid_items else "none"

    if character_lock:
        character_block = (
            "CHARACTER: Match the character shown in the reference image exactly. "
            "Same face, same likeness, same hair, same skin tone. "
            "Fine-art portrait subject.\n\n"
        )
    else:
        # B-roll / abstract scene — no character instruction, no portrait reference seeds.
        # The scene's seed_prompt should already contain explicit "no person" negatives
        # as a belt-and-suspenders backstop.
        character_block = ""

    return (
        f"SCENE: {scene['seed_prompt']}\n\n"
        f"STYLE: {style_str}\n\n"
        f"{character_block}"
        f"AVOID: {avoid_str}"
    )


# ---------------------------------------------------------------------------
# Manifest helpers
# ---------------------------------------------------------------------------


def _load_manifest(path: Path) -> dict:
    """Load manifest — dedup on load via pipeline.manifest.load_manifest.

    Returns the legacy list-dict format {"scenes": [...], "summary": {...}} so
    calling code does not need to change.  Duplicate scene_ids are resolved to
    the last entry (B1 fix).
    """
    from pipeline.manifest import load_manifest as _canon_load, _scene_key as _sk
    scenes_by_id = _canon_load(path)
    result: dict = {"scenes": list(scenes_by_id.values())}
    # Preserve any existing top-level summary key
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


def _append_manifest_entry(manifest: dict, entry: dict) -> None:
    """Upsert by scene_id — prevents duplicates (B1 fix replaces append semantics)."""
    from pipeline.manifest import _scene_key as _sk
    try:
        sid = _sk(entry)
    except (KeyError, TypeError, ValueError):
        # No valid ID — fall back to append so bad entries don't silently disappear
        manifest.setdefault("scenes", []).append(entry)
        return
    for i, existing in enumerate(manifest.setdefault("scenes", [])):
        try:
            if _sk(existing) == sid:
                manifest["scenes"][i] = entry
                return
        except (KeyError, TypeError, ValueError):
            continue
    manifest["scenes"].append(entry)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Storyboard HTML generation
# ---------------------------------------------------------------------------

# Shot-type → CSS border-color (dark-aesthetic palette; reusable for any dark-aesthetic artist)
_SHOT_TYPE_COLORS: dict[str, str] = {
    "NARRATIVE": "#7a8aa8",    # muted blue
    "PERFORMANCE": "#7a1a38",  # wine / deep crimson
    "ATMOSPHERE": "#3a2a5a",   # deep violet
    "TRANSITION": "#5a5560",   # neutral grey
}

_SHOT_TYPE_DEFAULT_COLOR = "#5a5560"


def _write_storyboard_html(project_dir: Path, storyboard: dict) -> None:
    """Generate a dark-theme HTML storyboard viewer and write it to project_dir/storyboard.html.

    The viewer shows all scenes in a responsive grid. Each card includes the scene image
    (lazy-loaded), scene ID, shot_type, lyric anchor text + timestamps, framing description,
    and a visual status badge indicating whether the PNG exists on disk.

    The footer instructs the principal to create `storyboard.approved` to unlock video_gen.

    Args:
        project_dir: Absolute path to the project directory.
        storyboard:  Parsed storyboard dict (from storyboard.json).
    """
    scenes: list[dict] = storyboard.get("scenes", [])
    artist: str = storyboard.get("brand", "Unknown Artist")
    track: str = storyboard.get("track", "Unknown Track")
    scene_count: int = storyboard.get("scene_count", len(scenes))
    duration: float = storyboard.get("duration_seconds", 0.0)
    tempo: float = storyboard.get("tempo_bpm", 0.0)

    images_dir = project_dir / "images"

    cards_html = ""
    for scene in scenes:
        sid: int = scene.get("id", 0)
        shot_type: str = scene.get("shot_type", "UNKNOWN").upper()
        framing: str = scene.get("framing", "")
        lyric_anchor: dict = scene.get("lyric_anchor", {})
        lyric_text: str = lyric_anchor.get("text", "")
        start_s: float = lyric_anchor.get("start", 0.0)
        end_s: float = lyric_anchor.get("end", 0.0)

        img_path = images_dir / f"scene-{sid:02d}.png"
        img_exists = img_path.exists() and img_path.stat().st_size > 0

        border_color = _SHOT_TYPE_COLORS.get(shot_type, _SHOT_TYPE_DEFAULT_COLOR)
        status_char = "&#10003;" if img_exists else "&#10007;"  # ✓ or ✗
        status_class = "badge-ok" if img_exists else "badge-missing"

        e = _html_mod.escape

        cards_html += f"""\
<div class="scene" style="border-left:3px solid {border_color}">
<img src="images/scene-{sid:02d}.png" loading="lazy" alt="Scene {sid:02d}">
<div class="body">
<div class="scene-header">
  <span class="id">SCENE {sid:02d} &middot; {e(shot_type)}</span>
  <span class="badge {status_class}">{status_char}</span>
</div>
<div class="lyric">&ldquo;{e(lyric_text)}&rdquo;</div>
<div class="time">{start_s:.1f}s &ndash; {end_s:.1f}s</div>
<div class="framing">{e(framing)}</div>
</div></div>
"""

    html = f"""\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_html_mod.escape(artist)} &mdash; {_html_mod.escape(track)} Storyboard</title>
<style>
*,*::before,*::after{{box-sizing:border-box}}
body{{background:#0a0608;color:#e8d8d0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;margin:0;padding:24px 28px 48px}}
h1{{margin:0 0 6px;font-weight:300;letter-spacing:.06em;font-size:22px}}
.meta{{color:#7a8aa8;font-size:13px;margin-bottom:32px;letter-spacing:.02em}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(360px,1fr));gap:22px}}
.scene{{background:#120a12;border:1px solid #221a22;border-radius:6px;overflow:hidden}}
.scene img{{width:100%;display:block;background:#0d0810;min-height:80px;object-fit:cover}}
.body{{padding:13px 14px 14px}}
.scene-header{{display:flex;align-items:center;justify-content:space-between;margin-bottom:6px}}
.id{{color:#7a8aa8;font-size:11px;letter-spacing:.1em;font-weight:600;font-family:ui-monospace,'Cascadia Code',Menlo,monospace}}
.badge{{font-size:12px;font-weight:700;width:20px;height:20px;display:flex;align-items:center;justify-content:center;border-radius:3px;flex-shrink:0}}
.badge-ok{{background:#1a2e1a;color:#5db85d}}
.badge-missing{{background:#2e1a1a;color:#b85d5d}}
.lyric{{color:#e8d8d0;font-style:italic;font-size:14px;line-height:1.45;margin:0 0 8px;min-height:32px}}
.time{{color:#5a5560;font-size:11px;margin-bottom:7px;font-family:ui-monospace,'Cascadia Code',Menlo,monospace}}
.framing{{color:#a8a5b0;font-size:12px;line-height:1.5}}
footer{{margin-top:48px;padding:22px 24px;background:#120a12;border:1px solid #2a1a2a;border-radius:6px;color:#a898b0;font-size:13px;line-height:1.7}}
footer code{{background:#1e0e1e;padding:2px 7px;border-radius:3px;font-size:12px;color:#d8b8d8;font-family:ui-monospace,'Cascadia Code',Menlo,monospace}}
footer .instruction{{color:#e8d8d0;font-weight:500;margin-bottom:8px}}
</style>
</head>
<body>
<h1>{_html_mod.escape(artist)} &mdash; {_html_mod.escape(track)}</h1>
<div class="meta">{scene_count} scenes &middot; {duration:.1f}s @ {tempo:.1f} BPM</div>
<div class="grid">
{cards_html}</div>
<footer>
<div class="instruction">Storyboard Approval Gate</div>
Review all scenes above. Flag bad ones for regen: delete the PNG, edit <code>storyboard.json</code> seed_prompt, re-run <code>python cli/run.py &lt;project&gt; --stages images</code>.<br>
When satisfied, approve this storyboard to unlock video generation:<br><br>
<code>touch {_html_mod.escape(str(project_dir))}/storyboard.approved</code>
</footer>
</body>
</html>
"""

    out_path = project_dir / "storyboard.html"
    out_path.write_text(html, encoding="utf-8")
