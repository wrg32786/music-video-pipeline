#!/usr/bin/env python3
"""One-shot script: write storyboard_schema.json to pipeline/ directory."""
import json

schema = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "title": "Music Video Storyboard",
    "description": (
        "Per-chunk storyboard for the music-video v2 pipeline. "
        "Contract between storyboard stage (scene-director output) and downstream: "
        "seed_images.py -> video_gen.py -> compose.py."
    ),
    "type": "object",
    "required": ["version", "song", "chunks"],
    "properties": {
        "version": {
            "type": "string",
            "const": "2.0",
            "description": "Schema version. Bump minor for additive changes, major for breaking."
        },
        "song": {
            "type": "object",
            "required": ["title", "artist", "duration_s", "bpm"],
            "properties": {
                "title": {"type": "string"},
                "artist": {"type": "string"},
                "duration_s": {
                    "type": "number",
                    "minimum": 0,
                    "description": "Total song duration in seconds."
                },
                "bpm": {
                    "type": "number",
                    "minimum": 0,
                    "description": "Beats per minute. Set to 0 if unknown; add a notes entry."
                },
                "key": {
                    "type": "string",
                    "description": "Musical key, e.g. 'A minor'."
                },
                "audio_path": {
                    "type": "string",
                    "description": "Relative path from project root to the master audio file."
                }
            },
            "additionalProperties": False
        },
        "characters": {
            "type": "object",
            "description": (
                "Character roster. Each key is a short identifier used in chunks[].characters_present. "
                "Each entry maps to a set of reference images."
            ),
            "additionalProperties": {
                "type": "object",
                "required": ["name", "refs"],
                "properties": {
                    "name": {"type": "string"},
                    "role": {
                        "type": "string",
                        "description": "e.g. 'lead', 'love-interest', 'supporting'"
                    },
                    "description": {
                        "type": "string",
                        "description": "Physical description used in image-gen prompts."
                    },
                    "refs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                        "description": "Relative paths to reference images from project root."
                    },
                    "lock_token": {
                        "type": "string",
                        "description": "Character-consistency prompt token reused across gpt-image-2 calls."
                    }
                },
                "additionalProperties": False
            }
        },
        "chunks": {
            "type": "array",
            "minItems": 1,
            "description": "Ordered list of video chunks in playback order. Index 0 = first frame.",
            "items": {
                "type": "object",
                "required": [
                    "index",
                    "scene_id",
                    "start_s",
                    "end_s",
                    "mode",
                    "lyric_section",
                    "shot_prompt",
                    "scene_image_prompt"
                ],
                "properties": {
                    "index": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "Zero-based playback position. Determines concat order in compose.py."
                    },
                    "scene_id": {
                        "type": "integer",
                        "minimum": 1,
                        "description": (
                            "Original scene number from the storyboard doc (not playback order). "
                            "Used to locate images-v3/scene-NN.png and clips-veo-v3/scene-NN.mp4."
                        )
                    },
                    "start_s": {
                        "type": "number",
                        "minimum": 0,
                        "description": "Clip start time in seconds relative to song start."
                    },
                    "end_s": {
                        "type": "number",
                        "minimum": 0,
                        "description": "Clip end time in seconds. Duration = end_s - start_s before crossfade trim."
                    },
                    "mode": {
                        "enum": ["performance", "narrative"],
                        "description": (
                            "performance = lead subject sings to camera, lip-sync path in video_gen. "
                            "narrative = cinematic B-roll, no lip-sync."
                        )
                    },
                    "lyric_section": {
                        "type": ["string", "null"],
                        "description": (
                            "Song section label. One of: 'Intro', 'Verse 1', 'Verse 2', 'Verse 3', "
                            "'Pre-Chorus', 'Pre-Chorus 2', 'Chorus 1', 'Chorus 2', "
                            "'Bridge', 'Last Chorus', 'Outro'."
                        )
                    },
                    "lyric_text": {
                        "type": ["string", "null"],
                        "description": "Lyrics sung during this chunk. Null for instrumental/non-vocal."
                    },
                    "characters_present": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Character keys from the roster. Empty array for environment/insert shots."
                    },
                    "scene_image_prompt": {
                        "type": "string",
                        "description": "Full prompt passed to gpt-image-2 to generate the seed frame."
                    },
                    "shot_prompt": {
                        "type": "string",
                        "description": "Full motion prompt passed to Veo 3.1. Describes camera, lighting, subject behavior."
                    },
                    "camera": {
                        "type": "object",
                        "description": (
                            "Structured camera metadata. Complements shot_prompt. "
                            "Used for variety-law checks across choruses."
                        ),
                        "properties": {
                            "framing": {
                                "enum": [
                                    "extreme-wide",
                                    "wide",
                                    "medium-wide",
                                    "medium",
                                    "medium-close",
                                    "close-up",
                                    "extreme-close-up",
                                    "overhead",
                                    "insert"
                                ]
                            },
                            "movement": {
                                "enum": [
                                    "locked",
                                    "handheld",
                                    "dolly-in",
                                    "dolly-out",
                                    "dolly-lateral",
                                    "tracking",
                                    "orbit",
                                    "crane",
                                    "drone",
                                    "pan",
                                    "tilt",
                                    "focus-pull"
                                ]
                            },
                            "angle": {
                                "enum": [
                                    "eye-level",
                                    "low",
                                    "high",
                                    "dutch",
                                    "overhead"
                                ]
                            }
                        },
                        "additionalProperties": False
                    },
                    "lighting": {
                        "type": "string",
                        "description": "Primary lighting descriptor, e.g. 'golden hour', 'red neon + cool blue', 'bare bulb'."
                    },
                    "continuity_from_prev": {
                        "type": "boolean",
                        "description": (
                            "If true, video_gen uses the last frame of the preceding clip as seed "
                            "to maintain spatial continuity across the cut."
                        )
                    },
                    "subject": {
                        "type": "string",
                        "enum": ["MALE", "FEMALE", "BOTH", "NONE", "DISTINCT_MEN"],
                        "description": "Who appears in this chunk. Drives ref image selection in seed_images.py."
                    },
                    "audio_stem_slice": {
                        "type": ["object", "null"],
                        "description": (
                            "Populated by video_gen at runtime when mode=performance. "
                            "Null at storyboard-authoring time."
                        ),
                        "properties": {
                            "path": {"type": "string"},
                            "start_s": {"type": "number"},
                            "end_s": {"type": "number"}
                        },
                        "additionalProperties": False
                    },
                    "notes": {
                        "type": "string",
                        "description": "Free-text annotation for ambiguous calls, TODO items, review flags."
                    },
                    "keyframe_lock": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Per-scene Runway keyframe lock. When True, video_gen instantiates "
                            "RunwayVideoBackend(keyframe_lock=True) for this scene only, pinning "
                            "both first and last frames to the scene image. Defends against "
                            "mid-clip face drift (e.g. scene 19 in an earlier production). "
                            "Ignored for non-Runway backends. Defaults False."
                        )
                    },
                    "character_lock": {
                        "type": "boolean",
                        "default": True,
                        "description": (
                            "When true (default), seed_images.py prepends the character sheet "
                            "reference to the generation call, enforcing face/likeness consistency. "
                            "Set to false for B-roll scenes that should NOT contain the artist "
                            "(landscapes, objects, weather, textures, hands without face). "
                            "Existing storyboards without this field are treated as character_lock=true."
                        )
                    },
                    "character_sheet_id": {
                        "type": "string",
                        "default": "main",
                        "description": (
                            "Which character sheet to use as identity reference for this scene. "
                            "Resolves to projects/<song>/character_sheets/<id>.png (or "
                            "character-sheet/turnaround.png for 'main' / legacy). "
                            "Default 'main' = single-sheet projects continue to work unchanged."
                        )
                    },
                    "settings_sheet_id": {
                        "type": "string",
                        "default": "main",
                        "description": (
                            "Which settings sheet to use as environmental reference for this scene. "
                            "Resolves to projects/<song>/settings_sheets/<id>.png (or "
                            "settings-sheet/settings-sheet.png for 'main' / legacy). "
                            "Default 'main' = single-sheet projects continue to work unchanged."
                        )
                    }
                },
                "additionalProperties": False
            }
        }
    },
    "additionalProperties": False
}

out_path = "pipeline/storyboard_schema.json"
with open(out_path, "w", encoding="utf-8") as f:
    json.dump(schema, f, indent=2, ensure_ascii=False)
    f.write("\n")

print(f"Written {out_path}")

# ---------------------------------------------------------------------------
# R1.2: Compose config cascade schemas
# ---------------------------------------------------------------------------

# Shared sub-schema for the compose_defaults namespace.
# Used in both brand.json["compose_defaults"] and compose.config.json top-level.
_COMPOSE_DEFAULTS_PROPERTIES = {
    "fonts": {
        "type": "object",
        "description": "Font overrides for compose title renders.",
        "properties": {
            "title": {
                "type": "string",
                "description": "Absolute path to the font file used in drawtext and intro-title overlays.",
                "default": "C:/Windows/Fonts/arial.ttf"
            }
        },
        "additionalProperties": False
    },
    "codec_defaults": {
        "type": "object",
        "description": "FFmpeg encode settings for intermediate and final compose passes.",
        "properties": {
            "fps": {"type": "integer", "default": 30, "description": "Output frame rate."},
            "preset": {"type": "string", "default": "fast", "description": "libx264 speed preset."},
            "crf": {"type": "integer", "default": 20, "description": "libx264 constant rate factor (lower = better quality)."},
            "video_track_timescale": {"type": "integer", "default": 30, "description": "MP4 video track timescale."},
            "audio_codec": {"type": "string", "default": "aac", "description": "Audio codec for final output."},
            "audio_bitrate": {"type": "string", "default": "192k", "description": "Audio bitrate for final output."}
        },
        "additionalProperties": False
    },
    "title_overlay": {
        "type": "object",
        "description": "Drawtext title overlay rendering defaults.",
        "properties": {
            "drawtext_size_ratio": {
                "type": "number", "default": 0.0926,
                "description": "Font size as ratio of frame height (100/1080 = 0.0926)."
            },
            "drawtext_y_anchor": {
                "type": "string", "default": "top-third",
                "enum": ["top-third"],
                "description": "Vertical placement anchor. Only top-third is implemented."
            }
        },
        "additionalProperties": False
    },
    "intro_title": {
        "type": "object",
        "description": "Letter-cascade intro title overlay defaults.",
        "properties": {
            "font_size_ratio": {
                "type": "number", "default": 0.1111,
                "description": "Font size as ratio of frame height (120/1080 = 0.1111)."
            },
            "letter_spacing_ratio": {
                "type": "number", "default": 0.0521,
                "description": "Letter spacing as ratio of frame width (100/1920 = 0.0521)."
            },
            "reveal_interval_seconds": {
                "type": "number", "default": 0.3,
                "description": "Seconds between each letter reveal in cascade mode."
            },
            "reveal_mode": {
                "type": "string", "default": "cascade",
                "enum": ["cascade"],
                "description": "Letter reveal animation mode. Only cascade is implemented."
            }
        },
        "additionalProperties": False
    },
    "audio": {
        "type": "object",
        "description": "Audio fade settings.",
        "properties": {
            "fade_out_seconds": {
                "type": "number", "default": 3.0,
                "description": "Duration in seconds of the audio fade-out at end of composition."
            }
        },
        "additionalProperties": False
    },
    "scene_filename_pattern": {
        "type": "string",
        "default": "scene-{sid:02d}.mp4",
        "description": "Python str.format pattern for clip filenames. {sid} is the scene ID integer."
    },
    "approval_sentinel_name": {
        "type": "string",
        "default": "clips.approved",
        "description": "Filename of the approval sentinel that gates the compose stage."
    }
}

brand_compose_defaults_schema = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "title": "brand.json compose_defaults namespace (R1.2)",
    "description": (
        "Optional brand-level compose overrides. Lives at brand.json['compose_defaults']. "
        "Merged between engine defaults (config/defaults.yaml) and project compose.config.json. "
        "All fields are optional — absent fields inherit from engine defaults."
    ),
    "type": "object",
    "properties": _COMPOSE_DEFAULTS_PROPERTIES,
    "additionalProperties": False
}

compose_config_schema = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "title": "compose.config.json (R1.2 extended)",
    "description": (
        "Per-project compose configuration. Legacy project-extras keys (trim_slow_scenes, xfade_pairs, "
        "etc.) are preserved. New cascade keys (fonts, codec_defaults, title_overlay, intro_title, "
        "audio, scene_filename_pattern, approval_sentinel_name) are optional overrides that win over "
        "brand.json['compose_defaults'] and engine defaults."
    ),
    "type": "object",
    "properties": {
        # --- New cascade keys (R1.2) ---
        **_COMPOSE_DEFAULTS_PROPERTIES,
        # --- Legacy project-extras keys ---
        "trim_slow_scenes": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["scene_id"],
                "properties": {
                    "scene_id": {"type": "integer"},
                    "trim_intro_seconds": {"type": "number", "default": 1.0}
                },
                "additionalProperties": False
            },
            "description": "Scenes to trim+slow before compositing."
        },
        "xfade_pairs": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["from_scene", "to_scene"],
                "properties": {
                    "from_scene": {"type": "integer"},
                    "to_scene": {"type": "integer"},
                    "duration_seconds": {"type": "number", "default": 0.6}
                },
                "additionalProperties": False
            }
        },
        "fade_black_transitions": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["from_scene", "to_scene"],
                "properties": {
                    "from_scene": {"type": "integer"},
                    "to_scene": {"type": "integer"},
                    "duration_seconds": {"type": "number", "default": 1.0}
                },
                "additionalProperties": False
            }
        },
        "intro_fade_seconds": {"type": "number", "description": "Fade-from-black duration at start."},
        "outro_fade_seconds": {"type": "number", "description": "Fade-to-black duration at end."},
        "audio_fade_out_seconds": {
            "type": "number",
            "description": "Audio fade-out duration (legacy key — prefer audio.fade_out_seconds)."
        },
        "apply_overlays": {"type": "boolean", "default": False},
        "keyframe_lock_scenes": {
            "type": "array",
            "items": {"type": "integer"},
            "description": "Scene IDs with keyframe lock (W3.1b scope — data only, no-op in compose)."
        },
        "scene_effects": {
            "type": ["object", "null"],
            "description": "Per-scene visual effect configs keyed by scene ID string."
        },
        "title_overlay": {
            "type": ["object", "null"],
            "description": "Drawtext title config for simple overlay (null = no overlay).",
            "properties": {
                "text": {"type": "string"},
                "duration_seconds": {"type": "number", "default": 2.0},
                "fade_out_seconds": {"type": "number", "default": 0.5}
            }
        },
        "intro_title": {
            "type": ["object", "null"],
            "description": "Letter-cascade intro title config (null = no intro title)."
        }
    },
    "additionalProperties": False
}

brand_schema_path = "pipeline/brand_compose_defaults_schema.json"
compose_config_schema_path = "pipeline/compose_config_schema.json"

with open(brand_schema_path, "w", encoding="utf-8") as f:
    json.dump(brand_compose_defaults_schema, f, indent=2, ensure_ascii=False)
    f.write("\n")

with open(compose_config_schema_path, "w", encoding="utf-8") as f:
    json.dump(compose_config_schema, f, indent=2, ensure_ascii=False)
    f.write("\n")

print(f"Written {brand_schema_path}")
print(f"Written {compose_config_schema_path}")

# ---------------------------------------------------------------------------
# B6: brand.json["pipeline_defaults"]["audio_analysis"] schema
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# A2: brand.json multi-sheet arrays schema
# ---------------------------------------------------------------------------

brand_multi_sheet_schema = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "title": "brand.json multi-sheet arrays (A2)",
    "description": (
        "Optional brand-level arrays declaring named character and settings sheets. "
        "Lives at brand.json['character_sheets'] and brand.json['settings_sheets']. "
        "When present, individual scenes can reference a sheet by id via "
        "storyboard.json scenes[].character_sheet_id / scenes[].settings_sheet_id. "
        "Single-sheet projects do not need these arrays — the 'main' default resolves "
        "to the legacy turnaround.png / settings-sheet.png paths."
    ),
    "type": "object",
    "properties": {
        "character_sheets": {
            "type": "array",
            "description": (
                "Named character sheet registry. Each entry declares a sheet id used "
                "in storyboard scenes[].character_sheet_id. Files must exist at "
                "projects/<song>/character_sheets/<id>.png before seed_images runs."
            ),
            "items": {
                "type": "object",
                "required": ["id"],
                "properties": {
                    "id": {
                        "type": "string",
                        "description": "Short unique identifier, e.g. 'main', 'alt', 'youth'."
                    },
                    "prompt_template": {
                        "type": "string",
                        "description": "Optional prompt fragment injected when this sheet is active."
                    }
                },
                "additionalProperties": False
            }
        },
        "settings_sheets": {
            "type": "array",
            "description": (
                "Named settings sheet registry. Each entry declares a sheet id used "
                "in storyboard scenes[].settings_sheet_id. Files must exist at "
                "projects/<song>/settings_sheets/<id>.png before seed_images runs."
            ),
            "items": {
                "type": "object",
                "required": ["id"],
                "properties": {
                    "id": {
                        "type": "string",
                        "description": "Short unique identifier, e.g. 'main', 'night', 'desert'."
                    },
                    "prompt_template": {
                        "type": "string",
                        "description": "Optional prompt fragment injected when this sheet is active."
                    }
                },
                "additionalProperties": False
            }
        }
    },
    "additionalProperties": False
}

brand_multi_sheet_schema_path = "pipeline/brand_multi_sheet_schema.json"
with open(brand_multi_sheet_schema_path, "w", encoding="utf-8") as f:
    json.dump(brand_multi_sheet_schema, f, indent=2, ensure_ascii=False)
    f.write("\n")

print(f"Written {brand_multi_sheet_schema_path}")

# ---------------------------------------------------------------------------
# B6: brand.json["pipeline_defaults"]["audio_analysis"] schema
# ---------------------------------------------------------------------------

brand_pipeline_defaults_schema = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "title": "brand.json pipeline_defaults namespace (B6)",
    "description": (
        "Optional brand-level pipeline threshold overrides. "
        "Lives at brand.json['pipeline_defaults']. "
        "All fields are optional — absent fields inherit from config/defaults.yaml."
    ),
    "type": "object",
    "properties": {
        "transcribe_model": {
            "type": "string",
            "description": "Whisper model size for transcription (tiny/base/small/medium/large).",
            "default": "medium"
        },
        "audio_analysis": {
            "type": "object",
            "description": (
                "Audio analysis threshold overrides. Merged over defaults.yaml['audio_analysis']. "
                "Use when an artist's genre or tempo range requires different signal-processing params."
            ),
            "properties": {
                "bpm_ceiling": {
                    "type": "integer",
                    "minimum": 60,
                    "maximum": 300,
                    "default": 130,
                    "description": (
                        "Halve the detected BPM if it exceeds this value. "
                        "Fixes librosa double-tempo detection on half-time tracks. "
                        "Default 130 preserves prior hardcoded behaviour."
                    )
                },
                "drop_energy_threshold": {
                    "type": "number",
                    "minimum": 0.0,
                    "maximum": 1.0,
                    "default": 0.40,
                    "description": (
                        "Fraction of RMS rise (relative to preceding baseline) required to flag "
                        "an energy drop event. Lower values detect more drops; higher values "
                        "detect only very pronounced energy spikes. Default 0.40 matches prior "
                        "hardcoded _DROP_RISE_THRESHOLD."
                    )
                }
            },
            "additionalProperties": False
        }
    },
    "additionalProperties": False
}

brand_pipeline_defaults_schema_path = "pipeline/brand_pipeline_defaults_schema.json"
with open(brand_pipeline_defaults_schema_path, "w", encoding="utf-8") as f:
    json.dump(brand_pipeline_defaults_schema, f, indent=2, ensure_ascii=False)
    f.write("\n")

print(f"Written {brand_pipeline_defaults_schema_path}")
