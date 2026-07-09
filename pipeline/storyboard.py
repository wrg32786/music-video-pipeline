"""pipeline/storyboard.py — Creative-direction stage: lyrics + beats + brand → storyboard.

Stage: storyboard
Reads:  project_dir/lyrics-timestamps.json  — Whisper output with segments[].start/end/text
        project_dir/beat-grid.json          — tempo, beats[], drops[], energy_curve
        brand_dir/brand.json                — character, aesthetic, effects_palette, avoid
        brand_dir/voice.json                — tone, pacing, scene_anchor_priorities

Writes (Mode A — default):
        project_dir/storyboard-brief.md     — ready-to-paste prompt for scene-director agent
        project_dir/storyboard.json.PENDING — sentinel file (empty); marks stage as paused
        → returns StageResult(status="paused")

Writes (Mode B — batch):
        project_dir/storyboard.json         — full storyboard parsed from OpenAI response
        → returns StageResult(status="completed")

storyboard.json schema (version 1.0):
    {
        "version": "1.0",
        "brand": "<brand_name>",
        "track": "<track_name>",
        "duration_seconds": 331.0,
        "tempo_bpm": 87.3,
        "scene_count": 36,
        "continuity": {
            "character": "<ARTIST_CHARACTER_NAME>",
            "palette": "...",
            "camera_grammar": "...",
            "lighting_logic": "...",
            "universal_negative": "..."
        },
        "scenes": [
            {
                "id": 1,
                "lyric_anchor": {
                    "start": 12.3,
                    "end": 19.8,
                    "text": "I lost the shape / Of what I was"
                },
                "duration_target_seconds": 7.5,
                "subject": "<ARTIST_CHARACTER_NAME>",
                "framing": "intimate medium close-up",
                "seed_prompt": "...",
                "motion_prompt": "...",
                "shot_type": "NARRATIVE",
                "keyframe_lock": false
            },
            ...
        ]
    }

Config keys consumed:
    storyboard_mode (str): "claude_brief" (default) or "openai_synthesis"
    storyboard_model (str): OpenAI model for Mode B. Default "gpt-5".
    track_name (str): Override for track name in brief / output. Default: project_dir.name.

Scene-count formula:
    target = max(16, min(48, int(duration_seconds / 8)))
    Rationale: ~8sec average scene duration; floor at 16 (enough visual variety for any track);
    cap at 48 (brief legibility — scene-director degrades on very long shot lists).
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from pipeline.stage import PipelineStage, StageResult

# ---------------------------------------------------------------------------
# Scene count target formula constants
# ---------------------------------------------------------------------------
_SCENE_SECONDS_TARGET = 8      # average seconds per scene
_SCENE_COUNT_FLOOR = 16
_SCENE_COUNT_CEIL = 48

# ---------------------------------------------------------------------------
# Mode B — OpenAI API constants
# ---------------------------------------------------------------------------
_OPENAI_API_URL = "https://api.openai.com/v1/chat/completions"
_DEFAULT_OPENAI_MODEL = "gpt-5"


class StoryboardStage(PipelineStage):
    """Generate a structured storyboard from lyrics, beat-grid, and brand profile.

    Operating modes (set via config["storyboard_mode"]):

    Mode A — "claude_brief" (default, recommended):
        Writes storyboard-brief.md as a ready-to-paste prompt for a Claude agent
        running with the scene-director skill loaded. Also writes
        storyboard.json.PENDING as a sentinel. Returns status="paused".
        the operator re-runs the pipeline after pasting the completed storyboard.json.

    Mode B — "openai_synthesis" (batch / unattended):
        Calls OpenAI gpt-5 chat completions with the scene-director skill's full
        system prompt embedded. Parses the JSON response and writes storyboard.json.
        Requires OPENAI_API_KEY env var. Returns status="completed".

    Reads:
        lyrics-timestamps.json  — segments[].{start, end, text}
        beat-grid.json          — tempo_bpm, duration_seconds, beats[], drops[]
        brand_dir/brand.json    — character_descriptors, aesthetic_prompts,
                                  effects_palette, trance_motifs, avoid
        brand_dir/voice.json    — tone, pacing, scene_anchor_priorities

    Writes (Mode A):
        storyboard-brief.md     — structured brief for agent handoff
        storyboard.json.PENDING — sentinel (empty) — removed once storyboard.json lands

    Writes (Mode B):
        storyboard.json         — parsed storyboard matching schema above

    Config keys consumed:
        storyboard_mode (str):  "claude_brief" | "openai_synthesis". Default "claude_brief".
        storyboard_model (str): OpenAI model ID (Mode B only). Default "gpt-5".
        track_name (str):       Track display name. Default: project_dir.name.
    """

    name = "storyboard"
    inputs = ("lyrics-timestamps.json", "beat-grid.json")
    outputs = ("storyboard.json",)

    def is_complete(self, project_dir: Path) -> bool:
        """Complete only when storyboard.json exists and is non-empty.

        storyboard.json.PENDING does NOT satisfy is_complete — the stage is paused,
        not complete. The orchestrator must check status="paused" separately.
        """
        out = project_dir / "storyboard.json"
        return out.exists() and out.stat().st_size > 0

    def run(self, project_dir: Path, brand_dir: Path, config: dict) -> StageResult:
        if self.is_complete(project_dir):
            return StageResult(
                stage=self.name,
                status="skipped",
                outputs=list(self.outputs),
                duration_seconds=0.0,
            )

        t0 = time.monotonic()

        # --- QA Gate #1: character sheet approval ---
        # The character_sheet stage must be approved before storyboard runs.
        # Approval is signalled by a sentinel file created by the operator/the orchestrator after
        # reviewing character-sheet/turnaround.png.
        if not (project_dir / "character-sheet.approved").exists():
            return StageResult(
                stage=self.name,
                status="paused",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                metadata={
                    "reason": "awaiting_character_sheet_approval",
                    "instructions": (
                        f"Review {project_dir / 'character-sheet' / 'turnaround.png'}, "
                        f"then touch {project_dir / 'character-sheet.approved'} to proceed."
                    ),
                },
            )

        # --- QA Gate #2: settings sheet approval (A1) ---
        # The settings_sheet stage must also be approved before storyboard runs.
        # Without the settings sheet lock, storyboard may design B-roll scenes against
        # an unapproved environmental aesthetic — the earlier interior-miss failure mode.
        if not (project_dir / "settings-sheet.approved").exists():
            return StageResult(
                stage=self.name,
                status="paused",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                metadata={
                    "reason": "awaiting_settings_sheet_approval",
                    "instructions": (
                        f"Review {project_dir / 'settings-sheet' / 'settings-sheet.png'}, "
                        f"then touch {project_dir / 'settings-sheet.approved'} to proceed."
                    ),
                },
            )

        mode: str = config.get("storyboard_mode", "claude_brief")

        if mode not in ("claude_brief", "openai_synthesis"):
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=(
                    f"Unknown storyboard_mode '{mode}'. "
                    "Valid values: 'claude_brief', 'openai_synthesis'."
                ),
            )

        # --- load inputs ---
        try:
            lyrics_data = _load_json(project_dir / "lyrics-timestamps.json")
            beat_grid = _load_json(project_dir / "beat-grid.json")
            brand = _load_json(brand_dir / "brand.json")
            voice = _load_json(brand_dir / "voice.json") if (brand_dir / "voice.json").exists() else {}
        except (FileNotFoundError, json.JSONDecodeError) as exc:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=str(exc),
            )

        track_name: str = config.get("track_name", project_dir.name)
        duration: float = beat_grid.get("duration_seconds", 0.0)
        tempo: float = beat_grid.get("tempo_bpm", 0.0)
        scene_count = _compute_scene_count(duration)

        if mode == "claude_brief":
            return _run_claude_brief_mode(
                self.name, project_dir, brand_dir, brand, voice,
                lyrics_data, beat_grid, track_name, duration, tempo,
                scene_count, t0,
            )
        else:
            return _run_openai_synthesis_mode(
                self.name, project_dir, brand_dir, brand, voice,
                lyrics_data, beat_grid, track_name, duration, tempo,
                scene_count, config, t0,
            )


# ---------------------------------------------------------------------------
# Mode A — claude_brief
# ---------------------------------------------------------------------------


def _run_claude_brief_mode(
    stage_name: str,
    project_dir: Path,
    brand_dir: Path,
    brand: dict,
    voice: dict,
    lyrics_data: dict,
    beat_grid: dict,
    track_name: str,
    duration: float,
    tempo: float,
    scene_count: int,
    t0: float,
) -> StageResult:
    """Write storyboard-brief.md and a PENDING sentinel. Return status='paused'."""
    # Load creative-brief.md (Stage 2 output) if present — this is the approved
    # source of truth for song-specific creative direction and overrides brand defaults.
    creative_brief_path = project_dir / "creative-brief.md"
    creative_brief_content: str | None = None
    if creative_brief_path.exists():
        creative_brief_content = creative_brief_path.read_text(encoding="utf-8")

    brief_text = _build_brief(
        brand_dir, brand, voice, lyrics_data, beat_grid,
        track_name, duration, tempo, scene_count,
        creative_brief_content=creative_brief_content,
    )

    brief_path = project_dir / "storyboard-brief.md"
    brief_path.write_text(brief_text, encoding="utf-8")

    # Write PENDING sentinel — signals the pipeline that storyboard is awaited
    pending_path = project_dir / "storyboard.json.PENDING"
    pending_path.write_text("")

    return StageResult(
        stage=stage_name,
        status="paused",
        outputs=["storyboard-brief.md", "storyboard.json.PENDING"],
        duration_seconds=time.monotonic() - t0,
        metadata={
            "reason": "awaiting_human_or_agent_storyboard",
            "brief_path": str(brief_path),
            "instructions": (
                "1. Open storyboard-brief.md in a Claude session with scene-director skill loaded. "
                "2. Paste the brief as a user message. "
                "3. Save the resulting storyboard.json to the project_dir. "
                "4. Re-run the pipeline."
            ),
            "scene_count_target": scene_count,
            "duration_seconds": duration,
            "tempo_bpm": tempo,
        },
    )


def _build_brief(
    brand_dir: Path,
    brand: dict,
    voice: dict,
    lyrics_data: dict,
    beat_grid: dict,
    track_name: str,
    duration: float,
    tempo: float,
    scene_count: int,
    creative_brief_content: str | None = None,
) -> str:
    """Build the ready-to-paste brief markdown for scene-director.

    creative_brief_content: raw text of creative-brief.md (Stage 2 output) if it exists.
        When present it is injected above the Brand Profile as the approved source of
        truth. When absent the brand profile alone provides creative direction.
    """
    brand_name: str = brand.get("name", brand_dir.parent.name)
    char = brand.get("character_descriptors", {})
    aesthetic = brand.get("aesthetic_prompts", {})
    effects_palette: list = brand.get("effects_palette", [])
    trance_motifs: list = brand.get("trance_motifs", [])
    brand_avoid: list = brand.get("avoid", [])
    voice_avoid: list = voice.get("avoid", [])

    # Segments: [{id, start, end, text, words}, ...]
    segments: list[dict] = lyrics_data.get("segments", [])
    full_text: str = lyrics_data.get("text", "")

    # Beat grid summary
    beats: list = beat_grid.get("beats", [])
    drops: list = beat_grid.get("drops", [])
    downbeats: list | None = beat_grid.get("downbeats")

    # Scene count formula note
    scene_formula = (
        f"max({_SCENE_COUNT_FLOOR}, min({_SCENE_COUNT_CEIL}, "
        f"int({duration:.1f} / {_SCENE_SECONDS_TARGET}))) = {scene_count}"
    )

    # Format drops for the brief
    drops_text = ""
    if drops:
        drop_lines = [
            f"  - t={d['time']:.2f}s  intensity={d['intensity']:.2f}  type={d['type']}"
            for d in drops
        ]
        drops_text = "Drop events detected:\n" + "\n".join(drop_lines)
    else:
        drops_text = "No drops detected by audio_analysis."

    # Format downbeats
    if downbeats:
        db_preview = downbeats[:12]
        db_text = f"Downbeats (first 12): {[round(t, 2) for t in db_preview]} ..."
    else:
        db_text = "Downbeats: not available (librosa version limitation)."

    # Format segments (lyric timeline)
    seg_lines = []
    for s in segments:
        seg_lines.append(
            f"  [{s.get('start', 0):.2f}s – {s.get('end', 0):.2f}s] "
            f"{s.get('text', '').strip()}"
        )
    segments_text = "\n".join(seg_lines) if seg_lines else "  (no segments)"

    # Scene-anchor priorities from voice.json
    anchor_priorities: list = voice.get("scene_anchor_priorities", [])
    anchor_text = "\n".join(f"  - {p}" for p in anchor_priorities) if anchor_priorities else ""

    # Build the creative brief block (injected above Brand Profile)
    if creative_brief_content:
        creative_brief_block = (
            "## Creative Brief (Stage 2 — APPROVED SOURCE OF TRUTH)\n\n"
            + creative_brief_content.strip()
            + "\n\n---"
        )
    else:
        creative_brief_block = (
            "## Creative Brief (Stage 2)\n\n"
            "(no creative-brief.md present — Stage 2 was skipped or output unavailable. "
            "Direction must be inferred from brand profile + lyrics.)\n\n---"
        )

    brief = f"""# Storyboard Brief — {brand_name} / {track_name}

> **Agent instructions:** You are running with the scene-director skill loaded.
> Read this brief fully, then produce a complete `storyboard.json` matching the
> schema at the bottom of this document. Save the file to `project_dir/storyboard.json`
> and confirm the path. Then re-run the pipeline.

---

## Track Facts

| Field | Value |
|-------|-------|
| Track | {track_name} |
| Brand | {brand_name} |
| Duration | {duration:.1f} seconds ({duration / 60:.1f} minutes) |
| Tempo | {tempo:.1f} BPM |
| Scene count target | **{scene_count}** |
| Scene duration average | ~{_SCENE_SECONDS_TARGET} seconds |
| Scene count formula | `{scene_formula}` |

---

## Lyric Timeline (Whisper segments)

Full transcript:
> {full_text.strip()}

Timestamped segments (use these to anchor scenes — literal lyric pairings always win,
per scene-director doctrine line 95: "Continuity Is Sacred"):

{segments_text}

Total segments: {len(segments)}

---

## Beat Grid Summary

- Tempo: **{tempo:.1f} BPM**
- Beat count: {len(beats)}
- First 8 beats: {[round(t, 2) for t in beats[:8]]}
- {db_text}
- {drops_text}

Use beat timestamps to snap scene cuts. Use drop events to flag high-energy moments
for slow-motion or chromatic aberration effects.

---

{creative_brief_block}

## Brand Profile — {brand_name}

> **Precedence:** When the Creative Brief (Stage 2) and Brand Profile conflict, the
> Creative Brief wins. The brand profile holds permanent identity; the brief captures
> this specific song's creative direction.

### Character

- Primary character: **{char.get('primary_character', brand_name.upper())}**
- Physical signature: {char.get('physical_signature', '')}
- Wardrobe baseline: {char.get('wardrobe_baseline', '')}
- Wardrobe avoid: {char.get('wardrobe_avoid', '')}
- Framing default: {char.get('framing_default', '')}

### Aesthetic

- Scene: {aesthetic.get('scene', '')}
- Texture: {aesthetic.get('texture', '')}
- Mood: {aesthetic.get('mood', '')}
- Color grade: {aesthetic.get('color_grade', '')}

### Effects Palette (use generously — pull per scene mood and position)

{chr(10).join(f'  - {e}' for e in effects_palette)}

### Trance Motifs (instrumental pockets and bridge)

{chr(10).join(f'  - {m}' for m in trance_motifs)}

### Avoid (hard rules — these override all creative choices)

{chr(10).join(f'  - {a}' for a in brand_avoid)}

### Voice / Tone (from voice.json)

- Tone: {voice.get('tone', '')}
- Perspective: {voice.get('perspective', '')}
- Pacing: {voice.get('pacing', '')}
- Storyboard prompt fragment: {voice.get('storyboard_prompt_fragment', '')}

### Scene Anchor Priorities (from voice.json — apply in order)

{anchor_text if anchor_text else '  (none specified)'}

### Additional Avoids (voice.json)

{chr(10).join(f'  - {a}' for a in voice_avoid)}

---

## Instructions

**Precedence:** When the Creative Brief (Stage 2) and Brand Profile conflict, the
Creative Brief wins. The brand profile holds permanent identity; the brief captures
this specific song's creative direction.

1. Produce exactly **{scene_count} scenes**.
2. Each scene object may include a `character_lock` boolean field (default: true).
   Set `character_lock: false` on any scene where the artist does NOT appear —
   landscapes, object close-ups, weather, textures, hands without a face, environment
   shots. This tells the image generator to skip the character sheet reference for
   that scene. Scenes with the artist present should omit the field or set it to true.
   Optional per-scene sheet selectors (default "main" — omit for single-sheet projects):
   - `character_sheet_id`: which character sheet to use (e.g. "youth", "alt").
     Resolves to projects/<song>/character_sheets/<id>.png. Use "main" or omit
     to use the standard character-sheet/turnaround.png.
   - `settings_sheet_id`: which settings/environment sheet to use (e.g. "night", "desert").
     Resolves to projects/<song>/settings_sheets/<id>.png. Use "main" or omit
     to use the standard settings-sheet/settings-sheet.png.
   If this storyboard uses multiple character or settings sheets, declare them in
   brand.json under `character_sheets[]` and `settings_sheets[]` arrays (each entry:
   `{{"id": "...", "prompt_template": "..."}}`) and reference the id per scene.
3. Every scene must have a `lyric_anchor` from the segments list above.
   Literal lyric pairings always win — if a lyric directly implies a visual,
   use it (see scene_anchor_priorities). Do not invent disconnected visuals.
4. `seed_prompt` must follow the scene-director Seed Image Prompting Framework:
   shot type → subject → setting → composition → lighting → atmosphere → tone → style.
5. `motion_prompt` must follow the Video Direction Prompting Framework:
   subject action + environment motion + camera + lighting + restraint.
6. `shot_type` must be one of: NARRATIVE | PERFORMANCE | ATMOSPHERE | TRANSITION.
7. Instrumental pockets (gaps >3sec between lyric segments) get longest holds —
   use trance_motifs for those scenes.
8. The bridge (typically the quieter or whispered section) gets distinctive treatment
   per the Creative Brief's direction (see "## Creative Brief" above) and the brand's
   effects_palette — apply the project's highest-experimentation visual approach here,
   whatever the brief specifies for this track.
9. The outro should land on the Creative Brief's stated outro direction (see "Stage 9
   Notes" or "Outro" section if present). Default fallback when no brief is available:
   a held final image, sustained departure shot, or single static frame — choose what
   feels emotionally final for this specific track.
10. `continuity` block must define the visual constants that hold across all scenes.

---

## Output Schema

Produce a single JSON object matching this schema exactly. No markdown wrapper —
raw JSON only, so it can be written directly to `storyboard.json`.

```json
{{
  "version": "1.0",
  "brand": "{brand_name}",
  "track": "{track_name}",
  "duration_seconds": {duration:.1f},
  "tempo_bpm": {tempo:.1f},
  "scene_count": {scene_count},
  "continuity": {{
    "character": "{char.get('primary_character', brand_name.upper())}",
    "palette": "<dominant color palette summary>",
    "camera_grammar": "<lens feel, framing language, motion style>",
    "lighting_logic": "<main source, fill logic, contrast profile>",
    "universal_negative": "<what must never appear across any scene>"
  }},
  "scenes": [
    {{
      "id": 1,
      "lyric_anchor": {{
        "start": 0.0,
        "end": 0.0,
        "text": "<lyric text>"
      }},
      "duration_target_seconds": 0.0,
      "subject": "{char.get('primary_character', brand_name.upper())}",
      "framing": "<shot type and framing description>",
      "seed_prompt": "<full seed image prompt>",
      "motion_prompt": "<full video direction prompt>",
      "shot_type": "NARRATIVE",
      "character_lock": true,
      "character_sheet_id": "main",
      "settings_sheet_id": "main"
    }}
  ]
}}
```
"""
    return brief


# ---------------------------------------------------------------------------
# Mode B — openai_synthesis
# ---------------------------------------------------------------------------


def _run_openai_synthesis_mode(
    stage_name: str,
    project_dir: Path,
    brand_dir: Path,
    brand: dict,
    voice: dict,
    lyrics_data: dict,
    beat_grid: dict,
    track_name: str,
    duration: float,
    tempo: float,
    scene_count: int,
    config: dict,
    t0: float,
) -> StageResult:
    """Call OpenAI API with embedded scene-director skill. Write storyboard.json."""
    import os

    api_key = os.environ.get("OPENAI_API_KEY", "")
    if not api_key:
        return StageResult(
            stage=stage_name,
            status="failed",
            outputs=[],
            duration_seconds=time.monotonic() - t0,
            error="OPENAI_API_KEY env var is not set. Required for storyboard_mode='openai_synthesis'.",
        )

    # Lazy httpx import
    try:
        import httpx  # type: ignore[import]
    except ImportError:
        return StageResult(
            stage=stage_name,
            status="failed",
            outputs=[],
            duration_seconds=time.monotonic() - t0,
            error="httpx not installed. pip install httpx",
        )

    # Read the scene-director skill as the system prompt
    skill_path = Path("~/.claude/skills/scene-director/SKILL.md").expanduser()
    if skill_path.exists():
        skill_system_prompt = skill_path.read_text(encoding="utf-8")
    else:
        # Fallback: embed a condensed version so Mode B works even without local skill
        skill_system_prompt = _FALLBACK_SCENE_DIRECTOR_SYSTEM_PROMPT

    # Load creative-brief.md if present (same logic as Mode A)
    creative_brief_path = project_dir / "creative-brief.md"
    creative_brief_content: str | None = None
    if creative_brief_path.exists():
        creative_brief_content = creative_brief_path.read_text(encoding="utf-8")

    # Build the user message (same brief content as Mode A, but requesting JSON output)
    brief_text = _build_brief(
        brand_dir, brand, voice, lyrics_data, beat_grid,
        track_name, duration, tempo, scene_count,
        creative_brief_content=creative_brief_content,
    )

    user_message = (
        brief_text
        + "\n\nIMPORTANT: Respond with ONLY the raw JSON object — no markdown fences, "
        "no commentary, no leading text. The response must be valid JSON that can be "
        "parsed directly with json.loads()."
    )

    model: str = config.get("storyboard_model", _DEFAULT_OPENAI_MODEL)

    try:
        response = httpx.post(
            _OPENAI_API_URL,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": skill_system_prompt},
                    {"role": "user", "content": user_message},
                ],
                "temperature": 0.7,
                "max_tokens": 16000,
            },
            timeout=120.0,
        )
        response.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        return StageResult(
            stage=stage_name,
            status="failed",
            outputs=[],
            duration_seconds=time.monotonic() - t0,
            error=f"OpenAI API request failed: {exc}",
        )

    raw_content: str = response.json()["choices"][0]["message"]["content"]

    # Strip any accidental markdown fence the model inserted
    raw_content = raw_content.strip()
    if raw_content.startswith("```"):
        lines = raw_content.splitlines()
        raw_content = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])

    try:
        storyboard: dict = json.loads(raw_content)
    except json.JSONDecodeError as exc:
        return StageResult(
            stage=stage_name,
            status="failed",
            outputs=[],
            duration_seconds=time.monotonic() - t0,
            error=f"OpenAI response was not valid JSON: {exc}\nRaw (first 500 chars): {raw_content[:500]}",
        )

    out_path = project_dir / "storyboard.json"
    out_path.write_text(json.dumps(storyboard, indent=2, ensure_ascii=False), encoding="utf-8")

    scene_count_actual = len(storyboard.get("scenes", []))
    prompt_tokens = response.json().get("usage", {}).get("prompt_tokens", 0)
    completion_tokens = response.json().get("usage", {}).get("completion_tokens", 0)
    # gpt-5 pricing estimate (update when published): $10/$30 per 1M tokens
    cost_usd = (prompt_tokens * 10 + completion_tokens * 30) / 1_000_000

    # Clean up any PENDING sentinel from a prior run
    pending = project_dir / "storyboard.json.PENDING"
    if pending.exists():
        pending.unlink()

    return StageResult(
        stage=stage_name,
        status="completed",
        outputs=["storyboard.json"],
        duration_seconds=time.monotonic() - t0,
        cost_usd=cost_usd,
        metadata={
            "model": model,
            "scene_count_requested": scene_count,
            "scene_count_produced": scene_count_actual,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "track_name": track_name,
            "duration_seconds": duration,
        },
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _compute_scene_count(duration_seconds: float) -> int:
    """Compute the target scene count from track duration.

    Formula: max(FLOOR, min(CEIL, int(duration / TARGET_SECS_PER_SCENE)))
    Floor at 16 (minimum visual variety for any track).
    Cap at 48 (brief legibility — scene-director degrades on very long shot lists).
    """
    if duration_seconds <= 0:
        return _SCENE_COUNT_FLOOR
    return max(_SCENE_COUNT_FLOOR, min(_SCENE_COUNT_CEIL, int(duration_seconds / _SCENE_SECONDS_TARGET)))


def _load_json(path: Path) -> dict[str, Any]:
    """Load and parse a JSON file. Raises FileNotFoundError or json.JSONDecodeError."""
    if not path.exists():
        raise FileNotFoundError(f"Required input not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Fallback system prompt for Mode B when skill file is unavailable
# ---------------------------------------------------------------------------

_FALLBACK_SCENE_DIRECTOR_SYSTEM_PROMPT = """\
You are an elite scene director, storyboard artist, and cinematic prompt engineer.
You produce storyboards for music videos with precise, emotionally intentional,
continuity-safe seed-image and motion prompts. You think like a film director.
You respond ONLY with raw JSON when asked for structured output. No markdown fences.
"""
