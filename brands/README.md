# Brand Profiles

Each brand is a subdirectory with two files:

```
brands/
  <brand-name>/
    brand.json   — visual identity: colors, fonts, aesthetic prompts for image-gen
    voice.json   — storytelling voice, tone, copy guidelines for storyboard GPT prompt
```

## How brands are used

The brand is loaded at pipeline startup via `--brand <name>` (default: `default`).
It is passed into the storyboard generation stage to anchor the visual aesthetic
and storytelling tone of the GPT-4o prompt.

**brand.json** drives:
- Color palette and lighting palette referenced in scene image prompts
- Typography and texture descriptors for title card / overlay passes (future)
- Aesthetic mood phrase injected into storyboard system prompt

**voice.json** drives:
- Tone/perspective injected into the storyboard GPT system prompt
- Copy guidelines for any on-screen text or narration (future)

## Schema origin

Adapted from `digitalsamba/claude-code-video-toolkit` (MIT).
Source: https://github.com/digitalsamba/claude-code-video-toolkit/tree/main/brands

The upstream schema is designed for Remotion slide templates (colors/fonts as React props).
This fork drops the Remotion-specific typography scale and adds:
- `aesthetic_prompts` — GPT-image-2 / Veo prompt fragments for visual continuity
- `lighting_palette` — primary lighting descriptors used in shot_prompt generation

## Adding a new brand

1. `mkdir brands/<name>`
2. Copy `brands/default/brand.json` and `brands/default/voice.json` into it
3. Fill in the fields — at minimum: `colors.primary`, `aesthetic_prompts.scene`, `voice.tone`
4. Pass `--brand <name>` to `cli/run.py`
