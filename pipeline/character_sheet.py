"""pipeline/character_sheet.py — Stage 3: Character Sheet generation as PipelineStage.

Stage: character_sheet
Reads:  project_dir/creative-brief.md             — Stage 2 output (REQUIRED — see pause gate)
        brand_dir/brand.json                       — character_sheet block + image_backend selection
        brand_dir/voice.json                       — optional additional context
        project_dir/source-uploads/*.{png,jpg,jpeg} — per-song photos (preferred)
        brand_dir/source-refs/*.png                — permanent reference pool (fallback)

Writes: project_dir/character-sheet/turnaround.png — generated character sheet (1024x1536)
        project_dir/character-sheet/manifest.json  — generation log
        project_dir/character-sheet/generation-log.md — append-only one-liner per attempt

Pause gate:
    If creative-brief.md is absent, returns status="paused" with instructions.
    The Stage 2 chat gate produces creative-brief.md; no code exists for Stage 2.

Approval gate wired into storyboard.py:
    storyboard.py checks for project_dir/character-sheet.approved sentinel before running.
    If absent, it returns status="paused" with instructions to touch the sentinel.

Key architecture change:
    Character sheets are now PER-PROJECT, not per-brand.
    Output: projects/<song>/character-sheet/turnaround.png
    NOT:    brands/<artist>/character-sheet/turnaround.png
    Brand-level sheets in brands/<artist>/character-sheet/ are HISTORICAL ONLY.

This stage wraps similar logic to pipeline/generate_character_sheet.py (the manual
CLI tool) but adapts it for orchestrated pipeline runs. The standalone script is
NOT modified — it remains available for manual brand-level sheet generation.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from backends.image.base import BackendError, ImageBackend
from backends.image.registry import get_image_backend
from pipeline.sentinels import check_sentinels
from pipeline.stage import PipelineStage, StageResult

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DEFAULT_OUTPUT_SIZE = "1024x1536"  # 9:16 portrait — matches generate_character_sheet.py turnaround mode
_DEFAULT_SEEDS_PER_CALL = 6
_COST_PER_IMAGE_USD = 0.35          # gpt-image-2 high quality (estimate)
_IMAGE_GLOB_PATTERNS = ("*.png", "*.jpg", "*.jpeg")

# Sections we extract from creative-brief.md to augment the character sheet prompt.
# Keys = what we call them internally, values = the ## heading to match in the brief.
_BRIEF_SECTIONS = {
    "wardrobe": "Wardrobe Direction",
    "lighting": "Lighting Direction",
    "mood": "Mood",
    "reference_filter": "Reference Filter",
    "stage_3_notes": "Stage 3 Notes",
}


class CharacterSheetStage(PipelineStage):
    """Generate a per-project character sheet using creative-brief.md as the constraint layer.

    The creative-brief.md (Stage 2 output) provides wardrobe direction, lighting direction,
    mood, and reference filter guidance that augment the brand's base prompt_template.
    Photos from source-uploads/ (song-specific) and source-refs/ (permanent pool) serve
    as reference seeds for character lock.

    Pause gate: returns status="paused" if creative-brief.md is absent. This is the natural
    wait for Stage 2 (the conversational chat gate) to complete.

    Approval gate: storyboard.py checks for character-sheet.approved before running.
    """

    name = "character_sheet"
    inputs = ("creative-brief.md",)
    outputs = ("character-sheet/turnaround.png", "character-sheet/manifest.json")

    def is_complete(self, project_dir: Path) -> bool:
        """Complete when turnaround.png and manifest.json both exist and are non-empty."""
        for rel in self.outputs:
            p = project_dir / rel
            if not p.exists() or p.stat().st_size == 0:
                return False
        return True

    def run(self, project_dir: Path, brand_dir: Path, config: dict) -> StageResult:
        if self.is_complete(project_dir):
            return StageResult(
                stage=self.name,
                status="skipped",
                outputs=list(self.outputs),
                duration_seconds=0.0,
            )

        t0 = time.monotonic()

        # --- sentinel gate (via central registry) ---
        # character_sheet requires creative-brief.md (Stage 2 chat gate output).
        # check_sentinels is the single source of truth — no inline path checks here.
        sentinel_ok, sentinel_err = check_sentinels(self.name, project_dir)
        if not sentinel_ok:
            return StageResult(
                stage=self.name,
                status="paused",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                metadata={
                    "reason": "awaiting_creative_brief",
                    "instructions": sentinel_err,
                },
            )

        # --- load brand ---
        try:
            brand = _load_json(brand_dir / "brand.json")
        except (FileNotFoundError, json.JSONDecodeError) as exc:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=f"brand.json error: {exc}",
            )

        # brand.json must have a character_sheet block for turnaround mode.
        # If absent, we still proceed but use a generic prompt fallback.
        char_sheet_cfg = brand.get("character_sheet", {})
        prompt_template = char_sheet_cfg.get("prompt_template", "")
        output_size = char_sheet_cfg.get("output_size", _DEFAULT_OUTPUT_SIZE)
        seeds_per_call = char_sheet_cfg.get("seeds_per_call", _DEFAULT_SEEDS_PER_CALL)

        if not prompt_template:
            # Fallback: build from character_descriptors if no prompt_template
            char = brand.get("character_descriptors", {})
            physical = char.get("physical_signature", "the artist")
            wardrobe = char.get("wardrobe_baseline", "dark elegant attire")
            prompt_template = (
                f"CHARACTER: {physical}. "
                f"WARDROBE: {wardrobe}. "
                "TURNAROUND: multiple angles showing the full character. "
                "AESTHETIC: dark ethereal cinematography, cold blue-violet color grade, "
                "single moonlight key source, deep shadows, film grain."
            )

        # --- parse creative-brief.md for constraint sections ---
        brief_path = project_dir / "creative-brief.md"
        brief_text = brief_path.read_text(encoding="utf-8")
        brief_sections = _parse_brief_sections(brief_text)

        # --- build photo seed list ---
        seed_paths = _collect_seeds(
            project_dir=project_dir,
            brand_dir=brand_dir,
            seeds_per_call=seeds_per_call,
        )

        if not seed_paths:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=(
                    "No seed images found. "
                    f"Add PNG files to {brand_dir / 'source-refs'} "
                    f"or {project_dir / 'source-uploads'}."
                ),
            )

        # --- build final prompt ---
        # Base: brand prompt_template
        # Augmented: creative-brief wardrobe + lighting + mood + stage_3_notes
        prompt = _build_prompt(prompt_template, brief_sections)

        # --- resolve image backend ---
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

        # --- ensure output directory ---
        output_dir = project_dir / "character-sheet"
        output_dir.mkdir(parents=True, exist_ok=True)

        # --- call image backend ---
        turnaround_path = output_dir / "turnaround.png"
        try:
            result = backend.generate(
                prompt=prompt,
                references=seed_paths,
                size=output_size,
                quality="high",
            )
        except BackendError as exc:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=f"Image backend error: {exc}",
            )

        if result.status == "rejected":
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=f"Character sheet generation rejected by moderation: {result.error}",
            )

        if result.status == "error" or result.image_bytes is None:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=f"Character sheet generation failed: {result.error}",
            )

        # --- save PNG ---
        try:
            turnaround_path.write_bytes(result.image_bytes)
        except OSError as exc:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=f"Failed to write turnaround.png: {exc}",
            )

        now_iso = datetime.now(timezone.utc).isoformat()
        seeds_used = [p.name for p in seed_paths]

        # Extract brief revision from frontmatter if present
        brief_revision = _parse_frontmatter_field(brief_text, "revision") or "1"

        # --- write manifest.json ---
        manifest = {
            "status": "completed",
            "cost_usd": _COST_PER_IMAGE_USD,
            "timestamp": now_iso,
            "model": backend_name,
            "prompt_used": prompt,
            "seeds_used": seeds_used,
            "brief_revision": brief_revision,
            "output_size": output_size,
            "project": project_dir.name,
            "brand": brand.get("name", brand_dir.name),
            **result.metadata,
        }
        manifest_path = output_dir / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

        # --- append to generation-log.md (one-liner, append-only) ---
        log_path = output_dir / "generation-log.md"
        log_line = (
            f"| {now_iso[:10]} | {project_dir.name} | turnaround "
            f"| seeds: {seeds_used} "
            f"| brief_rev: {brief_revision} "
            f"| cost: ${_COST_PER_IMAGE_USD:.2f} |"
        )
        _append_log(log_path, log_line)

        return StageResult(
            stage=self.name,
            status="completed",
            outputs=[
                "character-sheet/turnaround.png",
                "character-sheet/manifest.json",
                "character-sheet/generation-log.md",
            ],
            duration_seconds=time.monotonic() - t0,
            cost_usd=_COST_PER_IMAGE_USD,
            metadata={
                "seeds_used": seeds_used,
                "brief_revision": brief_revision,
                "output_size": output_size,
                "backend": backend_name,
            },
        )


# ---------------------------------------------------------------------------
# Creative-brief parsing
# ---------------------------------------------------------------------------

def _parse_brief_sections(brief_text: str) -> dict[str, str]:
    """Extract relevant sections from creative-brief.md using heading-based parsing.

    Each section runs from its ## heading until the next ## heading (or end of file).
    Returns a dict keyed by our internal names (from _BRIEF_SECTIONS).
    Strips frontmatter (--- ... ---) before parsing.
    """
    # Strip YAML frontmatter if present
    text = re.sub(r"^---\n.*?\n---\n", "", brief_text, flags=re.DOTALL)

    results: dict[str, str] = {}

    for internal_key, heading_text in _BRIEF_SECTIONS.items():
        # Match the ## heading and capture everything until the next ## or end
        pattern = rf"##\s+{re.escape(heading_text)}\s*\n(.*?)(?=\n##\s|\Z)"
        match = re.search(pattern, text, re.DOTALL)
        if match:
            content = match.group(1).strip()
            # Strip HTML comments (template instructions)
            content = re.sub(r"<!--.*?-->", "", content, flags=re.DOTALL).strip()
            # Skip placeholder values from the template
            if content and not content.startswith("{{"):
                results[internal_key] = content

    return results


def _parse_frontmatter_field(brief_text: str, field: str) -> str | None:
    """Extract a single YAML frontmatter field value from creative-brief.md."""
    match = re.search(rf"^{re.escape(field)}:\s*(.+)$", brief_text, re.MULTILINE)
    if match:
        return match.group(1).strip().strip('"').strip("'")
    return None


# ---------------------------------------------------------------------------
# Prompt construction
# ---------------------------------------------------------------------------

def _build_prompt(prompt_template: str, brief_sections: dict[str, str]) -> str:
    """Augment the brand prompt_template with creative-brief constraints.

    Structure:
        [brand base prompt]
        BRIEF WARDROBE: [from creative-brief]
        BRIEF LIGHTING: [from creative-brief]
        BRIEF MOOD: [from creative-brief]
        BRIEF NOTES: [stage_3_notes from creative-brief]
        REFERENCE FILTER: [reference_filter note — text only, not programmatic filtering]

    The reference filter is logged as a text constraint. We do not filter images
    programmatically in the MVP — the model receives it as directional guidance.
    """
    parts = [prompt_template.rstrip()]

    if brief_sections.get("wardrobe"):
        parts.append(f"\nBRIEF WARDROBE: {brief_sections['wardrobe']}")

    if brief_sections.get("lighting"):
        parts.append(f"\nBRIEF LIGHTING: {brief_sections['lighting']}")

    if brief_sections.get("mood"):
        parts.append(f"\nBRIEF MOOD: {brief_sections['mood']}")

    if brief_sections.get("stage_3_notes"):
        parts.append(f"\nBRIEF NOTES: {brief_sections['stage_3_notes']}")

    if brief_sections.get("reference_filter"):
        parts.append(f"\nREFERENCE FILTER (directional, not programmatic): {brief_sections['reference_filter']}")

    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Seed image collection
# ---------------------------------------------------------------------------

def _collect_seeds(
    project_dir: Path,
    brand_dir: Path,
    seeds_per_call: int,
) -> list[Path]:
    """Build the ordered seed list for character sheet generation.

    Order: project source-uploads/ first (song-specific, preferred), then
    brand source-refs/ to fill remaining slots up to seeds_per_call.

    This mirrors analyze_inputs._collect_images() but caps at seeds_per_call
    instead of _MAX_IMAGES.
    """
    selected: list[Path] = []

    # Step 1: project-specific uploads (preferred)
    uploads_dir = project_dir / "source-uploads"
    if uploads_dir.exists():
        for pattern in _IMAGE_GLOB_PATTERNS:
            for p in sorted(uploads_dir.glob(pattern)):
                if len(selected) >= seeds_per_call:
                    break
                if p not in selected:
                    selected.append(p)
            if len(selected) >= seeds_per_call:
                break

    # Step 2: brand source-refs to fill remaining slots
    if len(selected) < seeds_per_call:
        source_refs_dir = brand_dir / "source-refs"
        if source_refs_dir.exists():
            for p in sorted(source_refs_dir.glob("*.png")):
                if len(selected) >= seeds_per_call:
                    break
                if p not in selected:
                    selected.append(p)

    return selected


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _load_json(path: Path) -> dict:
    """Load and parse a JSON file. Raises FileNotFoundError or json.JSONDecodeError."""
    if not path.exists():
        raise FileNotFoundError(f"Required file not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _append_log(log_path: Path, line: str) -> None:
    """Append a single line to the generation log. Creates file if absent."""
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(line + "\n")
