"""pipeline/compose/types.py — shared data classes and exceptions.

Extracted verbatim from pipeline/compose.py (R1.1 un-monolith).
No logic changes — pure extraction.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


class ComposeError(Exception):
    """Raised when ffmpeg exits non-zero or a per-clip effects pass fails."""


@dataclass
class ClipSpec:
    """A single clip entry from scene-timing.json."""

    index: int
    file: str
    start_s: float
    mode: str  # "performance" or "narrative"; defaults to "narrative" if absent in JSON

    @staticmethod
    def from_dict(d: dict) -> "ClipSpec":
        return ClipSpec(
            index=int(d["index"]),
            file=str(d["file"]),
            start_s=float(d["start_s"]),
            mode=str(d.get("mode", "narrative")).lower(),
        )


@dataclass
class TimingSpec:
    """Parsed contents of scene-timing.json."""

    end_s: float
    clips: list[ClipSpec] = field(default_factory=list)

    @staticmethod
    def from_dict(d: dict) -> "TimingSpec":
        clips = [ClipSpec.from_dict(c) for c in d.get("clips", [])]
        # Sort by start_s to guard against out-of-order JSON authoring.
        clips.sort(key=lambda c: c.start_s)
        return TimingSpec(end_s=float(d["end_s"]), clips=clips)

    @staticmethod
    def load(path: Path) -> "TimingSpec":
        return TimingSpec.from_dict(json.loads(path.read_text(encoding="utf-8")))
