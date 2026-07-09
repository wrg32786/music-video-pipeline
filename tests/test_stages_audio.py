"""Smoke tests for M2 audio pipeline stages.

Tests are purely structural — no model loading, no audio decode.
Run with:
    python -m unittest discover tests
    pytest tests/test_stages_audio.py   (if dev deps installed)
"""
from __future__ import annotations

import unittest
from pathlib import Path

from pipeline.stage import PipelineStage
from pipeline._audio_utils import find_audio_file
from pipeline.transcribe import TranscribeStage
from pipeline.vocal_isolate import VocalIsolateStage
from pipeline.audio_analysis import AudioAnalysisStage


# ---------------------------------------------------------------------------
# _audio_utils.find_audio_file
# ---------------------------------------------------------------------------


class TestFindAudioFile(unittest.TestCase):
    def test_happy_path_returns_first_sorted_wav(self, tmp_path: Path = None) -> None:  # type: ignore[assignment]
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            audio_dir = p / "audio"
            audio_dir.mkdir()
            (audio_dir / "beta.wav").write_bytes(b"\x00")
            (audio_dir / "alpha.wav").write_bytes(b"\x00")
            result = find_audio_file(p)
            self.assertEqual(result.name, "alpha.wav")  # sorted; alpha < beta

    def test_missing_audio_dir_raises(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            with self.assertRaises(FileNotFoundError) as ctx:
                find_audio_file(p)
            self.assertIn("audio/", str(ctx.exception))

    def test_empty_audio_dir_raises(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "audio").mkdir()
            with self.assertRaises(FileNotFoundError) as ctx:
                find_audio_file(p)
            self.assertIn(".wav", str(ctx.exception))


# ---------------------------------------------------------------------------
# TranscribeStage — class attributes
# ---------------------------------------------------------------------------


class TestTranscribeStageAttributes(unittest.TestCase):
    def test_name(self) -> None:
        self.assertEqual(TranscribeStage.name, "transcribe")

    def test_inputs_contains_audio_dir(self) -> None:
        self.assertIn("audio/", TranscribeStage.inputs)

    def test_outputs_contains_timestamps_json(self) -> None:
        self.assertIn("lyrics-timestamps.json", TranscribeStage.outputs)

    def test_is_subclass_of_pipeline_stage(self) -> None:
        self.assertTrue(issubclass(TranscribeStage, PipelineStage))


class TestTranscribeIsComplete(unittest.TestCase):
    def test_incomplete_when_output_missing(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(TranscribeStage().is_complete(Path(tmp)))

    def test_complete_when_output_present(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "lyrics-timestamps.json").write_text('{"segments": []}')
            self.assertTrue(TranscribeStage().is_complete(p))

    def test_incomplete_when_output_empty(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "lyrics-timestamps.json").touch()
            self.assertFalse(TranscribeStage().is_complete(p))


# ---------------------------------------------------------------------------
# VocalIsolateStage — class attributes
# ---------------------------------------------------------------------------


class TestVocalIsolateStageAttributes(unittest.TestCase):
    def test_name(self) -> None:
        self.assertEqual(VocalIsolateStage.name, "vocal_isolate")

    def test_inputs_contains_audio_dir(self) -> None:
        self.assertIn("audio/", VocalIsolateStage.inputs)

    def test_outputs_contains_both_stems(self) -> None:
        self.assertIn("stems/vocals.wav", VocalIsolateStage.outputs)
        self.assertIn("stems/instrumental.wav", VocalIsolateStage.outputs)

    def test_is_subclass_of_pipeline_stage(self) -> None:
        self.assertTrue(issubclass(VocalIsolateStage, PipelineStage))


class TestVocalIsolateIsComplete(unittest.TestCase):
    def test_incomplete_when_stems_missing(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(VocalIsolateStage().is_complete(Path(tmp)))

    def test_incomplete_when_only_one_stem_present(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "stems").mkdir()
            (p / "stems" / "vocals.wav").write_bytes(b"\x00\x01")
            # instrumental.wav missing
            self.assertFalse(VocalIsolateStage().is_complete(p))

    def test_complete_when_both_stems_present(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "stems").mkdir()
            (p / "stems" / "vocals.wav").write_bytes(b"\x00\x01")
            (p / "stems" / "instrumental.wav").write_bytes(b"\x00\x01")
            self.assertTrue(VocalIsolateStage().is_complete(p))


# ---------------------------------------------------------------------------
# AudioAnalysisStage — class attributes
# ---------------------------------------------------------------------------


class TestAudioAnalysisStageAttributes(unittest.TestCase):
    def test_name(self) -> None:
        self.assertEqual(AudioAnalysisStage.name, "audio_analysis")

    def test_inputs_contains_audio_dir(self) -> None:
        self.assertIn("audio/", AudioAnalysisStage.inputs)

    def test_outputs_contains_beat_grid(self) -> None:
        self.assertIn("beat-grid.json", AudioAnalysisStage.outputs)

    def test_is_subclass_of_pipeline_stage(self) -> None:
        self.assertTrue(issubclass(AudioAnalysisStage, PipelineStage))


class TestAudioAnalysisIsComplete(unittest.TestCase):
    def test_incomplete_when_beat_grid_missing(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(AudioAnalysisStage().is_complete(Path(tmp)))

    def test_complete_when_beat_grid_present(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "beat-grid.json").write_text('{"tempo_bpm": 120.0}')
            self.assertTrue(AudioAnalysisStage().is_complete(p))

    def test_incomplete_when_beat_grid_empty(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "beat-grid.json").touch()
            self.assertFalse(AudioAnalysisStage().is_complete(p))


if __name__ == "__main__":
    unittest.main()
