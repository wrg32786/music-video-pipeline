"""pipeline/analyze_inputs.py — Stage 1 AI Analysis.

Stage: analyze_inputs
Reads:  project_dir/lyrics-timestamps.json  — Whisper output with segments[].start/end/text
        project_dir/beat-grid.json           — tempo, beats[], drops[], energy_curve
        brand_dir/brand.json                 — character, aesthetic, effects_palette, avoid
        brand_dir/voice.json                 — tone, pacing, scene_anchor_priorities
        brand_dir/source-refs/*.png          — permanent reference photo pool (fallback)
        project_dir/source-uploads/*         — optional per-song photos (preferred when present)

Writes: project_dir/mood-proposal.md         — ~300-word creative proposal (YAML frontmatter + 6 sections)
        project_dir/analyze-manifest.json    — cost/token/status log

Cost:   ~$0.05/run  (3-5K input tokens for images + lyrics + brand; 400-600 output tokens)
        Claude Sonnet pricing: $3/$15 per 1M tokens (input/output) as of 2026-01.

Auth:   ANTHROPIC_API_KEY env var. Raises BackendError with a clear message if absent.

Image cap: 12 images max (token cost control).
           source-uploads/ are preferred when present (more recent, song-specific).
           brand source-refs/ fill remaining slots up to the cap.
"""
from __future__ import annotations

import base64
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from backends.image.base import BackendError
from pipeline.stage import PipelineStage, StageResult

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_ANTHROPIC_API_URL = "https://api.anthropic.com/v1/messages"
_MODEL = "claude-sonnet-4-6"
_MAX_OUTPUT_TOKENS = 800      # proposal is ~300 words ≈ 400-600 tokens
_MAX_IMAGES = 12              # hard cap — each image ≈ 200-800 input tokens
_SONNET_PRICE_INPUT_PER_M = 3.0    # $ per 1M input tokens (Sonnet, 2026-01)
_SONNET_PRICE_OUTPUT_PER_M = 15.0  # $ per 1M output tokens

_IMAGE_GLOB_PATTERNS = ("*.png", "*.jpg", "*.jpeg")

_SYSTEM_PROMPT = (
    "You are a music video creative director. Read the lyrics + the artist photos "
    "+ the brand profile. Propose a creative direction for this specific song in "
    "~300 words. Be specific. Avoid generic mood words alone — every section should "
    "have concrete visual / emotional anchors. Output as markdown with exactly these "
    "6 sections, each preceded by a level-2 heading (##):\n\n"
    "## Mood\n"
    "## Story Arc\n"
    "## Emotional Arc\n"
    "## Visual Lane\n"
    "## Voice Direction\n"
    "## Wardrobe + Lighting Suggestion"
)


class AnalyzeInputsStage(PipelineStage):
    """Read song inputs + artist photos + brand profile → produce mood-proposal.md.

    The output feeds the Stage 2 conversational chat gate, where the orchestrator presents
    the proposal to the operator and collaborates to produce creative-brief.md. This stage
    has no knowledge of that conversation — it only writes the proposal.

    Inputs (declared for validate_inputs()):
        lyrics-timestamps.json — from Stage 0b Transcribe
        beat-grid.json         — from Stage 0d Audio Analysis

    Brand inputs (brand_dir, validated in run()):
        brand.json + voice.json — required
        source-refs/*.png       — optional; serve as image fallback

    Project-optional inputs:
        source-uploads/         — per-song images; preferred over source-refs when present

    Outputs:
        mood-proposal.md        — markdown with YAML frontmatter + 6 sections
        analyze-manifest.json   — cost/token/status log
    """

    name = "analyze_inputs"
    inputs = ("lyrics-timestamps.json", "beat-grid.json")
    outputs = ("mood-proposal.md", "analyze-manifest.json")

    def is_complete(self, project_dir: Path) -> bool:
        """Complete when both output files exist and are non-empty."""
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

        # --- validate API key ---
        api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        if not api_key:
            raise BackendError(
                "ANTHROPIC_API_KEY environment variable is not set. "
                "Fix: export ANTHROPIC_API_KEY=sk-ant-..."
            )

        # --- lazy httpx import ---
        try:
            import httpx  # type: ignore[import]
        except ImportError:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error="httpx not installed. pip install httpx",
            )

        # --- load required inputs ---
        try:
            lyrics_data = _load_json(project_dir / "lyrics-timestamps.json")
            beat_grid = _load_json(project_dir / "beat-grid.json")
        except (FileNotFoundError, json.JSONDecodeError) as exc:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=str(exc),
            )

        # --- load brand files ---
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

        voice: dict = {}
        voice_path = brand_dir / "voice.json"
        if voice_path.exists():
            try:
                voice = _load_json(voice_path)
            except json.JSONDecodeError as exc:
                return StageResult(
                    stage=self.name,
                    status="failed",
                    outputs=[],
                    duration_seconds=time.monotonic() - t0,
                    error=f"voice.json parse error: {exc}",
                )

        # --- build image list ---
        # Prefer source-uploads/ (song-specific); fill remaining slots from source-refs/.
        image_paths = _collect_images(
            project_dir=project_dir,
            brand_dir=brand_dir,
            max_images=_MAX_IMAGES,
        )

        # --- extract lyrics text ---
        lyrics_text = _extract_lyrics_text(lyrics_data)

        # --- build brand summary (concise, token-efficient) ---
        brand_summary = _build_brand_summary(brand, voice)

        # --- build Claude API request ---
        user_content = _build_user_content(lyrics_text, brand_summary, image_paths)

        try:
            response = httpx.post(
                _ANTHROPIC_API_URL,
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": _MODEL,
                    "max_tokens": _MAX_OUTPUT_TOKENS,
                    "system": _SYSTEM_PROMPT,
                    "messages": [{"role": "user", "content": user_content}],
                },
                timeout=120.0,
            )
            response.raise_for_status()
        except Exception as exc:  # noqa: BLE001
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=f"Claude API request failed: {exc}",
            )

        resp_json = response.json()

        # --- parse response ---
        try:
            proposal_body = resp_json["content"][0]["text"]
        except (KeyError, IndexError) as exc:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=f"Unexpected Claude API response shape: {exc}\nRaw: {str(resp_json)[:400]}",
            )

        usage = resp_json.get("usage", {})
        prompt_tokens = usage.get("input_tokens", 0)
        completion_tokens = usage.get("output_tokens", 0)
        cost_usd = (
            prompt_tokens * _SONNET_PRICE_INPUT_PER_M
            + completion_tokens * _SONNET_PRICE_OUTPUT_PER_M
        ) / 1_000_000

        # --- write mood-proposal.md ---
        now_iso = datetime.now(timezone.utc).isoformat()
        brand_name = brand.get("name", brand_dir.name)
        frontmatter = (
            "---\n"
            f"project: {project_dir.name}\n"
            f"brand: {brand_name}\n"
            f"created: {now_iso}\n"
            f"model: {_MODEL}\n"
            f"cost_usd: {round(cost_usd, 5)}\n"
            f"image_count_analyzed: {len(image_paths)}\n"
            "---\n\n"
            "# Mood Proposal\n\n"
        )
        proposal_path = project_dir / "mood-proposal.md"
        proposal_path.write_text(frontmatter + proposal_body, encoding="utf-8")

        # --- write analyze-manifest.json ---
        manifest = {
            "status": "completed",
            "cost_usd": round(cost_usd, 5),
            "timestamp": now_iso,
            "model": _MODEL,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "image_count": len(image_paths),
            "project": project_dir.name,
            "brand": brand_name,
        }
        manifest_path = project_dir / "analyze-manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

        return StageResult(
            stage=self.name,
            status="completed",
            outputs=["mood-proposal.md", "analyze-manifest.json"],
            duration_seconds=time.monotonic() - t0,
            cost_usd=cost_usd,
            metadata={
                "model": _MODEL,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "image_count": len(image_paths),
            },
        )


# ---------------------------------------------------------------------------
# Lyrics extraction — reuses the same segment-based approach as storyboard.py
# ---------------------------------------------------------------------------

def _extract_lyrics_text(lyrics_data: dict) -> str:
    """Concatenate all segment texts from lyrics-timestamps.json into a single string.

    Prefers the top-level 'text' field when present (faster). Falls back to
    joining segments[].text for files that omit the full-text summary field.

    This mirrors the approach in storyboard.py:_build_brief() — keep them in sync
    if the lyrics-timestamps.json schema evolves.
    """
    full_text = lyrics_data.get("text", "").strip()
    if full_text:
        return full_text

    segments = lyrics_data.get("segments", [])
    return " ".join(s.get("text", "").strip() for s in segments if s.get("text", "").strip())


# ---------------------------------------------------------------------------
# Image collection
# ---------------------------------------------------------------------------

def _collect_images(project_dir: Path, brand_dir: Path, max_images: int) -> list[Path]:
    """Build the ordered analysis image list.

    Order: project source-uploads/ first (song-specific), then brand source-refs/
    (permanent pool) to fill remaining slots. Caps at max_images total.

    Uses source-uploads preferentially because they are the most recent / song-specific
    reference material. source-refs/ are the permanent fallback pool.
    """
    selected: list[Path] = []

    # Step 1: song-specific uploads (preferred)
    uploads_dir = project_dir / "source-uploads"
    if uploads_dir.exists():
        for pattern in _IMAGE_GLOB_PATTERNS:
            for p in sorted(uploads_dir.glob(pattern)):
                if len(selected) >= max_images:
                    break
                if p not in selected:
                    selected.append(p)
            if len(selected) >= max_images:
                break

    # Step 2: brand source-refs to fill remaining slots
    if len(selected) < max_images:
        source_refs_dir = brand_dir / "source-refs"
        if source_refs_dir.exists():
            for p in sorted(source_refs_dir.glob("*.png")):
                if len(selected) >= max_images:
                    break
                if p not in selected:
                    selected.append(p)

    return selected


# ---------------------------------------------------------------------------
# Brand summary (concise for token efficiency)
# ---------------------------------------------------------------------------

def _build_brand_summary(brand: dict, voice: dict) -> str:
    """Build a concise brand context string for the Claude prompt.

    Keeps to essential identity signals — full brand.json verbatim would be
    noisy and token-expensive alongside 12 images. The storyboard stage handles
    the verbose brand injection; this is the compressed version for the proposal.
    """
    char = brand.get("character_descriptors", {})
    aesthetic = brand.get("aesthetic_prompts", {})
    avoid = brand.get("avoid", [])
    voice_tone = voice.get("tone", "")
    voice_pacing = voice.get("pacing", "")

    parts = [
        f"Artist brand: {brand.get('name', 'Unknown')}",
    ]
    if char.get("physical_signature"):
        parts.append(f"Character: {char['physical_signature']}")
    if char.get("wardrobe_baseline"):
        parts.append(f"Wardrobe baseline: {char['wardrobe_baseline']}")
    if aesthetic.get("mood"):
        parts.append(f"Aesthetic mood: {aesthetic['mood']}")
    if aesthetic.get("color_grade"):
        parts.append(f"Color grade: {aesthetic['color_grade']}")
    if voice_tone:
        parts.append(f"Voice tone: {voice_tone}")
    if voice_pacing:
        parts.append(f"Pacing: {voice_pacing}")
    if avoid:
        parts.append(f"Hard avoids: {'; '.join(avoid[:6])}")  # cap at 6 to control tokens

    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Claude API user content builder
# ---------------------------------------------------------------------------

def _build_user_content(
    lyrics_text: str,
    brand_summary: str,
    image_paths: list[Path],
) -> list[dict]:
    """Build the multimodal user content list for the Claude API call.

    Structure:
        [text block: lyrics + brand summary]
        [image block: photo 1]
        [image block: photo 2]
        ...

    Images are base64-encoded and sent as image/jpeg or image/png content blocks.
    PNG files stay as PNG (Claude accepts both). JPEG/JPG files sent as image/jpeg.
    """
    content: list[dict] = []

    # Text block: lyrics + brand context
    text_block = (
        f"## Song Lyrics\n\n{lyrics_text}\n\n"
        f"## Brand Profile\n\n{brand_summary}\n\n"
        "## Task\n\n"
        "Analyze the lyrics and the artist photos above, combined with the brand profile, "
        "and produce a creative proposal for this music video. "
        "Be specific about visual and emotional anchors for each section."
    )
    content.append({"type": "text", "text": text_block})

    # Image blocks
    for img_path in image_paths:
        try:
            img_bytes = img_path.read_bytes()
        except OSError:
            # Skip unreadable images — don't fail the whole stage for one bad file
            continue

        ext = img_path.suffix.lower()
        media_type = "image/jpeg" if ext in (".jpg", ".jpeg") else "image/png"

        content.append({
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": media_type,
                "data": base64.standard_b64encode(img_bytes).decode("ascii"),
            },
        })

    return content


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _load_json(path: Path) -> dict:
    """Load and parse a JSON file. Raises FileNotFoundError or json.JSONDecodeError."""
    if not path.exists():
        raise FileNotFoundError(f"Required input not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))
