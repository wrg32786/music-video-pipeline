"""tests/test_backends_video.py — Unit tests for backends/video/ refactor.

Tests cover:
  - Registry lookup (get_video_backend / get_backend alias)
  - VideoGenResult dataclass fields
  - VeoDirectBackend raises BackendError when no API key is available
  - RunwayVideoBackend raises BackendError when no API key is available
  - Duration snapping in RunwayVideoBackend
  - Stub backends (hedra, omni, original veo) raise NotImplementedError
  - Mock backend round-trip via generate_scene()
  - Backwards-compat: get_backend() alias still works

All tests are structural — no real API calls.

Run with:
    python -m unittest tests/test_backends_video.py
    pytest tests/test_backends_video.py
"""
from __future__ import annotations

import os
import unittest
from pathlib import Path


class TestVideoBackendImports(unittest.TestCase):
    """Verify the video backend package imports cleanly."""

    def test_base_imports_cleanly(self) -> None:
        from backends.video.base import BackendError, UnsupportedModeError, VideoBackend, VideoGenResult
        self.assertTrue(issubclass(BackendError, Exception))
        self.assertTrue(issubclass(UnsupportedModeError, BackendError))

    def test_registry_imports(self) -> None:
        from backends.video.registry import REGISTRY, get_video_backend
        self.assertIn("veo_direct", REGISTRY)
        self.assertIn("runway", REGISTRY)
        self.assertIn("veo", REGISTRY)
        self.assertIn("omni", REGISTRY)
        self.assertIn("hedra", REGISTRY)

    def test_package_init_exports(self) -> None:
        import backends.video as vid
        self.assertTrue(hasattr(vid, "VideoBackend"))
        self.assertTrue(hasattr(vid, "VideoGenResult"))
        self.assertTrue(hasattr(vid, "VeoDirectBackend"))
        self.assertTrue(hasattr(vid, "RunwayVideoBackend"))
        self.assertTrue(hasattr(vid, "get_video_backend"))
        self.assertTrue(hasattr(vid, "get_backend"))  # backwards compat alias


class TestVideoGenResultFields(unittest.TestCase):
    """VideoGenResult is a frozen dataclass with expected fields."""

    def test_ok_result_with_path(self) -> None:
        from backends.video.base import VideoGenResult
        p = Path("/tmp/scene-01.mp4")
        result = VideoGenResult(
            status="ok",
            video_bytes=None,
            video_path=p,
            cost_usd=0.40,
            error=None,
            metadata={"operation_id": "op-abc"},
        )
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.video_path, p)
        self.assertIsNone(result.video_bytes)
        self.assertEqual(result.cost_usd, 0.40)
        self.assertIsNone(result.error)

    def test_error_result(self) -> None:
        from backends.video.base import VideoGenResult
        result = VideoGenResult(
            status="error",
            video_bytes=None,
            video_path=None,
            cost_usd=0.0,
            error="API timeout",
        )
        self.assertEqual(result.status, "error")
        self.assertIsNone(result.video_path)
        self.assertIsNotNone(result.error)

    def test_frozen(self) -> None:
        from backends.video.base import VideoGenResult
        result = VideoGenResult(status="ok", video_bytes=None, video_path=None, cost_usd=0.0, error=None)
        with self.assertRaises((AttributeError, TypeError)):
            result.status = "error"  # type: ignore[misc]


class TestVideoRegistryLookup(unittest.TestCase):
    """get_video_backend() returns the right class and raises on unknown names."""

    def test_veo_direct_lookup(self) -> None:
        os.environ["GOOGLE_AI_STUDIO_API_KEY"] = "test-key"
        try:
            from backends.video.registry import get_video_backend
            backend = get_video_backend("veo_direct")
            self.assertEqual(backend.name, "veo_direct")
        finally:
            del os.environ["GOOGLE_AI_STUDIO_API_KEY"]

    def test_runway_lookup(self) -> None:
        os.environ["RUNWAYML_API_SECRET"] = "test-secret"
        try:
            from backends.video.registry import get_video_backend
            backend = get_video_backend("runway")
            self.assertEqual(backend.name, "runway")
        finally:
            del os.environ["RUNWAYML_API_SECRET"]

    def test_unknown_backend_raises_value_error(self) -> None:
        from backends.video.registry import get_video_backend
        with self.assertRaises(ValueError) as ctx:
            get_video_backend("nonexistent_xyz")
        self.assertIn("nonexistent_xyz", str(ctx.exception))

    def test_get_backend_alias(self) -> None:
        """get_backend() alias must be equivalent to get_video_backend()."""
        os.environ["GOOGLE_AI_STUDIO_API_KEY"] = "test-key"
        try:
            from backends.video.registry import get_backend, get_video_backend
            b1 = get_video_backend("veo_direct")
            b2 = get_backend("veo_direct")
            self.assertEqual(type(b1), type(b2))
        finally:
            del os.environ["GOOGLE_AI_STUDIO_API_KEY"]


class TestVeoDirectBackendAuth(unittest.TestCase):
    """VeoDirectBackend raises BackendError when no API key is available."""

    def test_raises_without_key(self) -> None:
        os.environ.pop("GOOGLE_AI_STUDIO_API_KEY", None)
        os.environ.pop("GOOGLE_AI_API_KEY", None)
        from backends.video.base import BackendError
        from backends.video.veo_direct import VeoDirectBackend
        with self.assertRaises(BackendError) as ctx:
            VeoDirectBackend()
        self.assertIn("GOOGLE_AI_STUDIO_API_KEY", str(ctx.exception))

    def test_accepts_explicit_key(self) -> None:
        from backends.video.veo_direct import VeoDirectBackend
        backend = VeoDirectBackend(api_key="test-key")
        self.assertEqual(backend.name, "veo_direct")

    def test_reads_from_env(self) -> None:
        os.environ["GOOGLE_AI_STUDIO_API_KEY"] = "env-key"
        try:
            from backends.video.veo_direct import VeoDirectBackend
            backend = VeoDirectBackend()
            self.assertEqual(backend._api_key, "env-key")
        finally:
            del os.environ["GOOGLE_AI_STUDIO_API_KEY"]

    def test_reads_fallback_key(self) -> None:
        os.environ.pop("GOOGLE_AI_STUDIO_API_KEY", None)
        os.environ["GOOGLE_AI_API_KEY"] = "fallback-key"
        try:
            from backends.video.veo_direct import VeoDirectBackend
            backend = VeoDirectBackend()
            self.assertEqual(backend._api_key, "fallback-key")
        finally:
            del os.environ["GOOGLE_AI_API_KEY"]


class TestRunwayBackendAuth(unittest.TestCase):
    """RunwayVideoBackend raises BackendError when no API key is available."""

    def test_raises_without_key(self) -> None:
        os.environ.pop("RUNWAYML_API_SECRET", None)
        from backends.video.base import BackendError
        from backends.video.runway import RunwayVideoBackend
        with self.assertRaises(BackendError) as ctx:
            RunwayVideoBackend()
        self.assertIn("RUNWAYML_API_SECRET", str(ctx.exception))

    def test_accepts_explicit_key(self) -> None:
        from backends.video.runway import RunwayVideoBackend
        backend = RunwayVideoBackend(api_key="test-secret")
        self.assertEqual(backend.name, "runway")

    def test_reads_from_env(self) -> None:
        os.environ["RUNWAYML_API_SECRET"] = "env-secret"
        try:
            from backends.video.runway import RunwayVideoBackend
            backend = RunwayVideoBackend()
            self.assertEqual(backend._api_key, "env-secret")
        finally:
            del os.environ["RUNWAYML_API_SECRET"]


class TestRunwayDurationSnap(unittest.TestCase):
    """Duration snapping logic snaps to nearest allowed Runway value."""

    def setUp(self) -> None:
        from backends.video.runway import _snap_duration
        self._snap = _snap_duration

    def test_snap_8_to_10(self) -> None:
        snapped, was_snapped = self._snap(8)
        self.assertEqual(snapped, 10)
        self.assertTrue(was_snapped)

    def test_snap_6_to_5(self) -> None:
        snapped, was_snapped = self._snap(6)
        self.assertEqual(snapped, 5)
        self.assertTrue(was_snapped)

    def test_exact_5_no_snap(self) -> None:
        snapped, was_snapped = self._snap(5)
        self.assertEqual(snapped, 5)
        self.assertFalse(was_snapped)

    def test_exact_10_no_snap(self) -> None:
        snapped, was_snapped = self._snap(10)
        self.assertEqual(snapped, 10)
        self.assertFalse(was_snapped)

    def test_snap_1_to_5(self) -> None:
        snapped, was_snapped = self._snap(1)
        self.assertEqual(snapped, 5)
        self.assertTrue(was_snapped)

    def test_snap_7_to_5_or_10(self) -> None:
        # 7 is equidistant from 5 and 10; Python min() takes the first minimum → 5
        snapped, was_snapped = self._snap(7)
        self.assertIn(snapped, [5, 10])
        self.assertTrue(was_snapped)


class TestRunwayResolutionMap(unittest.TestCase):
    """Resolution mapping converts pipeline keys to Runway ratio strings."""

    def test_720p_maps_to_ratio(self) -> None:
        from backends.video.runway import _RESOLUTION_MAP
        self.assertIn("720p", _RESOLUTION_MAP)
        self.assertIn(":", _RESOLUTION_MAP["720p"])

    def test_1080p_maps_to_ratio(self) -> None:
        from backends.video.runway import _RESOLUTION_MAP
        self.assertIn("1080p", _RESOLUTION_MAP)

    def test_portrait_maps_to_ratio(self) -> None:
        from backends.video.runway import _RESOLUTION_MAP
        self.assertIn("portrait", _RESOLUTION_MAP)


class TestStubBackendsRaiseNotImplemented(unittest.TestCase):
    """Old stub backends raise NotImplementedError with helpful messages."""

    def test_veo_stub_raises(self) -> None:
        from backends.video.veo import VeoBackend
        backend = VeoBackend(api_key="test")
        import tempfile
        from backends.video.types import Chunk, VideoMode
        chunk = Chunk(
            index=0, start_s=0.0, end_s=8.0,
            mode=VideoMode.NARRATIVE,
            lyric_section=None, lyric_text=None,
            prompt="test",
            scene_image_path=Path("/tmp/fake.png"),
            audio_stem_path=None,
        )
        with self.assertRaises(NotImplementedError):
            backend.generate(chunk, character_seeds=[], output_dir=Path("/tmp"))

    def test_omni_stub_raises(self) -> None:
        from backends.video.omni import OmniBackend
        from backends.video.types import Chunk, VideoMode
        backend = OmniBackend(api_key="test")
        chunk = Chunk(
            index=0, start_s=0.0, end_s=8.0,
            mode=VideoMode.NARRATIVE,
            lyric_section=None, lyric_text=None,
            prompt="test",
            scene_image_path=Path("/tmp/fake.png"),
            audio_stem_path=None,
        )
        with self.assertRaises(NotImplementedError):
            backend.generate(chunk, character_seeds=[], output_dir=Path("/tmp"))

    def test_hedra_stub_raises(self) -> None:
        from backends.video.hedra import HedraBackend
        from backends.video.types import Chunk, VideoMode
        backend = HedraBackend(api_key="test")
        chunk = Chunk(
            index=0, start_s=0.0, end_s=8.0,
            mode=VideoMode.PERFORMANCE,
            lyric_section="Chorus", lyric_text="hollow proof",
            prompt="test",
            scene_image_path=Path("/tmp/fake.png"),
            audio_stem_path=Path("/tmp/fake.wav"),
        )
        with self.assertRaises(NotImplementedError):
            backend.generate(chunk, character_seeds=[], output_dir=Path("/tmp"))


class TestMockVideoBackendRoundTrip(unittest.TestCase):
    """Verify that a mock backend satisfying VideoBackend generates correctly."""

    def _make_mock_backend(self, status: str = "ok") -> object:
        from backends.video.base import VideoBackend, VideoGenResult
        from backends.video.types import Chunk, VideoMode

        class _MockVideoBackend(VideoBackend):
            name = "mock_video"
            supported_modes: frozenset[VideoMode] = frozenset({VideoMode.NARRATIVE})
            max_duration_s: float = 10.0

            def generate_scene(
                self_inner,
                image_path: Path,
                prompt: str,
                references: list[Path],
                duration: int,
                resolution: str,
                output_dir: Path,
                scene_id: int,
            ) -> VideoGenResult:
                dest = output_dir / f"scene-{scene_id:02d}.mp4"
                if status == "ok":
                    dest.write_bytes(b"FAKE_MP4")
                    return VideoGenResult(
                        status="ok",
                        video_bytes=None,
                        video_path=dest,
                        cost_usd=0.40,
                        error=None,
                        metadata={"scene_id": scene_id},
                    )
                return VideoGenResult(
                    status="error",
                    video_bytes=None,
                    video_path=None,
                    cost_usd=0.0,
                    error="Mock failure",
                    metadata={"scene_id": scene_id},
                )

            def generate(
                self_inner,
                chunk: Chunk,
                character_seeds: list[Path],
                output_dir: Path,
                last_frame: Path | None = None,
            ) -> Path:
                raise NotImplementedError("use generate_scene")

        return _MockVideoBackend()

    def test_ok_result_creates_file(self) -> None:
        import tempfile
        backend = self._make_mock_backend("ok")
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            result = backend.generate_scene(
                image_path=Path("/tmp/fake.png"),
                prompt="camera push-in on Testartist",
                references=[],
                duration=8,
                resolution="720p",
                output_dir=out_dir,
                scene_id=1,
            )
            self.assertEqual(result.status, "ok")
            self.assertIsNotNone(result.video_path)
            self.assertTrue(result.video_path.exists())  # type: ignore[union-attr]
            self.assertGreater(result.video_path.stat().st_size, 0)  # type: ignore[union-attr]
            self.assertEqual(result.cost_usd, 0.40)
            self.assertIsNone(result.error)

    def test_error_result(self) -> None:
        import tempfile
        backend = self._make_mock_backend("error")
        with tempfile.TemporaryDirectory() as tmp:
            result = backend.generate_scene(
                image_path=Path("/tmp/fake.png"),
                prompt="test",
                references=[],
                duration=8,
                resolution="720p",
                output_dir=Path(tmp),
                scene_id=1,
            )
            self.assertEqual(result.status, "error")
            self.assertIsNone(result.video_path)
            self.assertIsNotNone(result.error)


if __name__ == "__main__":
    unittest.main()
