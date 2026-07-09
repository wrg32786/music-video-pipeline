"""backends/image/registry.py — instantiate image backends by name.

Used by seed_images.py to route generation calls to the backend named in
brand.json["image_backend"] (default: "openai").

Adding a new backend:
    1. Implement ImageBackend in a new file (e.g. stability.py)
    2. Add an entry to REGISTRY below
    3. Update pyproject.toml dependencies if the backend has a new SDK dep
    4. Update brand.json with the new backend name to activate it

Registry is keyed by the string value of brand.json["image_backend"].
"""
from __future__ import annotations

from .base import ImageBackend
from .flux import FluxBackend
from .imagen import ImagenBackend
from .openai_gpt_image_2 import OpenAIImageBackend

REGISTRY: dict[str, type[ImageBackend]] = {
    "openai": OpenAIImageBackend,
    "imagen": ImagenBackend,
    "flux": FluxBackend,
}


def get_image_backend(name: str, **kwargs: object) -> ImageBackend:
    """Instantiate an image backend by name.

    Args:
        name:     Backend identifier from brand.json["image_backend"].
                  One of: "openai" (default), "imagen", "flux".
        **kwargs: Forwarded verbatim to the backend's __init__.
                  Typically empty — backends read auth from environment.

    Returns:
        Instantiated ImageBackend ready to call .generate().

    Raises:
        ValueError: if name is not registered.

    Example::

        backend = get_image_backend(brand.get("image_backend", "openai"))
        result = backend.generate(prompt, references=[turnaround, *source_refs], size, quality)
    """
    if name not in REGISTRY:
        raise ValueError(
            f"Unknown image backend: {name!r}. "
            f"Available: {sorted(REGISTRY)}. "
            "Set image_backend in brand.json to one of the available values."
        )
    return REGISTRY[name](**kwargs)  # type: ignore[arg-type]
