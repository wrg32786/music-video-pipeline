"""tests/test_backends_image.py — Unit tests for backends/image/ package.

Tests cover:
  - Registry lookup (get_image_backend)
  - Lazy import — base classes importable without vendor SDKs installed
  - Stub backends raise NotImplementedError cleanly
  - OpenAIImageBackend raises BackendError when API key is missing
  - Mock backend round-trip (status, fields, cost)

All tests are structural — no real API calls.

Run with:
    python -m unittest tests/test_backends_image.py
    pytest tests/test_backends_image.py
"""
from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


class TestImageBackendImports(unittest.TestCase):
    """Verify that the image backend package imports cleanly without vendor SDKs."""

    def test_base_imports(self) -> None:
        from backends.image.base import BackendError, ImageBackend, ImageGenResult
        self.assertTrue(issubclass(BackendError, Exception))

    def test_registry_imports(self) -> None:
        from backends.image.registry import REGISTRY, get_image_backend
        self.assertIsInstance(REGISTRY, dict)
        self.assertIn("openai", REGISTRY)
        self.assertIn("imagen", REGISTRY)
        self.assertIn("flux", REGISTRY)

    def test_package_init_exports(self) -> None:
        import backends.image as img
        self.assertTrue(hasattr(img, "ImageBackend"))
        self.assertTrue(hasattr(img, "ImageGenResult"))
        self.assertTrue(hasattr(img, "BackendError"))
        self.assertTrue(hasattr(img, "OpenAIImageBackend"))
        self.assertTrue(hasattr(img, "get_image_backend"))


class TestImageRegistryLookup(unittest.TestCase):
    """get_image_backend() returns the right class and raises on unknown names."""

    def test_openai_lookup(self) -> None:
        os.environ["OPENAI_API_KEY"] = "test-key"
        try:
            from backends.image.registry import get_image_backend
            backend = get_image_backend("openai")
            self.assertEqual(backend.name, "openai")
        finally:
            del os.environ["OPENAI_API_KEY"]

    def test_unknown_backend_raises_value_error(self) -> None:
        from backends.image.registry import get_image_backend
        with self.assertRaises(ValueError) as ctx:
            get_image_backend("nonexistent_backend_xyz")
        self.assertIn("nonexistent_backend_xyz", str(ctx.exception))

    def test_error_message_lists_available(self) -> None:
        from backends.image.registry import get_image_backend
        with self.assertRaises(ValueError) as ctx:
            get_image_backend("bad")
        # Should list available backends in error
        self.assertIn("openai", str(ctx.exception))


class TestOpenAIImageBackendAuth(unittest.TestCase):
    """OpenAIImageBackend raises BackendError when no API key is available."""

    def test_raises_backend_error_without_key(self) -> None:
        os.environ.pop("OPENAI_API_KEY", None)
        from backends.image.base import BackendError
        from backends.image.openai_gpt_image_2 import OpenAIImageBackend
        with self.assertRaises(BackendError) as ctx:
            OpenAIImageBackend()
        self.assertIn("OPENAI_API_KEY", str(ctx.exception))

    def test_accepts_explicit_api_key(self) -> None:
        from backends.image.openai_gpt_image_2 import OpenAIImageBackend
        backend = OpenAIImageBackend(api_key="sk-test-key")
        self.assertEqual(backend.name, "openai")

    def test_reads_api_key_from_env(self) -> None:
        os.environ["OPENAI_API_KEY"] = "sk-env-key"
        try:
            from backends.image.openai_gpt_image_2 import OpenAIImageBackend
            backend = OpenAIImageBackend()
            self.assertEqual(backend._api_key, "sk-env-key")
        finally:
            del os.environ["OPENAI_API_KEY"]


class TestImagenBackendStub(unittest.TestCase):
    """ImagenBackend raises NotImplementedError with a helpful message."""

    def test_generate_raises_not_implemented(self) -> None:
        from backends.image.imagen import ImagenBackend
        backend = ImagenBackend()
        with self.assertRaises(NotImplementedError) as ctx:
            backend.generate("prompt", references=[], size="1536x1024", quality="high")
        self.assertIn("ImagenBackend", str(ctx.exception))
        self.assertIn("openai", str(ctx.exception))  # message should recommend the working backend

    def test_name_attribute(self) -> None:
        from backends.image.imagen import ImagenBackend
        self.assertEqual(ImagenBackend.name, "imagen")


class TestFluxBackendStub(unittest.TestCase):
    """FluxBackend raises NotImplementedError with a helpful message."""

    def test_generate_raises_not_implemented(self) -> None:
        from backends.image.flux import FluxBackend
        backend = FluxBackend()
        with self.assertRaises(NotImplementedError) as ctx:
            backend.generate("prompt", references=[], size="1536x1024", quality="high")
        self.assertIn("FluxBackend", str(ctx.exception))

    def test_name_attribute(self) -> None:
        from backends.image.flux import FluxBackend
        self.assertEqual(FluxBackend.name, "flux")


class TestImageGenResultFields(unittest.TestCase):
    """ImageGenResult is a frozen dataclass with the expected fields."""

    def test_ok_result(self) -> None:
        from backends.image.base import ImageGenResult
        result = ImageGenResult(
            status="ok",
            image_bytes=b"\x89PNG",
            cost_usd=0.35,
            metadata={"model": "gpt-image-2"},
            error=None,
        )
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.image_bytes, b"\x89PNG")
        self.assertEqual(result.cost_usd, 0.35)
        self.assertIsNone(result.error)

    def test_rejected_result(self) -> None:
        from backends.image.base import ImageGenResult
        result = ImageGenResult(
            status="rejected",
            image_bytes=None,
            cost_usd=0.0,
            error="Content policy violation",
        )
        self.assertEqual(result.status, "rejected")
        self.assertIsNone(result.image_bytes)
        self.assertEqual(result.cost_usd, 0.0)
        self.assertIsNotNone(result.error)

    def test_error_result(self) -> None:
        from backends.image.base import ImageGenResult
        result = ImageGenResult(
            status="error",
            image_bytes=None,
            cost_usd=0.0,
            error="HTTP 503: service unavailable",
        )
        self.assertEqual(result.status, "error")
        self.assertIsNone(result.image_bytes)

    def test_frozen(self) -> None:
        from backends.image.base import ImageGenResult
        result = ImageGenResult(status="ok", image_bytes=b"x", cost_usd=0.1)
        with self.assertRaises((AttributeError, TypeError)):
            result.status = "error"  # type: ignore[misc]


class TestMockImageBackendRoundTrip(unittest.TestCase):
    """Verify that the stage can call a mocked backend and process the result."""

    def _make_mock_backend(self, status: str = "ok") -> object:
        """Return a mock ImageBackend that returns a preset ImageGenResult."""
        from backends.image.base import ImageBackend, ImageGenResult

        class _MockBackend(ImageBackend):
            name = "mock"

            def generate(
                self,
                prompt: str,
                references: list[Path],
                size: str,
                quality: str,
            ) -> ImageGenResult:
                if status == "ok":
                    return ImageGenResult(
                        status="ok",
                        image_bytes=b"\x89PNG\r\n\x1a\n" + b"\x00" * 100,
                        cost_usd=0.35,
                        metadata={"model": "mock"},
                    )
                if status == "rejected":
                    return ImageGenResult(
                        status="rejected",
                        image_bytes=None,
                        cost_usd=0.0,
                        error="Moderation block",
                    )
                return ImageGenResult(
                    status="error",
                    image_bytes=None,
                    cost_usd=0.0,
                    error="Backend exploded",
                )

        return _MockBackend()

    def test_ok_result_has_image_bytes(self) -> None:
        backend = self._make_mock_backend("ok")
        result = backend.generate("prompt", references=[], size="1536x1024", quality="high")
        self.assertEqual(result.status, "ok")
        self.assertIsNotNone(result.image_bytes)
        self.assertGreater(len(result.image_bytes), 0)  # type: ignore[arg-type]
        self.assertEqual(result.cost_usd, 0.35)

    def test_rejected_result(self) -> None:
        backend = self._make_mock_backend("rejected")
        result = backend.generate("prompt", references=[], size="1536x1024", quality="high")
        self.assertEqual(result.status, "rejected")
        self.assertIsNone(result.image_bytes)
        self.assertEqual(result.cost_usd, 0.0)

    def test_error_result(self) -> None:
        backend = self._make_mock_backend("error")
        result = backend.generate("prompt", references=[], size="1536x1024", quality="high")
        self.assertEqual(result.status, "error")
        self.assertIsNone(result.image_bytes)
        self.assertIsNotNone(result.error)


if __name__ == "__main__":
    unittest.main()
