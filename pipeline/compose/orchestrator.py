"""pipeline/compose/orchestrator.py — compose() main function, ComposeStage, main() CLI.

Extracted verbatim from pipeline/compose.py (R1.1 un-monolith).
No logic changes — pure extraction.
"""
from __future__ import annotations

import json
import logging
import subprocess
import tempfile
import time as _time
from pathlib import Path
from typing import Optional

from pipeline.stage import PipelineStage, StageResult
from pipeline.scene_effects import apply_scene_effects_from_config  # noqa: F401 (re-used indirectly)

from .types import ClipSpec, TimingSpec, ComposeError
from .config import load_compose_config, ComposeConfig
from .io import (
    _ffprobe_duration, _ffprobe_size, _is_up_to_date, _cleanup_dir,
    _load_enriched_storyboard, _match_scene_for_clip,
)
from .filter_builders import (
    CROSSFADE, INTRO_FADE, OUTRO_FADE, AUDIO_FADE_OUT,
    _build_overlay_vf, _derive_durations, _mode_switch, _build_filter_complex,
)
from .per_clip_effects import _apply_per_clip_effects, _run_ffmpeg_clip, _atempo_chain
from .black_fades import _prepend_intro_black, _append_outro_black
from .title_overlay import (
    _apply_title_overlay_drawtext, _render_intro_title_overlay, _composite_intro_title,
)
from .transitions import _preprocess_fade_black_transitions, _preprocess_xfade_pairs
from .preprocessing import (
    _preprocess_trim_slow, _preprocess_storyboard_clips, _preprocess_scene_effects,
)
from .concat import _build_concat_from_scene_order

log = logging.getLogger(__name__)


def compose(
    clips_dir: Path,
    timing_path: Path,
    audio_path: Path,
    output_path: Path,
    ffmpeg_path: str = "ffmpeg",
    force: bool = False,
    # v3 config knobs — all optional, default to module-level constants or True
    project_dir: Optional[Path] = None,
    intro_fade_seconds: float = INTRO_FADE,
    outro_fade_seconds: float = OUTRO_FADE,
    audio_fade_out: float = AUDIO_FADE_OUT,
    apply_speed_ramps: bool = True,
    apply_overlays: bool = True,
    enriched_storyboard_filename: str = "storyboard-enriched.json",
) -> None:
    """Assemble clip files into a final music-video MP4.

    Reads ``timing_path`` (scene-timing.json v2 schema) to determine clip order,
    anchor start times, and per-clip mode (performance|narrative).  Clips that
    share the same mode across a boundary are joined with an xfade crossfade;
    clips that differ in mode are joined with a hard cut.

    The output audio is taken entirely from ``audio_path`` (the original master
    mix).  Any audio embedded in the source clips is discarded.

    v3 effects layer (backward compatible):
        If ``project_dir`` is set AND storyboard-enriched.json is present there,
        per-clip effects (speed ramps + overlay effects) are applied before stitching.
        Intro and outro crossfade-from/to-black are always applied via the
        filter graph fade filters (same as v1) when no enriched storyboard is present.
        When an enriched storyboard IS present, the intro/outro fades are baked
        into the first/last clips via _prepend_intro_black/_append_outro_black,
        and the filter graph fades are suppressed (set to 0) to avoid double-fading.

    Args:
        clips_dir:   Directory containing ``clip-NNN.mp4`` files.
        timing_path: Path to scene-timing.json with v2 schema.
        audio_path:  Master mix WAV or MP3 to mux as audio track.
        output_path: Destination MP4 path.
        ffmpeg_path: Path to ffmpeg binary (default: ``"ffmpeg"`` from PATH).
        force:       If True, re-encode even if output is already up-to-date.
        project_dir: Project root directory. Required for effects layer. If None,
                     effects layer is skipped entirely (full backward compat).
        intro_fade_seconds: Duration of fade-from-black at start (default INTRO_FADE).
        outro_fade_seconds: Duration of fade-to-black at end (default OUTRO_FADE).
        apply_speed_ramps:  Apply speed_ramp effect_events from enriched storyboard.
        apply_overlays:     Apply overlay effect_events from enriched storyboard.
        enriched_storyboard_filename: Filename to look for in project_dir.

    Raises:
        FileNotFoundError: If a clip file listed in timing_path does not exist.
        ComposeError: If ffmpeg exits with non-zero return code.
    """
    timing = TimingSpec.load(timing_path)
    clip_specs = timing.clips

    if not clip_specs:
        raise ValueError("timing_path contains no clips")

    # Resolve absolute clip paths and validate existence.
    clip_paths: list[Path] = []
    for spec in clip_specs:
        p = clips_dir / spec.file
        if not p.exists():
            raise FileNotFoundError(f"clip not found: {p}")
        clip_paths.append(p)

    # Idempotency check.
    all_inputs = clip_paths + [timing_path, audio_path]
    if not force and _is_up_to_date(output_path, all_inputs):
        log.info("output is up-to-date, skipping: %s", output_path)
        return

    output_path.parent.mkdir(parents=True, exist_ok=True)

    # --- v3 effects layer ---
    # Temp dir for per-clip processed clips and intro/outro black clips.
    # All temp files are cleaned up on exit (success or failure).
    effects_work_dir: Optional[Path] = None
    enriched_scenes: Optional[list[dict]] = None
    effective_clip_paths = list(clip_paths)  # may be replaced by effects-processed versions
    effects_applied = False

    if project_dir is not None:
        enriched_scenes = _load_enriched_storyboard(project_dir, enriched_storyboard_filename)

    if enriched_scenes is not None:
        effects_work_dir = Path(tempfile.mkdtemp(prefix="compose_fx_"))
        log.info("compose: effects work dir: %s", effects_work_dir)

        try:
            # --- Per-clip effects (speed ramps + overlays) ---
            for i, (spec, clip_path) in enumerate(zip(clip_specs, clip_paths)):
                scene = _match_scene_for_clip(spec, enriched_scenes)
                if scene is None:
                    log.debug(
                        "compose: clip %s (start=%.2fs) — no matching scene in enriched storyboard",
                        spec.file, spec.start_s,
                    )
                    continue

                processed = _apply_per_clip_effects(
                    clip_path=clip_path,
                    scene=scene,
                    work_dir=effects_work_dir,
                    ffmpeg_path=ffmpeg_path,
                    apply_speed_ramps=apply_speed_ramps,
                    apply_overlays=apply_overlays,
                )
                if processed != clip_path:
                    effective_clip_paths[i] = processed
                    effects_applied = True
                    log.info("compose: scene %s effects applied -> %s", scene.get("id"), processed.name)

            # --- Intro crossfade from black (baked into first clip) ---
            if intro_fade_seconds > 0:
                first_processed = _prepend_intro_black(
                    first_clip=effective_clip_paths[0],
                    work_dir=effects_work_dir,
                    fade_seconds=intro_fade_seconds,
                    ffmpeg_path=ffmpeg_path,
                )
                effective_clip_paths[0] = first_processed
                effects_applied = True
                log.info("compose: intro black crossfade (%.2fs) baked into first clip", intro_fade_seconds)

            # --- Outro crossfade to black (baked into last clip) ---
            if outro_fade_seconds > 0:
                last_processed = _append_outro_black(
                    last_clip=effective_clip_paths[-1],
                    work_dir=effects_work_dir,
                    fade_seconds=outro_fade_seconds,
                    ffmpeg_path=ffmpeg_path,
                )
                effective_clip_paths[-1] = last_processed
                effects_applied = True
                log.info("compose: outro black crossfade (%.2fs) baked into last clip", outro_fade_seconds)

        except ComposeError:
            # Clean up temp dir on effects failure then re-raise.
            _cleanup_dir(effects_work_dir)
            raise

    # --- Stitch ---
    durations = _derive_durations(clip_specs, timing.end_s)
    n = len(clip_specs)

    # Total visible timeline: sum of durations minus xfade overlaps for same-mode boundaries.
    xfade_overlaps = sum(
        CROSSFADE
        for i in range(n - 1)
        if not _mode_switch(clip_specs, i)
    )
    total_duration = sum(durations) - xfade_overlaps

    log.info(
        "composing %d clips -> %s  (%.2fs, %d xfades, %d hard-cuts, effects=%s)",
        n,
        output_path,
        total_duration,
        sum(1 for i in range(n - 1) if not _mode_switch(clip_specs, i)),
        sum(1 for i in range(n - 1) if _mode_switch(clip_specs, i)),
        effects_applied,
    )

    # When effects are applied, intro/outro fades are already baked into clips.
    # Set filter graph fade durations to 0 to avoid double-fading.
    stitch_intro_fade = 0.0 if effects_applied else intro_fade_seconds
    stitch_outro_fade = 0.0 if effects_applied else outro_fade_seconds

    # Probe actual clip durations so _build_filter_complex can insert tpad for
    # clips that are shorter than their timeline slot (e.g. 8s clips in a 13s slot).
    # This is the canonical fix for the 64s truncation bug: the normalization chain's
    # trim=duration=N used to silently output a shorter stream when the clip was shorter
    # than N, causing xfade offsets to fire past the stream end.
    actual_clip_durations: list[float] = []
    for p in effective_clip_paths:
        try:
            actual_clip_durations.append(_ffprobe_duration(p))
        except Exception as exc:  # noqa: BLE001
            log.warning("compose: ffprobe duration failed for %s (%s) — using 0.0", p.name, exc)
            actual_clip_durations.append(0.0)

    # Build input args: processed clips first, audio last.
    audio_input_idx = n
    input_args: list[str] = []
    for p in effective_clip_paths:
        input_args += ["-i", str(p)]
    input_args += ["-i", str(audio_path)]

    filter_complex = _build_filter_complex(
        clip_specs, durations, audio_input_idx, total_duration,
        intro_fade=stitch_intro_fade,
        outro_fade=stitch_outro_fade,
        actual_durations=actual_clip_durations,
        audio_fade_out=audio_fade_out,
    )

    # Write filter_complex to a temp file (avoids shell quoting issues on Windows
    # for long filter strings — v1 pattern preserved verbatim).
    with tempfile.NamedTemporaryFile(
        mode="wb", suffix="_filter_complex.txt", delete=False
    ) as tmp:
        tmp.write(filter_complex.encode("utf-8"))
        filter_file = Path(tmp.name)

    log.debug("filter_complex written to %s (%d chars)", filter_file, len(filter_complex))

    # P1.8 Universal H.264 output — enforce yuv420p + High profile so the output
    # plays in Windows Media Player and consumer devices (yuv444p High 4:4:4 Predictive
    # was the prior default; it is not broadly decodable outside ffmpeg/VLC).
    cmd: list[str] = [
        ffmpeg_path,
        "-y",
        *input_args,
        "-/filter_complex", str(filter_file),
        "-map", "[vout]",
        "-map", "[aout]",
        "-c:v", "libx264",
        "-profile:v", "high",
        "-pix_fmt", "yuv420p",
        "-preset", "medium",
        "-crf", "20",
        "-c:a", "aac",
        "-b:a", "192k",
        "-movflags", "+faststart",
        "-shortest",
        str(output_path),
    ]

    log.debug("ffmpeg cmd: %s", " ".join(cmd))

    result = subprocess.run(cmd, capture_output=True)
    filter_file.unlink(missing_ok=True)

    # Clean up effects temp dir after stitch (success path).
    if effects_work_dir is not None:
        _cleanup_dir(effects_work_dir)

    if result.returncode != 0:
        raise ComposeError(result.stderr.decode("utf-8", errors="replace"))

    size_mb = output_path.stat().st_size // (1024 * 1024)
    log.info("done: %s  (%d MB)", output_path, size_mb)


def main(
    clips_dir: Path,
    timing_path: Path,
    audio_path: Path,
    output_path: Path,
    ffmpeg_path: str = "ffmpeg",
    force: bool = False,
) -> None:
    """CLI wrapper. Configures logging then calls compose()."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    compose(clips_dir, timing_path, audio_path, output_path, ffmpeg_path, force)


class ComposeStage(PipelineStage):
    """Pipeline stage wrapper around compose().

    Reads from project_dir:
        clips/                      — directory of clip-NNN.mp4 files
        storyboard.json             — scene ordering (required for config-driven path)
        scene-timing.json           — timing spec (v2 schema, legacy path)
        audio/                      — master mix audio (any .wav)
        audio.wav                   — master mix audio (legacy root location)
        storyboard-enriched.json    — OPTIONAL: per-scene effect_events from effects_planner
        compose.config.json         — OPTIONAL: per-project compose overrides

    Writes to project_dir:
        output/final.mp4    — final composited music video

    Config keys consumed from pipeline config (all optional, fall back to defaults):
        ffmpeg_path               (str):   path to ffmpeg binary (default: "ffmpeg")
        force                     (bool):  re-encode even if output is already up-to-date
        compose.intro_fade_seconds (float): fade-from-black duration (default: INTRO_FADE = 1.2s)
        compose.outro_fade_seconds (float): fade-to-black duration (default: OUTRO_FADE = 2.5s)
        compose.apply_speed_ramps  (bool):  apply speed_ramp effect_events (default: True)
        compose.apply_overlays     (bool):  apply overlay effect_events (default: True); P1.7 fix
        compose.enriched_storyboard (str):  enriched storyboard filename (default: storyboard-enriched.json)

    Per-project compose.config.json keys (highest priority, override pipeline config):
        trim_slow_scenes           (list): [{scene_id, trim_intro_seconds}]
        xfade_pairs                (list): [{from_scene, to_scene, duration_seconds}]
        intro_title                (dict): {text, reveal_pattern, duration_seconds, ...}
        intro_fade_seconds         (float)
        outro_fade_seconds         (float)
        audio_fade_out_seconds     (float)
        apply_overlays             (bool)
        keyframe_lock_scenes       (list): scene IDs — logged only, no-op in compose (W3.1b scope)
    """

    name = "compose"
    # Inputs are checked at run-time via validate_inputs() because compose accepts
    # either legacy schema (scene-timing.json + audio.wav at root) OR new schema
    # (storyboard.json + audio/*.wav).
    inputs = ("clips/",)
    outputs = ("output/final.mp4",)

    def validate_inputs(self, project_dir: Path) -> list[str]:
        """Accept either legacy or new schema for timing + audio."""
        missing = []
        clips_dir = project_dir / "clips"
        if not clips_dir.exists():
            missing.append("clips/")
        # Timing source: scene-timing.json OR storyboard.json
        if not (project_dir / "scene-timing.json").exists() and not (project_dir / "storyboard.json").exists():
            missing.append("scene-timing.json or storyboard.json")
        # Audio source: audio.wav at root OR any .wav in audio/
        audio_root = project_dir / "audio.wav"
        audio_dir = project_dir / "audio"
        has_audio = audio_root.exists() or (audio_dir.exists() and any(audio_dir.glob("*.wav")))
        if not has_audio:
            missing.append("audio.wav or audio/*.wav")
        return missing

    def run(self, project_dir: Path, brand_dir: Path, config: dict) -> StageResult:
        if self.is_complete(project_dir) and not config.get("force", False):
            return StageResult(
                stage=self.name,
                status="skipped",
                outputs=list(self.outputs),
                duration_seconds=0.0,
            )

        # --- Load 4-layer compose config cascade ---
        compose_cfg = load_compose_config(brand_dir=brand_dir, project_dir=project_dir)

        # --- clips approval gate ---
        # Require principal sign-off before spending compute on the final compose.
        # Approval is signalled by existence of project_dir/<approval_sentinel_name>.
        clips_approval_sentinel = project_dir / compose_cfg.approval_sentinel_name
        if not clips_approval_sentinel.exists():
            clips_html = project_dir / "clips.html"
            slug = project_dir.name
            return StageResult(
                stage=self.name,
                status="paused",
                outputs=[],
                duration_seconds=0.0,
                metadata={
                    "reason": "awaiting_clips_approval",
                    "clips_html": str(clips_html),
                    "instructions": (
                        f"Review {clips_html}. "
                        f"To approve, create the sentinel: "
                        f"`touch projects/{slug}/clips.approved` "
                        f"then re-run the pipeline."
                    ),
                },
            )

        # --- Extract legacy project-extras from the cascade result ---
        # compose_cfg.project_extras holds keys from compose.config.json that are
        # not part of the new cascade (trim_slow_scenes, xfade_pairs, etc.).
        proj_cfg = compose_cfg.project_extras

        ffmpeg_path = config.get("ffmpeg_path", "ffmpeg")
        clips_dir = project_dir / "clips"

        # Resolve fade/audio values: compose.config.json > pipeline config > module constants
        intro_fade = float(
            proj_cfg.get("intro_fade_seconds",
                config.get("compose.intro_fade_seconds", INTRO_FADE))
        )
        outro_fade = float(
            proj_cfg.get("outro_fade_seconds",
                config.get("compose.outro_fade_seconds", OUTRO_FADE))
        )
        audio_fade_out = float(
            proj_cfg.get("audio_fade_out_seconds", AUDIO_FADE_OUT)
        )
        # P1.7 fix: apply_overlays must flow from config to compose() — previously the
        # default here was True, which ignored defaults.yaml `apply_overlays: false`.
        # Now: compose.config.json > pipeline config (which reads defaults.yaml) > False.
        apply_overlays = bool(
            proj_cfg.get("apply_overlays",
                config.get("compose.apply_overlays", False))
        )

        # keyframe_lock_scenes: no-op in compose (W3.1b scope), but log for visibility.
        keyframe_lock = proj_cfg.get("keyframe_lock_scenes", [])
        if keyframe_lock:
            log.info("compose: keyframe_lock_scenes=%s (data only — W3.1b scope)", keyframe_lock)

        # --- Resolve audio path ---
        audio_path = project_dir / "audio.wav"
        if not audio_path.exists():
            wavs = sorted((project_dir / "audio").glob("*.wav"))
            if wavs:
                audio_path = wavs[0]

        # --- Config-driven path: trim_slow_scenes / xfade_pairs / intro_title ---
        # When any of these are present, run the direct-ffmpeg pipeline that matches
        # _build_final_v4.py.  Projects without compose.config.json fall through to
        # the legacy compose() function (full backward compat).
        trim_slow_cfg = proj_cfg.get("trim_slow_scenes", [])
        xfade_pairs_cfg = proj_cfg.get("xfade_pairs", [])
        intro_title_cfg = proj_cfg.get("intro_title")
        # fade_black_transitions and title_overlay also trigger config-driven path
        _fade_black_trigger = proj_cfg.get("fade_black_transitions", [])
        _title_overlay_trigger = proj_cfg.get("title_overlay")
        has_project_config = bool(
            trim_slow_cfg or xfade_pairs_cfg or intro_title_cfg
            or _fade_black_trigger or _title_overlay_trigger
        )

        t0 = _time.monotonic()

        if has_project_config:
            try:
                result = self._run_config_driven(
                    project_dir=project_dir,
                    clips_dir=clips_dir,
                    audio_path=audio_path,
                    proj_cfg=proj_cfg,
                    ffmpeg_path=ffmpeg_path,
                    trim_slow_cfg=trim_slow_cfg,
                    xfade_pairs_cfg=xfade_pairs_cfg,
                    intro_title_cfg=intro_title_cfg,
                    intro_fade=intro_fade,
                    outro_fade=outro_fade,
                    audio_fade_out=audio_fade_out,
                    compose_cfg=compose_cfg,
                )
                if not result:
                    raise ComposeError("config-driven compose returned no output path")
            except Exception as exc:  # noqa: BLE001
                return StageResult(
                    stage=self.name,
                    status="failed",
                    outputs=[],
                    duration_seconds=_time.monotonic() - t0,
                    error=str(exc),
                )
        else:
            # --- Legacy path: no project-specific config ---
            # Adapt new schema to legacy timing format if needed.
            timing_path = project_dir / "scene-timing.json"
            if not timing_path.exists():
                storyboard_path = project_dir / "storyboard.json"
                if storyboard_path.exists():
                    self._generate_scene_timing_from_storyboard(
                        storyboard_path, project_dir / "clips", timing_path,
                        scene_filename_pattern=compose_cfg.scene_filename_pattern,
                    )

            try:
                compose(
                    clips_dir=clips_dir,
                    timing_path=timing_path,
                    audio_path=audio_path,
                    output_path=project_dir / "output" / "final.mp4",
                    ffmpeg_path=ffmpeg_path,
                    force=config.get("force", False),
                    # v3 effects layer config knobs
                    project_dir=project_dir,
                    intro_fade_seconds=intro_fade,
                    outro_fade_seconds=outro_fade,
                    audio_fade_out=audio_fade_out,
                    apply_speed_ramps=config.get("compose.apply_speed_ramps", True),
                    apply_overlays=apply_overlays,
                    enriched_storyboard_filename=config.get(
                        "compose.enriched_storyboard", "storyboard-enriched.json"
                    ),
                )
            except Exception as exc:  # noqa: BLE001
                return StageResult(
                    stage=self.name,
                    status="failed",
                    outputs=[],
                    duration_seconds=_time.monotonic() - t0,
                    error=str(exc),
                )

        return StageResult(
            stage=self.name,
            status="completed",
            outputs=list(self.outputs),
            duration_seconds=_time.monotonic() - t0,
        )

    def _run_config_driven(
        self,
        project_dir: Path,
        clips_dir: Path,
        audio_path: Path,
        proj_cfg: dict,
        ffmpeg_path: str,
        trim_slow_cfg: list,
        xfade_pairs_cfg: list,
        intro_title_cfg: Optional[dict],
        intro_fade: float,
        outro_fade: float,
        audio_fade_out: float,
        compose_cfg: Optional[ComposeConfig] = None,
    ) -> Path:
        """Config-driven compose path: trim+slow → xfade → concat → title → final.

        This is the direct-ffmpeg pipeline extracted from _build_final_v4.py and
        made declarative via compose.config.json.  Runs when any of trim_slow_scenes,
        xfade_pairs, or intro_title are present in the per-project config.

        Returns the output path on success, raises ComposeError on failure.
        """
        output_path = project_dir / "output" / "final.mp4"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        work_dir = output_path.parent / "_work"
        work_dir.mkdir(parents=True, exist_ok=True)

        fade_black_cfg = proj_cfg.get("fade_black_transitions", [])
        title_overlay_cfg = proj_cfg.get("title_overlay")

        log.info(
            "compose: config-driven path (trim_slow=%d, xfade_pairs=%d, fade_black=%d, "
            "intro_title=%s, title_overlay=%s)",
            len(trim_slow_cfg), len(xfade_pairs_cfg), len(fade_black_cfg),
            bool(intro_title_cfg), bool(title_overlay_cfg),
        )

        # Extract codec values from cascade config (or use hardcoded defaults if no cfg)
        cd = compose_cfg.codec_defaults if compose_cfg else None
        _fps = cd.fps if cd else 30
        _preset = cd.preset if cd else "fast"
        _crf = cd.crf if cd else 20
        _timescale = cd.video_track_timescale if cd else 30
        _scene_pat = compose_cfg.scene_filename_pattern if compose_cfg else "scene-{sid:02d}.mp4"

        # Step A: pre-process trim+slow scenes
        trimslow_processed: dict[int, Path] = {}
        if trim_slow_cfg:
            log.info("compose: pre-processing %d trim+slow scenes", len(trim_slow_cfg))
            trimslow_processed = _preprocess_trim_slow(
                clips_dir=clips_dir,
                work_dir=work_dir,
                trim_slow_scenes=trim_slow_cfg,
                ffmpeg_path=ffmpeg_path,
                fps=_fps,
                preset=_preset,
                crf=_crf,
                video_track_timescale=_timescale,
                scene_filename_pattern=_scene_pat,
            )

        # Step B0: apply storyboard-level clip_start_offset_seconds / playback_speed
        sb_path_for_preprocess = project_dir / "storyboard.json"
        storyboard_processed: dict[int, Path] = {}
        if sb_path_for_preprocess.exists():
            sb_data = json.loads(sb_path_for_preprocess.read_text(encoding="utf-8"))
            sb_scenes = sb_data.get("scenes", [])
            needs_preprocess = any(
                float(s.get("clip_start_offset_seconds", 0.0)) > 0.001
                or float(s.get("clip_end_offset_seconds", 0.0)) > 0.001
                or abs(float(s.get("playback_speed", 1.0)) - 1.0) > 0.01
                for s in sb_scenes
            )
            if needs_preprocess:
                log.info("compose: pre-processing storyboard clip_start_offset / clip_end_offset / playback_speed fields")
                storyboard_processed = _preprocess_storyboard_clips(
                    clips_dir=clips_dir,
                    work_dir=work_dir,
                    storyboard_scenes=sb_scenes,
                    ffmpeg_path=ffmpeg_path,
                    fps=_fps,
                    preset=_preset,
                    crf=_crf,
                    video_track_timescale=_timescale,
                    scene_filename_pattern=_scene_pat,
                )

        # Step B1: pre-apply scene_effects — MUST run before xfade/fade_black so that
        # transition segments receive effected clips as their inputs.
        scene_effects_cfg = proj_cfg.get("scene_effects") or None
        scene_effects_processed: dict[int, Path] = {}
        if scene_effects_cfg:
            log.info("compose: pre-applying scene_effects (before transition rendering)")
            scene_effects_processed = _preprocess_scene_effects(
                clips_dir=clips_dir,
                work_dir=work_dir,
                scene_effects_config=scene_effects_cfg,
                trimslow_processed=trimslow_processed,
                storyboard_processed=storyboard_processed,
                ffmpeg_path=ffmpeg_path,
                scene_filename_pattern=_scene_pat,
            )

        # Step B: pre-render xfade segments (use effected clips when available)
        xfade_results: dict[tuple[int, int], Path] = {}
        if xfade_pairs_cfg:
            log.info("compose: pre-rendering %d xfade pair(s)", len(xfade_pairs_cfg))
            xfade_results = _preprocess_xfade_pairs(
                clips_dir=clips_dir,
                work_dir=work_dir,
                xfade_pairs=xfade_pairs_cfg,
                trimslow_processed=trimslow_processed,
                ffmpeg_path=ffmpeg_path,
                scene_effects_processed=scene_effects_processed,
                fps=_fps,
                preset=_preset,
                crf=_crf,
                video_track_timescale=_timescale,
                scene_filename_pattern=_scene_pat,
            )

        # Step B2: pre-render fade-to-black transition segments (use effected clips when available)
        fade_black_results: dict[tuple[int, int], Path] = {}
        if fade_black_cfg:
            log.info("compose: pre-rendering %d fade-to-black transition(s)", len(fade_black_cfg))
            fade_black_results = _preprocess_fade_black_transitions(
                clips_dir=clips_dir,
                work_dir=work_dir,
                fade_black_transitions=fade_black_cfg,
                trimslow_processed=trimslow_processed,
                ffmpeg_path=ffmpeg_path,
                scene_effects_processed=scene_effects_processed,
                fps=_fps,
                preset=_preset,
                crf=_crf,
                video_track_timescale=_timescale,
                scene_filename_pattern=_scene_pat,
            )

        # Step C: build concat.txt + concat.mp4 from storyboard scene order
        log.info("compose: building concat (storyboard scene order)")
        concat_mp4 = _build_concat_from_scene_order(
            project_dir=project_dir,
            clips_dir=clips_dir,
            work_dir=work_dir,
            trimslow_processed=trimslow_processed,
            xfade_results=xfade_results,
            xfade_pairs_cfg=xfade_pairs_cfg,
            storyboard_processed=storyboard_processed,
            ffmpeg_path=ffmpeg_path,
            scene_effects_processed=scene_effects_processed,
            fade_black_results=fade_black_results,
            fade_black_cfg=fade_black_cfg,
            fps=_fps,
            preset=_preset,
            crf=_crf,
            video_track_timescale=_timescale,
            scene_filename_pattern=_scene_pat,
        )

        # Step D: render intro title overlay + final composite (letter-cascade style)
        if intro_title_cfg:
            title_overlay = _render_intro_title_overlay(
                intro_title=intro_title_cfg,
                work_dir=work_dir,
                video_size="1280x720",
                fps=_fps,
                ffmpeg_path=ffmpeg_path,
                compose_cfg=compose_cfg,
            )
            if title_overlay is not None:
                # Probe audio duration for outro timing
                try:
                    audio_dur = _ffprobe_duration(audio_path)
                except Exception as exc:  # noqa: BLE001
                    raise ComposeError(f"compose: audio duration probe failed: {exc}") from exc

                _composite_intro_title(
                    concat_path=concat_mp4,
                    title_overlay_path=title_overlay,
                    audio_path=audio_path,
                    output_path=output_path,
                    intro_title_duration=float(intro_title_cfg.get("duration_seconds", 5.0)),
                    intro_fade=intro_fade,
                    outro_fade=outro_fade,
                    audio_fade_out_seconds=audio_fade_out,
                    audio_total_duration=audio_dur,
                    ffmpeg_path=ffmpeg_path,
                    compose_cfg=compose_cfg,
                )
                # Apply simple drawtext title_overlay on top if also configured
                if title_overlay_cfg:
                    final_with_title = work_dir / "final_titled.mp4"
                    _apply_title_overlay_drawtext(
                        input_path=output_path,
                        output_path=final_with_title,
                        title_text=str(title_overlay_cfg.get("text", "")),
                        duration_seconds=float(title_overlay_cfg.get("duration_seconds", 2.0)),
                        fade_out_seconds=float(title_overlay_cfg.get("fade_out_seconds", 0.5)),
                        ffmpeg_path=ffmpeg_path,
                        compose_cfg=compose_cfg,
                    )
                    final_with_title.replace(output_path)
                return output_path
            else:
                log.warning("compose: intro_title render failed — falling back to concat-only output")

        # No intro_title (or render failed): produce output directly from concat + audio
        # Apply fades + mux audio in a single pass.
        try:
            audio_dur = _ffprobe_duration(audio_path)
        except Exception as exc:  # noqa: BLE001
            raise ComposeError(f"compose: audio duration probe failed: {exc}") from exc

        outro_start = audio_dur - outro_fade
        filter_complex = (
            f"[0:v]fade=t=in:st=0:d={intro_fade},fade=t=out:st={outro_start:.3f}:d={outro_fade}[v];"
            f"[1:a]afade=t=in:st=0:d={intro_fade},afade=t=out:st={outro_start:.3f}:d={audio_fade_out}[a]"
        )

        _audio_codec = (compose_cfg.codec_defaults.audio_codec if compose_cfg else "aac")
        _audio_bitrate = (compose_cfg.codec_defaults.audio_bitrate if compose_cfg else "192k")
        log.info("compose: final pass (no letter-cascade title) — fades + audio mux")
        r = subprocess.run([
            ffmpeg_path, "-y",
            "-i", str(concat_mp4),
            "-i", str(audio_path),
            "-filter_complex", filter_complex,
            "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-preset", _preset, "-crf", str(_crf),
            "-c:a", _audio_codec, "-b:a", _audio_bitrate,
            "-movflags", "+faststart",
            "-shortest",
            str(output_path),
        ], capture_output=True, text=True)

        if r.returncode != 0:
            raise ComposeError(f"compose: final pass failed:\n{r.stderr[-2000:]}")

        # Step E: apply simple drawtext title_overlay as a final post-process pass
        if title_overlay_cfg:
            final_with_title = work_dir / "final_titled.mp4"
            _apply_title_overlay_drawtext(
                input_path=output_path,
                output_path=final_with_title,
                title_text=str(title_overlay_cfg.get("text", "")),
                duration_seconds=float(title_overlay_cfg.get("duration_seconds", 2.0)),
                fade_out_seconds=float(title_overlay_cfg.get("fade_out_seconds", 0.5)),
                ffmpeg_path=ffmpeg_path,
                compose_cfg=compose_cfg,
            )
            final_with_title.replace(output_path)

        size_mb = output_path.stat().st_size // (1024 * 1024)
        log.info("compose: done: %s (%d MB)", output_path.name, size_mb)
        return output_path

    @staticmethod
    def _generate_scene_timing_from_storyboard(
        storyboard_path: Path,
        clips_dir: Path,
        output_path: Path,
        scene_filename_pattern: str = "scene-{sid:02d}.mp4",
    ) -> None:
        """Convert storyboard.json schema to legacy scene-timing.json so compose can run.

        Each scene becomes a ClipSpec with start_s = lyric_anchor.start, file =
        scene_filename_pattern.format(sid=id), and mode = shot_type (lowercased;
        falls back to 'narrative').  end_s = storyboard.duration_seconds.
        """
        sb = json.loads(storyboard_path.read_text(encoding="utf-8"))
        clips = []
        for s in sb.get("scenes", []):
            sid = s["id"]
            clip_file = scene_filename_pattern.format(sid=sid)
            if not (clips_dir / clip_file).exists():
                continue
            anchor = s.get("lyric_anchor", {})
            start_s = float(anchor.get("start", 0.0))
            mode = str(s.get("shot_type", "narrative")).lower()
            clips.append({
                "index": sid,
                "file": clip_file,
                "start_s": start_s,
                "mode": mode,
            })
        clips.sort(key=lambda c: c["start_s"])
        for i, c in enumerate(clips, start=1):
            c["index"] = i
        timing = {
            "end_s": float(sb.get("duration_seconds", 0.0)),
            "clips": clips,
        }
        output_path.write_text(json.dumps(timing, indent=2), encoding="utf-8")


if __name__ == "__main__":
    import typer

    typer.run(main)
