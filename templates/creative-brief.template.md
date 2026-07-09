---
project: "{{slug}}"          # e.g. test-modern-ranch-debut-track
brand: "{{artist}}"          # e.g. test-modern-ranch — must match brands/<artist>/ folder
created: "{{date}}"          # ISO 8601
locked: false                 # set to true when the operator says "go"
revision: 1                   # increment on each revision during the chat gate
---

# Creative Brief — {{song title}}

<!-- ─────────────────────────────────────────────────────────────────────────
     INSTRUCTIONS FOR STAGE 2 OPERATOR (the orchestrator)
     ─────────────────────────────────────────────────────────────────────────
     Populate this brief verbatim from what the operator says in the Chat Gate session.
     Do NOT auto-fill from brand.json defaults — those are constraints, not the
     brief. Do NOT paraphrase — capture the operator's actual direction.
     Do NOT add fields beyond this schema.
     Write this file to disk only when the operator gives the "go" signal.
     ───────────────────────────────────────────────────────────────────────── -->

---

## Mood

<!-- Overarching emotional tone of the video as a whole. One sentence or a
     short phrase. This sets the register for every downstream stage. -->

{{mood}}

---

## Story Arc

<!-- Does this video tell a story? If yes, describe the shape in 1–3 sentences
     (beginning state → turning point → end state). If no, write "mood piece"
     and one sentence on why narrative would undercut the track. -->

{{story_arc}}

---

## Emotional Arc

<!-- The emotional trajectory across the video's timeline: where the viewer
     starts emotionally, what shifts, where they land. Format: start → middle
     → end. Can be one sentence each leg, or a single flowing arc description.
     This is distinct from Story Arc — it describes feeling, not event. -->

{{emotional_arc}}

---

## Visual Lane

<!-- High-level visual direction. Cover: color palette intent (warm/cold/
     desaturated/etc.), lighting register (hard/soft/single-source/etc.),
     location type (indoor/outdoor/abstract/etc.), time of day if relevant.
     This is the visual DNA that storyboard and seed images lock to. -->

{{visual_lane}}

---

## Voice Direction

<!-- Narrative voice, camera distance from subject, and pacing intent.
     How close is the camera to the subject emotionally? Does it observe or inhabit?
     What is the cut rhythm — long holds, or shorter emotional beats?
     This flows into voice.json overrides for the storyboard stage. -->

{{voice_direction}}

---

## Wardrobe Direction

<!-- Specific guidance for Stage 3 (character sheet generation).
     Required fields: silhouette style, color/tone, era or aesthetic reference,
     layering approach, what to explicitly avoid. Be concrete — "sheer black
     slip over mesh bodysuit, no accessories, exposed collarbone/back" is
     actionable; "dark and feminine" is not. -->

{{wardrobe_direction}}

---

## Lighting Direction

<!-- Specific guidance for Stage 3 (character sheet generation) and seed images.
     Required: key light direction, shadow density (0%=flat → 100%=near-silhouette),
     color temperature (cold/neutral/warm), any practical lights visible in frame,
     atmospheric elements (fog/mist/smoke/rain). -->

{{lighting_direction}}

---

## Reference Filter

<!-- Instructions for which source photos (from brands/<artist>/source-refs/
     and source-uploads/) to prioritize as character-sheet seeds.
     Specify look/expression/angle preferences AND what to exclude.
     Example: "prefer photos with downward gaze and loose hair; exclude any
     with direct-to-camera eye contact or visible smile." -->

{{reference_filter}}

---

## Avoid

<!-- Hard exclusions for this specific project. These override brand defaults
     where they conflict, or add project-specific restrictions on top.
     List as bullets. If nothing project-specific to add, write "brand defaults
     apply — see brands/<artist>/brand.json[avoid]." -->

{{avoid}}

---

## Stage 3 Notes

<!-- Open field for character sheet generation hints not covered by
     Wardrobe Direction or Lighting Direction above. Character-specific
     details, expression guidance, turnaround panel priorities, etc.
     Leave blank if nothing to add. -->

{{stage_3_notes}}

---

## Stage 5a Notes

<!-- Open field for storyboard generation hints. Scene count intent, shot
     rhythm notes, specific lyric-to-visual pairings the operator wants anchored,
     sections to treat experimentally (bridge, outro), etc.
     This flows into the storyboard-brief.md used by /scene-director. -->

{{stage_5a_notes}}

---

## Stage 9 Notes

<!-- Open field for final compose hints. Specific scenes to slow down,
     xfade pairs to consider, intro title text and reveal style,
     scenes to hold longer than default, audio fade preferences.
     These become starting suggestions for compose.config.json.
     Leave blank if nothing to add beyond defaults. -->

{{stage_9_notes}}

---

<!--
╔══════════════════════════════════════════════════════════════════════════════╗
║  WORKED EXAMPLE — TestModernRanch "Debut Track"                             ║
║  What this brief WOULD have looked like if written during Stage 2.          ║
║  Delete this block when populating a real project.                          ║
╚══════════════════════════════════════════════════════════════════════════════╝

---
project: "test-modern-ranch-debut-track"
brand: "test-modern-ranch"
created: "2026-05-01"
locked: true
revision: 2
---

## Mood

Detached, contemplative — post-industrial calm. Cold rather than cruel:
the quiet of a space built to keep feeling at arm's length.

## Story Arc

Mood piece. No narrative arc. This is not a story of events — it is a
sustained emotional condition. A narrative would imply something changes;
nothing changes here. Quinn exists inside the space, and so does the viewer.

## Emotional Arc

Start: composed distance — Quinn present but contained.
Middle: brief surfacing into something close to exposure, then back under.
End: full stillness — Quinn small against the architecture, unresolved.

## Visual Lane

Cold and desaturated throughout. Crushed blacks with a steel-to-grey shift in
the mids. No warmth anywhere. Locations should feel spacious and unfinished —
concrete-and-glass main room, outdoor patio at dusk, a long minimalist
hallway. Overcast or interior light, never golden hour. The image should feel
like held breath in a room too large to fill.

## Voice Direction

Camera observes Quinn's space from a controlled distance — not intimate,
not cold-clinical either. Spacious wide frames with negative space. Cuts
should breathe: extended holds on architecture, on light shifts. Do not cut
to a new scene until the current one has finished its feeling. No faster than
3s on any held shot during the chorus; instrumental pockets get 6–10s holds.

## Wardrobe Direction

Architectural minimalism as the baseline — black, charcoal, white. Wool,
cashmere, polished leather; tailored, not casual. No accessories beyond
what's structurally part of the garment. Avoid: western motifs, denim,
vintage, anything period-coded. Color: cool neutrals only, no warm tones.

## Lighting Direction

Key light: single hard source from above — sharp shadow, not studio-soft.
Shadow density: 60–70% (deep shadow fill, minimal bounce). Color temp: cold
steel-grey (not warm, not neutral-white — this brand's light is always cool).
No warm sources anywhere in frame. Overcast atmospheric quality preferred.
One permitted practical: fluorescent, color-corrected. No candles or neon.

## Reference Filter

Prioritize source-refs photos with a contained, composed expression. Exclude
any photo with an overt smile or high-energy pose. Prefer photos with clean
architectural backgrounds over busy or outdoor-natural ones.

## Avoid

- Any warm color grade or warm light source (overrides brand default — be
  explicit)
- Motion at cut-speed under 3s on held scenes (brand default is 1.5s; this
  track needs more air)
- Practical lights warmer than 5000K
- Western motifs, crowd scenes, heavy VFX
- Anything period-coded or vintage

## Stage 3 Notes

The turnaround should keep the face grid and full-body T-pose panels
balanced — this brand is architecture-forward, not face-forward. Expression
for all panels: contained, neutral — not blank, not dramatic.

## Stage 5a Notes

Smoke-test scene count (matched production). Prioritize:
- Any pre-chorus/chorus pairing → visual of contained pressure without
  release, not literal
- Bridge (instrumental) → static architectural holds, no character motion
- Outro → Quinn small against the architecture until she's just a silhouette
Do not over-anchor to lyrics — instrumental pockets should be pure visual, no
lyric cue needed.

## Stage 9 Notes

Scenes 3, 5, 17, 32: trim 1s from intro, slow to 0.8x.
Xfade: scene 39→40, 0.6s.
Intro title: brand name — letter cascade reveal, 5s duration, center position.
Keyframe lock: scene 19.
Hold outro fade to at least 2s to let the final image land.

-->
