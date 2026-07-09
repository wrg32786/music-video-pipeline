"""project_schema.py — Project state schema for the music-video pipeline.

Ported from digitalsamba/claude-code-video-toolkit lib/project/types.ts (MIT).
Source: https://github.com/digitalsamba/claude-code-video-toolkit/blob/main/lib/project/types.ts

Parallel to build_schema.py (storyboard schema). Do NOT merge — they own separate domains:
  build_schema.py   -> storyboard_schema.json  (shot-by-shot production schema)
  project_schema.py -> projects/<name>/project.json  (multi-session project state)

Design choices vs the TS original:
- @dataclass(slots=True) instead of interfaces — zero runtime deps, slots save memory.
- Enum instead of TS union literals for ProjectPhase.
- No SceneType/VisualType enums — this pipeline doesn't use Remotion slide templates.
  Scene.shot_mode replaces visual.type with pipeline-native values.
- AudioConfig simplified: voiceover/instrumental stems are what this pipeline manages.
- JSON round-trip: dataclasses.asdict() out, from_dict() classmethods in.
- No pydantic — keeps deps minimal (pydantic is available but not needed here).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from datetime import date, datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class ProjectPhase(str, Enum):
    """Lifecycle phases in progression order.

    Adapted from TS original. 'review' phase added between assets and audio
    to match this pipeline's storyboard-review gate.
    """
    PLANNING  = "planning"   # Scenes being defined, storyboard drafted
    ASSETS    = "assets"     # Ref images gathered, audio sourced
    REVIEW    = "review"     # Storyboard reviewed + locked
    AUDIO     = "audio"      # Stems separated, voiceover (if any) generated
    EDITING   = "editing"    # Timing, config, preview pass
    RENDERING = "rendering"  # FFmpeg compose in progress
    COMPLETE  = "complete"   # Final .mp4 delivered


PHASE_DESCRIPTIONS: dict[str, str] = {
    ProjectPhase.PLANNING.value:  "Planning scenes and writing storyboard",
    ProjectPhase.ASSETS.value:    "Gathering reference images and audio",
    ProjectPhase.REVIEW.value:    "Reviewing and locking the storyboard",
    ProjectPhase.AUDIO.value:     "Separating stems and generating voiceover",
    ProjectPhase.EDITING.value:   "Adjusting timing and previewing cuts",
    ProjectPhase.RENDERING.value: "Rendering final video with FFmpeg",
    ProjectPhase.COMPLETE.value:  "Video complete",
}


class AudioStatus(str, Enum):
    NEEDED   = "needed"    # Asset required, not yet created
    PRESENT  = "present"   # File exists, not verified in context
    VERIFIED = "verified"  # Confirmed good in a preview pass
    OPTIONAL = "optional"  # Nice to have, pipeline proceeds without it


# ---------------------------------------------------------------------------
# Scene
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class Scene:
    """Single chunk/shot in the project scene list.

    Lightweight index over the storyboard — references chunk index,
    not a full re-declaration. Use storyboard.json for the full shot config.
    """
    # Required
    chunk_index: int          # Zero-based index into storyboard.chunks[]
    scene_id: int             # scene_id from storyboard (for locating images/clips)
    lyric_section: str | None # e.g. "Chorus 1", null for instrumental
    mode: str                 # "performance" | "narrative"
    start_s: float
    end_s: float

    # Status tracking
    status: str = "pending"   # pending | image-ready | clip-ready | complete

    # Optional annotation
    notes: str = ""

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Scene:
        return cls(
            chunk_index=d["chunk_index"],
            scene_id=d["scene_id"],
            lyric_section=d.get("lyric_section"),
            mode=d["mode"],
            start_s=d["start_s"],
            end_s=d["end_s"],
            status=d.get("status", "pending"),
            notes=d.get("notes", ""),
        )


# ---------------------------------------------------------------------------
# Audio
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class AudioAsset:
    """Reference to a single audio file with tracking status."""
    file: str                      # Relative path from project root
    status: str = AudioStatus.NEEDED.value  # AudioStatus value

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AudioAsset:
        return cls(file=d["file"], status=d.get("status", AudioStatus.NEEDED.value))


@dataclass(slots=True)
class AudioConfig:
    """Audio asset set for the project.

    Simplified vs TS original: this pipeline deals in stems, not voiceover.
    master      -> full mix (source of truth for whisper transcription)
    vocals      -> demucs vocals stem (used for Hedra lip-sync)
    instrumental -> demucs instrumental (mixed under final render)
    """
    master:         AudioAsset
    vocals:         AudioAsset | None = None
    instrumental:   AudioAsset | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AudioConfig:
        return cls(
            master=AudioAsset.from_dict(d["master"]),
            vocals=AudioAsset.from_dict(d["vocals"]) if d.get("vocals") else None,
            instrumental=AudioAsset.from_dict(d["instrumental"]) if d.get("instrumental") else None,
        )


# ---------------------------------------------------------------------------
# Session log
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class Session:
    """Per-session log entry. Tracks work history across Claude Code sessions.

    Direct port of TS SessionEntry. Same day → summary is overwritten.
    """
    date:    str   # ISO date string YYYY-MM-DD
    summary: str

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Session:
        return cls(date=d["date"], summary=d["summary"])


# ---------------------------------------------------------------------------
# Top-level project
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class VideoProject:
    """Complete project state stored in projects/<name>/project.json.

    This is the source of intent — filesystem is source of truth for assets.
    On each session open: read this, reconcile against disk, update statuses.
    """
    name:    str          # Human name, e.g. "Your Track"
    slug:    str          # Directory name, e.g. "your-artist-your-track"
    brand:   str          # Brand profile name from brands/, e.g. "your-artist"
    created: str          # ISO timestamp
    updated: str          # ISO timestamp
    phase:   str          # ProjectPhase value

    scenes:   list[Scene]
    audio:    AudioConfig
    sessions: list[Session]

    # Convenience totals (computed at write time, not authoritative)
    total_duration_s: float = 0.0

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> VideoProject:
        return cls(
            name=d["name"],
            slug=d["slug"],
            brand=d["brand"],
            created=d["created"],
            updated=d["updated"],
            phase=d["phase"],
            scenes=[Scene.from_dict(s) for s in d.get("scenes", [])],
            audio=AudioConfig.from_dict(d["audio"]),
            sessions=[Session.from_dict(s) for s in d.get("sessions", [])],
            total_duration_s=d.get("total_duration_s", 0.0),
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-safe dict. Use this instead of asdict() directly."""
        d = asdict(self)
        return d

    @classmethod
    def load(cls, project_dir: Path) -> VideoProject:
        """Load project.json from a project directory."""
        path = project_dir / "project.json"
        with open(path, encoding="utf-8") as f:
            return cls.from_dict(json.load(f))

    def save(self, project_dir: Path) -> None:
        """Write project.json to a project directory, updating the timestamp."""
        self.updated = datetime.now(timezone.utc).isoformat()
        path = project_dir / "project.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=2, ensure_ascii=False)
            f.write("\n")


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------

def create_project(
    name: str,
    slug: str,
    brand: str = "default",
    master_audio_path: str = "audio/master.wav",
) -> VideoProject:
    """Create a new VideoProject with sensible defaults.

    Ported from TS createProject(). Call save() after to persist.
    """
    now = datetime.now(timezone.utc).isoformat()
    today = date.today().isoformat()
    return VideoProject(
        name=name,
        slug=slug,
        brand=brand,
        created=now,
        updated=now,
        phase=ProjectPhase.PLANNING.value,
        scenes=[],
        audio=AudioConfig(
            master=AudioAsset(file=master_audio_path, status=AudioStatus.NEEDED.value),
        ),
        sessions=[Session(date=today, summary="Project created")],
        total_duration_s=0.0,
    )


def add_session(project: VideoProject, summary: str) -> VideoProject:
    """Append or update the session entry for today.

    Same-day calls overwrite the last summary (matches TS addSession behaviour).
    Mutates project in place; call project.save() afterward.
    """
    today = date.today().isoformat()
    if project.sessions and project.sessions[-1].date == today:
        project.sessions[-1].summary = summary
    else:
        project.sessions.append(Session(date=today, summary=summary))
    project.updated = datetime.now(timezone.utc).isoformat()
    return project
