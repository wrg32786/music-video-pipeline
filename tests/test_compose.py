"""Tests for compose.py v3 effects layer.

Tests cover:
- _apply_per_clip_effects with no effect_events → no FFmpeg call, original path returned
- _apply_per_clip_effects with speed_ramp → transformed clip path returned
- _build_overlay_vf dispatch dict — supported effects return a string, unsupported return None
- _atempo_chain — correct chain for sub-0.5 speeds
- _match_scene_for_clip — matches on start time within tolerance
- _load_enriched_storyboard — returns None when file absent, returns scenes when present
- _build_filter_complex — zero intro/outro fades use passthrough, nonzero use fade filters

No actual FFmpeg invocations — subprocess is mocked.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from pipeline.compose import (
    ClipSpec,
    ComposeError,
    INTRO_FADE,
    OUTRO_FADE,
    _apply_per_clip_effects,
    _atempo_chain,
    _build_filter_complex,
    _build_overlay_vf,
    _load_enriched_storyboard,
    _match_scene_for_clip,
    _NOT_SUPPORTED_OVERLAYS,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_clip_spec(index: int = 0, start_s: float = 0.0, mode: str = "narrative") -> ClipSpec:
    return ClipSpec(index=index, file=f"clip-{index:03d}.mp4", start_s=start_s, mode=mode)


def _make_scene(scene_id: int = 1, anchor_start: float = 0.0, effect_events: list | None = None) -> dict:
    return {
        "id": scene_id,
        "lyric_anchor": {"start": anchor_start, "end": anchor_start + 8.0, "text": "test"},
        "duration_target_seconds": 8.0,
        "effect_events": effect_events or [],
    }


# ---------------------------------------------------------------------------
# _build_overlay_vf dispatch
# ---------------------------------------------------------------------------


class TestBuildOverlayVf(unittest.TestCase):

    def test_chromatic_aberration_returns_string(self) -> None:
        result = _build_overlay_vf("chromatic_aberration")
        self.assertIsNotNone(result)
        self.assertIn("split=3", result)
        self.assertIn("blend", result)
        self.assertIn("crop=1920:1080", result)

    def test_film_grain_returns_string(self) -> None:
        result = _build_overlay_vf("film_grain")
        self.assertIsNotNone(result)
        self.assertIn("noise", result)

    def test_subtle_film_grain_alias(self) -> None:
        # subtle_film_grain is an alias for film_grain
        result = _build_overlay_vf("subtle_film_grain")
        self.assertIsNotNone(result)
        self.assertIn("noise", result)

    def test_vignette_returns_string(self) -> None:
        result = _build_overlay_vf("vignette")
        self.assertIsNotNone(result)
        self.assertIn("vignette", result)

    def test_color_flash_returns_string(self) -> None:
        result = _build_overlay_vf("color_flash")
        self.assertIsNotNone(result)
        self.assertIn("eq=brightness", result)

    def test_reverse_time_motion_returns_string(self) -> None:
        result = _build_overlay_vf("reverse_time_motion")
        self.assertIsNotNone(result)
        self.assertEqual(result, "reverse")

    def test_unsupported_effects_return_none(self) -> None:
        for effect in _NOT_SUPPORTED_OVERLAYS:
            with self.subTest(effect=effect):
                result = _build_overlay_vf(effect)
                self.assertIsNone(result)

    def test_unknown_effect_returns_none(self) -> None:
        result = _build_overlay_vf("completely_made_up_effect_xyz")
        self.assertIsNone(result)


# ---------------------------------------------------------------------------
# _atempo_chain
# ---------------------------------------------------------------------------


class TestAtempoChain(unittest.TestCase):

    def test_normal_speed(self) -> None:
        chain = _atempo_chain(0.5)
        self.assertEqual(chain, "atempo=0.5000")

    def test_above_half(self) -> None:
        chain = _atempo_chain(0.8)
        self.assertEqual(chain, "atempo=0.8000")

    def test_sub_half_chains(self) -> None:
        # speed=0.4 → atempo=0.5000,atempo=0.8000 (0.4/0.5=0.8)
        chain = _atempo_chain(0.4)
        self.assertIn("atempo=0.5000", chain)
        self.assertIn("atempo=0.8000", chain)
        self.assertEqual(chain.count("atempo="), 2)

    def test_speed_at_boundary(self) -> None:
        # Exactly 0.5 should not chain
        chain = _atempo_chain(0.5)
        self.assertEqual(chain.count("atempo="), 1)

    def test_zero_raises(self) -> None:
        with self.assertRaises(ValueError):
            _atempo_chain(0.0)

    def test_negative_raises(self) -> None:
        with self.assertRaises(ValueError):
            _atempo_chain(-0.5)


# ---------------------------------------------------------------------------
# _match_scene_for_clip
# ---------------------------------------------------------------------------


class TestMatchSceneForClip(unittest.TestCase):

    def test_exact_match(self) -> None:
        spec = _make_clip_spec(start_s=30.96)
        scenes = [
            _make_scene(scene_id=1, anchor_start=0.0),
            _make_scene(scene_id=4, anchor_start=30.96),
            _make_scene(scene_id=5, anchor_start=39.52),
        ]
        result = _match_scene_for_clip(spec, scenes)
        self.assertIsNotNone(result)
        self.assertEqual(result["id"], 4)

    def test_within_tolerance(self) -> None:
        spec = _make_clip_spec(start_s=30.97)  # 0.01s off
        scenes = [_make_scene(scene_id=4, anchor_start=30.96)]
        result = _match_scene_for_clip(spec, scenes)
        self.assertIsNotNone(result)

    def test_outside_tolerance_returns_none(self) -> None:
        spec = _make_clip_spec(start_s=31.2)  # 0.24s off — exceeds 0.1 tolerance
        scenes = [_make_scene(scene_id=4, anchor_start=30.96)]
        result = _match_scene_for_clip(spec, scenes)
        self.assertIsNone(result)

    def test_no_scenes_returns_none(self) -> None:
        spec = _make_clip_spec(start_s=0.0)
        result = _match_scene_for_clip(spec, [])
        self.assertIsNone(result)


# ---------------------------------------------------------------------------
# _load_enriched_storyboard
# ---------------------------------------------------------------------------


class TestLoadEnrichedStoryboard(unittest.TestCase):

    def test_returns_none_when_file_absent(self, tmp_path: Path | None = None) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            project_dir = Path(td)
            result = _load_enriched_storyboard(project_dir)
            self.assertIsNone(result)

    def test_returns_scenes_when_present(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            project_dir = Path(td)
            enriched = {
                "scenes": [
                    _make_scene(scene_id=1, anchor_start=0.0),
                    _make_scene(scene_id=2, anchor_start=8.0),
                ],
                "effects_summary": {"drops_landed": 0},
            }
            (project_dir / "storyboard-enriched.json").write_text(
                json.dumps(enriched), encoding="utf-8"
            )
            result = _load_enriched_storyboard(project_dir)
            self.assertIsNotNone(result)
            self.assertEqual(len(result), 2)

    def test_returns_none_on_malformed_json(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            project_dir = Path(td)
            (project_dir / "storyboard-enriched.json").write_text(
                "{ invalid json !!!", encoding="utf-8"
            )
            result = _load_enriched_storyboard(project_dir)
            self.assertIsNone(result)

    def test_custom_filename(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            project_dir = Path(td)
            enriched = {"scenes": [_make_scene()]}
            (project_dir / "custom-enriched.json").write_text(
                json.dumps(enriched), encoding="utf-8"
            )
            result = _load_enriched_storyboard(project_dir, "custom-enriched.json")
            self.assertIsNotNone(result)


# ---------------------------------------------------------------------------
# _apply_per_clip_effects — no effects case
# ---------------------------------------------------------------------------


class TestApplyPerClipEffectsNoEffects(unittest.TestCase):

    def test_no_effect_events_returns_original_path(self) -> None:
        """Scene with no effect_events — original clip path returned, no FFmpeg call."""
        scene = _make_scene(effect_events=[])
        clip = Path("/fake/clip-001.mp4")

        import tempfile
        with tempfile.TemporaryDirectory() as td:
            with patch("pipeline.compose.subprocess.run") as mock_run:
                result = _apply_per_clip_effects(
                    clip_path=clip,
                    scene=scene,
                    work_dir=Path(td),
                )
        mock_run.assert_not_called()
        self.assertEqual(result, clip)

    def test_only_drop_event_returns_original_path(self) -> None:
        """Drop events have no clip-level effect; original path returned."""
        scene = _make_scene(effect_events=[
            {"type": "drop", "at_time": 46.7, "intensity": 0.8}
        ])
        clip = Path("/fake/clip-001.mp4")

        import tempfile
        with tempfile.TemporaryDirectory() as td:
            with patch("pipeline.compose.subprocess.run") as mock_run:
                result = _apply_per_clip_effects(
                    clip_path=clip,
                    scene=scene,
                    work_dir=Path(td),
                )
        mock_run.assert_not_called()
        self.assertEqual(result, clip)

    def test_apply_speed_ramps_false_skips_ramp(self) -> None:
        """apply_speed_ramps=False means speed_ramp events are ignored."""
        scene = _make_scene(effect_events=[
            {"type": "speed_ramp", "at_time": 46.2, "target_speed": 0.4, "ramp_duration": 0.5}
        ])
        clip = Path("/fake/clip-001.mp4")

        import tempfile
        with tempfile.TemporaryDirectory() as td:
            with patch("pipeline.compose.subprocess.run") as mock_run:
                result = _apply_per_clip_effects(
                    clip_path=clip,
                    scene=scene,
                    work_dir=Path(td),
                    apply_speed_ramps=False,
                )
        mock_run.assert_not_called()
        self.assertEqual(result, clip)

    def test_apply_overlays_false_skips_overlays(self) -> None:
        """apply_overlays=False means overlay events are ignored."""
        scene = _make_scene(effect_events=[
            {"type": "overlay", "effect_name": "film_grain", "at_time": 0.0, "duration": 1.2}
        ])
        clip = Path("/fake/clip-001.mp4")

        import tempfile
        with tempfile.TemporaryDirectory() as td:
            with patch("pipeline.compose.subprocess.run") as mock_run:
                result = _apply_per_clip_effects(
                    clip_path=clip,
                    scene=scene,
                    work_dir=Path(td),
                    apply_overlays=False,
                )
        mock_run.assert_not_called()
        self.assertEqual(result, clip)


# ---------------------------------------------------------------------------
# _apply_per_clip_effects — speed ramp triggers FFmpeg
# ---------------------------------------------------------------------------


class TestApplyPerClipEffectsSpeedRamp(unittest.TestCase):

    def test_speed_ramp_triggers_ffmpeg(self) -> None:
        """speed_ramp event triggers a subprocess.run call and returns a new path."""
        scene = _make_scene(
            scene_id=6,
            effect_events=[
                {"type": "speed_ramp", "at_time": 46.2, "target_speed": 0.4, "ramp_duration": 0.5}
            ],
        )
        clip = Path("/fake/clip-006.mp4")

        import tempfile
        with tempfile.TemporaryDirectory() as td:
            work_dir = Path(td)
            mock_result = MagicMock()
            mock_result.returncode = 0

            with patch("pipeline.compose.subprocess.run", return_value=mock_result) as mock_run:
                result = _apply_per_clip_effects(
                    clip_path=clip,
                    scene=scene,
                    work_dir=work_dir,
                )

        mock_run.assert_called_once()
        # Result path should differ from original
        self.assertNotEqual(result, clip)
        # Result should be in the work dir
        self.assertEqual(result.parent, work_dir)

    def test_speed_ramp_ffmpeg_failure_raises_compose_error(self) -> None:
        """FFmpeg non-zero exit raises ComposeError."""
        scene = _make_scene(
            scene_id=6,
            effect_events=[
                {"type": "speed_ramp", "at_time": 46.2, "target_speed": 0.4, "ramp_duration": 0.5}
            ],
        )
        clip = Path("/fake/clip-006.mp4")

        import tempfile
        with tempfile.TemporaryDirectory() as td:
            mock_result = MagicMock()
            mock_result.returncode = 1
            mock_result.stderr = b"ffmpeg error: something went wrong"

            with patch("pipeline.compose.subprocess.run", return_value=mock_result):
                with self.assertRaises(ComposeError):
                    _apply_per_clip_effects(
                        clip_path=clip,
                        scene=scene,
                        work_dir=Path(td),
                    )

    def test_invalid_speed_skips_and_returns_original(self) -> None:
        """target_speed=0 is out of range — ramp skipped, original path returned."""
        scene = _make_scene(
            scene_id=6,
            effect_events=[
                {"type": "speed_ramp", "at_time": 46.2, "target_speed": 0.0, "ramp_duration": 0.5}
            ],
        )
        clip = Path("/fake/clip-006.mp4")

        import tempfile
        with tempfile.TemporaryDirectory() as td:
            with patch("pipeline.compose.subprocess.run") as mock_run:
                result = _apply_per_clip_effects(
                    clip_path=clip,
                    scene=scene,
                    work_dir=Path(td),
                )
        mock_run.assert_not_called()
        self.assertEqual(result, clip)


# ---------------------------------------------------------------------------
# _build_filter_complex — fade passthrough when values are 0
# ---------------------------------------------------------------------------


class TestBuildFilterComplexFades(unittest.TestCase):

    def _make_single_clip_filter(self, intro_fade: float, outro_fade: float) -> str:
        clips = [_make_clip_spec(index=0, start_s=0.0, mode="narrative")]
        durations = [8.0]
        return _build_filter_complex(
            clips=clips,
            durations=durations,
            audio_input_idx=1,
            total_duration=8.0,
            intro_fade=intro_fade,
            outro_fade=outro_fade,
        )

    def test_both_fades_applied_by_default(self) -> None:
        fc = self._make_single_clip_filter(INTRO_FADE, OUTRO_FADE)
        self.assertIn("fade=t=in", fc)
        # Check for video out fade specifically (not audio afade)
        self.assertIn("fade=t=out:st=", fc)

    def test_zero_intro_zero_outro_uses_copy(self) -> None:
        fc = self._make_single_clip_filter(0.0, 0.0)
        self.assertIn("copy[vout]", fc)
        self.assertNotIn("fade=t=in", fc)
        # Video fade=t=out has the form "fade=t=out:st=..." — afade has "afade=t=out"
        # so we check specifically for the video variant (no 'a' prefix, has ':st=')
        self.assertNotIn("[vout_raw]fade=t=out", fc)

    def test_zero_intro_nonzero_outro(self) -> None:
        fc = self._make_single_clip_filter(0.0, 2.5)
        self.assertNotIn("fade=t=in", fc)
        self.assertIn("fade=t=out:st=", fc)

    def test_nonzero_intro_zero_outro(self) -> None:
        fc = self._make_single_clip_filter(1.2, 0.0)
        self.assertIn("fade=t=in", fc)
        # No video out fade; afade (audio) is always present — check vout chain specifically
        self.assertNotIn("[vout_raw]fade=t=out", fc)


if __name__ == "__main__":
    unittest.main()
