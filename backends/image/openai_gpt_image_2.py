"""backends/image/openai_gpt_image_2.py — OpenAI gpt-image-2 image backend.

Wraps the /images/edits endpoint with multi-image multipart upload.
Extracted from pipeline/seed_images.py (was inline API logic).

Auth:   OPENAI_API_KEY environment variable
Model:  gpt-image-2 (hardcoded — this backend is model-specific)
Cost:   $0.35 / image (high quality, 1536x1024)

Moderation rejections:
    OpenAI returns HTTP 400 with error.code == "moderation_blocked" or similar.
    These surface as ImageGenResult(status="rejected") — callers must not treat
    them as crashes. The stage logs them and continues to the next scene.

Multi-image character lock:
    All paths in references[] are sent as image[] multipart fields, matching
    the gpt-image-2 /images/edits capability (up to 16 images).
    Typical call: references=[turnaround.png, source-ref-1.png, ..., source-ref-N.png]
"""
from __future__ import annotations

import base64
import io
import os
from pathlib import Path

from .base import BackendError, ImageBackend, ImageGenResult

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_OPENAI_EDITS_URL = "https://api.openai.com/v1/images/edits"
_OPENAI_GENERATIONS_URL = "https://api.openai.com/v1/images/generations"
MODEL = "gpt-image-2"
COST_PER_IMAGE_USD = 0.35  # high quality, 1536x1024

# OpenAI limit: each multipart image must be < 3.5 MB
_MAX_IMAGE_BYTES = 3_500_000
_JPEG_QUALITY_INITIAL = 90

# Generous timeouts — gpt-image-2 high-quality calls regularly take 60–90s
_CONNECT_TIMEOUT = 30
_READ_TIMEOUT = 300
_WRITE_TIMEOUT = 60
_POOL_TIMEOUT = 30


class OpenAIImageBackend(ImageBackend):
    """gpt-image-2 image generation via /images/edits.

    Args:
        api_key: OpenAI API key. If not provided, reads OPENAI_API_KEY from env.
        model:   Model identifier (default "gpt-image-2").
    """

    name: str = "openai"

    def __init__(
        self,
        api_key: str | None = None,
        model: str = MODEL,
    ) -> None:
        self._api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        if not self._api_key:
            raise BackendError(
                "OPENAI_API_KEY environment variable is not set. "
                "Export it before running the pipeline."
            )
        self._model = model

    def generate(
        self,
        prompt: str,
        references: list[Path],
        size: str = "1536x1024",
        quality: str = "high",
    ) -> ImageGenResult:
        """Generate an image via gpt-image-2 /images/edits.

        references[0] is the primary seed (the artist's turnaround.png).
        Additional references are sent as extra image[] fields for character lock.

        Returns ImageGenResult(status="rejected") on moderation block.
        Returns ImageGenResult(status="error") on HTTP/network failures.
        Returns ImageGenResult(status="ok", image_bytes=...) on success.

        Raises:
            BackendError: on import failures (httpx/Pillow not installed).
        """
        try:
            import httpx  # type: ignore[import]
        except ImportError as exc:
            raise BackendError("httpx not installed. pip install httpx") from exc

        # Compress all reference images to JPEG under the 3.5 MB limit
        jpeg_refs: list[tuple[str, bytes]] = []
        for ref_path in references:
            try:
                jpeg_bytes = _image_to_jpeg_bytes(ref_path)
                jpeg_refs.append((ref_path.stem + ".jpg", jpeg_bytes))
            except (OSError, ValueError, ImportError) as exc:
                # Non-fatal: skip unreadable refs rather than aborting the scene
                pass

        timeout = httpx.Timeout(
            connect=_CONNECT_TIMEOUT,
            read=_READ_TIMEOUT,
            write=_WRITE_TIMEOUT,
            pool=_POOL_TIMEOUT,
        )
        headers = {"Authorization": f"Bearer {self._api_key}"}

        # When no references are provided (e.g. settings-sheet environment-only generation),
        # fall back to /images/generations (text-to-image). The /images/edits endpoint
        # requires at least one reference image and will reject empty references.
        if not jpeg_refs:
            json_payload = {
                "model": self._model,
                "prompt": prompt,
                "size": size,
                "quality": quality,
                "n": 1,
            }
            try:
                response = httpx.post(
                    _OPENAI_GENERATIONS_URL,
                    headers={**headers, "Content-Type": "application/json"},
                    json=json_payload,
                    timeout=timeout,
                )
            except httpx.TimeoutException as exc:
                return ImageGenResult(
                    status="error",
                    image_bytes=None,
                    cost_usd=0.0,
                    error=f"Request timeout: {exc}",
                )
            except httpx.RequestError as exc:
                return ImageGenResult(
                    status="error",
                    image_bytes=None,
                    cost_usd=0.0,
                    error=f"HTTP request error: {exc}",
                )
        else:
            # Build multipart files list — all refs as image[] fields
            files: list[tuple[str, tuple[str, bytes, str]]] = [
                ("image[]", (name, data, "image/jpeg"))
                for name, data in jpeg_refs
            ]

            data_fields = {
                "model": self._model,
                "prompt": prompt,
                "size": size,
                "quality": quality,
                "n": "1",
            }

            try:
                response = httpx.post(
                    _OPENAI_EDITS_URL,
                    headers=headers,
                    data=data_fields,
                    files=files,
                    timeout=timeout,
                )
            except httpx.TimeoutException as exc:
                return ImageGenResult(
                    status="error",
                    image_bytes=None,
                    cost_usd=0.0,
                    error=f"Request timeout: {exc}",
                )
            except httpx.RequestError as exc:
                return ImageGenResult(
                    status="error",
                    image_bytes=None,
                    cost_usd=0.0,
                    error=f"HTTP request error: {exc}",
                )

        # --- non-200 responses ---
        if response.status_code != 200:
            error_body: dict = {}
            try:
                error_body = response.json()
            except Exception:  # noqa: BLE001
                pass

            error_code = (
                error_body.get("error", {}).get("code", "")
                or error_body.get("error", {}).get("type", "")
            )
            error_msg = error_body.get("error", {}).get("message", response.text[:300])

            is_moderation = (
                response.status_code == 400
                and (
                    "moderation" in error_code.lower()
                    or "moderation" in error_msg.lower()
                    or "policy" in error_msg.lower()
                    or "content_policy" in error_code.lower()
                )
            )

            if is_moderation:
                return ImageGenResult(
                    status="rejected",
                    image_bytes=None,
                    cost_usd=0.0,
                    error=error_msg,
                )
            return ImageGenResult(
                status="error",
                image_bytes=None,
                cost_usd=0.0,
                error=f"HTTP {response.status_code}: {error_msg}",
            )

        # --- decode image ---
        try:
            resp_json = response.json()
            image_bytes, api_response_id = _extract_image(resp_json, headers)
        except (ValueError, OSError, Exception) as exc:  # noqa: BLE001
            return ImageGenResult(
                status="error",
                image_bytes=None,
                cost_usd=0.0,
                error=f"Failed to decode image: {exc}",
            )

        return ImageGenResult(
            status="ok",
            image_bytes=image_bytes,
            cost_usd=COST_PER_IMAGE_USD,
            metadata={
                "api_response_id": api_response_id,
                "model": self._model,
                "size": size,
                "quality": quality,
                "seeds_used": [name for name, _ in jpeg_refs],
            },
        )


# ---------------------------------------------------------------------------
# Image helpers (extracted from seed_images.py)
# ---------------------------------------------------------------------------


def _image_to_jpeg_bytes(path: Path, max_bytes: int = _MAX_IMAGE_BYTES) -> bytes:
    """Open any image, convert to JPEG, compress until under max_bytes.

    Tries from quality=90 down to 60 in steps of 10.
    Raises ValueError if the image cannot be compressed small enough.
    """
    try:
        from PIL import Image  # type: ignore[import]
    except ImportError as exc:
        raise ImportError("Pillow not installed. pip install pillow") from exc

    img = Image.open(path).convert("RGB")
    quality = _JPEG_QUALITY_INITIAL
    while quality >= 60:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        data = buf.getvalue()
        if len(data) <= max_bytes:
            return data
        quality -= 10

    raise ValueError(
        f"Cannot compress {path.name} below {max_bytes} bytes even at JPEG quality 60"
    )


def _extract_image(resp_json: dict, headers: dict) -> tuple[bytes, str]:
    """Extract PNG/JPEG bytes from an OpenAI /images/edits response.

    Supports b64_json and url response formats.
    Returns (image_bytes, api_response_id).
    """
    try:
        import httpx  # type: ignore[import]
    except ImportError as exc:
        raise ImportError("httpx not installed") from exc

    api_response_id: str = resp_json.get("id", "unknown")
    data: list = resp_json.get("data", [])
    if not data:
        raise ValueError(f"No data in OpenAI response: {resp_json}")

    item = data[0]

    if "b64_json" in item:
        return base64.b64decode(item["b64_json"]), api_response_id

    if "url" in item:
        url: str = item["url"]
        with httpx.Client(timeout=60) as client:
            img_resp = client.get(url, headers=headers)
            img_resp.raise_for_status()
        return img_resp.content, api_response_id

    raise ValueError(
        f"Unknown response format — no b64_json or url in item: {item}"
    )
