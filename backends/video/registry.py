"""backends/video/registry.py — instantiate video backends by name.

Used by video_gen.py to route generation to the backend named in
brand.json["video_backend"] (default: "veo_direct").

Default preference order for mode-aware routing (used when no explicit list is provided):
    PERFORMANCE: ["hedra", "omni"]  — Hedra first (live API + sung-vocal-capable as of 2026-05-22).
                                     Omni Flash has no developer API yet ("coming weeks" per Apidog 2026-05-20);
                                     promoted to first when Vertex AI endpoint ships + sung-vocal spike passes.
    NARRATIVE:   ["veo_direct", "runway", "omni"]
                    — veo_direct is proven (32 clips, earlier standalone spike);
                      runway is the multi-image character-lock unlock (active as of 2026-05-24);
                      omni is fallback when Vertex AI endpoint ships.

Adding a new backend:
    1. Implement VideoBackend in a new file.
    2. Add an entry to REGISTRY below.
    3. Update pyproject.toml dependencies.
    4. Set brand.json["video_backend"] to the new name to activate it.

See an internal research pass for the full Omni vs Hedra comparison.
"""
from __future__ import annotations

from .base import VideoBackend
from .hedra import HedraBackend
from .omni import OmniBackend
from .runway import RunwayVideoBackend
from .types import VideoMode
from .veo import VeoBackend
from .veo_direct import VeoDirectBackend

REGISTRY: dict[str, type[VideoBackend]] = {
    # Production-ready backends
    "veo_direct": VeoDirectBackend,  # Google Veo 3.1 direct API (proven, 32 clips)
    "runway": RunwayVideoBackend,    # Runway Gen-4 with multi-image character lock
    # Legacy / planned backends
    "veo": VeoBackend,               # Old ABC stub — kept for backwards compat; use veo_direct
    "omni": OmniBackend,             # Gemini Omni Flash stub (DEFERRED — no Vertex API yet)
    "hedra": HedraBackend,           # Hedra Character-3 stub (DEFERRED — PERFORMANCE mode)
}

_DEFAULT_PREFERENCES: dict[VideoMode, list[str]] = {
    VideoMode.PERFORMANCE: ["hedra", "omni"],
    VideoMode.NARRATIVE: ["veo_direct", "runway", "omni"],
}


def get_video_backend(name: str, **kwargs: object) -> VideoBackend:
    """Instantiate a video backend by name.

    Args:
        name:     Backend identifier from brand.json["video_backend"].
                  Production values: "veo_direct" (default), "runway".
        **kwargs: Forwarded verbatim to the backend's __init__.
                  Typically empty — backends read auth from environment.

    Returns:
        Instantiated VideoBackend ready to call .generate_scene().

    Raises:
        ValueError: if name is not registered.

    Example::

        backend = get_video_backend(brand.get("video_backend", "veo_direct"))
        result = backend.generate_scene(image_path, prompt, references, duration, resolution, clips_dir, scene_id)
    """
    if name not in REGISTRY:
        raise ValueError(
            f"Unknown video backend: {name!r}. "
            f"Available: {sorted(REGISTRY)}. "
            "Set video_backend in brand.json to one of the available values."
        )
    return REGISTRY[name](**kwargs)  # type: ignore[arg-type]


# Keep the old get_backend name for backwards compatibility with any existing code
def get_backend(name: str, **kwargs: object) -> VideoBackend:
    """Alias for get_video_backend(). Prefer get_video_backend() in new code."""
    return get_video_backend(name, **kwargs)


def get_backend_for_mode(
    mode: VideoMode,
    preferences: list[str] | None = None,
    **kwargs: object,
) -> VideoBackend:
    """Pick and instantiate the first backend in ``preferences`` that supports ``mode``.

    Args:
        mode: the VideoMode the caller needs (PERFORMANCE or NARRATIVE).
        preferences: ordered list of backend names to try. If None, the built-in
                     preference table is used (see module docstring).
        **kwargs: forwarded to the winning backend's __init__.

    Returns:
        Instantiated VideoBackend that supports the requested mode.

    Raises:
        ValueError: if no backend in the preference list supports the mode.
    """
    ordered = preferences if preferences is not None else _DEFAULT_PREFERENCES[mode]
    for name in ordered:
        backend_cls = REGISTRY.get(name)
        if backend_cls is None:
            continue
        if mode in backend_cls.supported_modes:
            return backend_cls(**kwargs)  # type: ignore[arg-type]
    raise ValueError(
        f"No backend supports mode {mode!r} from preferences {ordered}"
    )
