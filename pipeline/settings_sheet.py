"""pipeline/settings_sheet.py — Stage 2a: Settings Sheet generation as PipelineStage.

Stage: settings_sheet
Reads:  project_dir/creative-brief.md              — Stage 2 output (REQUIRED — see pause gate)
        brand_dir/brand.json                        — settings_sheet block, image_backend, locations,
                                                      aesthetic_prompts
        brand_dir/voice.json                        — optional tone context

Writes: project_dir/settings-sheet/settings-sheet.png   — generated environment grid
        project_dir/settings-sheet/manifest.json         — generation log
        project_dir/settings-sheet/generation-log.md     — append-only one-liner per attempt

Pause gate:
    If creative-brief.md is absent, returns status="paused" with instructions.
    This enforces that Stage 2 (chat gate) must complete before the settings sheet can generate.

Approval gate wired into storyboard.py:
    storyboard.py checks for project_dir/settings-sheet.approved before running.
    If absent, returns status="paused" with instructions to touch the sentinel.
    Approval command: touch <project_dir>/settings-sheet.approved

Stage order:
    Stage 2: chat-gate brief    → creative-brief.md      ← gated
    Stage 2a: settings_sheet    → settings-sheet.png      ← settings-sheet.approved gate
    Stage 3: character_sheet    → turnaround.png          ← character-sheet.approved gate
    Stage 4: storyboard         → storyboard.json         ← BOTH approved gates required

What the grid depicts (per Settings Sheet Doctrine):
    - Interiors: 1-3 panel options (primary, secondary, transitional)
    - Exteriors: 1-3 panel options (primary exterior, hero landscape, night variant)
    - Light schemes: day / night exterior, interior practical
    - Palette swatches: dominant tones, accent colors, forbidden colors
    - Period / era markers: 1-2 reference props anchoring the aesthetic era
    - Weather / atmosphere: default condition + variant

Grid layout:
    Config-driven via brand.json["settings_sheet"]["grid_layout"] (default: 2x3).
    ALL config lives in cascade: brand.json → project/config.yaml.
    The stage itself is brand-agnostic — same code path for any artist.

Cost: ~$0.35 per generation (gpt-image-2 high quality).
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

# Default output dimensions. Settings sheet uses landscape (3:2) to show
# multiple environment panels side-by-side — matches seed_images.py scene output.
_DEFAULT_OUTPUT_SIZE = "1536x1024"

# Default grid layout description used in the prompt if brand.json omits it.
_DEFAULT_GRID_LAYOUT = "2x3 grid"

# Estimated cost per gpt-image-2 high quality generation.
_COST_PER_IMAGE_USD = 0.35

# Creative-brief sections to extract for environment direction.
# These map internal key names → the ## heading text to match in creative-brief.md.
_BRIEF_SECTIONS = {
    "visual_lane": "Visual Lane",
    "locations": "Locations",
    "lighting": "Lighting Direction",
    "mood": "Mood",
    "stage_2a_notes": "Stage 2a Notes",
    "settings_sheet_notes": "Settings Sheet Notes",
}


class SettingsSheetStage(PipelineStage):
    """Generate a per-project environment settings sheet using creative-brief.md as the
    aesthetic constraint layer.

    The settings sheet locks the project's environmental aesthetic (interiors, exteriors,
    light schemes, palette, period markers, weather) before any scene-level seed generation
    begins. This prevents the aesthetic drift that occurred in an earlier production: 33 scenes
    generated against the wrong interior aesthetic because no environment gate existed.

    Pause gate:
        Returns status="paused" if creative-brief.md is absent. This waits for Stage 2
        (the conversational chat gate) to complete.

    Approval gate:
        storyboard.py checks for settings-sheet.approved before running.
        The principal reviews settings-sheet/settings-sheet.png, then:
            touch <project_dir>/settings-sheet.approved

    Idempotency:
        If settings-sheet/settings-sheet.png and settings-sheet/manifest.json both exist
        and are non-empty, run() returns status="skipped" immediately. Safe to re-run.
    """

    name = "settings_sheet"
    inputs = ("creative-brief.md",)
    outputs = (
        "settings-sheet/settings-sheet.png",
        "settings-sheet/manifest.json",
    )

    def is_complete(self, project_dir: Path) -> bool:
        """Complete when settings-sheet.png and manifest.json both exist and are non-empty."""
        for rel in self.outputs:
            p = project_dir / rel
            if not p.exists() or p.stat().st_size == 0:
                return False
        return True

    def run(self, project_dir: Path, brand_dir: Path, config: dict) -> StageResult:
        """Generate the settings sheet image.

        Flow:
            1. Idempotency check — skip if outputs exist.
            2. Sentinel gate — pause if creative-brief.md absent.
            3. Load brand.json for settings_sheet config block.
            4. Parse creative-brief.md for environment direction sections.
            5. Build the generation prompt from brand base + brief constraints.
            6. Call image backend.
            7. Write PNG, manifest.json, generation-log.md.
            8. Return StageResult.
        """
        if self.is_complete(project_dir):
            return StageResult(
                stage=self.name,
                status="skipped",
                outputs=list(self.outputs),
                duration_seconds=0.0,
            )

        t0 = time.monotonic()

        # --- sentinel gate ---
        # settings_sheet requires creative-brief.md (Stage 2 chat gate output).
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

        # --- extract settings_sheet config block ---
        # brand.json["settings_sheet"] is optional. Sensible defaults apply for any artist.
        ss_cfg: dict = brand.get("settings_sheet", {})
        output_size: str = ss_cfg.get("output_size", config.get("settings_sheet.output_size", _DEFAULT_OUTPUT_SIZE))
        grid_layout: str = ss_cfg.get("grid_layout", config.get("settings_sheet.grid_layout", _DEFAULT_GRID_LAYOUT))
        prompt_template: str = ss_cfg.get("prompt_template", "")

        # --- parse creative-brief.md for environment direction ---
        brief_path = project_dir / "creative-brief.md"
        brief_text = brief_path.read_text(encoding="utf-8")
        brief_sections = _parse_brief_sections(brief_text)
        brief_revision = _parse_frontmatter_field(brief_text, "revision") or "1"

        # --- build final prompt ---
        prompt = _build_prompt(
            brand=brand,
            ss_cfg=ss_cfg,
            prompt_template=prompt_template,
            brief_sections=brief_sections,
            grid_layout=grid_layout,
        )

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
        output_dir = project_dir / "settings-sheet"
        output_dir.mkdir(parents=True, exist_ok=True)

        # --- call image backend ---
        # Settings sheet has NO portrait reference seeds — it is environment-only.
        # We intentionally pass an empty reference list so no character bleeds in.
        sheet_path = output_dir / "settings-sheet.png"
        try:
            result = backend.generate(
                prompt=prompt,
                references=[],  # no portrait seeds — environment only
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
                error=f"Settings sheet generation rejected by moderation: {result.error}",
            )

        if result.status == "error" or result.image_bytes is None:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=f"Settings sheet generation failed: {result.error}",
            )

        # --- save PNG ---
        try:
            sheet_path.write_bytes(result.image_bytes)
        except OSError as exc:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=f"Failed to write settings-sheet.png: {exc}",
            )

        now_iso = datetime.now(timezone.utc).isoformat()

        # --- write manifest.json ---
        manifest = {
            "status": "completed",
            "cost_usd": _COST_PER_IMAGE_USD,
            "timestamp": now_iso,
            "model": backend_name,
            "prompt_used": prompt,
            "output_size": output_size,
            "grid_layout": grid_layout,
            "brief_revision": brief_revision,
            "project": project_dir.name,
            "brand": brand.get("name", brand_dir.name),
            **result.metadata,
        }
        manifest_path = output_dir / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
        )

        # --- append to generation-log.md (one-liner, append-only) ---
        log_path = output_dir / "generation-log.md"
        log_line = (
            f"| {now_iso[:10]} | {project_dir.name} | settings-sheet "
            f"| grid: {grid_layout} "
            f"| brief_rev: {brief_revision} "
            f"| cost: ${_COST_PER_IMAGE_USD:.2f} |"
        )
        _append_log(log_path, log_line)

        return StageResult(
            stage=self.name,
            status="completed",
            outputs=[
                "settings-sheet/settings-sheet.png",
                "settings-sheet/manifest.json",
                "settings-sheet/generation-log.md",
            ],
            duration_seconds=time.monotonic() - t0,
            cost_usd=_COST_PER_IMAGE_USD,
            metadata={
                "brief_revision": brief_revision,
                "output_size": output_size,
                "grid_layout": grid_layout,
                "backend": backend_name,
            },
        )


# ---------------------------------------------------------------------------
# Creative-brief parsing
# ---------------------------------------------------------------------------


def _parse_brief_sections(brief_text: str) -> dict[str, str]:
    """Extract environment-relevant sections from creative-brief.md.

    Each section runs from its ## heading until the next ## heading or EOF.
    Strips YAML frontmatter (--- ... ---) before parsing.
    Returns a dict keyed by internal names (from _BRIEF_SECTIONS).
    """
    # Strip YAML frontmatter
    text = re.sub(r"^---\n.*?\n---\n", "", brief_text, flags=re.DOTALL)

    results: dict[str, str] = {}
    for internal_key, heading_text in _BRIEF_SECTIONS.items():
        pattern = rf"##\s+{re.escape(heading_text)}\s*\n(.*?)(?=\n##\s|\Z)"
        match = re.search(pattern, text, re.DOTALL)
        if match:
            content = match.group(1).strip()
            # Strip HTML template comments
            content = re.sub(r"<!--.*?-->", "", content, flags=re.DOTALL).strip()
            # Skip unfilled template placeholders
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


def _build_prompt(
    brand: dict,
    ss_cfg: dict,
    prompt_template: str,
    brief_sections: dict[str, str],
    grid_layout: str,
) -> str:
    """Build the full generation prompt for the settings sheet.

    If brand.json["settings_sheet"]["prompt_template"] is set, it is used as the
    authoritative base (same pattern as character_sheet TurnaroundMode). Otherwise,
    we synthesize a prompt from brand aesthetic_prompts + locations + brief sections.

    The prompt instructs the model to generate a multi-panel grid showing:
        - Interior panels: primary + secondary locations with established lighting/dressing
        - Exterior panels: primary landscape, hero shot, night variant
        - Light scheme panels: day exterior, night exterior, interior practical
        - Palette swatches, period markers, weather/atmosphere

    All environmental — NO artist faces, NO characters.

    Structure:
        [brand base or synthesized environment base]
        GRID: {grid_layout} showing interior and exterior environments
        LOCATIONS: {from brief or brand}
        LIGHTING: {from brief}
        MOOD: {from brief}
        PALETTE: {brand colors}
        AVOID: characters, faces, people, artist likeness
        SETTINGS SHEET NOTES: {from brief}
    """
    if prompt_template:
        # Brand-provided authoritative template — augment with brief sections only
        parts = [prompt_template.rstrip()]
    else:
        # Synthesize from brand aesthetic_prompts and locations
        aesthetic = brand.get("aesthetic_prompts", {})
        locations = brand.get("locations", [])
        colors = brand.get("colors", {})

        scene_desc = aesthetic.get("scene", "cinematic real environments, natural photography")
        texture_desc = aesthetic.get("texture", "worn surfaces, authentic spaces")
        mood_desc = aesthetic.get("mood", "intimate, grounded, emotionally resonant")

        location_list = (
            " | ".join(str(loc) for loc in locations[:6])
            if locations else "interior rooms, sparse landscapes, outdoor settings"
        )

        color_values = " ".join(
            f"{k}: {v}" for k, v in list(colors.items())[:6]
        ) if colors else ""

        base_parts = [
            f"ENVIRONMENT SETTINGS SHEET for a music video.",
            f"STYLE: {scene_desc}.",
            f"TEXTURE: {texture_desc}.",
            f"BASE MOOD: {mood_desc}.",
        ]
        if location_list:
            base_parts.append(f"CANDIDATE LOCATIONS: {location_list}.")
        if color_values:
            base_parts.append(f"COLOR PALETTE: {color_values}.")

        parts = [" ".join(base_parts)]

    # Grid instruction — always explicit so the model produces a structured panel layout
    parts.append(
        f"\nGRID LAYOUT: {grid_layout}. "
        "Each panel depicts ONE distinct environment: "
        "interiors (show primary room with established lighting + dressing, "
        "secondary room if multi-location, transitional space), "
        "exteriors (primary landscape, hero wide shot, night exterior variant). "
        "Include palette swatch strip, 1-2 period/era marker props (e.g. specific furniture, "
        "vintage object, architectural detail), and weather/atmosphere label per panel. "
        "DO NOT include any human faces, artist likenesses, or characters — "
        "environments and objects only."
    )

    # Augment from creative-brief sections
    if brief_sections.get("visual_lane"):
        parts.append(f"\nVISUAL LANE: {brief_sections['visual_lane']}")

    if brief_sections.get("locations"):
        parts.append(f"\nSPECIFIC LOCATIONS: {brief_sections['locations']}")

    if brief_sections.get("lighting"):
        parts.append(f"\nLIGHTING DIRECTION: {brief_sections['lighting']}")

    if brief_sections.get("mood"):
        parts.append(f"\nMOOD: {brief_sections['mood']}")

    # Stage-specific notes take precedence — most specific direction
    notes = brief_sections.get("stage_2a_notes") or brief_sections.get("settings_sheet_notes")
    if notes:
        parts.append(f"\nSETTINGS SHEET NOTES: {notes}")

    parts.append("\nAVOID: human faces, artist likeness, characters, people, crowd scenes.")

    return "\n".join(parts)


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
