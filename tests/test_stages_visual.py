"""Smoke tests for M4 pipeline stages: SeedImagesStage + VideoGenStage.

All tests are structural — no API calls, no real image generation.

Run with:
    python -m unittest discover tests
    pytest tests/test_stages_visual.py   (if dev deps installed)
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pipeline.stage import PipelineStage
from pipeline.seed_images import SeedImagesStage, _build_scene_prompt, _write_storyboard_html
from pipeline.video_gen import VideoGenStage


# ---------------------------------------------------------------------------
# Fixtures — minimal fake data matching the real storyboard schema
# ---------------------------------------------------------------------------

_FAKE_BRAND = {
    "name": "Testartist",
    "character_descriptors": {
        "primary_character": "TESTARTIST",
        "physical_signature": "jet-black hair, pale alabaster skin",
        "wardrobe_baseline": "sheer black slip dress",
        "wardrobe_avoid": "bright colors",
        "framing_default": "intimate medium close-up",
    },
    "aesthetic_prompts": {
        "scene": "dark ethereal cinematography, low-key lighting, fog and mist",
        "texture": "soft focus on subject edges",
        "mood": "hollow, hypnotic",
        "color_grade": "desaturated, cold shadows, crushed blacks",
    },
    "avoid": [
        "warm golden lighting or sunlight",
        "bright/saturated colors",
        "smiling, laughter, joy",
    ],
}

_FAKE_STORYBOARD = {
    "version": "1.0",
    "brand": "Testartist",
    "track": "testartist-testtrack",
    "duration_seconds": 331.0,
    "tempo_bpm": 117.5,
    "scene_count": 3,
    "continuity": {
        "character": "TESTARTIST",
        "palette": "blue-violet, crushed blacks",
        "camera_grammar": "slow push-in",
        "lighting_logic": "moonlight key, shadow fill",
        "universal_negative": "no warm light, no smiling",
    },
    "scenes": [
        {
            "id": 1,
            "section": "intro",
            "lyric_anchor": {"start": 0.0, "end": 8.0, "text": "(instrumental)"},
            "duration_target_seconds": 8.0,
            "subject": "TESTARTIST",
            "framing": "extreme wide establishing shot",
            "seed_prompt": "extreme wide cinematic shot of a solitary female figure on a foggy pier",
            "motion_prompt": "Fog rolls slowly across water. Camera locked-off with slow push-in.",
            "shot_type": "ATMOSPHERE",
        },
        {
            "id": 11,
            "section": "verse",
            "lyric_anchor": {"start": 60.0, "end": 68.0, "text": "I lost the shape"},
            "duration_target_seconds": 8.0,
            "subject": "TESTARTIST",
            "framing": "intimate medium close-up",
            "seed_prompt": "medium close-up of a pale young woman, jet-black hair, kohl-rimmed eyes",
            "motion_prompt": "Testartist holds still. Eyes blink once at 6 seconds. Camera locked-off.",
            "shot_type": "NARRATIVE",
        },
        {
            "id": 19,
            "section": "chorus",
            "lyric_anchor": {"start": 120.0, "end": 128.0, "text": "hollow proof"},
            "duration_target_seconds": 8.0,
            "subject": "TESTARTIST",
            "framing": "wide shot in underground space",
            "seed_prompt": "low-angle medium shot of a young woman in a flooded concrete corridor",
            "motion_prompt": "Water ripples from her feet. Camera tilts up slowly to face.",
            "shot_type": "ATMOSPHERE",
        },
    ],
}


def _write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _make_project_dir(tmp: Path, storyboard: dict | None = None) -> Path:
    pd = tmp / "project"
    pd.mkdir(parents=True, exist_ok=True)
    _write_json(pd / "storyboard.json", storyboard or _FAKE_STORYBOARD)
    return pd


def _make_brand_dir(tmp: Path) -> Path:
    bd = tmp / "brands" / "testartist"
    bd.mkdir(parents=True, exist_ok=True)
    _write_json(bd / "brand.json", _FAKE_BRAND)
    return bd


def _write_fake_png(path: Path) -> None:
    """Write a minimal 1-byte file to stand in for a PNG (tests don't call APIs)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n")  # PNG magic bytes


def _write_fake_character_sheet(brand_dir: Path) -> Path:
    cs_dir = brand_dir / "character-sheet"
    cs_dir.mkdir(parents=True, exist_ok=True)
    cs = cs_dir / "turnaround.png"
    _write_fake_png(cs)
    return cs


# ---------------------------------------------------------------------------
# SeedImagesStage — class attribute tests
# ---------------------------------------------------------------------------


class TestSeedImagesAttributes(unittest.TestCase):
    def test_name(self) -> None:
        self.assertEqual(SeedImagesStage.name, "seed_images")

    def test_inputs_contains_storyboard(self) -> None:
        self.assertIn("storyboard.json", SeedImagesStage.inputs)

    def test_outputs_contains_images_dir(self) -> None:
        self.assertIn("images/", SeedImagesStage.outputs)

    def test_outputs_contains_manifest(self) -> None:
        self.assertIn("images/manifest.json", SeedImagesStage.outputs)

    def test_is_subclass_of_pipeline_stage(self) -> None:
        self.assertTrue(issubclass(SeedImagesStage, PipelineStage))


# ---------------------------------------------------------------------------
# SeedImagesStage — is_complete()
# ---------------------------------------------------------------------------


class TestSeedImagesIsComplete(unittest.TestCase):
    def test_incomplete_when_no_storyboard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pd = Path(tmp) / "project"
            pd.mkdir()
            self.assertFalse(SeedImagesStage().is_complete(pd))

    def test_incomplete_when_images_dir_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pd = _make_project_dir(Path(tmp))
            self.assertFalse(SeedImagesStage().is_complete(pd))

    def test_incomplete_when_only_some_images_present(self) -> None:
        """is_complete() must return False if even one scene PNG is missing."""
        with tempfile.TemporaryDirectory() as tmp:
            pd = _make_project_dir(Path(tmp))
            images_dir = pd / "images"
            images_dir.mkdir()
            # Only write scene-01.png; scenes 11 and 19 are absent
            _write_fake_png(images_dir / "scene-01.png")
            self.assertFalse(SeedImagesStage().is_complete(pd))

    def test_complete_when_all_scene_images_present(self) -> None:
        """is_complete() returns True only when ALL storyboard scenes have PNGs."""
        with tempfile.TemporaryDirectory() as tmp:
            pd = _make_project_dir(Path(tmp))
            images_dir = pd / "images"
            images_dir.mkdir()
            for sid in [1, 11, 19]:
                _write_fake_png(images_dir / f"scene-{sid:02d}.png")
            self.assertTrue(SeedImagesStage().is_complete(pd))

    def test_incomplete_when_image_is_empty_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pd = _make_project_dir(Path(tmp))
            images_dir = pd / "images"
            images_dir.mkdir()
            for sid in [1, 11]:
                _write_fake_png(images_dir / f"scene-{sid:02d}.png")
            # scene-19 is empty
            (images_dir / "scene-19.png").touch()
            self.assertFalse(SeedImagesStage().is_complete(pd))


# ---------------------------------------------------------------------------
# SeedImagesStage — run() with smoke_test_scenes=[] (no scenes to generate)
# ---------------------------------------------------------------------------


class TestSeedImagesRunEmptySmoke(unittest.TestCase):
    """When smoke_test_scenes=[] the stage should exit cleanly with 0 generated."""

    def test_status_completed_with_zero_scenes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            pd = _make_project_dir(p)
            bd = _make_brand_dir(p)
            _write_fake_character_sheet(bd)

            # Patch env so API key check passes (won't call API — no scenes)
            import os
            os.environ["OPENAI_API_KEY"] = "test-key-not-used"
            try:
                result = SeedImagesStage().run(
                    pd, bd, {"seed_images.smoke_test_scenes": []}
                )
            finally:
                del os.environ["OPENAI_API_KEY"]

            self.assertEqual(result.status, "completed")

    def test_zero_generated_zero_cost(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            pd = _make_project_dir(p)
            bd = _make_brand_dir(p)
            _write_fake_character_sheet(bd)

            import os
            os.environ["OPENAI_API_KEY"] = "test-key-not-used"
            try:
                result = SeedImagesStage().run(
                    pd, bd, {"seed_images.smoke_test_scenes": []}
                )
            finally:
                del os.environ["OPENAI_API_KEY"]

            self.assertEqual(result.cost_usd, 0.0)
            self.assertEqual(result.metadata.get("generated"), 0)

    def test_manifest_written_with_empty_scenes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            pd = _make_project_dir(p)
            bd = _make_brand_dir(p)
            _write_fake_character_sheet(bd)

            import os
            os.environ["OPENAI_API_KEY"] = "test-key-not-used"
            try:
                SeedImagesStage().run(pd, bd, {"seed_images.smoke_test_scenes": []})
            finally:
                del os.environ["OPENAI_API_KEY"]

            manifest_path = pd / "images" / "manifest.json"
            self.assertTrue(manifest_path.exists())


# ---------------------------------------------------------------------------
# SeedImagesStage — run() fast-fail cases (no API calls)
# ---------------------------------------------------------------------------


class TestSeedImagesRunFailFast(unittest.TestCase):
    def test_fails_fast_when_no_api_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            pd = _make_project_dir(p)
            bd = _make_brand_dir(p)
            _write_fake_character_sheet(bd)

            import os
            os.environ.pop("OPENAI_API_KEY", None)
            result = SeedImagesStage().run(pd, bd, {})
            self.assertEqual(result.status, "failed")
            self.assertIn("OPENAI_API_KEY", result.error or "")

    def test_fails_fast_when_character_sheet_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            pd = _make_project_dir(p)
            bd = _make_brand_dir(p)
            # Character sheet NOT written

            import os
            os.environ["OPENAI_API_KEY"] = "test-key"
            try:
                result = SeedImagesStage().run(pd, bd, {"seed_images.smoke_test_scenes": []})
            finally:
                del os.environ["OPENAI_API_KEY"]

            self.assertEqual(result.status, "failed")
            self.assertIn("Character sheet not found", result.error or "")

    def test_skipped_when_already_complete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            pd = _make_project_dir(p)
            bd = _make_brand_dir(p)
            images_dir = pd / "images"
            images_dir.mkdir()
            for sid in [1, 11, 19]:
                _write_fake_png(images_dir / f"scene-{sid:02d}.png")

            result = SeedImagesStage().run(pd, bd, {})
            self.assertEqual(result.status, "skipped")


# ---------------------------------------------------------------------------
# SeedImagesStage — prompt builder
# ---------------------------------------------------------------------------


class TestBuildScenePrompt(unittest.TestCase):
    def setUp(self) -> None:
        self.scene = _FAKE_STORYBOARD["scenes"][0]
        self.brand = _FAKE_BRAND

    def test_prompt_contains_seed_prompt(self) -> None:
        result = _build_scene_prompt(self.scene, self.brand)
        self.assertIn(self.scene["seed_prompt"][:40], result)

    def test_prompt_contains_style_section(self) -> None:
        result = _build_scene_prompt(self.scene, self.brand)
        self.assertIn("STYLE:", result)

    def test_prompt_contains_character_lock(self) -> None:
        result = _build_scene_prompt(self.scene, self.brand)
        self.assertIn("CHARACTER:", result)
        self.assertIn("Match the character", result)

    def test_prompt_contains_avoid_section(self) -> None:
        result = _build_scene_prompt(self.scene, self.brand)
        self.assertIn("AVOID:", result)
        # At least one avoid item from brand
        self.assertIn("warm golden", result)

    def test_prompt_contains_aesthetic_prompts(self) -> None:
        result = _build_scene_prompt(self.scene, self.brand)
        self.assertIn("dark ethereal cinematography", result)


# ---------------------------------------------------------------------------
# VideoGenStage — class attribute tests
# ---------------------------------------------------------------------------


class TestVideoGenAttributes(unittest.TestCase):
    def test_name(self) -> None:
        self.assertEqual(VideoGenStage.name, "video_gen")

    def test_inputs_contains_storyboard(self) -> None:
        self.assertIn("storyboard.json", VideoGenStage.inputs)

    def test_inputs_contains_images_dir(self) -> None:
        self.assertIn("images/", VideoGenStage.inputs)

    def test_outputs_contains_clips_dir(self) -> None:
        self.assertIn("clips/", VideoGenStage.outputs)

    def test_outputs_contains_manifest(self) -> None:
        self.assertIn("clips/manifest.json", VideoGenStage.outputs)

    def test_is_subclass_of_pipeline_stage(self) -> None:
        self.assertTrue(issubclass(VideoGenStage, PipelineStage))


# ---------------------------------------------------------------------------
# VideoGenStage — is_complete()
# ---------------------------------------------------------------------------


class TestVideoGenIsComplete(unittest.TestCase):
    def test_incomplete_when_no_storyboard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pd = Path(tmp) / "project"
            pd.mkdir()
            self.assertFalse(VideoGenStage().is_complete(pd))

    def test_incomplete_when_clips_dir_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pd = _make_project_dir(Path(tmp))
            self.assertFalse(VideoGenStage().is_complete(pd))

    def test_incomplete_when_only_some_clips_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pd = _make_project_dir(Path(tmp))
            clips_dir = pd / "clips"
            clips_dir.mkdir()
            # Only scene-01 written; 11 and 19 are absent
            (clips_dir / "scene-01.mp4").write_bytes(b"fake-video")
            self.assertFalse(VideoGenStage().is_complete(pd))

    def test_complete_when_all_clips_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pd = _make_project_dir(Path(tmp))
            clips_dir = pd / "clips"
            clips_dir.mkdir()
            for sid in [1, 11, 19]:
                (clips_dir / f"scene-{sid:02d}.mp4").write_bytes(b"fake-video")
            self.assertTrue(VideoGenStage().is_complete(pd))


# ---------------------------------------------------------------------------
# VideoGenStage — run() fail-fast: missing images directory
# ---------------------------------------------------------------------------


class TestVideoGenRunMissingImages(unittest.TestCase):
    def test_fails_when_images_dir_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            pd = _make_project_dir(p)
            bd = _make_brand_dir(p)
            # images/ does NOT exist
            # Approval sentinel must exist so the gate passes before the image check
            (pd / "storyboard.approved").touch()

            import os
            os.environ["GOOGLE_AI_STUDIO_API_KEY"] = "test-key"
            try:
                result = VideoGenStage().run(pd, bd, {"video_gen.smoke_test_scenes": [1]})
            finally:
                del os.environ["GOOGLE_AI_STUDIO_API_KEY"]

            self.assertEqual(result.status, "failed")
            self.assertIn("images/", result.error or "")

    def test_fails_when_specific_scene_image_missing(self) -> None:
        """Missing images for requested smoke_test_scenes must return failed."""
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            pd = _make_project_dir(p)
            bd = _make_brand_dir(p)
            images_dir = pd / "images"
            images_dir.mkdir()
            # scene-11 and scene-19 images missing; only scene-01 present
            _write_fake_png(images_dir / "scene-01.png")
            # Approval sentinel must exist so the gate passes before the image check
            (pd / "storyboard.approved").touch()

            import os
            os.environ["GOOGLE_AI_STUDIO_API_KEY"] = "test-key"
            try:
                # Ask for all three scenes; two are missing
                result = VideoGenStage().run(
                    pd, bd, {"video_gen.smoke_test_scenes": [1, 11, 19]}
                )
            finally:
                del os.environ["GOOGLE_AI_STUDIO_API_KEY"]

            self.assertEqual(result.status, "failed")
            self.assertIn("scene-11", result.error or "")

    def test_fails_when_no_api_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            pd = _make_project_dir(p)
            bd = _make_brand_dir(p)
            # Approval sentinel must exist so the gate passes before the API-key check
            (pd / "storyboard.approved").touch()

            import os
            os.environ.pop("GOOGLE_AI_STUDIO_API_KEY", None)
            os.environ.pop("GOOGLE_AI_API_KEY", None)
            result = VideoGenStage().run(pd, bd, {})
            self.assertEqual(result.status, "failed")
            self.assertIn("GOOGLE_AI_STUDIO_API_KEY", result.error or "")

    def test_skipped_when_already_complete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            pd = _make_project_dir(p)
            bd = _make_brand_dir(p)
            clips_dir = pd / "clips"
            clips_dir.mkdir()
            for sid in [1, 11, 19]:
                (clips_dir / f"scene-{sid:02d}.mp4").write_bytes(b"fake-video")
            # is_complete() returns True before gate is even reached
            result = VideoGenStage().run(pd, bd, {})
            self.assertEqual(result.status, "skipped")


# ---------------------------------------------------------------------------
# _write_storyboard_html — HTML generation
# ---------------------------------------------------------------------------


class TestWriteStoryboardHtml(unittest.TestCase):
    """_write_storyboard_html produces valid HTML for a 3-scene fake storyboard."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.project_dir = Path(self._tmp.name) / "project"
        self.project_dir.mkdir(parents=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run(self, storyboard: dict | None = None) -> str:
        sb = storyboard or _FAKE_STORYBOARD
        _write_storyboard_html(self.project_dir, sb)
        html_path = self.project_dir / "storyboard.html"
        self.assertTrue(html_path.exists(), "storyboard.html was not created")
        return html_path.read_text(encoding="utf-8")

    def test_html_file_created(self) -> None:
        self._run()
        self.assertTrue((self.project_dir / "storyboard.html").exists())

    def test_html_is_non_empty(self) -> None:
        html = self._run()
        self.assertGreater(len(html), 500)

    def test_html_has_doctype(self) -> None:
        html = self._run()
        self.assertTrue(html.strip().startswith("<!DOCTYPE html>"))

    def test_html_contains_artist_name(self) -> None:
        html = self._run()
        self.assertIn("Testartist", html)

    def test_html_contains_track_name(self) -> None:
        html = self._run()
        self.assertIn("testartist-testtrack", html)

    def test_html_contains_scene_ids(self) -> None:
        html = self._run()
        self.assertIn("SCENE 01", html)
        self.assertIn("SCENE 11", html)
        self.assertIn("SCENE 19", html)

    def test_html_contains_shot_types(self) -> None:
        html = self._run()
        self.assertIn("ATMOSPHERE", html)
        self.assertIn("NARRATIVE", html)

    def test_html_contains_lyric_text(self) -> None:
        html = self._run()
        self.assertIn("instrumental", html)
        self.assertIn("I lost the shape", html)

    def test_html_contains_framing(self) -> None:
        html = self._run()
        self.assertIn("extreme wide establishing shot", html)

    def test_html_contains_image_tags(self) -> None:
        html = self._run()
        self.assertIn('src="images/scene-01.png"', html)
        self.assertIn('loading="lazy"', html)

    def test_badge_missing_when_png_absent(self) -> None:
        """No scene PNGs exist → all badge spans should use badge-missing class."""
        html = self._run()
        # ✗ is encoded as &#10007;
        self.assertIn("&#10007;", html)
        # No card span should carry badge-ok (CSS defines it but no card uses it)
        self.assertNotIn('class="badge badge-ok"', html)

    def test_badge_ok_when_png_exists(self) -> None:
        """Write one PNG → its card gets a ✓ badge, others stay ✗."""
        images_dir = self.project_dir / "images"
        images_dir.mkdir()
        _write_fake_png(images_dir / "scene-01.png")
        html = self._run()
        self.assertIn("badge-ok", html)
        self.assertIn("badge-missing", html)

    def test_html_contains_approval_footer(self) -> None:
        html = self._run()
        self.assertIn("storyboard.approved", html)
        # Footer should mention the approval sentinel path
        self.assertIn("Storyboard Approval Gate", html)

    def test_html_escape_xss(self) -> None:
        """Malicious content in storyboard fields must be HTML-escaped."""
        evil_storyboard = dict(_FAKE_STORYBOARD)
        evil_scene = dict(_FAKE_STORYBOARD["scenes"][0])
        evil_scene = dict(evil_scene)
        evil_scene["framing"] = "<script>alert('xss')</script>"
        evil_storyboard = dict(evil_storyboard)
        evil_storyboard["scenes"] = [evil_scene] + _FAKE_STORYBOARD["scenes"][1:]
        html = self._run(evil_storyboard)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_html_timestamp_format(self) -> None:
        html = self._run()
        # Scene 1: 0.0s – 8.0s
        self.assertIn("0.0s", html)
        self.assertIn("8.0s", html)

    def test_html_contains_tempo_and_duration(self) -> None:
        html = self._run()
        self.assertIn("117.5 BPM", html)
        self.assertIn("331.0s", html)

    def test_overwrites_existing_file(self) -> None:
        """Calling _write_storyboard_html twice overwrites without error."""
        _write_storyboard_html(self.project_dir, _FAKE_STORYBOARD)
        _write_storyboard_html(self.project_dir, _FAKE_STORYBOARD)
        self.assertTrue((self.project_dir / "storyboard.html").exists())


# ---------------------------------------------------------------------------
# VideoGenStage — storyboard approval gate
# ---------------------------------------------------------------------------


class TestVideoGenApprovalGate(unittest.TestCase):
    """video_gen must pause if storyboard.approved sentinel is absent."""

    def _make_env(self, tmp: Path) -> tuple[Path, Path]:
        pd = _make_project_dir(tmp)
        bd = _make_brand_dir(tmp)
        # Write all scene images so image-check passes
        images_dir = pd / "images"
        images_dir.mkdir()
        for sid in [1, 11, 19]:
            _write_fake_png(images_dir / f"scene-{sid:02d}.png")
        return pd, bd

    def test_paused_when_approval_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pd, bd = self._make_env(Path(tmp))
            import os
            os.environ["GOOGLE_AI_STUDIO_API_KEY"] = "test-key"
            try:
                result = VideoGenStage().run(pd, bd, {"video_gen.smoke_test_scenes": [1, 11, 19]})
            finally:
                del os.environ["GOOGLE_AI_STUDIO_API_KEY"]
            self.assertEqual(result.status, "paused")

    def test_paused_reason_is_storyboard_approval(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pd, bd = self._make_env(Path(tmp))
            import os
            os.environ["GOOGLE_AI_STUDIO_API_KEY"] = "test-key"
            try:
                result = VideoGenStage().run(pd, bd, {"video_gen.smoke_test_scenes": [1, 11, 19]})
            finally:
                del os.environ["GOOGLE_AI_STUDIO_API_KEY"]
            self.assertEqual(result.metadata.get("reason"), "awaiting_storyboard_approval")

    def test_paused_result_has_instructions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pd, bd = self._make_env(Path(tmp))
            import os
            os.environ["GOOGLE_AI_STUDIO_API_KEY"] = "test-key"
            try:
                result = VideoGenStage().run(pd, bd, {"video_gen.smoke_test_scenes": [1, 11, 19]})
            finally:
                del os.environ["GOOGLE_AI_STUDIO_API_KEY"]
            instructions = result.metadata.get("instructions", "")
            self.assertIn("storyboard.approved", instructions)

    def test_validate_inputs_lists_missing_approval(self) -> None:
        """validate_inputs must include storyboard.approved when absent.

        Note: the base class validate_inputs only checks declared inputs.
        video_gen checks the sentinel inside run(). This test verifies that
        the gate fires correctly via run() returning status='paused'.
        The sentinel is NOT in the inputs tuple (it's a runtime gate, not a
        declared dependency), so we verify via run() behaviour.
        """
        with tempfile.TemporaryDirectory() as tmp:
            pd, bd = self._make_env(Path(tmp))
            import os
            os.environ["GOOGLE_AI_STUDIO_API_KEY"] = "test-key"
            try:
                result = VideoGenStage().run(pd, bd, {"video_gen.smoke_test_scenes": [1, 11, 19]})
            finally:
                del os.environ["GOOGLE_AI_STUDIO_API_KEY"]
            # Gate fires before API work
            self.assertEqual(result.cost_usd, 0.0)
            self.assertEqual(result.outputs, [])

    def test_proceeds_past_gate_when_approval_exists(self) -> None:
        """When storyboard.approved is present the gate is cleared and run() proceeds.

        It will then fail at the API key / httpx layer (smoke_test_scenes=[]),
        but crucially it must NOT return status='paused'.
        """
        with tempfile.TemporaryDirectory() as tmp:
            pd, bd = self._make_env(Path(tmp))
            # Create the approval sentinel
            (pd / "storyboard.approved").touch()
            import os
            os.environ["GOOGLE_AI_STUDIO_API_KEY"] = "test-key"
            try:
                # smoke_test_scenes=[] → no scenes to generate → completed
                result = VideoGenStage().run(pd, bd, {"video_gen.smoke_test_scenes": []})
            finally:
                del os.environ["GOOGLE_AI_STUDIO_API_KEY"]
            # Must NOT be paused — gate was cleared
            self.assertNotEqual(result.status, "paused")


if __name__ == "__main__":
    unittest.main()
