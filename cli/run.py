"""cli/run.py — End-to-end music-video pipeline orchestrator.

Usage:
    python cli/run.py projects/your-project/
    python cli/run.py projects/your-project/ --stages audio,storyboard
    python cli/run.py projects/your-project/ --smoke-scenes 1,11,19
    python cli/run.py projects/your-project/ --dry-run

Stage order:
    transcribe → vocal_isolate (skippable) → audio_analysis → storyboard
    → effects_planner → seed_images → video_gen → compose

Brand resolution (first match wins):
    1. project/refs/manifest.json["character_sheet_source"] walks up to brands/<artist>/
    2. --brand <name> flag pointing at brands/<name>/

Config merge (later wins):
    config/defaults.yaml → brand.json["pipeline_defaults"] → project/config.yaml → CLI flags
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Repo root helpers
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parent.parent

# Ensure repo root is importable so `import pipeline.*` works regardless of
# the working directory the user invokes the script from.
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

# ---------------------------------------------------------------------------
# Auto-load .env from repo root (if present) before any stage reads env vars.
# This allows ANTHROPIC_API_KEY and other secrets to live in .env without
# requiring the shell to export them. Shell env vars always win (os.environ
# takes precedence — we use setdefault so existing values are never overridden).
# ---------------------------------------------------------------------------
_ENV_FILE = _REPO_ROOT / ".env"
if _ENV_FILE.exists():
    import os as _os
    for _raw_line in _ENV_FILE.read_text(encoding="utf-8").splitlines():
        _line = _raw_line.strip()
        if not _line or _line.startswith("#") or "=" not in _line:
            continue
        _k, _, _v = _line.partition("=")
        _os.environ.setdefault(_k.strip(), _v.strip())


def _ts() -> str:
    """Return a compact UTC timestamp for log lines."""
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


def _log(msg: str) -> None:
    """Write a timestamped line to stderr."""
    print(f"[{_ts()}] {msg}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

def _load_yaml(path: Path) -> dict:
    """Load a YAML file using stdlib only (no pyyaml required at import time).

    Falls back to an empty dict if the file doesn't exist or has no content.
    We parse only the flat key: value form used in defaults.yaml and config.yaml —
    no nested block syntax beyond one level of indentation.

    For nested keys (e.g. transcribe.model) we flatten to dotted keys:
        transcribe:
          model: medium   →   {"transcribe.model": "medium"}
    """
    if not path.exists():
        return {}
    try:
        import yaml  # type: ignore[import]
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return _flatten_yaml(data)
    except ImportError:
        pass
    # Fallback: minimal parser for simple key: value YAML (no lists, no anchors)
    return _parse_simple_yaml(path)


def _flatten_yaml(data: Any, prefix: str = "") -> dict:
    """Recursively flatten a nested dict to dotted keys."""
    out: dict = {}
    if not isinstance(data, dict):
        return out
    for key, val in data.items():
        full_key = f"{prefix}.{key}" if prefix else key
        if isinstance(val, dict):
            out.update(_flatten_yaml(val, full_key))
        else:
            out[full_key] = val
    return out


def _parse_simple_yaml(path: Path) -> dict:
    """Minimal YAML parser: handles one level of nesting and comment lines only."""
    out: dict = {}
    current_section: str | None = None
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.rstrip()
        if not line or line.lstrip().startswith("#"):
            continue
        if not line.startswith(" ") and not line.startswith("\t"):
            # Top-level key
            if ":" in line:
                k, _, v = line.partition(":")
                k = k.strip()
                v = v.strip()
                if v and not v.startswith("#"):
                    out[k] = _coerce(v)
                    current_section = None
                else:
                    current_section = k
        else:
            # Nested key under current_section
            if current_section and ":" in line:
                k, _, v = line.strip().partition(":")
                v = v.strip()
                if v and not v.startswith("#"):
                    out[f"{current_section}.{k.strip()}"] = _coerce(v)
    return out


def _coerce(v: str) -> Any:
    """Coerce a string value to bool/int/float/list/None where appropriate."""
    v = v.strip()
    if v.lower() in ("true", "yes"):
        return True
    if v.lower() in ("false", "no"):
        return False
    if v.lower() in ("null", "none", "~", ""):
        return None
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        if not inner:
            return []
        return [_coerce(x.strip()) for x in inner.split(",")]
    try:
        return int(v)
    except ValueError:
        pass
    try:
        return float(v)
    except ValueError:
        pass
    return v


def _load_brand_pipeline_defaults(brand_dir: Path) -> dict:
    """Extract pipeline_defaults block from brand.json, if present."""
    brand_json = brand_dir / "brand.json"
    if not brand_json.exists():
        return {}
    try:
        data = json.loads(brand_json.read_text(encoding="utf-8"))
        raw = data.get("pipeline_defaults", {})
        return _flatten_yaml(raw)
    except (json.JSONDecodeError, OSError):
        return {}


def _merge_configs(*layers: dict) -> dict:
    """Merge config dicts left-to-right (rightmost wins on conflict)."""
    merged: dict = {}
    for layer in layers:
        merged.update(layer)
    return merged


# ---------------------------------------------------------------------------
# Brand resolution
# ---------------------------------------------------------------------------

def _resolve_brand_dir(project_dir: Path, brand_flag: str | None) -> Path:
    """Resolve brand directory from project manifest or --brand flag.

    Priority:
      1. project/refs/manifest.json["character_sheet_source"] walks up to brands/<artist>/
      2. --brand <name> → brands/<name>/
    """
    manifest_path = project_dir / "refs" / "manifest.json"
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            sheet_source = manifest.get("character_sheet_source", "")
            if sheet_source:
                # character_sheet_source is relative to refs/ dir, e.g.:
                #   "../../brands/<artist>/character-sheet/" → walk up to brands/<artist>/
                resolved = (manifest_path.parent / sheet_source).resolve()
                # brand_dir is one level up from character-sheet/
                candidate = resolved.parent
                if (candidate / "brand.json").exists():
                    return candidate
        except (json.JSONDecodeError, OSError):
            pass

    if brand_flag:
        candidate = _REPO_ROOT / "brands" / brand_flag
        if (candidate / "brand.json").exists():
            return candidate
        raise FileNotFoundError(
            f"Brand not found: brands/{brand_flag}/. "
            f"Available: {[d.name for d in (_REPO_ROOT / 'brands').iterdir() if d.is_dir()]}"
        )

    raise FileNotFoundError(
        f"Cannot resolve brand for project '{project_dir.name}'. "
        "Either ensure refs/manifest.json has 'character_sheet_source' pointing at a brand dir, "
        "or pass --brand <name>."
    )


# ---------------------------------------------------------------------------
# API key validation
# ---------------------------------------------------------------------------

_API_KEY_MAP: dict[str, str] = {
    # stage_name → logical key group name (not a literal env var)
    "analyze_inputs": "ANTHROPIC_API_KEY",
    "seed_images": "OPENAI_API_KEY",
    "settings_sheet": "OPENAI_API_KEY",
    "character_sheet": "OPENAI_API_KEY",
    "storyboard": "OPENAI_API_KEY",
    "video_gen": "GOOGLE_VIDEO_KEY",
}

_STAGE_KEY_HINTS: dict[str, str] = {
    "ANTHROPIC_API_KEY": "export ANTHROPIC_API_KEY=sk-ant-...",
    "OPENAI_API_KEY": "export OPENAI_API_KEY=sk-...",
    "GOOGLE_VIDEO_KEY": (
        "export GOOGLE_AI_STUDIO_API_KEY=AIza...  "
        "(or GOOGLE_AI_API_KEY or GOOGLE_API_KEY)"
    ),
}

# For the video_gen stage, any of these env vars satisfies the key check.
_GOOGLE_VIDEO_KEY_NAMES = (
    "GOOGLE_AI_STUDIO_API_KEY",
    "GOOGLE_AI_API_KEY",
    "GOOGLE_API_KEY",
)


def _check_api_keys(stages: list[str]) -> list[str]:
    """Return list of error messages for missing API keys needed by the stage list."""
    import os
    errors: list[str] = []
    seen_vars: set[str] = set()
    for stage_name in stages:
        var = _API_KEY_MAP.get(stage_name)
        if not var or var in seen_vars:
            continue
        seen_vars.add(var)

        # video_gen accepts any of three Google key names
        if var == "GOOGLE_VIDEO_KEY":
            if not any(os.environ.get(k) for k in _GOOGLE_VIDEO_KEY_NAMES):
                errors.append(
                    f"Missing API key for stage '{stage_name}': none of "
                    f"GOOGLE_AI_STUDIO_API_KEY, GOOGLE_AI_API_KEY, or GOOGLE_API_KEY "
                    f"is set. Fix: export GOOGLE_AI_STUDIO_API_KEY=AIza..."
                )
        else:
            if not os.environ.get(var):
                hint = _STAGE_KEY_HINTS.get(var, f"set {var} in your environment")
                errors.append(
                    f"Missing API key for stage '{stage_name}': {var} is not set. "
                    f"Fix: {hint}"
                )
    return errors


# ---------------------------------------------------------------------------
# Stage registry
# ---------------------------------------------------------------------------

# Canonical order — must match pipeline dependency graph
_ALL_STAGES = [
    "transcribe",
    "vocal_isolate",
    "audio_analysis",
    "analyze_inputs",    # Stage 1: AI analysis → mood-proposal.md
    "settings_sheet",   # Stage 2a: environment settings sheet (requires creative-brief.md)
    "character_sheet",   # Stage 3: per-project character sheet (Stage 2 chat gate is conversational)
    "storyboard",
    "effects_planner",
    "seed_images",
    "video_gen",
    "compose",
]

# Friendly aliases for --stages flag
_STAGE_ALIASES: dict[str, str] = {
    "audio": "audio_analysis",
    "stems": "vocal_isolate",
    "images": "seed_images",
    "video": "video_gen",
    "analyze": "analyze_inputs",
    "settings": "settings_sheet",
    "environment": "settings_sheet",
    "character": "character_sheet",
    "sheet": "character_sheet",
}


def _resolve_stage_names(raw: str) -> list[str]:
    """Parse a comma-separated stage list, resolving aliases, preserving pipeline order."""
    requested = {_STAGE_ALIASES.get(s.strip(), s.strip()) for s in raw.split(",")}
    unknown = requested - set(_ALL_STAGES)
    if unknown:
        raise ValueError(
            f"Unknown stage(s): {sorted(unknown)}. "
            f"Valid: {_ALL_STAGES}  Aliases: {list(_STAGE_ALIASES)}"
        )
    # Return in canonical order
    return [s for s in _ALL_STAGES if s in requested]


def _import_stage(name: str):
    """Lazy-import and instantiate the named stage class."""
    if name == "transcribe":
        from pipeline.transcribe import TranscribeStage
        return TranscribeStage()
    if name == "vocal_isolate":
        from pipeline.vocal_isolate import VocalIsolateStage
        return VocalIsolateStage()
    if name == "audio_analysis":
        from pipeline.audio_analysis import AudioAnalysisStage
        return AudioAnalysisStage()
    if name == "analyze_inputs":
        from pipeline.analyze_inputs import AnalyzeInputsStage
        return AnalyzeInputsStage()
    if name == "settings_sheet":
        from pipeline.settings_sheet import SettingsSheetStage
        return SettingsSheetStage()
    if name == "character_sheet":
        from pipeline.character_sheet import CharacterSheetStage
        return CharacterSheetStage()
    if name == "storyboard":
        from pipeline.storyboard import StoryboardStage
        return StoryboardStage()
    if name == "effects_planner":
        from pipeline.effects_planner import EffectsPlannerStage
        return EffectsPlannerStage()
    if name == "seed_images":
        from pipeline.seed_images import SeedImagesStage
        return SeedImagesStage()
    if name == "video_gen":
        from pipeline.video_gen import VideoGenStage
        return VideoGenStage()
    if name == "compose":
        from pipeline.compose import ComposeStage
        return ComposeStage()
    raise ValueError(f"No stage class mapped for '{name}'")


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python cli/run.py",
        description="Run the music-video generation pipeline end-to-end.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Examples:
  python cli/run.py projects/your-project/
  python cli/run.py projects/your-project/ --stages audio,storyboard
  python cli/run.py projects/your-project/ --smoke-scenes 1,11,19
  python cli/run.py projects/your-project/ --dry-run
""",
    )
    p.add_argument(
        "project_dir",
        help="Path to the project directory (e.g. projects/your-project/)",
    )
    p.add_argument(
        "--stages",
        default=None,
        help=(
            "Comma-separated list of stages to run. Default: all. "
            f"Valid: {', '.join(_ALL_STAGES)}. "
            "Aliases: audio=audio_analysis, stems=vocal_isolate, "
            "images=seed_images, video=video_gen"
        ),
    )
    p.add_argument(
        "--smoke-scenes",
        default=None,
        help=(
            "Comma-separated scene IDs to run in seed_images and video_gen. "
            "Example: 1,11,19  (runs 3 scenes, ~$2.25 vs ~$30 for full run)"
        ),
    )
    p.add_argument(
        "--brand",
        default=None,
        help=(
            "Brand name under brands/ to use if manifest.json resolution fails. "
            "Example: --brand your-artist"
        ),
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Log what would run without executing any stage.",
    )
    p.add_argument(
        "--skip-pip-check",
        action="store_true",
        help="Skip the Python package availability check at startup.",
    )
    p.add_argument(
        "--force",
        action="store_true",
        help="Re-run stages even if their outputs already exist.",
    )
    p.add_argument(
        "--force-scene",
        default=None,
        metavar="SCENE_IDS",
        help=(
            "Comma-separated scene IDs to bypass the regen guard for seed_images and video_gen. "
            "Resets the regen count to 0 for those scenes before generation. "
            "Example: --force-scene 17,22"
        ),
    )
    return p


# ---------------------------------------------------------------------------
# Storyboard approval banner
# ---------------------------------------------------------------------------

_BANNER_LINE = "━" * 44


def _print_approval_banner(html_path: str, project_dir: Path) -> None:
    """Print the storyboard approval gate banner to stderr."""
    lines = [
        "",
        _BANNER_LINE,
        "STORYBOARD APPROVAL GATE",
        _BANNER_LINE,
        f"Visual storyboard: {html_path}",
        "",
        "Review all scenes. When satisfied, approve:",
        f"  touch {project_dir / 'storyboard.approved'}",
        "",
        f"Then re-run:  python cli/run.py {project_dir}",
        _BANNER_LINE,
    ]
    for line in lines:
        _log(line)


# ---------------------------------------------------------------------------
# Main orchestrator
# ---------------------------------------------------------------------------

def main() -> int:
    """Run the pipeline. Returns exit code (0 = success, 1 = failure)."""
    parser = _build_parser()
    args = parser.parse_args()

    # --- resolve project_dir ---
    project_dir = Path(args.project_dir).resolve()
    if not project_dir.is_dir():
        _log(f"ERROR: project directory not found: {project_dir}")
        return 1

    _log(f"Project: {project_dir}")

    # --- resolve brand_dir ---
    try:
        brand_dir = _resolve_brand_dir(project_dir, args.brand)
    except FileNotFoundError as exc:
        _log(f"ERROR: {exc}")
        return 1

    _log(f"Brand:   {brand_dir}")

    # --- load merged config ---
    defaults = _load_yaml(_REPO_ROOT / "config" / "defaults.yaml")
    brand_defaults = _load_brand_pipeline_defaults(brand_dir)
    project_config = _load_yaml(project_dir / "config.yaml")
    config = _merge_configs(defaults, brand_defaults, project_config)

    # --- inject smoke-scenes into config ---
    if args.smoke_scenes:
        try:
            scene_ids = [int(x.strip()) for x in args.smoke_scenes.split(",")]
        except ValueError:
            _log(f"ERROR: --smoke-scenes must be comma-separated integers, got: {args.smoke_scenes}")
            return 1
        config["seed_images.smoke_test_scenes"] = scene_ids
        config["video_gen.smoke_test_scenes"] = scene_ids
        _log(f"Smoke test: scenes {scene_ids}")

    # --- inject --force-scene IDs into config ---
    # Both seed_images and video_gen read their respective keys.
    if args.force_scene:
        try:
            force_ids = [int(x.strip()) for x in args.force_scene.split(",")]
        except ValueError:
            _log(
                f"ERROR: --force-scene must be comma-separated integers, got: {args.force_scene}"
            )
            return 1
        config["seed_images.force_scene_ids"] = force_ids
        config["video_gen.force_scene_ids"] = force_ids
        _log(f"Force-scene: regen guard bypassed for scenes {force_ids}")

    # --- inject force flag ---
    if args.force:
        config["force"] = True

    # --- determine stage list ---
    if args.stages:
        try:
            stage_names = _resolve_stage_names(args.stages)
        except ValueError as exc:
            _log(f"ERROR: {exc}")
            return 1
    else:
        stage_names = list(_ALL_STAGES)

    _log(f"Stages:  {' → '.join(stage_names)}")

    # --- fail-fast on missing API keys ---
    key_errors = _check_api_keys(stage_names)
    if key_errors:
        for err in key_errors:
            _log(f"ERROR: {err}")
        return 1

    if args.dry_run:
        _log("[DRY-RUN] Mode active — no stages will execute.")

    # --- run stages ---
    run_start = time.monotonic()
    total_cost = 0.0
    outputs_produced: list[str] = []
    skipped_stages: list[str] = []

    for stage_name in stage_names:
        # VocalIsolateStage: check for Windows FFmpeg DLL incompatibility
        if stage_name == "vocal_isolate":
            try:
                _check_torchcodec_compat()
            except _TorchcodecIncompat as exc:
                _log(f"[{stage_name}] SKIPPED ({exc})")
                skipped_stages.append(stage_name)
                continue

        # Load stage instance
        try:
            stage = _import_stage(stage_name)
        except Exception as exc:  # noqa: BLE001
            _log(f"[{stage_name}] ERROR: could not import stage: {exc}")
            return 1

        # Check is_complete → skip
        if not args.force and stage.is_complete(project_dir):
            _log(f"[{stage_name}] SKIP  (outputs already present)")
            skipped_stages.append(stage_name)
            continue

        # Check validate_inputs → blocked
        missing = stage.validate_inputs(project_dir)
        if missing:
            _log(
                f"[{stage_name}] BLOCKED — missing required inputs:\n"
                + "\n".join(f"  {project_dir / m}" for m in missing)
            )
            _log("Pipeline halted. Fix missing inputs and re-run.")
            return 1

        if args.dry_run:
            _log(f"[{stage_name}] [DRY-RUN] would run")
            continue

        # Execute stage
        _log(f"[{stage_name}] START")
        stage_start = time.monotonic()
        try:
            result = stage.run(project_dir, brand_dir, config)
        except Exception as exc:  # noqa: BLE001
            _log(f"[{stage_name}] EXCEPTION: {exc}")
            return 1

        duration = time.monotonic() - stage_start
        cost_str = f"  cost=${result.cost_usd:.4f}" if result.cost_usd else ""
        _log(
            f"[{stage_name}] {result.status.upper()}  "
            f"({duration:.1f}s{cost_str})"
        )

        if result.status == "failed":
            _log(f"[{stage_name}] ERROR: {result.error}")
            _log("Pipeline halted. Fix the error above and re-run.")
            return 1

        if result.status == "paused":
            # Human-in-loop gate.  Not an error — clean stop.
            reason = result.metadata.get("reason", "")
            instructions = result.metadata.get("instructions", "")

            if reason == "awaiting_storyboard_approval":
                html_path = result.metadata.get("storyboard_html", "")
                _print_approval_banner(html_path, project_dir)
                # Best-effort: open the HTML in the default browser
                if html_path and Path(html_path).exists():
                    try:
                        webbrowser.open(Path(html_path).as_uri())
                    except Exception:  # noqa: BLE001
                        pass  # non-fatal — user can open manually

            elif reason == "awaiting_creative_brief":
                # character_sheet stage paused: creative-brief.md sentinel missing.
                # The sentinel error message comes from pipeline/sentinels.py.
                _log(f"[{stage_name}] PAUSED — {instructions or 'creative brief not yet written'}")
                _log(f"  Mood proposal: {project_dir / 'mood-proposal.md'}")
                _log("")
                _log("  Next steps:")
                _log("  1. Open mood-proposal.md and review the AI analysis")
                _log("  2. Run the Stage 2 chat gate in a the orchestrator session")
                _log(f"  3. the orchestrator writes creative-brief.md to {project_dir}")
                _log(f"  4. Re-run: python cli/run.py {project_dir}")

            elif reason == "awaiting_character_sheet_approval":
                # storyboard stage paused: character sheet not yet approved.
                _log(f"[{stage_name}] PAUSED — character sheet approval required")
                _log(f"  Review: {project_dir / 'character-sheet' / 'turnaround.png'}")
                _log("")
                _log("  When satisfied, approve:")
                _log(f"    touch {project_dir / 'character-sheet.approved'}")
                _log(f"  Then re-run: python cli/run.py {project_dir}")

            elif reason == "awaiting_settings_sheet_approval":
                # storyboard stage paused: settings sheet not yet approved (A1 gate).
                _log(f"[{stage_name}] PAUSED — settings sheet approval required")
                _log(f"  Review: {project_dir / 'settings-sheet' / 'settings-sheet.png'}")
                _log("")
                _log("  When satisfied, approve:")
                _log(f"    touch {project_dir / 'settings-sheet.approved'}")
                _log(f"  Then re-run: python cli/run.py {project_dir}")

            elif reason == "regen_limit_reached":
                # seed_images or video_gen hit the per-scene regen limit.
                # The decision prompt was already printed to stdout by the stage.
                # cli/run.py adds the re-run hint.
                sid = result.metadata.get("scene_id", "?")
                count = result.metadata.get("regen_count", "?")
                limit = result.metadata.get("regen_limit", "?")
                _log(
                    f"[{stage_name}] PAUSED — scene {sid} regen limit "
                    f"({count}/{limit}). Human decision required."
                )
                _log("")
                _log("  Options:")
                _log(f"    (1) Force another regen: python cli/run.py {project_dir} --force-scene {sid}")
                _log(f"    (2) Accept current output and skip scene {sid}")
                _log(f"    (3) Edit storyboard.json scene {sid} motion_prompt then re-run")

            else:
                # Generic pause (Mode A storyboard generation, or unknown reason)
                brief_path = result.metadata.get("brief_path", "")
                _log(f"[{stage_name}] PAUSED — human/agent handoff required")
                if brief_path:
                    _log(f"  Brief written to: {brief_path}")
                if instructions:
                    _log(f"  Next steps:\n  " + instructions.replace(". ", ".\n  "))
                if stage_name == "storyboard":
                    _log("Re-run the pipeline after storyboard.json is in place.")

            return 0  # not a failure — clean exit code

        total_cost += result.cost_usd
        outputs_produced.extend(result.outputs)

    # --- final summary ---
    elapsed = time.monotonic() - run_start
    _log("")
    _log(f"=== Pipeline complete ===")
    _log(f"Time:     {elapsed:.1f}s")
    _log(f"Cost:     ${total_cost:.4f}")
    _log(f"Outputs:  {len(outputs_produced)} files/dirs")
    if skipped_stages:
        _log(f"Skipped:  {', '.join(skipped_stages)}")
    if args.dry_run:
        _log("[DRY-RUN] No stages were actually executed.")

    return 0


# ---------------------------------------------------------------------------
# Torchcodec / demucs Windows compatibility check
# ---------------------------------------------------------------------------

class _TorchcodecIncompat(Exception):
    pass


def _check_torchcodec_compat() -> None:
    """Raise _TorchcodecIncompat on Windows if torchcodec FFmpeg DLL is incompatible.

    demucs imports torchcodec, which on Windows conflicts with the system FFmpeg DLL.
    This is a known limitation for v2.0 on Windows — vocal_isolate is skipped
    gracefully, not treated as a pipeline failure.
    """
    import platform
    if platform.system() != "Windows":
        return
    try:
        import torchcodec  # type: ignore[import]
        return  # installed and importable — assume OK
    except ImportError:
        # torchcodec not installed — demucs will likely hit the same DLL issue,
        # but let's let it fail at run time with the real error message
        return
    except Exception:
        raise _TorchcodecIncompat(
            "torchcodec FFmpeg DLL incompatibility on Windows — not blocking for v2.0"
        )


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    sys.exit(main())
