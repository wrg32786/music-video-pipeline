# music-video

AI music video generation pipeline with pluggable video-gen backends. Given a song and a creative brief, it transcribes the audio, separates vocals, generates a shot-by-shot storyboard, renders images, submits to a video-gen API, and composes the final cut.

> **🚧 Work in progress — built in public.** This pipeline is live and produces real videos, but it's rough in places and evolving fast. We're open-sourcing it as-is so the community can build it out with us: issues, PRs, new backends, and better prompts are all welcome. From the team behind [The AIgent](https://theaigent.xyz). The included `test-modern-ranch` demo project uses a fully synthetic artist persona.

## Status

v2.0 production — see [ARCHITECTURE.md](ARCHITECTURE.md) for the full 10-stage flow.

## Documentation

- **[ARCHITECTURE.md](ARCHITECTURE.md)** — authoritative deep doc: stage spec, data contracts, config schema, backend routing, approval gates, and the full 10-stage pipeline diagram.
- `config/defaults.yaml` — all config keys with defaults and commentary.

## Quickstart

```bash
cp .env.example .env
# fill in API keys

pip install -r requirements.txt

python cli/run.py projects/your-artist-your-track/
```

The project directory must contain a `config.yaml`. Outputs land in `projects/<name>/output/`.

## Pipeline stages

Ten sequential stages (see ARCHITECTURE.md for full spec):

| Stage | Alias | Output | Cost |
|-------|-------|--------|------|
| `transcribe` | — | `lyrics-timestamps.json` | $0 |
| `vocal_isolate` | `stems` | `stems/vocals.wav` | $0 |
| `audio_analysis` | `audio` | `beat-grid.json` | $0 |
| `analyze_inputs` | `analyze` | `mood-proposal.md` | ~$0.01 |
| `character_sheet` | `sheet` | `character-sheet/turnaround.png` | ~$0.35 |
| `storyboard` | — | `storyboard.json` | $0–$5 |
| `effects_planner` | — | `storyboard-enriched.json` | $0 |
| `seed_images` | `images` | `images/scene-*.png` | $0.35/scene |
| `video_gen` | `video` | `clips/scene-*.mp4` | ~$0.40/scene |
| `compose` | — | `output/final.mp4` | $0 |

## Per-project compose overrides

Each project can ship a `projects/<slug>/compose.config.json` to override compose behaviour (trim+slow scenes, xfade pairs, intro title, fade durations). This file is the per-project source of truth for compose tuning and is always committed to git.

## Usage

### 1. Set up a new artist brand (one-time per artist)

```bash
mkdir -p brands/<artist>/source-refs brands/<artist>/character-sheet
# populate: brands/<artist>/brand.json
#           brands/<artist>/voice.json
#           brands/<artist>/bio.md
#           brands/<artist>/source-refs/*.png  (seed reference images)
# generate character sheet:
python cli/sheet.py --artist <artist>
```

### 2. Scaffold a new project

```bash
python cli/bootstrap.py --artist your-artist --track your-track \
    --audio /path/to/song.wav --lyrics /path/to/lyrics.txt
```

Creates `projects/your-artist-your-track/` with audio, lyrics, config, and brand manifest.

### 3. Run end-to-end

```bash
export OPENAI_API_KEY=sk-...
export GOOGLE_AI_STUDIO_API_KEY=AIza...

python cli/run.py projects/your-artist-your-track/
```

**Smoke test with a subset of scenes first (recommended — saves ~$27):**

```bash
python cli/run.py projects/your-artist-your-track/ --smoke-scenes 1,11,19
```

**Run specific stages only:**

```bash
python cli/run.py projects/your-artist-your-track/ --stages audio,storyboard
```

**Dry-run to see what would execute:**

```bash
python cli/run.py projects/your-artist-your-track/ --dry-run
```

### Config layering

Config merges left-to-right (rightmost wins):

```
config/defaults.yaml → brands/<artist>/brand.json["pipeline_defaults"]
  → projects/<slug>/config.yaml → CLI flags
```

All keys are documented in `config/defaults.yaml`.

### Resumability

Every stage is idempotent. Re-running the pipeline skips stages whose outputs already exist. To force re-run a stage: `--force`.
