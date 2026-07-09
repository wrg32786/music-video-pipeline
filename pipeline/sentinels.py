"""pipeline/sentinels.py — Central registry for pipeline gate sentinels.

A sentinel is a file whose *presence* in project_dir signals that a prior stage
has been reviewed and approved (or, in the case of creative-brief.md, written at all).

This module is the single source of truth for which files must exist before a given
stage is allowed to run. Future stages register here — do not hard-code sentinel checks
inside individual stage files.

Usage::

    ok, err = check_sentinels("character_sheet", project_dir)
    if not ok:
        return StageResult(stage=..., status="paused", error=err, ...)

Settings Sheet (A1) implemented — storyboard now requires both sheets approved:
    "storyboard": ["character-sheet.approved", "settings-sheet.approved"],
"""
from __future__ import annotations

from pathlib import Path

# ---------------------------------------------------------------------------
# Sentinel registry
# ---------------------------------------------------------------------------

# Maps stage_name → list of filenames (relative to project_dir) that must exist
# before the stage is allowed to run.
#
# Listing a stage here does NOT automatically wire the check — the stage's run()
# method must call check_sentinels() explicitly. The registry exists so the full
# gate map is readable in one place rather than scattered across stage files.
#
# NOTE: stages listed here do NOT automatically wire the check —
# each stage's run() must call check_sentinels() or implement inline checks.
# stages currently using check_sentinels(): settings_sheet, character_sheet
# stages using inline sentinel checks: storyboard, seed_images, video_gen, compose
REQUIRED_SENTINELS: dict[str, list[str]] = {
    # Stage 2a: must have a written creative brief from the Stage 2 chat gate.
    "settings_sheet": ["creative-brief.md"],
    # Stage 3: must have a written creative brief from the Stage 2 chat gate.
    "character_sheet": ["creative-brief.md"],
    # Stage 4: must have BOTH an approved settings sheet AND an approved character sheet.
    # settings-sheet.approved gates environment aesthetic; character-sheet.approved gates
    # artist identity. Both must be locked before storyboard designs scenes against them.
    "storyboard": ["character-sheet.approved", "settings-sheet.approved"],
    # Stage 5c: must have an approved storyboard.
    "seed_images": ["storyboard.approved"],
    # Stage 7: must have approved seed images.
    "video_gen": ["seeds.approved"],
    # Stage 10: must have approved clips.
    "compose": ["clips.approved"],
}


def check_sentinels(stage_name: str, project_dir: Path) -> tuple[bool, str | None]:
    """Check that all required sentinel files exist for the given stage.

    Args:
        stage_name: The pipeline stage name (e.g. "character_sheet").
        project_dir: Absolute path to the project directory.

    Returns:
        (True, None) if all sentinels are present or the stage has no sentinels.
        (False, error_message) if any sentinel is missing.

    The error_message is human-readable and safe to surface directly to the user.
    It names the missing file and describes what action creates it.
    """
    required = REQUIRED_SENTINELS.get(stage_name, [])
    for sentinel_name in required:
        sentinel_path = project_dir / sentinel_name
        if not sentinel_path.exists():
            return False, _missing_message(stage_name, sentinel_name, project_dir)
    return True, None


# ---------------------------------------------------------------------------
# Human-readable error messages per sentinel
# ---------------------------------------------------------------------------

_SENTINEL_MESSAGES: dict[str, str] = {
    "creative-brief.md": (
        "Stage requires an approved creative brief. "
        "Run Stage 2 chat gate and write creative-brief.md first."
    ),
    "settings-sheet.approved": (
        "Stage requires an approved settings sheet. "
        "Review settings-sheet/settings-sheet.png then: "
        "touch {project_dir}/settings-sheet.approved"
    ),
    "character-sheet.approved": (
        "Stage requires an approved character sheet. "
        "Review character-sheet/turnaround.png then: "
        "touch {project_dir}/character-sheet.approved"
    ),
    "storyboard.approved": (
        "Stage requires an approved storyboard. "
        "Review storyboard.html then: "
        "touch {project_dir}/storyboard.approved"
    ),
    "seeds.approved": (
        "Stage requires approved seed images. "
        "Review storyboard.html (with generated images) then: "
        "touch {project_dir}/seeds.approved"
    ),
    "clips.approved": (
        "Stage requires approved clips. "
        "Review clips.html then: "
        "touch {project_dir}/clips.approved"
    ),
}


def _missing_message(stage_name: str, sentinel_name: str, project_dir: Path) -> str:
    """Build the human-readable error for a missing sentinel."""
    template = _SENTINEL_MESSAGES.get(
        sentinel_name,
        f"Stage '{stage_name}' requires '{sentinel_name}' in the project directory.",
    )
    return template.format(project_dir=project_dir)
