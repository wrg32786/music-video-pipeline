"""Smoke tests for M3 pipeline stages: StoryboardStage + EffectsPlannerStage.

All tests are structural — no API calls, no model loading, no heavy deps.

Run with:
    python -m unittest discover tests
    pytest tests/test_stages_storyboard.py   (if dev deps installed)
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pipeline.stage import PipelineStage
from pipeline.storyboard import StoryboardStage, _compute_scene_count
from pipeline.effects_planner import (
    EffectsPlannerStage,
    _normalise_palette,
    _classify_section,
    _is_instrumental_pocket,
)


# ---------------------------------------------------------------------------
# Fixtures — minimal fake input data
# ---------------------------------------------------------------------------

_FAKE_LYRICS = {
    "text": "I lost the shape of what I was",
    "segments": [
        {"id": 0, "start": 0.0,  "end": 5.0,  "text": "I lost the shape", "words": []},
        {"id": 1, "start": 5.5,  "end": 12.0, "text": "of what I was",    "words": []},
        # instrumental pocket — long gap, short text
        {"id": 2, "start": 20.0, "end": 22.0, "text": "...",               "words": []},
        {"id": 3, "start": 25.0, "end": 32.0, "text": "nothing left to break", "words": []},
    ],
    "language": "en",
}

_FAKE_BEAT_GRID = {
    "tempo_bpm": 87.3,
    "duration_seconds": 60.0,
    "sample_rate": 22050,
    "beats": [0.69, 1.38, 2.07, 2.76],
    "onsets": [0.1, 0.69],
    "energy_curve": {"hop_seconds": 0.1, "values": [0.01, 0.02]},
    "drops": [
        {"time": 26.0, "intensity": 0.80, "type": "energy_spike"},
    ],
    "downbeats": None,
}

_FAKE_BRAND = {
    "name": "Testartist",
    "character_descriptors": {
        "primary_character": "TESTARTIST",
        "physical_signature": "jet-black hair, pale skin",
        "wardrobe_baseline": "sheer black slip dress",
        "wardrobe_avoid": "bright colors",
        "framing_default": "intimate medium close-up",
    },
    "aesthetic_prompts": {
        "scene": "dark ethereal cinematography",
        "texture": "soft focus",
        "mood": "hollow, hypnotic",
        "color_grade": "cold shadows",
    },
    "effects_palette": [
        "slow-motion (hair, fabric, water droplets)",
        "double exposure / ghosting",
        "anamorphic horizontal lens flare in blue",
        "particle systems (embers, ash)",
        "kaleidoscopic mirror fragmentation during trance moments",
        "reverse-time motion",
        "smoke/fog rolling across frame",
        "subtle film grain throughout",
    ],
    "trance_motifs": [
        "extended hold on Testartist's eyes during instrumental pockets",
    ],
    "avoid": ["warm golden lighting", "smiling"],
}

_FAKE_VOICE = {
    "tone": "hollow, hypnotic",
    "perspective": "first-person interior",
    "pacing": "slow",
    "storyboard_prompt_fragment": "dark trance-coded mood piece",
    "scene_anchor_priorities": [
        "literal lyric pairings ALWAYS win",
        "instrumental pockets get longest holds",
    ],
    "avoid": ["narrative arcs"],
}

# Minimal 2-scene storyboard — scene 2 contains the drop at t=26.0
_FAKE_STORYBOARD = {
    "version": "1.0",
    "brand": "Testartist",
    "track": "Hollowproof",
    "duration_seconds": 60.0,
    "tempo_bpm": 87.3,
    "scene_count": 2,
    "continuity": {
        "character": "TESTARTIST",
        "palette": "blue-violet, crushed blacks",
        "camera_grammar": "slow push-in, 35mm feel",
        "lighting_logic": "moonlight key, shadow fill",
        "universal_negative": "no warm light, no smiling",
    },
    "scenes": [
        {
            "id": 1,
            "lyric_anchor": {"start": 0.0, "end": 12.0, "text": "I lost the shape of what I was"},
            "duration_target_seconds": 12.0,
            "subject": "TESTARTIST",
            "framing": "intimate medium close-up",
            "seed_prompt": "TESTARTIST in a derelict bedroom at dusk.",
            "motion_prompt": "Slow push-in from medium to close-up.",
            "shot_type": "NARRATIVE",
        },
        {
            "id": 2,
            "lyric_anchor": {"start": 25.0, "end": 32.0, "text": "nothing left to break"},
            "duration_target_seconds": 7.0,
            "subject": "TESTARTIST",
            "framing": "wide shot",
            "seed_prompt": "TESTARTIST standing at a foggy shoreline.",
            "motion_prompt": "Locked-off frame. Environment breathes.",
            "shot_type": "NARRATIVE",
        },
    ],
}


def _write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _make_brand_dir(tmp: Path) -> Path:
    bd = tmp / "brand"
    bd.mkdir()
    _write_json(bd / "brand.json", _FAKE_BRAND)
    _write_json(bd / "voice.json", _FAKE_VOICE)
    return bd


# ---------------------------------------------------------------------------
# StoryboardStage — class attributes
# ---------------------------------------------------------------------------


class TestStoryboardStageAttributes(unittest.TestCase):
    def test_name(self) -> None:
        self.assertEqual(StoryboardStage.name, "storyboard")

    def test_inputs(self) -> None:
        self.assertIn("lyrics-timestamps.json", StoryboardStage.inputs)
        self.assertIn("beat-grid.json", StoryboardStage.inputs)

    def test_outputs(self) -> None:
        self.assertIn("storyboard.json", StoryboardStage.outputs)

    def test_is_subclass(self) -> None:
        self.assertTrue(issubclass(StoryboardStage, PipelineStage))


# ---------------------------------------------------------------------------
# StoryboardStage — is_complete()
# ---------------------------------------------------------------------------


class TestStoryboardIsComplete(unittest.TestCase):
    def test_incomplete_when_output_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(StoryboardStage().is_complete(Path(tmp)))

    def test_incomplete_when_only_pending_exists(self) -> None:
        """PENDING sentinel must NOT satisfy is_complete."""
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "storyboard.json.PENDING").write_text("")
            self.assertFalse(StoryboardStage().is_complete(p))

    def test_complete_when_storyboard_json_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "storyboard.json").write_text('{"version": "1.0"}')
            self.assertTrue(StoryboardStage().is_complete(p))

    def test_incomplete_when_storyboard_json_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "storyboard.json").touch()
            self.assertFalse(StoryboardStage().is_complete(p))


# ---------------------------------------------------------------------------
# StoryboardStage — run() / Mode A (claude_brief)
# ---------------------------------------------------------------------------


class TestStoryboardRunModeA(unittest.TestCase):
    def _run_mode_a(self, tmp: Path) -> object:
        bd = _make_brand_dir(tmp)
        pd = tmp / "project"
        pd.mkdir()
        _write_json(pd / "lyrics-timestamps.json", _FAKE_LYRICS)
        _write_json(pd / "beat-grid.json", _FAKE_BEAT_GRID)
        stage = StoryboardStage()
        return stage.run(pd, bd, {"storyboard_mode": "claude_brief", "track_name": "Hollowproof"})

    def test_status_is_paused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run_mode_a(Path(tmp))
            self.assertEqual(result.status, "paused")  # type: ignore[attr-defined]

    def test_brief_md_is_written(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self._run_mode_a(p)
            brief = p / "project" / "storyboard-brief.md"
            self.assertTrue(brief.exists())
            self.assertGreater(brief.stat().st_size, 100)

    def test_brief_contains_track_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self._run_mode_a(p)
            brief = (p / "project" / "storyboard-brief.md").read_text(encoding="utf-8")
            self.assertIn("Hollowproof", brief)

    def test_brief_contains_lyric_segments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self._run_mode_a(p)
            brief = (p / "project" / "storyboard-brief.md").read_text(encoding="utf-8")
            self.assertIn("I lost the shape", brief)

    def test_pending_sentinel_is_written(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self._run_mode_a(p)
            sentinel = p / "project" / "storyboard.json.PENDING"
            self.assertTrue(sentinel.exists())

    def test_is_complete_false_after_mode_a(self) -> None:
        """Mode A leaves stage incomplete — storyboard.json must not exist yet."""
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self._run_mode_a(p)
            self.assertFalse(StoryboardStage().is_complete(p / "project"))

    def test_invalid_mode_returns_failed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            bd = _make_brand_dir(p)
            pd = p / "project"
            pd.mkdir()
            _write_json(pd / "lyrics-timestamps.json", _FAKE_LYRICS)
            _write_json(pd / "beat-grid.json", _FAKE_BEAT_GRID)
            result = StoryboardStage().run(pd, bd, {"storyboard_mode": "bad_mode"})
            self.assertEqual(result.status, "failed")
            self.assertIn("bad_mode", result.error)  # type: ignore[operator]

    def test_skipped_when_already_complete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            bd = _make_brand_dir(p)
            pd = p / "project"
            pd.mkdir()
            (pd / "storyboard.json").write_text('{"version":"1.0","scenes":[]}')
            result = StoryboardStage().run(pd, bd, {})
            self.assertEqual(result.status, "skipped")


# ---------------------------------------------------------------------------
# StoryboardStage — helpers
# ---------------------------------------------------------------------------


class TestComputeSceneCount(unittest.TestCase):
    def test_short_track_clamps_to_floor(self) -> None:
        # 60s / 8 = 7.5 → floor at 16
        self.assertEqual(_compute_scene_count(60.0), 16)

    def test_typical_track(self) -> None:
        # 300s / 8 = 37.5 → 37
        self.assertEqual(_compute_scene_count(300.0), 37)

    def test_long_track_clamps_to_ceil(self) -> None:
        # 1000s / 8 = 125 → cap at 48
        self.assertEqual(_compute_scene_count(1000.0), 48)

    def test_zero_duration_returns_floor(self) -> None:
        self.assertEqual(_compute_scene_count(0.0), 16)


# ---------------------------------------------------------------------------
# EffectsPlannerStage — class attributes
# ---------------------------------------------------------------------------


class TestEffectsPlannerAttributes(unittest.TestCase):
    def test_name(self) -> None:
        self.assertEqual(EffectsPlannerStage.name, "effects_planner")

    def test_inputs(self) -> None:
        self.assertIn("storyboard.json", EffectsPlannerStage.inputs)
        self.assertIn("beat-grid.json", EffectsPlannerStage.inputs)

    def test_outputs(self) -> None:
        self.assertIn("storyboard-enriched.json", EffectsPlannerStage.outputs)

    def test_is_subclass(self) -> None:
        self.assertTrue(issubclass(EffectsPlannerStage, PipelineStage))


# ---------------------------------------------------------------------------
# EffectsPlannerStage — is_complete()
# ---------------------------------------------------------------------------


class TestEffectsPlannerIsComplete(unittest.TestCase):
    def test_incomplete_when_output_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(EffectsPlannerStage().is_complete(Path(tmp)))

    def test_complete_when_output_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "storyboard-enriched.json").write_text('{"version": "1.0"}')
            self.assertTrue(EffectsPlannerStage().is_complete(p))


# ---------------------------------------------------------------------------
# EffectsPlannerStage — run() smoke test
# ---------------------------------------------------------------------------


class TestEffectsPlannerRun(unittest.TestCase):
    def _run(self, tmp: Path):  # type: ignore[return]
        pd = tmp / "project"
        pd.mkdir()
        bd = _make_brand_dir(tmp)
        _write_json(pd / "storyboard.json", _FAKE_STORYBOARD)
        _write_json(pd / "beat-grid.json", _FAKE_BEAT_GRID)
        result = EffectsPlannerStage().run(pd, bd, {})
        enriched = json.loads((pd / "storyboard-enriched.json").read_text())
        return result, enriched

    def test_status_completed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result, _ = self._run(Path(tmp))
            self.assertEqual(result.status, "completed")

    def test_output_file_written(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self._run(p)
            self.assertTrue((p / "project" / "storyboard-enriched.json").exists())

    def test_scene_count_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, enriched = self._run(Path(tmp))
            self.assertEqual(len(enriched["scenes"]), 2)

    def test_scene2_has_drop_event(self) -> None:
        """Scene 2 window [25,32) contains the drop at t=26.0."""
        with tempfile.TemporaryDirectory() as tmp:
            _, enriched = self._run(Path(tmp))
            scene2 = enriched["scenes"][1]
            drop_events = [e for e in scene2["effect_events"] if e["type"] == "drop"]
            self.assertEqual(len(drop_events), 1)
            self.assertAlmostEqual(drop_events[0]["at_time"], 26.0, places=1)

    def test_scene2_has_speed_ramp(self) -> None:
        """Brand has slow-motion → a speed_ramp must accompany the drop."""
        with tempfile.TemporaryDirectory() as tmp:
            _, enriched = self._run(Path(tmp))
            scene2 = enriched["scenes"][1]
            ramp_events = [e for e in scene2["effect_events"] if e["type"] == "speed_ramp"]
            self.assertGreater(len(ramp_events), 0)
            ramp = ramp_events[0]
            self.assertAlmostEqual(ramp["target_speed"], 0.4, places=2)
            # ramp must start before the drop
            drop_events = [e for e in scene2["effect_events"] if e["type"] == "drop"]
            self.assertLess(ramp["at_time"], drop_events[0]["at_time"])

    def test_scene1_has_no_drop(self) -> None:
        """Scene 1 window [0,12) has no drops — should have no drop events."""
        with tempfile.TemporaryDirectory() as tmp:
            _, enriched = self._run(Path(tmp))
            scene1 = enriched["scenes"][0]
            drop_events = [e for e in scene1["effect_events"] if e["type"] == "drop"]
            self.assertEqual(len(drop_events), 0)

    def test_effects_summary_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, enriched = self._run(Path(tmp))
            summary = enriched.get("effects_summary")
            self.assertIsNotNone(summary)
            self.assertIn("drops_landed", summary)
            self.assertIn("slow_mo_ramps_inserted", summary)

    def test_effects_summary_counts_match_actual(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, enriched = self._run(Path(tmp))
            summary = enriched["effects_summary"]
            total_drops = sum(
                len([e for e in s["effect_events"] if e["type"] == "drop"])
                for s in enriched["scenes"]
            )
            self.assertEqual(summary["drops_landed"], total_drops)

    def test_skipped_when_already_complete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            pd = p / "project"
            pd.mkdir()
            bd = _make_brand_dir(p)
            (pd / "storyboard-enriched.json").write_text('{"done": true}')
            result = EffectsPlannerStage().run(pd, bd, {})
            self.assertEqual(result.status, "skipped")


# ---------------------------------------------------------------------------
# _normalise_palette helper
# ---------------------------------------------------------------------------


class TestNormalisePalette(unittest.TestCase):
    def test_slow_motion_detected(self) -> None:
        palette = ["slow-motion (hair, fabric, water droplets)"]
        result = _normalise_palette(palette)
        self.assertIn("slow_motion", result)

    def test_multiple_effects_in_one_entry(self) -> None:
        # "smoke/fog rolling across frame" → both smoke and fog keywords fire
        palette = ["smoke/fog rolling across frame"]
        result = _normalise_palette(palette)
        self.assertIn("smoke_fog_roll", result)

    def test_unknown_entry_produces_no_canonical(self) -> None:
        palette = ["totally unknown effect XYZ"]
        result = _normalise_palette(palette)
        self.assertEqual(len(result), 0)


if __name__ == "__main__":
    unittest.main()
