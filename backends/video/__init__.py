"""video backends package — pluggable video-generation backends for the music-video v2 pipeline.

Public surface:
    VideoBackend         — abstract base class all backends implement
    VideoGenResult       — dataclass returned by backend.generate_scene()
    VeoDirectBackend     — Google Veo 3.1 via AI Studio direct API (NARRATIVE, production)
    RunwayVideoBackend   — Runway Gen-4 with multi-image character lock (NARRATIVE, production)
    VeoBackend           — Old ABC stub (kept for backwards compat; use VeoDirectBackend)
    OmniBackend          — Gemini Omni Flash stub (DEFERRED, v2.1)
    HedraBackend         — Hedra Character-3 stub (PERFORMANCE, DEFERRED, v2.1)
    Chunk                — immutable dataclass: one ~10s pipeline segment
    VideoMode            — enum: PERFORMANCE | NARRATIVE
    BackendError         — base exception for backend failures
    UnsupportedModeError — raised when mode is not supported by backend
    get_video_backend    — instantiate a backend by name (primary function)
    get_backend          — alias for get_video_backend (backwards compat)
    get_backend_for_mode — pick the best available backend for a given mode
"""
from __future__ import annotations

from .base import BackendError, UnsupportedModeError, VideoBackend, VideoGenResult
from .hedra import HedraBackend
from .omni import OmniBackend
from .registry import get_backend, get_backend_for_mode, get_video_backend
from .runway import RunwayVideoBackend
from .types import Chunk, VideoMode
from .veo import VeoBackend
from .veo_direct import VeoDirectBackend

__all__ = [
    "VideoBackend",
    "VideoGenResult",
    "VeoDirectBackend",
    "RunwayVideoBackend",
    "VeoBackend",
    "OmniBackend",
    "HedraBackend",
    "Chunk",
    "VideoMode",
    "BackendError",
    "UnsupportedModeError",
    "get_video_backend",
    "get_backend",
    "get_backend_for_mode",
]
