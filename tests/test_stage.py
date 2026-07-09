"""Smoke tests for PipelineStage interface and ComposeStage wrapper.

Run with:
    pytest tests/test_stage.py        (if dev deps installed)
    python -m unittest discover tests (fallback)
"""
from __future__ import annotations

import unittest
from pathlib import Path

from pipeline.stage import PipelineStage, StageResult
from pipeline.compose import ComposeStage


class TestStageResult(unittest.TestCase):
    def test_defaults(self) -> None:
        r = StageResult(stage="x", status="completed", outputs=[], duration_seconds=1.0)
        self.assertEqual(r.cost_usd, 0.0)
        self.assertEqual(r.metadata, {})
        self.assertIsNone(r.error)

    def test_explicit_fields(self) -> None:
        r = StageResult(
            stage="transcribe",
            status="failed",
            outputs=[],
            duration_seconds=3.5,
            cost_usd=0.02,
            metadata={"model": "whisper-large"},
            error="ffmpeg not found",
        )
        self.assertEqual(r.cost_usd, 0.02)
        self.assertEqual(r.error, "ffmpeg not found")
        self.assertEqual(r.metadata["model"], "whisper-large")


class TestComposeStageAttributes(unittest.TestCase):
    def test_name(self) -> None:
        self.assertEqual(ComposeStage.name, "compose")

    def test_outputs_declared(self) -> None:
        self.assertGreater(len(ComposeStage.outputs), 0)

    def test_inputs_declared(self) -> None:
        self.assertGreater(len(ComposeStage.inputs), 0)

    def test_is_subclass(self) -> None:
        self.assertTrue(issubclass(ComposeStage, PipelineStage))


class TestIsComplete(unittest.TestCase):
    def test_returns_false_when_output_missing(self) -> None:
        class DummyStage(PipelineStage):
            name = "dummy"
            outputs = ("nonexistent.json",)

            def run(self, p: Path, b: Path, c: dict) -> StageResult:  # type: ignore[override]
                ...  # pragma: no cover

        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(DummyStage().is_complete(Path(tmp)))

    def test_returns_true_when_output_exists(self) -> None:
        class DummyStage(PipelineStage):
            name = "dummy"
            outputs = ("present.json",)

            def run(self, p: Path, b: Path, c: dict) -> StageResult:  # type: ignore[override]
                ...  # pragma: no cover

        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "present.json").write_text('{"ok": true}')
            self.assertTrue(DummyStage().is_complete(Path(tmp)))

    def test_returns_false_for_empty_file(self) -> None:
        class DummyStage(PipelineStage):
            name = "dummy"
            outputs = ("empty.json",)

            def run(self, p: Path, b: Path, c: dict) -> StageResult:  # type: ignore[override]
                ...  # pragma: no cover

        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "empty.json").touch()
            self.assertFalse(DummyStage().is_complete(Path(tmp)))

    def test_no_outputs_always_false(self) -> None:
        class DummyStage(PipelineStage):
            name = "dummy"
            outputs = ()

            def run(self, p: Path, b: Path, c: dict) -> StageResult:  # type: ignore[override]
                ...  # pragma: no cover

        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(DummyStage().is_complete(Path(tmp)))


class TestValidateInputs(unittest.TestCase):
    def test_missing_inputs_returned(self) -> None:
        class DummyStage(PipelineStage):
            name = "dummy"
            inputs = ("audio.wav", "scene-timing.json")
            outputs = ()

            def run(self, p: Path, b: Path, c: dict) -> StageResult:  # type: ignore[override]
                ...  # pragma: no cover

        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            missing = DummyStage().validate_inputs(Path(tmp))
            self.assertIn("audio.wav", missing)
            self.assertIn("scene-timing.json", missing)

    def test_no_missing_when_all_present(self) -> None:
        class DummyStage(PipelineStage):
            name = "dummy"
            inputs = ("audio.wav",)
            outputs = ()

            def run(self, p: Path, b: Path, c: dict) -> StageResult:  # type: ignore[override]
                ...  # pragma: no cover

        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "audio.wav").write_bytes(b"\x00")
            self.assertEqual(DummyStage().validate_inputs(Path(tmp)), [])


if __name__ == "__main__":
    unittest.main()
