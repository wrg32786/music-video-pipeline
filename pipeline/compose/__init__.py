"""pipeline/compose — final-stage FFmpeg compositor for the music-video pipeline.

This package is the un-monolithed form of the original pipeline/compose.py (R1.1).
Public API is preserved exactly — all existing callers continue to work unchanged.

Usage:
    from pipeline.compose import ComposeStage, compose, ComposeError
    from pipeline.compose import ClipSpec, TimingSpec, main
"""
from .orchestrator import compose, ComposeStage, main
from .types import ComposeError, ClipSpec, TimingSpec

__all__ = [
    "compose",
    "ComposeStage",
    "main",
    "ComposeError",
    "ClipSpec",
    "TimingSpec",
]
