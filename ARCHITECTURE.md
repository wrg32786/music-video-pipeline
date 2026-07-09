# Music Video Pipeline — Architecture

This pipeline takes a song (audio + lyrics) and an artist brand profile and produces a fully composed music video as a single MP4. It works by generating a shot-by-shot storyboard, rendering one reference image per scene, submitting each image to a video-gen API for motion, and compositing the clips with audio in FFmpeg. Human QA gates at four points prevent expensive regen of work that was never approved.

The pipeline is designed around swappable Lego bricks: every stage subclasses `PipelineStage`, every backend implements `VideoBackend`, brands are filesystem folders, and per-scene assets are independently regen-able. Swap a backend, drop a new brand folder, regen one scene — nothing else breaks.

---

## Stage Status Legend

| Status | Meaning |
|--------|---------|
| `EXISTS` | Stage is implemented and working in production |
| `EXTEND` | Stage exists; needs targeted additions described below |
| `WIRE` | Code exists outside the stage registry; needs promotion to `PipelineStage` subclass |
| `BUILD NEW` | Does not exist yet; implementation required |
| `HARDEN` | Core logic exists but project-specific one-offs need to be merged into the stage |

---

## The 10-Stage Flow

| # | Stage | File | Status |
|---|-------|------|--------|
| 0a | Bootstrap | `cli/bootstrap.py` | EXTEND |
| 0b | Transcribe | `pipeline/transcribe.py` | EXISTS |
| 0c | Vocal Isolate | `pipeline/vocal_isolate.py` | EXISTS |
| 0d | Audio Analysis | `pipeline/audio_analysis.py` | EXISTS |
| 1 | AI Analysis | `pipeline/analyze_inputs.py` | BUILD NEW |
| 2 | Chat Gate | (protocol, no code) | BUILD NEW |
| 3 | Character Sheet | `pipeline/character_sheet.py` | WIRE |
| 4 | QA Gate #1 — Character Sheet | `character-sheet.approved` sentinel | BUILD NEW |
| 5a | Storyboard | `pipeline/storyboard.py` | EXTEND |
| 5b | Effects Planner | `pipeline/effects_planner.py` | EXISTS |
| 5c | Seed Images | `pipeline/seed_images.py` | EXISTS |
| 6 | QA Gate #2 — Storyboard/Seeds | `storyboard.approved` sentinel | EXISTS |
| 7 | Video Clips | `pipeline/video_gen.py` | EXTEND |
| 8 | QA Gate #3 — Video Clips | `clips.approved` sentinel | BUILD NEW |
| 9 | Final Compose | `pipeline/compose.py` | HARDEN |
| 10 | QA Gate #4 — Final | `final.approved` sentinel | BUILD NEW |

---

## Per-Stage Detail

### Stage 0 — Ingest (4 sub-stages)

Stage 0 consists of four sequential sub-stages that must all complete before Stage 1 (AI Analysis) can read their outputs. Sub-stage 0a is the only manual step; 0b–0d run automatically as the first three pipeline stages when `cli/run.py` is invoked.

---

#### Stage 0a — Bootstrap

**File:** `cli/bootstrap.py`
**Status:** EXTEND
**Trigger:** Manual one-time CLI command per project

Scaffolds the project directory. Extended signature:

```bash
python cli/bootstrap.py \
  --artist your-artist \
  --track your-track \
  --audio /path/to/song.wav \
  --lyrics /path/to/lyrics.txt \
  --images /path/to/shoot-photos/   # optional: per-song source uploads
```

Creates:

```
projects/<artist>-<track>/
  audio/song.wav
  lyrics.txt
  source-uploads/     # optional per-song photos (supplements brand source-refs/)
  config.yaml         # auto-generated from brand defaults
```

The `--images` flag is optional. When provided, photos land in `source-uploads/` and the character sheet stage draws from both `brand/source-refs/` and `source-uploads/` when selecting reference photos.

---

#### Stage 0b — Transcribe

**File:** `pipeline/transcribe.py`
**Status:** EXISTS
**Trigger:** Auto-runs as first pipeline stage in `cli/run.py` orchestration

Runs Whisper (medium model) locally — no API call. Transcribes `audio/song.wav` and aligns word-level timestamps to the existing `lyrics.txt`.

Why local Whisper instead of the Whisper API: the API has a 25 MB file cap that excludes most lossless WAVs.

**Inputs:** `audio/song.wav`, `lyrics.txt`
**Outputs:** `lyrics-timestamps.json`

---

#### Stage 0c — Vocal Isolate

**File:** `pipeline/vocal_isolate.py`
**Status:** EXISTS
**Trigger:** Auto-runs after 0b completes

Runs Demucs (`htdemucs` model) as a local subprocess. Separates the audio into two stems.

**Inputs:** `audio/song.wav`
**Outputs:** `stems/vocals.wav`, `stems/instrumental.wav`

The instrumental stem feeds the beat analysis in 0d. The vocal stem is available to downstream stages (e.g., Hedra lip-sync when that backend is activated).

---

#### Stage 0d — Audio Analysis

**File:** `pipeline/audio_analysis.py`
**Status:** EXISTS
**Trigger:** Auto-runs after 0c completes

Runs Librosa locally — deterministic, no randomness. Detects beat grid, drop moments, and energy profile across the track timeline.

**Inputs:** `stems/instrumental.wav` (or falls back to `audio/song.wav`)
**Outputs:** `beat-grid.json`

`beat-grid.json` is consumed by Stage 5b (Effects Planner) to anchor drop-triggered effects to precise timestamps.

---

### Stage 1 — AI Analysis

**File:** `pipeline/analyze_inputs.py`
**Status:** BUILD NEW (~150 LOC)

Reads lyrics, any uploaded images in `source-uploads/`, and the full brand profile. Calls the Claude API. Outputs `mood-proposal.md` (~300 words) to the project root.

`mood-proposal.md` covers:
- Proposed mood and emotional arc across the song's timeline
- Story arc (or mood-piece rationale for non-narrative artists)
- Visual lane: lighting palette, location archetypes, color grade direction
- Voice direction: pacing, shot rhythm, effects palette priorities
- Wardrobe/character-state notes for the character sheet stage

Reuses lyric and brand-reading scaffolding from `pipeline/storyboard.py:_build_brief()`.

**Inputs:** `lyrics.txt`, `source-uploads/` (optional), `brands/<artist>/brand.json`, `brands/<artist>/voice.json`
**Outputs:** `mood-proposal.md`

---

### Stage 2 — Chat Gate

**Status:** BUILD NEW (protocol, no code)

This stage is a conversation inside the Claude Code session — no Python required.

1. the orchestrator presents `mood-proposal.md` in the session
2. You discuss, refine direction, propose alternatives — multi-round until resolved
3. When you say "go," the orchestrator writes `creative-brief.md` to the project root

`creative-brief.md` is the locked creative direction for this song. All downstream stages (character sheet, storyboard) read it as a constraint. It is not overwritten by subsequent pipeline runs.

**Inputs:** `mood-proposal.md` + conversation
**Outputs:** `creative-brief.md` (written by the orchestrator at end of conversation)

---

### Stage 3 — Character Sheet

**File:** `pipeline/character_sheet.py` (promoted from `pipeline/generate_character_sheet.py`)
**Status:** WIRE

`generate_character_sheet.py` exists and works. Promote it to a `PipelineStage` subclass in `pipeline/character_sheet.py`.

This stage reads `creative-brief.md` for wardrobe, lighting, and mood direction. It selects the best reference photos from `brand/source-refs/` and optionally `source-uploads/` that match the emotional lane defined in the brief. Generates the turnaround PNG.

**Critical change from prior architecture:** Character sheets are now PER-PROJECT, not per-brand.

- Output goes to: `projects/<song>/character-sheet/turnaround.png`
- NOT to: `brands/<artist>/character-sheet/turnaround.png`

The brand keeps `source-refs/` as the permanent reference photo pool. Existing brand-level character sheets are retained as historical records but are not generated going forward.

**Inputs:** `creative-brief.md`, `brands/<artist>/source-refs/`, `source-uploads/` (optional)
**Outputs:** `character-sheet/turnaround.png`

---

### Stage 4 — QA Gate #1: Character Sheet

**Sentinel:** `character-sheet.approved`
**Status:** BUILD NEW

Pipeline pauses after character sheet generation. the orchestrator surfaces the turnaround PNG.

Gate loop:
1. the orchestrator shows `character-sheet/turnaround.png`
2. You review. Options:
   - **Approve:** the orchestrator touches `character-sheet.approved` → pipeline resumes to Stage 5a
   - **Request changes:** Chat with the orchestrator ("more wardrobe variation, less makeup") → the orchestrator edits `creative-brief.md` wardrobe direction → re-runs character_sheet stage → loop back to review
3. Multi-round until approved

---

### Stage 5a — Storyboard

**File:** `pipeline/storyboard.py`
**Status:** EXTEND

Works in two modes:

**Mode A (default):** Writes `storyboard-brief.md` for the scene-director skill to consume. You paste the brief into a scene-director session, get back the JSON, paste it into `storyboard.json`. Pipeline resumes.

**Mode B:** Direct GPT-5 call that writes `storyboard.json` automatically.

**Extension required:** Read `creative-brief.md` as an additional constraint layer on top of the existing brand profile injection. The creative brief's mood, visual lane, and wardrobe notes must flow into the storyboard prompt.

**Inputs:** `lyrics-timestamps.json`, `beat-grid.json`, `creative-brief.md`, brand profile
**Outputs:** `storyboard.json` (or `storyboard-brief.md` in Mode A)

---

### Stage 5b — Effects Planner

**File:** `pipeline/effects_planner.py`
**Status:** EXISTS

Deterministic rule engine — no LLM call, no API cost, no randomness. Reads the storyboard and beat grid and writes per-scene effect events back into an enriched storyboard file. Replayable: run it twice on the same inputs and you get identical output.

**Inputs:** `storyboard.json`, `beat-grid.json`, `brands/<artist>/brand.json["effects_palette"]`
**Outputs:** `storyboard-enriched.json` (same structure as `storyboard.json` with `effect_events[]` added per scene)

What it injects:

| Trigger | Effect |
|---------|--------|
| Drop events (from `beat-grid.json`) | `speed_ramp` anchored to drop timestamp |
| Instrumental pockets > 3s | `extended_hold` with `trance_motifs` |
| Section: intro | `particles` + `grain` overlays |
| Section: chorus / drop | `anamorphic`, `chromatic_aberration`, `slow_mo` |
| Section: bridge | `kaleidoscope`, `reverse`, `double_exposure` |
| Section: outro | `smoke`, `mirrors`, `bokeh` |

Max 2 overlays per scene. All effect names must exist in the brand's `effects_palette` — the planner will not inject effects the brand hasn't declared.

`storyboard-enriched.json` is what Stage 9 (compose) reads, not `storyboard.json` directly.

---

### Stage 5c — Seed Images

**File:** `pipeline/seed_images.py`
**Status:** EXISTS

Generates `images/scene-NN.png` (one per storyboard scene) and writes `storyboard.html` as a visual reviewer. No changes needed.

**Cost:** ~$0.35/scene with gpt-image-2
**Outputs:** `images/scene-*.png`, `storyboard.html`

---

### Stage 6 — QA Gate #2: Storyboard / Seeds

**Sentinel:** `storyboard.approved`
**Status:** EXISTS (proven in production)

`storyboard.html` opens automatically in your browser. Per-scene grid shows PNG, shot type, lyric anchor, framing description, and status badge.

Gate loop:
1. Review all scene PNGs in the grid
2. Options:
   - **Approve all:** `touch projects/<slug>/storyboard.approved` → pipeline runs video_gen
   - **Regen one scene:** Delete the PNG + edit `seed_prompt` in `storyboard.json` → re-run seed_images stage → loop
   - **Redo scene completely:** Edit both `seed_prompt` and `motion_prompt` in `storyboard.json` → regen image and clip

---

### Stage 7 — Video Clips

**File:** `pipeline/video_gen.py`
**Status:** EXTEND

Generates `clips/scene-NN.mp4` by submitting each seed image + motion prompt to the configured video backend (Veo by default).

**Extension required:** Auto-generate `clips.html` viewer on completion — same pattern as `storyboard.html`. Per-clip preview with scene ID, duration, shot type, lyric anchor, and status badge.

**Cost:** ~$0.40/scene with Veo
**Outputs:** `clips/scene-*.mp4`, `clips.html`

---

### Stage 8 — QA Gate #3: Video Clips

**Sentinel:** `clips.approved`
**Status:** BUILD NEW

`clips.html` opens automatically in your browser.

Gate loop:
1. Review per-clip video previews
2. Options:
   - **Approve all:** the orchestrator touches `clips.approved` → pipeline runs compose
   - **Regen one clip:** Chat with the orchestrator → the orchestrator edits `motion_prompt` in `storyboard.json` → `rm clips/scene-NN.mp4` → re-runs video_gen for that scene → loop

---

### Stage 9 — Final Compose

**File:** `pipeline/compose.py`
**Status:** HARDEN

Core compose logic exists. Project-specific tweaks (trim+slow scenes, xfade pairs, intro title overlay) currently live in `projects/<x>/_build_final_v4.py` as a one-off script. This script is being deprecated.

**Hardening:** merge those features into `compose.py` driven by `projects/<x>/compose.config.json`:

```json
{
  "intro_fade_seconds": 1.5,
  "outro_fade_seconds": 2.0,
  "trim_slow_scenes": [3, 5, 17, 32],
  "xfade_pairs": [[39, 40]],
  "xfade_duration_seconds": 0.6,
  "title_overlay": {
    "text": "ARTIST NAME",
    "font_size": 120,
    "duration_seconds": 5.0,
    "letter_reveal_interval_seconds": 0.3
  }
}
```

**Also bundled in this hardening pass:**
- Auto-30fps normalization in video_gen (24fps freeze bug fix)
- `keyframe_lock` per-scene config (currently constructor-only)
- `apply_overlays` bug fix (currently crashes on CA two-pass branch)
- Universal H.264 / yuv420p output by default (replace yuv444p)

**Inputs:** `clips/scene-*.mp4`, `compose.config.json`, `audio/`
**Outputs:** `output/final.mp4`

---

### Stage 10 — QA Gate #4: Final

**Sentinel:** `final.approved`
**Status:** BUILD NEW

Gate loop:
1. Review `output/final.mp4`
2. Options:
   - **Approve:** the orchestrator touches `final.approved` → pipeline complete
   - **Request changes:** Chat with the orchestrator → the orchestrator edits `compose.config.json` → re-runs compose → loop

Example change requests handled at this gate:
- "shorten intro to 1s" → edit `compose.config.json` `intro_fade_seconds` → re-run compose
- "kill the xfade at 39-40" → remove entry from `compose.config.json` `xfade_pairs` → re-run compose
- "scene 7 motion bad" → goes back to Stage 8 (edit storyboard.json + regen clip + re-approve clips + re-compose)

---

## Effects System

Every visual effect in a finished music video came from one of two paths. Understanding which path to use for a given effect is the core judgment call in visual production.

### Path 1: Generation-Time Effects (baked into the AI clip)

Described in `storyboard.json[scene].motion_prompt` and submitted to Veo or Runway alongside the seed image. The video generation model renders mist, lens flare, smoke, color cast, slow-motion-feel, and other effects inside the 8-second clip itself.

This is where approximately 80% of a finished video's visual quality comes from. The `motion-prompt-changelog.md` in `projects/<slug>/` documents the full iteration history on these prompts — which phrasings produced which results.

Generation-time effects are cheaper (no additional FFmpeg pass), higher-fidelity (the model composes the effect with the motion natively), and harder to adjust after the fact (requires a clip regen). They are the default choice for anything involving mist, atmospheric haze, light flare, natural slow motion, depth of field, or any effect that needs to feel physically integrated with the scene.

### Path 2: Compose-Time Effects (post-applied via FFmpeg)

Three sub-layers:

**Brand effects palette** (`brands/<artist>/brand.json["effects_palette"]`) — declares what effects are available for this artist. This is a curated list, not an exhaustive registry. A dark-aesthetic artist's palette might have entries like: slow-motion, double exposure, mirror reflections, anamorphic blue lens flare, particle systems, smoke/fog, extreme shallow DOF, chromatic aberration, kaleidoscopic mirror fragmentation, subtle film grain, lens distortion, reverse-time motion, tracking match-cuts.

**Effects planner** (`pipeline/effects_planner.py`) — deterministic rule engine (Stage 5b). Reads palette + beat-grid + section position and injects per-scene `effect_events[]` into `storyboard-enriched.json`. No LLM, no API cost, fully replayable.

**Compose handlers** (`pipeline/compose.py`) — actual FFmpeg filter implementations. Current wiring status:

| Effect | Status |
|--------|--------|
| chromatic_aberration | Wired |
| color_flash | Wired |
| film_grain | Wired |
| vignette | Wired |
| reverse_time_motion | Wired |
| anamorphic_flare_blue | Deferred |
| particle_systems | Deferred |
| kaleidoscopic_mirror_fragmentation | Deferred |
| double_exposure | Deferred |
| smoke_fog_roll | Deferred |
| mirror_reflections | Deferred |
| extreme_shallow_dof | Deferred |
| lens_distortion_breathing | Deferred |
| tracking_match_cuts | Deferred |

Most deferred effects are easier to bake at generation-time via `motion_prompt` than to implement in FFmpeg. They remain deferred until the generation-time approach proves insufficient.

### Per-Project Compose Config

`projects/<song>/compose.config.json` lets you tweak compose behavior per-song without editing pipeline code. This replaces the one-off `_build_final_v4.py` scripts. Full schema:

```json
{
  "trim_slow_scenes": [
    {"scene_id": 3, "trim_intro_seconds": 1.0, "speed_factor": 0.8},
    {"scene_id": 5, "trim_intro_seconds": 1.0, "speed_factor": 0.8}
  ],
  "xfade_pairs": [
    {"from_scene": 39, "to_scene": 40, "duration_seconds": 0.6}
  ],
  "intro_title": {
    "text": "ARTIST NAME",
    "reveal_pattern": "letter_cascade",
    "duration_seconds": 5.0,
    "font": "default",
    "position": "center"
  },
  "intro_fade_seconds": 1.5,
  "outro_fade_seconds": 2.0,
  "audio_fade_out_seconds": 3.0,
  "apply_overlays": true,
  "keyframe_lock_scenes": [19]
}
```

**An early production's actual config** (currently hardcoded in `_build_final_v4.py`, migrating to this schema):
- `trim_slow_scenes`: scenes 3, 5, 17, 32 — each trims 1s intro, slows to 0.8x
- `xfade_pairs`: scene 39→40 over 0.6s
- `intro_title`: "ARTIST NAME" letter-cascade reveal over 5s, center position
- `keyframe_lock_scenes`: [19]

**Known gap:** `apply_overlays: false` is the current safe default. The compose.py CA two-pass branch has a bug (M5a, tracked in the hardening backlog). P1 fix. Set `apply_overlays: true` only after that fix ships.

---

## Brand vs Project Separation

```
brands/
  <artist>/                        ← PERMANENT artist identity
    brand.json                     ← visual profile, character descriptors, backends
    voice.json                     ← storytelling voice, storyboard prompt fragments
    bio.md                         ← artist background
    source-refs/                   ← permanent reference photo pool (all sessions)
    character-sheet/               ← HISTORICAL ONLY (not generated going forward)

projects/
  <artist>-<track>/                ← PER-SONG state
    audio/song.wav
    lyrics.txt
    source-uploads/                ← optional per-song photos (supplements source-refs/)
    mood-proposal.md               ← Stage 1 output
    creative-brief.md              ← Stage 2 output (locked)
    character-sheet/
      turnaround.png               ← Stage 3 output (per-project, not per-brand)
    character-sheet.approved       ← Gate 1 sentinel
    storyboard.json
    storyboard-brief.md            ← Mode A intermediate
    storyboard.html
    storyboard.approved            ← Gate 2 sentinel
    images/
      scene-01.png
      scene-02.png
      ...
    clips/
      scene-01.mp4
      scene-02.mp4
      ...
    clips.html
    clips.approved                 ← Gate 3 sentinel
    compose.config.json            ← per-project compose overrides
    output/
      final.mp4
    final.approved                 ← Gate 4 sentinel
    regen-log.md                   ← every regen request appended here
    config.yaml
    manifest.json
```

**Deprecation note:** `brands/<artist>/character-sheet/` was the prior source of truth. Each song now generates its own character sheet driven by its creative brief. The brand's `source-refs/` folder remains the permanent photo pool that feeds character sheet generation across all songs.

---

## Modularity Guarantees

Every stage subclasses `PipelineStage` (`pipeline/stage.py`) with two required contracts:

```python
class MyStage(PipelineStage):
    name = "my-stage"
    inputs = ("required-input.json",)    # relative to project_dir
    outputs = ("output-file.png",)       # relative to project_dir

    def run(self, project_dir, brand_dir, config) -> StageResult: ...
    def is_complete(self, project_dir) -> bool: ...
```

- `is_complete()` — orchestrator calls this before `run()` to skip already-finished stages
- `validate_inputs()` — inherited; checks all declared inputs exist before running
- `run()` must be idempotent: when `is_complete()` returns True, return `StageResult(status='skipped')`
- No in-memory state between stages — file-based handoff only

**Backend pluggability:** image and video backends are registry-pluggable via `brand.json`:

```json
{
  "image_backend": "openai",
  "video_backend": "runway"
}
```

Swap backends per-brand or per-project without touching pipeline code. Add a new backend by implementing `VideoBackend` (`backends/base.py`) and registering it in `backends/video/registry.py`.

**Brand pluggability:** brands are folders. Drop `brands/<name>/brand.json` + `voice.json` and it's available immediately.

**Project independence:** projects are folders with independent state. Re-running one project never touches another.

**Per-scene regen:** each scene's assets are independently regen-able via file presence + manifest skip-status. Delete one file, re-run the stage, only that asset regenerates.

---

## QA Gate Pattern

All four gates follow the same pattern:

1. **Sentinel file** checked by the next stage before it runs
2. **Pipeline pauses** with `status="paused"` if sentinel absent — clean exit code 0, not a failure
3. **HTML viewer** auto-generated and auto-opened in browser for visual review
4. **Human reviews artifacts** in the session — chat requests interpreted by the orchestrator
5. **Multi-round** — regen → review → regen loop until satisfied
6. **the orchestrator touches the sentinel** when you say "go" — pipeline resumes

Gate sentinels and their blocking stages:

| Sentinel | Blocks |
|----------|--------|
| `character-sheet.approved` | Stage 5a (Storyboard) |
| `storyboard.approved` | Stage 7 (Video Clips) |
| `clips.approved` | Stage 9 (Compose) |
| `final.approved` | Delivery |

**Example gate interaction (Stage 6):**

```
[the orchestrator] Seed images complete. Opening storyboard.html in browser.
        41 scenes generated. Review the grid.

[the operator]  Scene 7 has wrong lighting — she looks warm. Redo it.

[the orchestrator] Deleting images/scene-07.png. Editing storyboard.json scene 7
        seed_prompt to add cold moonlight emphasis. Re-running seed_images
        for scene 7 only.

        → rm projects/your-artist-your-track/images/scene-07.png
        → python cli/run.py projects/your-artist-your-track/ --stages seed_images

[the operator]  Better. Approve all.

[the orchestrator] → touch projects/your-artist-your-track/storyboard.approved
        Proceeding to video_gen.
```

---

## Selective Regen / Asset Reuse

All stages use manifest-based skip: if `manifest.json[scene].status == "ok"` and the output file exists, the scene is skipped.

To regen one scene:
1. Delete the output file
2. Re-run the stage (full stage run is safe — other scenes skip)
3. Manifest updates with a new entry for the changed scene

Nothing already-approved gets re-done unless explicitly requested.

Every regen request is appended to `projects/<x>/regen-log.md`. This formalizes the `motion-prompt-changelog.md` pattern established in earlier productions.

---

## Config Cascade

Config merges left-to-right (rightmost wins):

| Priority | Source | Notes |
|----------|--------|-------|
| 1 (lowest) | `config/defaults.yaml` | Repo-wide defaults |
| 2 | `brands/<artist>/brand.json["pipeline_defaults"]` | Artist-level overrides |
| 3 | `projects/<song>/config.yaml` | Per-song overrides |
| 4 | `projects/<song>/compose.config.json` | Compose-specific overrides (NEW) |
| 5 (highest) | CLI flags | Per-run overrides |

All keys are documented in `config/defaults.yaml`.

---

## Conversational Regen Translator

the orchestrator interprets natural-language QA requests into file operations and stage re-runs. Common patterns:

**Single image regen:**
```
[the operator]  Redo scene 3 image — more fog.
[the orchestrator] Edit storyboard.json scene 3 seed_prompt → add fog emphasis
        rm projects/<x>/images/scene-03.png
        python cli/run.py projects/<x>/ --stages seed_images
```

**Single clip regen:**
```
[the operator]  Scene 7 motion bad, more deliberate.
[the orchestrator] Edit storyboard.json scene 7 motion_prompt → add deliberate pacing
        rm projects/<x>/clips/scene-07.mp4
        python cli/run.py projects/<x>/ --stages video_gen
```

**Full scene replacement (image + clip):**
```
[the operator]  Swap scene 14 completely.
[the orchestrator] Edit storyboard.json scene 14 seed_prompt + motion_prompt
        rm projects/<x>/images/scene-14.png
        rm projects/<x>/clips/scene-14.mp4
        python cli/run.py projects/<x>/ --stages seed_images,video_gen
```

**Compose adjustment:**
```
[the operator]  Shorten intro to 1s.
[the orchestrator] Edit compose.config.json → intro_fade_seconds: 1.0
        python cli/run.py projects/<x>/ --stages compose
```

**Character sheet revision:**
```
[the operator]  Character sheet needs more wardrobe variation.
[the orchestrator] Edit creative-brief.md wardrobe direction
        rm projects/<x>/character-sheet/turnaround.png
        python cli/run.py projects/<x>/ --stages character_sheet
```

All regen requests are appended to `regen-log.md` with timestamp and description.

---

## Directory Layout

### Brand directory (permanent, per artist)

```
brands/
  <artist>/
    brand.json              ← visual profile: colors, lighting, character descriptors,
                              backend selection, aesthetic_prompts, effects_palette
    voice.json              ← storyboard voice: tone, pacing, scene_anchor_priorities,
                              copy_guidelines, avoid list
    bio.md                  ← artist background (injected into analysis + storyboard)
    source-refs/            ← permanent reference photo pool
      photo-001.png
      photo-002.png
      ...
    character-sheet/        ← HISTORICAL ONLY — not generated going forward
      turnaround.png
```

### Project directory (per song)

```
projects/
  your-artist-your-track/
    config.yaml             ← project-level config overrides
    audio/
      song.wav
    lyrics.txt
    lyrics-timestamps.json  ← Stage 0 transcribe output
    beat-grid.json          ← Stage 0 audio_analysis output
    source-uploads/         ← optional: per-song reference photos
    mood-proposal.md        ← Stage 1 output
    creative-brief.md       ← Stage 2 output (locked creative direction)
    character-sheet/
      turnaround.png        ← Stage 3 output
    character-sheet.approved
    storyboard-brief.md     ← Stage 5a Mode A intermediate
    storyboard.json         ← Stage 5a output (41 scenes for Hollowproof)
    storyboard-enriched.json← effects_planner output
    storyboard.html         ← Stage 5c visual reviewer
    storyboard.approved
    images/
      scene-01.png
      scene-02.png
      ...                   ← Stage 5c output
    clips/
      scene-01.mp4
      scene-02.mp4
      ...                   ← Stage 7 output
    clips.html              ← Stage 7 viewer
    clips.approved
    compose.config.json     ← per-project compose overrides (NEW)
    output/
      final.mp4             ← Stage 9 output
    final.approved
    regen-log.md            ← append-only log of every regen request
    manifest.json           ← per-scene status tracking
    refs/                   ← legacy (manifest.json["character_sheet_source"] pointer)
```

---

## Key Files Reference

| File | Role |
|------|------|
| `pipeline/stage.py` | `PipelineStage` ABC + `StageResult` dataclass — base contract for all stages |
| `cli/run.py` | Orchestrator — stage registry, config merge, QA gate handling, dry-run |
| `cli/bootstrap.py` | Project scaffolding |
| `cli/sheet.py` | Character sheet CLI (wraps `generate_character_sheet.py`) |
| `pipeline/storyboard.py` | Storyboard generation (Mode A: brief → scene-director; Mode B: direct GPT-5) |
| `pipeline/seed_images.py` | gpt-image-2 image generation + `storyboard.html` viewer |
| `pipeline/video_gen.py` | Video backend dispatch + polling + manifest tracking |
| `pipeline/compose.py` | FFmpeg concat + effects + audio mux |
| `pipeline/generate_character_sheet.py` | Character sheet generator (to be promoted to `pipeline/character_sheet.py`) |
| `backends/base.py` | `VideoBackend` ABC |
| `backends/video/registry.py` | Backend registry — maps brand.json `video_backend` to class |
| `backends/video/veo.py` | Google Veo backend |
| `backends/video/runway.py` | RunwayML backend |
| `backends/video/hedra.py` | Hedra Character-3 backend (lip-sync) |
| `config/defaults.yaml` | Repo-wide config defaults |
| `brands/README.md` | Brand schema documentation |

---

## Unit Economics (reference production)

| Stage | Cost | Notes |
|-------|------|-------|
| AI Analysis (Claude) | ~$0.05 | Single API call, ~1K tokens |
| Seed Images (gpt-image-2) | ~$0.35/scene | 41 scenes = ~$14 |
| Video Clips (Veo 3.1) | ~$0.40/scene | 41 scenes = ~$16 |
| Compose (FFmpeg) | $0 | Local compute |
| **Total** | **~$25–30** | Per 5-minute track |

Wall clock: ~45 min with default parallelism (4 concurrent image workers, 2 concurrent video workers).

---

## Adding a New Artist

```bash
# 1. Create brand profile
mkdir -p brands/<artist>/source-refs
# Edit brands/<artist>/brand.json (copy from brands/default/brand.json as template)
# Edit brands/<artist>/voice.json
# Edit brands/<artist>/bio.md
# Add reference photos to brands/<artist>/source-refs/

# 2. Scaffold first project
python cli/bootstrap.py \
  --artist <artist> \
  --track <trackname> \
  --audio /path/to/song.wav \
  --lyrics /path/to/lyrics.txt

# 3. Run pipeline
python cli/run.py projects/<artist>-<trackname>/
```

The pipeline pauses at Stage 2 (Chat Gate) for creative direction, at Stage 4 (character sheet approval), at Stage 6 (storyboard approval), at Stage 8 (clips approval), and at Stage 10 (final approval). All other stages run without intervention.

---

## Stack & Dependencies

### Providers in Use

| Provider | Model / Service | Used For | Auth Env Var | Cost |
|----------|----------------|----------|--------------|------|
| OpenAI | gpt-image-2 (`/images/edits`) | Character sheet, seed images | `OPENAI_API_KEY` | $0.35/image (high quality) |
| OpenAI | gpt-5 chat | Storyboard Mode B (optional) | `OPENAI_API_KEY` | ~$10/$30 per 1M tokens |
| Anthropic | Claude (Sonnet/Opus) | Stage 1 AI analysis, Stage 5a storyboard Mode A | `ANTHROPIC_API_KEY` | varies |
| Google AI Studio | veo-3.1-generate-preview | Video clip generation (`veo_direct` backend) | `GOOGLE_AI_STUDIO_API_KEY` or `GOOGLE_AI_API_KEY` | $0.40 / 8s clip |
| Runway | gen-4, veo3.1 (hosted), veo3.1_fast | Video clip generation with multi-image character lock (`runway` backend) | `RUNWAYML_API_SECRET` | $0.48–$1.20 / 8s depending on model |
| Higgsfield | stubbed | Video clip generation fallback | `HF_API_KEY` + `HF_API_SECRET` | not in use |
| Hedra | stubbed | PERFORMANCE mode (lip-sync) | `HEDRA_API_KEY` | deferred |

Note: Higgsfield requires credentials (see .env.example).py` is not implemented. Activate when Runway tier hits limits.

### Local / Open-Source Dependencies

| Dependency | Purpose | License | Notes |
|------------|---------|---------|-------|
| openai-whisper (medium model) | Transcribe stage (0b) | MIT | Local inference, no API. 25 MB API cap excludes most lossless WAVs. |
| demucs (htdemucs) | Vocal isolate stage (0c) | MIT | Local subprocess. Two-stem output: vocals + instrumental. |
| librosa | Audio analysis (0d) | ISC | Local, deterministic. Beat/drop/energy detection. |
| FFmpeg (system binary) | Compose stage (9) — all audio/video processing | LGPL/GPL | Required. Path override via `FFMPEG_PATH` env var on Windows. |
| Pillow | Image post-processing in OpenAI backend | HPND | JPEG re-compression for OpenAI 3.5 MB upload limit. |
| runwayml SDK | Runway backend | Runway terms | Optional dep: `pip install runwayml>=0.16.0`. Falls back to httpx if not installed. |
| httpx | API calls (all backends) | BSD | Default HTTP client. |
| pydantic | Data models | MIT | `StageResult`, `ImageGenResult`, `VideoGenResult`. |
| typer | CLI | MIT | `cli/run.py` framework. |
| python-dotenv | `.env` loading | BSD | Reads `.env` for all auth keys. |
| pyyaml | Config parsing | MIT | `config/defaults.yaml`, project `config.yaml`. |

### Skills & External Workflows

| Skill / Tool | When Invoked | What It Does |
|-------------|-------------|--------------|
| `/scene-director` (Claude Code skill) | Stage 5a, Mode A (default) | Reads `storyboard-brief.md`, produces full storyboard JSON. Paste output back into `storyboard.json`. Replaces Mode B's direct gpt-5 call. |
| `/core-ethos` (Claude Code skill) | Always-on via Caddy | Applies Da Vinci's six pillars before any task. |
| Browser (default OS) | Stages 6 + 8 | Auto-opens `storyboard.html` (after seed_images) and `clips.html` (after video_gen) for human QA review. |
| FFmpeg CLI | Stages 0c (vocal_isolate via demucs subprocess) + 9 (compose, direct FFmpeg calls) | All audio/video processing outside the AI generation calls. |

### Per-Stage Dependency Map

| Stage | APIs | Local Deps | Env Vars Required |
|-------|------|------------|-------------------|
| 0a Bootstrap | none | none | none |
| 0b Transcribe | none | openai-whisper, torch | none |
| 0c Vocal Isolate | none | demucs, torch, ffmpeg | none |
| 0d Audio Analysis | none | librosa, numpy | none |
| 1 AI Analysis | Anthropic Claude | none | `ANTHROPIC_API_KEY` |
| 2 Chat Gate | none (conversational) | none | none |
| 3 Character Sheet | OpenAI gpt-image-2 | Pillow, httpx | `OPENAI_API_KEY` |
| 4 QA Gate #1 | none | none | none |
| 5a Storyboard | (Mode A) /scene-director skill; (Mode B) OpenAI gpt-5 | httpx | `OPENAI_API_KEY` (Mode B only) |
| 5b Effects Planner | none | none | none |
| 5c Seed Images | OpenAI gpt-image-2 | Pillow, httpx | `OPENAI_API_KEY` |
| 6 QA Gate #2 | none | browser (system) | none |
| 7 Video Clips | Google Veo OR Runway | runwayml SDK (optional), httpx | `GOOGLE_AI_STUDIO_API_KEY` or `RUNWAYML_API_SECRET` |
| 8 QA Gate #3 | none | browser (system) | none |
| 9 Final Compose | none | FFmpeg (system binary) | `FFMPEG_PATH` (Windows path override) |
| 10 QA Gate #4 | none | none | none |
