"""pipeline/video_gen.py — Scene video generation via pluggable video backend.

Stage: video_gen
Reads:  project_dir/storyboard.json          — 41-scene storyboard
        project_dir/images/scene-{id:02d}.png — seed images from seed_images stage
        brand_dir/brand.json                  — video_backend, source-refs

Writes: project_dir/clips/scene-{id:02d}.mp4 — one MP4 clip per scene
        project_dir/clips/manifest.json        — per-scene cost/status log

Backend dispatch:
    brand.json["video_backend"] selects the generation backend (default: "veo_direct").
    Available: "veo_direct" (Google Veo 3.1 direct API), "runway" (Runway Gen-4, multi-image lock).
    Add new backends by implementing VideoBackend and registering in backends/video/registry.py.

Runway character lock:
    When video_backend="runway", the stage passes:
        references = [turnaround_path] + source_refs[:3]
    to backend.generate_scene(). Runway sends these as API-level reference images,
    locking character identity at the video API level — not just through image priming.

Cost:
    veo_direct:  ~$0.40 / clip (8s × $0.05/s, estimate — verify with Google billing)
    runway:      ~$0.375 / clip (5s × gen4_turbo, estimate — verify with Runway billing)
    41 scenes = ~$16.40 (veo) or ~$15.40 (runway) if all run.
    Always gate with config["video_gen.smoke_test_scenes"] = [1, 11, 19] for first run.

Per-scene resumability:
    If clips/scene-{id:02d}.mp4 exists AND manifest has a successful entry, skip.

Rate-limit retry (stage-level, applies to all backends):
    Submit errors matching "429" or "RESOURCE_EXHAUSTED" trigger a backoff cascade:
    [30, 60, 120, 240] seconds. This keeps the retry logic backend-agnostic.

is_complete() contract:
    Returns True only when every scene in storyboard.json has a corresponding MP4 in clips/.
    Returns False if storyboard.json is missing or any scene MP4 is absent.
"""
from __future__ import annotations

import html as _html_mod
import json
import time
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backends.video.base import BackendError, VideoBackend
from backends.video.registry import get_video_backend
from backends.video.runway import RunwayVideoBackend
from pipeline.regen_guard import (
    check_regen_limit,
    format_decision_prompt,
    increment_regen_count,
    reset_regen_count,
)
from pipeline.stage import PipelineStage, StageResult

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Poll config defaults (for backends that need stage-level polling; veo_direct handles internally)
_DEFAULT_POLL_INTERVAL = 10
_MAX_POLL_SECONDS = 600

# 429 retry backoff — shared across all backends
_RATE_LIMIT_BACKOFFS = [30, 60, 120, 240]  # cumulative ~7.5 min max wait per scene

# Source-refs used for Runway character lock (stage picks these from brand_dir)
_MAX_SOURCE_REFS_FOR_VIDEO = 3

# Runway/Veo promptText hard limit (verified empirically 2026-05-26: HTTP 400 "too_big maximum 1000")
_MOTION_PROMPT_MAX_CHARS = 1000


# ---------------------------------------------------------------------------
# VideoGenStage
# ---------------------------------------------------------------------------


class VideoGenStage(PipelineStage):
    """Generate one video clip per storyboard scene via a pluggable video backend.

    Each scene's PNG (from seed_images stage) is the image input. The scene's
    motion_prompt drives the video direction. Output is an MP4 clip.

    Config keys:
        video_gen.resolution (str):
            Output resolution key. "720p" (default) or "1080p".
        video_gen.duration_seconds (int):
            Clip duration in seconds. Default 8.
            Note: backends may snap this to their allowed values (Runway: 5 or 10).
        video_gen.smoke_test_scenes (list[int] | None):
            If set, only generate these scene IDs. CRITICAL cost gate.
        video_gen.max_parallel (int):
            Default 1 (serial). Parallelism deferred to a later milestone.
        video_gen.poll_interval_seconds (int):
            Polling interval for async backends. Default 10.
    """

    name = "video_gen"
    inputs = ("storyboard.json", "images/")
    outputs = ("clips/", "clips/manifest.json")

    def is_complete(self, project_dir: Path) -> bool:
        """Return True only when every scene in storyboard.json has a clip file."""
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

        clips_dir = project_dir / "clips"
        if not clips_dir.exists():
            return False

        for scene in scenes:
            scene_id = scene["id"]
            clip_path = clips_dir / f"scene-{scene_id:02d}.mp4"
            if not clip_path.exists() or clip_path.stat().st_size == 0:
                return False

        return True

    def run(self, project_dir: Path, brand_dir: Path, config: dict) -> StageResult:
        """Generate video clips from scene images. Serial, per-scene resumable."""
        if self.is_complete(project_dir):
            return StageResult(
                stage=self.name,
                status="skipped",
                outputs=list(self.outputs),
                duration_seconds=0.0,
            )

        # --- storyboard approval gate ---
        # Require principal sign-off before spending ~$16 on video generation.
        # Approval is signalled by the existence of project_dir/storyboard.approved.
        approval_sentinel = project_dir / "storyboard.approved"
        if not approval_sentinel.exists():
            storyboard_html = project_dir / "storyboard.html"
            html_hint = (
                str(storyboard_html) if storyboard_html.exists()
                else str(project_dir / "storyboard.html") + " (run seed_images first)"
            )
            return StageResult(
                stage=self.name,
                status="paused",
                outputs=[],
                duration_seconds=0.0,
                metadata={
                    "reason": "awaiting_storyboard_approval",
                    "storyboard_html": html_hint,
                    "instructions": (
                        f"Review {html_hint}. "
                        f"To approve, create the sentinel: "
                        f"`touch {approval_sentinel}` "
                        f"then re-run the pipeline."
                    ),
                },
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

        # --- load config ---
        resolution_key: str = config.get("video_gen.resolution", "720p")
        duration_seconds: int = int(config.get("video_gen.duration_seconds", 8))
        smoke_test_scenes: list[int] | None = config.get("video_gen.smoke_test_scenes", None)
        # Regen guard: max regens per scene before pausing for human decision.
        regen_limit: int = int(config.get("regen_guard.max_regen_per_scene", 3))
        # --force-scene <sid,sid,...> bypasses the regen guard for listed scene IDs only.
        force_scene_ids: set[int] = set(config.get("video_gen.force_scene_ids", []) or [])

        # --- instantiate video backend ---
        backend_name: str = brand.get("video_backend", "veo_direct")
        try:
            backend: VideoBackend = get_video_backend(backend_name)
        except (ValueError, BackendError) as exc:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=f"Could not instantiate video backend {backend_name!r}: {exc}",
            )

        # --- build reference image list for character lock ---
        # Turnaround is always index 0. Source-refs follow (up to _MAX_SOURCE_REFS_FOR_VIDEO).
        # These are passed to backend.generate_scene() — Runway uses them as API-level refs.
        #
        # Per-project sheet (Stage 3 output) takes precedence over brand-level sheet.
        # Brand-level fallback preserves legacy-production backwards compatibility.
        turnaround_path = _resolve_character_sheet(project_dir, brand_dir)
        reference_paths: list[Path] = []
        if turnaround_path is not None:
            reference_paths.append(turnaround_path)
        source_refs_dir = brand_dir / "source-refs"
        if source_refs_dir.exists():
            source_refs = sorted(source_refs_dir.glob("*.png"))[:_MAX_SOURCE_REFS_FOR_VIDEO]
            reference_paths.extend(source_refs)

        # --- verify scene images exist ---
        images_dir = project_dir / "images"
        if not images_dir.exists():
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error="images/ directory not found. Run seed_images stage first.",
            )

        if smoke_test_scenes is not None:
            scenes_needing_images = [s for s in scenes if s["id"] in smoke_test_scenes]
        else:
            scenes_needing_images = scenes

        missing_images: list[str] = []
        for scene in scenes_needing_images:
            sid = scene["id"]
            img_path = images_dir / f"scene-{sid:02d}.png"
            if not img_path.exists():
                missing_images.append(f"scene-{sid:02d}.png")

        if missing_images:
            missing_str = ", ".join(missing_images[:10])
            suffix = f" (and {len(missing_images) - 10} more)" if len(missing_images) > 10 else ""
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=f"Missing images: {missing_str}{suffix}. Run seed_images first.",
            )

        # --- pre-flight motion_prompt length validation (Runway limit = 1000 chars) ---
        over_limit: list[tuple[int, int]] = []
        for scene in scenes_needing_images:
            sid = scene["id"]
            mp = scene.get("motion_prompt", "") or ""
            if len(mp) > _MOTION_PROMPT_MAX_CHARS:
                over_limit.append((sid, len(mp)))
        if over_limit:
            details = ", ".join(f"scene-{sid:02d} ({n} chars)" for sid, n in over_limit[:10])
            suffix = f" (and {len(over_limit) - 10} more)" if len(over_limit) > 10 else ""
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=(
                    f"motion_prompt exceeds Runway/Veo {_MOTION_PROMPT_MAX_CHARS}-char limit: "
                    f"{details}{suffix}. Compress before re-running."
                ),
            )

        # --- ensure clips directory ---
        clips_dir = project_dir / "clips"
        clips_dir.mkdir(parents=True, exist_ok=True)

        # --- load existing manifest ---
        manifest_path = clips_dir / "manifest.json"
        manifest = _load_manifest(manifest_path)

        already_done: set[int] = {
            entry["scene_id"]
            for entry in manifest.get("scenes", [])
            if entry.get("status") == "ok"
        }

        # --- filter by smoke_test_scenes ---
        if smoke_test_scenes is not None:
            scenes_to_run = [s for s in scenes if s["id"] in smoke_test_scenes]
        else:
            scenes_to_run = scenes

        # --- counters ---
        n_generated = 0
        n_skipped = 0
        n_errored = 0
        total_cost = 0.0

        # --- per-scene loop ---
        for scene in scenes_to_run:
            scene_id: int = scene["id"]
            motion_prompt: str = scene.get("motion_prompt", "")
            clip_path = clips_dir / f"scene-{scene_id:02d}.mp4"
            img_path = images_dir / f"scene-{scene_id:02d}.png"

            # Resumability
            if clip_path.exists() and clip_path.stat().st_size > 0 and scene_id in already_done:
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
                        outputs=["clips/", "clips/manifest.json"],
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

            # P0.2 — per-scene keyframe_lock wiring.
            # If the scene declares keyframe_lock=True AND the backend is Runway,
            # instantiate a per-scene RunwayVideoBackend with the flag set.
            # The shared `backend` instance is used for all other cases.
            #
            # Priority rules:
            #   - Global constructor True (e.g. get_video_backend("runway", keyframe_lock=True))
            #     already baked into `backend._keyframe_lock` — per-scene False doesn't override it.
            #   - Per-scene True always gets a keyframe_lock=True instance regardless of global.
            #   - Per-scene False (or absent) uses the shared backend (preserving global).
            scene_keyframe_lock: bool = bool(scene.get("keyframe_lock", False))
            scene_backend: VideoBackend = backend
            if scene_keyframe_lock and isinstance(backend, RunwayVideoBackend):
                # Global flag already True: shared backend is sufficient — avoid double-instantiation
                if not backend._keyframe_lock:
                    scene_backend = RunwayVideoBackend(
                        api_key=backend._api_key,
                        model=backend._model,
                        timeout=backend._timeout,
                        keyframe_lock=True,
                    )

            # --- 429 rate-limit retry loop (stage-level, backend-agnostic) ---
            result = None
            last_error: str = ""
            for attempt_idx in range(len(_RATE_LIMIT_BACKOFFS) + 1):
                try:
                    result = scene_backend.generate_scene(
                        image_path=img_path,
                        prompt=motion_prompt,
                        references=reference_paths,
                        duration=duration_seconds,
                        resolution=resolution_key,
                        output_dir=clips_dir,
                        scene_id=scene_id,
                    )
                    last_error = result.error or ""
                    # Detect rate limit inside a returned error (some backends return
                    # status="error" instead of raising for 429s)
                    is_rate_limit = (
                        result.status == "error"
                        and ("429" in last_error or "RESOURCE_EXHAUSTED" in last_error)
                    )
                    if is_rate_limit and attempt_idx < len(_RATE_LIMIT_BACKOFFS):
                        wait_s = _RATE_LIMIT_BACKOFFS[attempt_idx]
                        print(
                            f"  scene {scene_id}: rate limit, sleeping {wait_s}s then retry"
                            f" ({attempt_idx + 1}/{len(_RATE_LIMIT_BACKOFFS)})",
                            flush=True,
                        )
                        time.sleep(wait_s)
                        result = None
                        continue
                    break
                except Exception as exc:  # noqa: BLE001
                    last_error = str(exc)
                    is_rate_limit = "HTTP 429" in last_error or "RESOURCE_EXHAUSTED" in last_error
                    if is_rate_limit and attempt_idx < len(_RATE_LIMIT_BACKOFFS):
                        wait_s = _RATE_LIMIT_BACKOFFS[attempt_idx]
                        print(
                            f"  scene {scene_id}: rate limit (exc), sleeping {wait_s}s then retry"
                            f" ({attempt_idx + 1}/{len(_RATE_LIMIT_BACKOFFS)})",
                            flush=True,
                        )
                        time.sleep(wait_s)
                        continue
                    result = None
                    break

            if result is None or result.status == "error":
                err_msg = (result.error if result is not None else last_error) or "unknown error"
                _append_manifest_entry(manifest, {
                    "scene_id": scene_id,
                    "output_path": str(clip_path.relative_to(project_dir)),
                    "motion_prompt": motion_prompt,
                    "status": "error",
                    "error": f"Generate failed: {err_msg}",
                    "cost_usd": 0.0,
                    "timestamp": _now_iso(),
                    "backend": backend_name,
                })
                n_errored += 1
                _save_manifest(manifest_path, manifest)
                continue

            # Inter-scene throttle — modest pause helps stay under per-minute quota.
            # Applies to all backends. Each successful call often has its own wait
            # (Veo polls for ~60-90s; Runway waits internally), but the throttle
            # covers the fast-fail safety-filter case.
            time.sleep(8)

            # Increment regen count on success so the guard tracks cumulative attempts.
            increment_regen_count(scene_id, self.name, manifest_path)

            # Success
            _append_manifest_entry(manifest, {
                "scene_id": scene_id,
                "output_path": str(clip_path.relative_to(project_dir)),
                "motion_prompt": motion_prompt,
                "status": "ok",
                "cost_usd": result.cost_usd,
                "timestamp": _now_iso(),
                "backend": backend_name,
                "video_path": str(result.video_path) if result.video_path else None,
                **result.metadata,
            })
            total_cost += result.cost_usd
            n_generated += 1
            already_done.add(scene_id)
            _save_manifest(manifest_path, manifest)

        # --- final manifest ---
        manifest["summary"] = {
            "generated": n_generated,
            "skipped": n_skipped,
            "errored": n_errored,
            "total_cost_usd": round(total_cost, 4),
            "backend": backend_name,
        }
        _save_manifest(manifest_path, manifest)

        # --- generate clips HTML (approval gate viewer) ---
        # Failures are non-fatal — a missing HTML doesn't block compose.
        try:
            html_path = _write_clips_html(project_dir, storyboard, manifest, total_cost)
            webbrowser.open(html_path.as_uri())
        except Exception as _html_exc:  # noqa: BLE001
            print(
                f"[video_gen] WARNING: could not write clips.html: {_html_exc}",
                flush=True,
            )

        # --- overall status ---
        total_attempted = n_generated + n_errored
        if n_generated == 0 and total_attempted > 0:
            overall_status = "failed"
        elif n_generated == 0 and total_attempted == 0:
            overall_status = "completed"
        elif n_errored > 0:
            overall_status = "partial"
        else:
            overall_status = "completed"

        return StageResult(
            stage=self.name,
            status=overall_status,
            outputs=["clips/", "clips/manifest.json", "clips.html"],
            duration_seconds=time.monotonic() - t0,
            cost_usd=total_cost,
            metadata={
                "generated": n_generated,
                "skipped": n_skipped,
                "errored": n_errored,
                "total_cost_usd": round(total_cost, 4),
                "backend": backend_name,
            },
        )


# ---------------------------------------------------------------------------
# Character sheet resolution
# ---------------------------------------------------------------------------


def _resolve_character_sheet(project_dir: Path, brand_dir: Path) -> Path | None:
    """Return the best available character sheet path, or None if neither exists.

    Priority:
        1. projects/<song>/character-sheet/turnaround.png  — per-project (Stage 3 output)
        2. brands/<artist>/character-sheet/turnaround.png  — historical / legacy production

    The brand-level fallback ensures that early productions and any project predating
    Stage 3 continue to work without re-running the character sheet stage.
    """
    per_project = project_dir / "character-sheet" / "turnaround.png"
    if per_project.exists() and per_project.stat().st_size > 0:
        return per_project

    brand_level = brand_dir / "character-sheet" / "turnaround.png"
    if brand_level.exists() and brand_level.stat().st_size > 0:
        return brand_level

    return None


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
# Clips HTML generation (approval gate viewer)
# ---------------------------------------------------------------------------

# Shot-type → CSS border-color (matches storyboard.html convention)
_SHOT_TYPE_COLORS: dict[str, str] = {
    "NARRATIVE": "#7a8aa8",    # muted blue
    "PERFORMANCE": "#7a1a38",  # wine / deep crimson
    "ATMOSPHERE": "#3a2a5a",   # deep violet
    "TRANSITION": "#5a5560",   # neutral grey
}

_SHOT_TYPE_DEFAULT_COLOR = "#5a5560"


def _write_clips_html(
    project_dir: Path,
    storyboard: dict,
    manifest: dict,
    total_cost: float,
) -> Path:
    """Generate a dark-theme HTML clip viewer and write it to project_dir/clips.html.

    Shows one card per scene with an HTML5 video preview (lazy-loaded / preload=metadata),
    shot_type label, lyric anchor, and a status badge derived from the clips manifest.
    The footer instructs the principal to create `clips.approved` to unlock compose.

    Args:
        project_dir: Absolute path to the project directory.
        storyboard:  Parsed storyboard dict (from storyboard.json).
        manifest:    Current clips manifest dict (in-memory; already written to disk).
        total_cost:  Total USD spent on successful clip generation this run.

    Returns:
        Path to the written clips.html file.
    """
    scenes: list[dict] = storyboard.get("scenes", [])
    artist: str = storyboard.get("brand", "Unknown Artist")
    track: str = storyboard.get("track", "Unknown Track")

    # Build a lookup from scene_id → manifest entry for status resolution.
    manifest_by_id: dict[int, dict] = {
        entry["scene_id"]: entry
        for entry in manifest.get("scenes", [])
    }

    summary: dict = manifest.get("summary", {})
    n_generated: int = summary.get("generated", 0)
    n_skipped: int = summary.get("skipped", 0)
    n_errored: int = summary.get("errored", 0)

    clips_dir = project_dir / "clips"
    e = _html_mod.escape

    cards_html = ""
    for scene in scenes:
        sid: int = scene.get("id", 0)
        shot_type: str = scene.get("shot_type", "UNKNOWN").upper()
        lyric_anchor: dict = scene.get("lyric_anchor", {})
        lyric_text: str = lyric_anchor.get("text", "")
        start_s: float = lyric_anchor.get("start", 0.0)
        end_s: float = lyric_anchor.get("end", 0.0)

        clip_path = clips_dir / f"scene-{sid:02d}.mp4"
        clip_exists = clip_path.exists() and clip_path.stat().st_size > 0

        # Determine status from manifest; fall back to file-presence check.
        m_entry = manifest_by_id.get(sid)
        if m_entry:
            raw_status = m_entry.get("status", "missing")
            # Map manifest status → badge label
            status_label = {
                "ok": "ok",
                "error": "error",
                "rejected": "rejected",
            }.get(raw_status, "missing")
        else:
            status_label = "ok" if clip_exists else "missing"

        status_class = {
            "ok": "badge-ok",
            "error": "badge-error",
            "rejected": "badge-rejected",
            "missing": "badge-missing",
        }.get(status_label, "badge-missing")

        border_color = _SHOT_TYPE_COLORS.get(shot_type, _SHOT_TYPE_DEFAULT_COLOR)

        # Video element: preload=metadata avoids loading 41 full clips at once.
        # src points to clips/ relative to the HTML file (both live in project_dir).
        if clip_exists:
            video_el = (
                f'<video controls preload="metadata" '
                f'src="clips/scene-{sid:02d}.mp4"></video>'
            )
        else:
            video_el = '<div class="no-clip">clip not found</div>'

        cards_html += f"""\
<div class="scene" style="border-left:3px solid {border_color}">
{video_el}
<div class="body">
<div class="scene-header">
  <span class="id">SCENE {sid:02d} &middot; {e(shot_type)}</span>
  <span class="badge {status_class}">{e(status_label)}</span>
</div>
<div class="lyric">&ldquo;{e(lyric_text)}&rdquo;</div>
<div class="time">{start_s:.1f}s &ndash; {end_s:.1f}s</div>
</div></div>
"""

    # Summary stats line
    avg_dur_str = ""
    if scenes:
        # Estimate avg clip duration from storyboard lyric anchors where possible
        durs = [
            s.get("lyric_anchor", {}).get("end", 0.0) - s.get("lyric_anchor", {}).get("start", 0.0)
            for s in scenes
        ]
        valid_durs = [d for d in durs if d > 0]
        if valid_durs:
            avg_dur_str = f" &middot; avg anchor {sum(valid_durs) / len(valid_durs):.1f}s"

    stats_html = (
        f"{len(scenes)} scenes &middot; "
        f"{n_generated} generated &middot; "
        f"{n_skipped} skipped &middot; "
        f"{n_errored} errors &middot; "
        f"${total_cost:.2f} cost"
        f"{avg_dur_str}"
    )

    slug = project_dir.name

    html = f"""\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(artist)} &mdash; {e(track)} Clips</title>
<style>
*,*::before,*::after{{box-sizing:border-box}}
body{{background:#0a0608;color:#e8d8d0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;margin:0;padding:24px 28px 48px}}
h1{{margin:0 0 6px;font-weight:300;letter-spacing:.06em;font-size:22px}}
.meta{{color:#7a8aa8;font-size:13px;margin-bottom:32px;letter-spacing:.02em}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(420px,1fr));gap:22px}}
.scene{{background:#120a12;border:1px solid #221a22;border-radius:6px;overflow:hidden}}
.scene video{{width:100%;display:block;background:#0d0810;min-height:100px}}
.no-clip{{width:100%;min-height:80px;display:flex;align-items:center;justify-content:center;background:#0d0810;color:#5a5560;font-size:12px;font-style:italic}}
.body{{padding:13px 14px 14px}}
.scene-header{{display:flex;align-items:center;justify-content:space-between;margin-bottom:6px}}
.id{{color:#7a8aa8;font-size:11px;letter-spacing:.1em;font-weight:600;font-family:ui-monospace,'Cascadia Code',Menlo,monospace}}
.badge{{font-size:10px;font-weight:700;padding:2px 7px;display:flex;align-items:center;justify-content:center;border-radius:3px;letter-spacing:.05em;text-transform:uppercase;flex-shrink:0}}
.badge-ok{{background:#1a2e1a;color:#5db85d}}
.badge-error{{background:#2e1a1a;color:#b85d5d}}
.badge-rejected{{background:#2e2a1a;color:#b8a05d}}
.badge-missing{{background:#1e1e1e;color:#605860}}
.lyric{{color:#e8d8d0;font-style:italic;font-size:14px;line-height:1.45;margin:0 0 8px;min-height:32px}}
.time{{color:#5a5560;font-size:11px;font-family:ui-monospace,'Cascadia Code',Menlo,monospace}}
.stats{{margin-top:40px;color:#7a8aa8;font-size:13px;letter-spacing:.02em}}
footer{{margin-top:32px;padding:22px 24px;background:#120a12;border:1px solid #2a1a2a;border-radius:6px;color:#a898b0;font-size:13px;line-height:1.7}}
footer code{{background:#1e0e1e;padding:2px 7px;border-radius:3px;font-size:12px;color:#d8b8d8;font-family:ui-monospace,'Cascadia Code',Menlo,monospace}}
footer .instruction{{color:#e8d8d0;font-weight:500;margin-bottom:8px}}
</style>
</head>
<body>
<h1>{e(artist)} &mdash; {e(track)}</h1>
<div class="meta">Clip Review</div>
<div class="grid">
{cards_html}</div>
<div class="stats">{stats_html}</div>
<footer>
<div class="instruction">Clips Approval Gate</div>
Review all clips above. Re-run <code>python cli/run.py &lt;project&gt; --stages video_gen</code> to regenerate failed scenes.<br>
When satisfied, approve the clips to unlock composition:<br><br>
<code>touch projects/{e(slug)}/clips.approved</code>
</footer>
</body>
</html>
"""

    out_path = project_dir / "clips.html"
    out_path.write_text(html, encoding="utf-8")
    return out_path
