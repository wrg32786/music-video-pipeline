from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class VideoMode(str, Enum):
    """Directorial intent for a video chunk."""

    PERFORMANCE = "performance"  # vocal-driven lip-sync (lead subject sings to camera)
    NARRATIVE = "narrative"      # cinematic/B-roll (no lip-sync required)


@dataclass(frozen=True)
class Chunk:
    """One ~10s segment of the song with its directorial intent.

    Populated by upstream pipeline stages; consumed by VideoBackend.generate().
    Immutable so it can be safely passed across threads or cached.
    """

    index: int                    # 0-based clip index
    start_s: float                # song time, start of chunk
    end_s: float                  # song time, end of chunk
    mode: VideoMode               # PERFORMANCE or NARRATIVE
    lyric_section: str | None     # "Verse 1" | "Chorus" | "Bridge" | "Last Chorus" | None
    lyric_text: str | None        # lyrics for this chunk (for prompt context)
    prompt: str                   # shot direction (camera, framing, emotion)
    # populated by upstream stages, used by VideoBackend.generate()
    scene_image_path: Path        # gpt-image-2 storyboard frame for this chunk
    audio_stem_path: Path | None  # isolated vocal slice (None if NARRATIVE)

    @property
    def duration_s(self) -> float:
        """Duration of this chunk in seconds."""
        return self.end_s - self.start_s
