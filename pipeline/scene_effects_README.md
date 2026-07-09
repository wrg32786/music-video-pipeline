# Scene Effects Framework

Per-scene declarative visual effects for the music-video pipeline. Configure effects via JSON — no code changes required for iteration.

## How it works

Add a `scene_effects` key to your project's `compose.config.json`. Keys are scene IDs (as strings); values are arrays of effect objects. The compose pipeline applies the effects to each scene clip before it enters the concat stitch.

```json
{
  "scene_effects": {
    "3":  [{"type": "vignette", "intensity": 0.6}],
    "17": [{"type": "chromatic_aberration", "px_shift": 3}],
    "26": [{"type": "vhs_glitch", "time_seconds": 4.0, "duration_frames": 3}],
    "32": [
      {"type": "grain", "intensity": 0.5},
      {"type": "light_leak", "overlay": "overlays/leak-warm.mov", "blend": "screen"}
    ]
  }
}
```

Scenes without an entry in `scene_effects` are unaffected. Effects are applied in array order (first to last).

## Effect library

### `grain`
Film grain via temporal + uniform noise.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `intensity` | float | 0.3 | 0.0–1.0 | Grain strength. Maps to noise strength 0–30. |

```json
{"type": "grain", "intensity": 0.4}
```

Visual: adds analog film texture. Low values (0.1–0.2) are subtle; 0.5+ is pronounced.

---

### `vignette`
Darkened edges — natural cinematic vignette.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `intensity` | float | 0.5 | 0.0–1.0 | Vignette darkness. 0 = invisible, 1 = heavy. |
| `angle_pi` | float | — | — | (Ignored — intensity drives angle internally.) |

```json
{"type": "vignette", "intensity": 0.6}
```

Visual: darkens frame edges toward corners. Focuses viewer on center subject.

---

### `chromatic_aberration`
RGB channel offset producing retro lens aberration.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `px_shift` | int | 2 | 1–10 | Pixel offset between R and B channels. |
| `channels` | string | "rb" | "rb", "rg", "gb" | Which channel pair to split. |

```json
{"type": "chromatic_aberration", "px_shift": 3}
```

Visual: red fringe on right edge, blue fringe on left. Classic old-lens / digital-glitch look. Uses `-filter_complex` internally (split/blend graph).

---

### `vhs_glitch`
VHS tape glitch — procedural horizontal pixel corruption in a time window.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `time_seconds` | float | **required** | ≥0 | When (in clip time) the glitch fires. |
| `duration_frames` | int | 3 | ≥1 | How many frames the glitch lasts. |
| `style` | string | "tape_tear" | "tape_tear", "tracking_roll", "rgb_burst" | Style variant. Only tape_tear is implemented; others fall back with a warning. |

```json
{"type": "vhs_glitch", "time_seconds": 4.0, "duration_frames": 3}
```

Visual: brief horizontal pixel tear in the top third of the frame. Simulates a VHS read error.

---

### `letterbox_43`
4:3-windowed look within a 16:9 frame (pillarbox).

| Param | Type | Default | Description |
|-------|------|---------|-------------|
| — | — | — | Toggle only — no params needed. |

```json
{"type": "letterbox_43"}
```

Visual: crops center 75% width → 4:3 content area (1440×1080), then pads back to 1920×1080 with black bars on each side (240px each). Output is always 1920×1080. The visible window appears 4:3.

---

### `light_leak`
Overlay a light-leak asset (warm flare, lens bloom, halation).

| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `overlay` | string | **required** | Path to .mov or .mp4 overlay asset. |
| `blend` | string | "screen" | "screen", "lighten", "overlay" |
| `opacity` | float | 0.6 | 0.0–1.0 |

```json
{"type": "light_leak", "overlay": "overlays/leak-warm.mov", "blend": "screen", "opacity": 0.5}
```

Visual: warm or cool light artifact passing across the frame. Requires an external asset file — see Overlays convention below.

---

### `lut`
Apply a 3D color grading LUT (.cube file).

| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `file` | string | **required** | Path to a .cube LUT file. |
| `interp` | string | "tetrahedral" | "tetrahedral", "trilinear", "nearest" |

```json
{"type": "lut", "file": "luts/cinematic-teal-orange.cube"}
```

Visual: changes overall color grade. Use tetrahedral interpolation (default) for highest quality. Nearest is fastest but posterizes.

---

### `scan_lines`
CRT / TV scan-line overlay via procedural geq darkening.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `opacity` | float | 0.3 | 0.0–1.0 | Darkness of the scan lines. |
| `line_density` | int | 4 | ≥1 | Pixels between each dark line. |

```json
{"type": "scan_lines", "opacity": 0.4, "line_density": 3}
```

Visual: horizontal dark bands across the frame. Low density (2–3) is aggressive CRT; 6–8 is subtle texture.

---

### `speed_ramp`
Artistic speed ramp for the whole clip (distinct from `playback_speed` storyboard field).

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `factor` | float | **required** | (0, 8] | Speed multiplier. 0.5 = half speed, 2.0 = double. |

```json
{"type": "speed_ramp", "factor": 0.5}
```

Visual: slow-motion or fast-forward effect for the whole scene clip. Use `playback_speed` in the storyboard when you want to control timeline slot duration; use `speed_ramp` here when the creative intent is an artistic speed change.

---

### `shake`
Camera shake / earthquake effect via oscillating crop offset.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `intensity` | float | 0.3 | 0.0–1.0 | Shake amplitude. Maps to max px offset 0–20. |
| `frequency_hz` | float | 8.0 | >0 | Oscillation frequency. 4–8 = natural, 12+ = aggressive. |

```json
{"type": "shake", "intensity": 0.4, "frequency_hz": 6}
```

Visual: handheld camera or earthquake feel. Scales the clip up slightly to provide headroom for the crop offset.

---

## Color / grading effects

### `monochrome`
Pure black and white conversion.

| Param | Type | Default | Description |
|-------|------|---------|-------------|
| — | — | — | Toggle only — no params needed. |

```json
{"type": "monochrome"}
```

Visual: desaturates entirely via `hue=s=0`. Cleaner than greyscale LUT — no color cast.

---

### `sepia`
Warm brownish classic photograph look.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `strength` | float | 1.0 | 0.0–1.0 | Sepia intensity. 1.0 = full sepia, 0.0 = no change. |

```json
{"type": "sepia", "strength": 0.8}
```

Visual: amber/brown tone reminiscent of antique photographs.

---

### `teal_orange`
Cinema teal-and-orange color grade — cool shadows, warm highlights.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `strength` | float | 0.6 | 0.0–1.0 | Grade intensity. |

```json
{"type": "teal_orange", "strength": 0.7}
```

Visual: the dominant Hollywood color grade. Skin tones push warm; backgrounds push cool/teal. Uses curves filter.

---

### `bleach_bypass`
Desaturated high-contrast film look (no bleach step in processing).

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `strength` | float | 0.7 | 0.0–1.0 | Effect intensity. |

```json
{"type": "bleach_bypass", "strength": 0.6}
```

Visual: muted colors, high contrast, slightly lifted blacks — gritty, silver-retentive feel.

---

### `warm_tint`
Warm color temperature shift — orange/amber cast.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `warmth` | float | 0.4 | 0.0–1.0 | Warmth intensity. 0 = neutral (6500K), 1.0 = very warm (3500K). |

```json
{"type": "warm_tint", "warmth": 0.5}
```

Visual: golden hour feel. Uses `colortemperature` filter.

---

### `cool_tint`
Cool color temperature shift — blue/teal cast.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `coolness` | float | 0.4 | 0.0–1.0 | Coolness intensity. 0 = neutral (6500K), 1.0 = very cool (10000K). |

```json
{"type": "cool_tint", "coolness": 0.4}
```

Visual: cold, sterile, or moonlit feel. Uses `colortemperature` filter.

---

### `cross_process`
Film cross-processing — wild color shifts from wrong-chemistry development.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `strength` | float | 0.8 | 0.0–1.0 | Effect intensity. |

```json
{"type": "cross_process", "strength": 0.8}
```

Visual: lifted shadows (warm), acid-green midtones, crushed blue highlights. Simulates E-6 film processed in C-41 chemistry.

---

### `crushed_blacks`
Deep shadow crush — very dark blacks with cinematic tone curve.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `crush` | float | 0.5 | 0.0–1.0 | Shadow crush amount. 1.0 = extreme (all shadows to black). |

```json
{"type": "crushed_blacks", "crush": 0.6}
```

Visual: deep, inky blacks. Enhances contrast in dark scenes.

---

## Glitch family (new)

### `tape_static`
Random static burst — VHS tape noise/static overlay for a brief window.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `time_seconds` | float | **required** | ≥0 | When the static fires within the clip. |
| `duration_frames` | int | 4 | ≥1 | Frames of static. |
| `intensity` | float | 0.5 | 0.0–1.0 | Static strength. |

```json
{"type": "tape_static", "time_seconds": 2.0, "intensity": 0.6}
```

Visual: brief burst of luma noise across the whole frame — corrupted VHS tape read.

---

### `vhs_tracking_error`
VHS horizontal tracking error — sync band shift at a specific moment.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `time_seconds` | float | **required** | ≥0 | When the tracking error fires. |
| `duration_frames` | int | 6 | ≥1 | Frame duration. |
| `band_height` | int | 40 | — | Height in pixels of the shifted band. |
| `shift_px` | int | 20 | — | Horizontal pixel shift of the band. |

```json
{"type": "vhs_tracking_error", "time_seconds": 3.0}
```

Visual: a horizontal band in the lower middle of the frame shifts sideways — classic VHS tracking error.

---

### `frame_drop`
Strategic frame drop — creates stutter by dropping every Nth frame.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `drop_every` | int | 3 | ≥2 | Drop 1 frame every N frames. 2 = aggressive, 4 = subtle. |

```json
{"type": "frame_drop", "drop_every": 3}
```

Visual: choppy, low-frame-rate look. Good for intense or corrupted moments.

---

## Distortion effects

### `barrel_distort`
Fisheye / barrel distortion via lens correction.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `strength` | float | 0.3 | 0.0–1.0 | Distortion amount. 0.1–0.3 = subtle, 0.8–1.0 = heavy fisheye. |

```json
{"type": "barrel_distort", "strength": 0.4}
```

Visual: outward bulge — wide-angle lens feel. Uses `lenscorrection` filter.

---

### `wave_horizontal`
Horizontal wave distortion — animated ripple across the frame.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `amplitude` | float | 8.0 | 1.0–30.0 | Wave height in pixels. |
| `frequency` | float | 3.0 | 1.0–10.0 | Cycles across the frame height. |
| `speed` | float | 1.0 | 0.1–5.0 | Animation speed multiplier. |

```json
{"type": "wave_horizontal", "amplitude": 10.0, "frequency": 4.0}
```

Visual: the frame ripples like water — sin-wave horizontal pixel displacement that animates over time.

---

## Time / motion effects (new)

### `motion_blur`
Additive motion blur via temporal frame blending.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `frames` | int | 3 | 2–8 | Frames to blend. More = more blur. |
| `strength` | float | 0.5 | 0.0–1.0 | Blend weight of neighbouring frames. |

```json
{"type": "motion_blur", "strength": 0.6}
```

Visual: smooth motion smear. Simulates long exposure or fast pan blur.

---

### `echo_trail`
Ghost/echo trail — blends multiple past frames for a motion-echo look.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `frames` | int | 4 | 2–9 | Past frames to mix in. |
| `opacity` | float | 0.4 | 0.0–1.0 | Echo transparency. |

```json
{"type": "echo_trail", "frames": 5, "opacity": 0.5}
```

Visual: ghostly after-images follow motion — psychedelic or digital-glitch feel.

---

### `interlace`
Interlaced video look — CRT/broadcast interlacing simulation.

| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `mode` | string | "interleave_top" | "interleave_top" or "interleave_bottom" — field order. |

```json
{"type": "interlace"}
```

Visual: visible field lines — old broadcast TV or surveillance camera look.

---

## Light / exposure effects (new)

### `flicker`
Brightness flicker — irregular light pulsing.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `intensity` | float | 0.3 | 0.0–1.0 | Flicker amplitude. |
| `frequency_hz` | float | 8.0 | 1.0–30.0 | Base flicker rate in Hz. |

```json
{"type": "flicker", "intensity": 0.4, "frequency_hz": 6.0}
```

Visual: light source instability — fluorescent tube flicker, candle, or damaged projector feel.

---

### `strobe`
Strobe flash effect — alternates between full frame and black.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `rate_hz` | float | 4.0 | 1.0–15.0 | Flashes per second. |
| `duty` | float | 0.5 | (0.0, 1.0] | Bright fraction of each cycle. Lower = shorter flash. |

```json
{"type": "strobe", "rate_hz": 6.0, "duty": 0.3}
```

Visual: nightclub strobe or police light effect. Caution: high rates can be intense.

---

### `glow_bloom`
Soft glow/bloom — highlights bleed outward, brightening bright areas.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `sigma` | float | 10.0 | 2.0–30.0 | Bloom spread in pixels (gblur sigma). |
| `strength` | float | 0.5 | 0.0–1.0 | Bloom opacity. |

```json
{"type": "glow_bloom", "sigma": 12.0, "strength": 0.6}
```

Visual: aura/halo around bright elements. Dreamy, ethereal, or overexposed feel. Uses `-filter_complex` internally.

---

## Stylization effects

### `posterize`
Color posterization — reduces color depth for bold, graphic look.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `levels` | int | 16 | 2–64 | Color clusters (codebook size). 2 = aggressive, 64 = subtle. |

```json
{"type": "posterize", "levels": 12}
```

Visual: flat color regions, reduced palette — comic book or screen-print feel. Uses `elbg` filter.

---

### `pixelate`
Pixel-art / mosaic look — downscale then upscale with nearest-neighbor.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `block_size` | int | 8 | 2–64 | Pixel block size. 2 = fine, 32–64 = coarse mosaic. |

```json
{"type": "pixelate", "block_size": 16}
```

Visual: chunky pixel blocks — 8-bit game aesthetic or censored/blurred region look.

---

### `edge_outline`
Edge detection outline — highlights edges for a drawn or graphic feel.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `strength` | float | 0.5 | 0.0–1.0 | Edge detection sensitivity. |
| `invert` | bool | false | — | True = light edges on dark background. |

```json
{"type": "edge_outline", "strength": 0.6}
```

Visual: sketch/cartoon outline effect. `colormix` mode (default) overlays edges on original. `wires` mode (invert=true) shows only edge lines on black.

---

## Aspect / framing effects (new)

### `aspect_1_1`
Square 1:1 crop — crops center square from the 16:9 frame.

| Param | Type | Default | Description |
|-------|------|---------|-------------|
| — | — | — | Toggle only — no params needed. |

```json
{"type": "aspect_1_1"}
```

Visual: crops a 1080×1080 square from center, pads back to 1920×1080 with black bars (420px each side). Output is always 1920×1080. Instagram-ready framing.

---

### `aspect_cinemascope`
2.35:1 Cinemascope letterbox — wide-screen bars within any 16:9 frame.

| Param | Type | Default | Description |
|-------|------|---------|-------------|
| — | — | — | Toggle only — no params needed. |

```json
{"type": "aspect_cinemascope"}
```

Visual: horizontal black bars produce the classic wide-screen cinema ratio. Works at any input resolution (expressions are relative, not hardcoded to 1080p).

---

### `pillarbox`
Pillarbox — adds vertical black bars for portrait/narrow content in 16:9.

| Param | Type | Default | Range | Description |
|-------|------|---------|-------|-------------|
| `width_ratio` | float | 0.5625 | 0.3–0.8 | Content width fraction of frame. 0.5625 = 9:16 portrait. |

```json
{"type": "pillarbox", "width_ratio": 0.5625}
```

Visual: portrait video centered in landscape frame. Default 0.5625 matches 9:16 (TikTok/Instagram Stories) content in a 16:9 output.

---

## Stacking effects

Multiple effects compose in order. Any combination is valid:

```json
"12": [
  {"type": "grain", "intensity": 0.3},
  {"type": "vignette", "intensity": 0.5},
  {"type": "chromatic_aberration", "px_shift": 2}
]
```

Performance note: each scene with effects runs an extra FFmpeg pass (fast preset, CRF 18). A 10-scene video with all scenes effected adds ~2–3 minutes to compose time on a modern CPU.

---

## Overlays convention

The `light_leak` effect requires an external asset file. Convention:

```
projects/<project>/
  overlays/
    leak-warm.mov       # warm orange/red light leak
    leak-cool.mov       # blue/teal leak
    leak-white.mov      # clean white flash
    bloom-soft.mov      # soft circular bloom
```

Asset format: `.mov` or `.mp4`, ideally with alpha channel (qtrle or ProRes 4444). Plain video without alpha also works — the blend mode handles mixing. The file loops automatically if shorter than the clip.

Free light-leak packs: search for "free light leak overlays ProRes" — many are available on Motion Array, Videezy, and similar sites.

---

## Minimum viable test

Apply grain + vignette to a 5-second clip and verify output:

```python
import sys
sys.path.insert(0, '.')
from pathlib import Path
from pipeline.scene_effects import apply_scene_effects

input_clip = Path('projects/your-project/clips/scene-01.mp4')
output_clip = Path('/tmp/test_effects.mp4')

result = apply_scene_effects(
    input_clip_path=input_clip,
    output_clip_path=output_clip,
    effects_list=[
        {'type': 'grain', 'intensity': 0.4},
        {'type': 'vignette', 'intensity': 0.65},
    ],
)
print(f'Output: {result}  exists={result.exists()}')
```

Expected: output file exists, duration matches source, file size is comparable (grain increases entropy, so CRF output will be slightly larger than the source).

---

## Error handling

The framework validates all effect configs before spawning any FFmpeg process:

- Unknown `type` → `SceneEffectError` with list of known types
- Missing required param (e.g., `vhs_glitch` without `time_seconds`) → `SceneEffectError`
- Out-of-range param (e.g., `intensity: 1.5`) → `SceneEffectError`
- Missing overlay file (absolute path) → `SceneEffectError` at validation time

All errors include the scene ID and effect index so you can pinpoint the offending config entry quickly.
