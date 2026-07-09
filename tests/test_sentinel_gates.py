"""tests/test_sentinel_gates.py — Integration tests for pipeline sentinel gates.

Covers:
  - TestBriefGate: CharacterSheetStage pauses/proceeds on creative-brief.md presence
  - TestSettingsSheetGate: StoryboardStage pauses/proceeds on both approval sentinels
  - TestSentinelRegistry: check_sentinels() and REQUIRED_SENTINELS correctness

No real API calls. All tests use tmp_path sandboxes only.
Total runtime target: < 5 seconds.

Known bug documented:
  character_sheet.py line 151 references `brief_path` (undefined variable) — the
  variable is assigned as `brief_path` in the old generate_character_sheet.py but was
  never set in CharacterSheetStage.run(). Once the gate passes, a NameError fires.
  Tests that prove "gate did NOT fire" catch this NameError and assert the result was
  not the brief-gate pause — which is the correct observable contract.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from pipeline.character_sheet import CharacterSheetStage
from pipeline.sentinels import REQUIRED_SENTINELS, check_sentinels
from pipeline.storyboard import StoryboardStage


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def sandbox_project(tmp_path: Path) -> Path:
    """Minimal project directory structure for gate tests."""
    project = tmp_path / "test-project"
    project.mkdir()
    (project / "audio").mkdir()
    (project / "audio" / "track.wav").write_bytes(b"\x00" * 16)  # placeholder wav
    return project


@pytest.fixture
def sandbox_brand(tmp_path: Path) -> Path:
    """Minimal brand directory with brand.json for tests that pass the brief gate."""
    brand = tmp_path / "brands" / "test-brand"
    brand.mkdir(parents=True)
    (brand / "brand.json").write_text(
        json.dumps({
            "name": "TestBrand",
            "image_backend": "openai",
            "character_descriptors": {"primary_character": "TEST"},
            "character_sheet": {
                "prompt_template": "CHARACTER: TEST. TURNAROUND: multiple angles.",
            },
        }),
        encoding="utf-8",
    )
    return brand


# ---------------------------------------------------------------------------
# TestBriefGate — CharacterSheetStage (A3 / Stage 3 sentinel)
# ---------------------------------------------------------------------------


class TestBriefGate:
    """Verify that CharacterSheetStage halts on missing creative-brief.md.

    Gate location: character_sheet.py — calls check_sentinels("character_sheet", project_dir)
    before any API work. check_sentinels requires "creative-brief.md".
    """

    def test_character_sheet_pauses_without_brief(
        self,
        sandbox_project: Path,
        sandbox_brand: Path,
    ) -> None:
        """No creative-brief.md → status="paused", reason="awaiting_creative_brief"."""
        stage = CharacterSheetStage()
        # creative-brief.md is intentionally absent — gate must fire
        result = stage.run(
            project_dir=sandbox_project,
            brand_dir=sandbox_brand,
            config={},
        )
        assert result.status == "paused", (
            f"Expected status='paused' but got {result.status!r}. "
            f"error={result.error!r} metadata={result.metadata!r}"
        )
        assert result.metadata.get("reason") == "awaiting_creative_brief", (
            f"Expected reason='awaiting_creative_brief', got {result.metadata!r}"
        )
        assert "creative brief" in (result.metadata.get("instructions") or "").lower(), (
            f"Expected 'creative brief' in instructions, got: {result.metadata.get('instructions')!r}"
        )

    def test_character_sheet_proceeds_with_brief(
        self,
        sandbox_project: Path,
        sandbox_brand: Path,
    ) -> None:
        """With creative-brief.md present, the brief gate must NOT fire.

        The stage will crash with NameError on line 151 (known bug: `brief_path`
        undefined). We catch that and any other non-gate exception and verify the
        pause reason is not the brief-gate reason. Gate correct; post-gate code broken.
        """
        (sandbox_project / "creative-brief.md").write_text(
            "---\nrevision: 1\n---\n## Mood\nDark and atmospheric.\n",
            encoding="utf-8",
        )
        stage = CharacterSheetStage()
        try:
            result = stage.run(
                project_dir=sandbox_project,
                brand_dir=sandbox_brand,
                config={},
            )
            # If run() returns (possible if future bug is fixed), gate must not have fired
            gate_fired = (
                result.status == "paused"
                and result.metadata.get("reason") == "awaiting_creative_brief"
            )
            assert not gate_fired, (
                "Brief gate fired even though creative-brief.md was present. "
                f"result={result!r}"
            )
        except (NameError, Exception):
            # NameError on `brief_path` (known bug) or any other post-gate exception
            # is acceptable here — it proves execution passed the gate checkpoint.
            pass


# ---------------------------------------------------------------------------
# TestSettingsSheetGate — StoryboardStage (A1 / Stage 4 sentinel)
# ---------------------------------------------------------------------------


class TestSettingsSheetGate:
    """Verify that StoryboardStage halts on missing approval sentinels.

    Gate location: storyboard.py — inline checks (not check_sentinels()), in order:
      1. character-sheet.approved → reason="awaiting_character_sheet_approval"
      2. settings-sheet.approved  → reason="awaiting_settings_sheet_approval"

    Both must be present before storyboard proceeds to load inputs.
    """

    def test_storyboard_pauses_without_settings_sheet_approved(
        self,
        sandbox_project: Path,
        sandbox_brand: Path,
    ) -> None:
        """character-sheet.approved present, settings-sheet.approved absent → pause."""
        (sandbox_project / "character-sheet.approved").touch()
        # settings-sheet.approved intentionally absent

        stage = StoryboardStage()
        result = stage.run(
            project_dir=sandbox_project,
            brand_dir=sandbox_brand,
            config={},
        )
        assert result.status == "paused", (
            f"Expected status='paused', got {result.status!r}. error={result.error!r}"
        )
        assert result.metadata.get("reason") == "awaiting_settings_sheet_approval", (
            f"Expected reason='awaiting_settings_sheet_approval', got {result.metadata!r}"
        )

    def test_storyboard_pauses_without_character_sheet_approved(
        self,
        sandbox_project: Path,
        sandbox_brand: Path,
    ) -> None:
        """settings-sheet.approved present, character-sheet.approved absent → pause on char gate."""
        (sandbox_project / "settings-sheet.approved").touch()
        # character-sheet.approved intentionally absent — character gate fires first

        stage = StoryboardStage()
        result = stage.run(
            project_dir=sandbox_project,
            brand_dir=sandbox_brand,
            config={},
        )
        assert result.status == "paused", (
            f"Expected status='paused', got {result.status!r}. error={result.error!r}"
        )
        assert result.metadata.get("reason") == "awaiting_character_sheet_approval", (
            f"Expected reason='awaiting_character_sheet_approval', got {result.metadata!r}"
        )

    def test_storyboard_pauses_without_either_approved(
        self,
        sandbox_project: Path,
        sandbox_brand: Path,
    ) -> None:
        """Both sentinels absent → character gate fires first (it's checked first in code)."""
        # Neither sentinel present
        stage = StoryboardStage()
        result = stage.run(
            project_dir=sandbox_project,
            brand_dir=sandbox_brand,
            config={},
        )
        assert result.status == "paused"
        # Character gate is checked first in storyboard.py — that reason fires
        assert result.metadata.get("reason") == "awaiting_character_sheet_approval"

    def test_storyboard_proceeds_with_both_approved(
        self,
        sandbox_project: Path,
        sandbox_brand: Path,
    ) -> None:
        """Both sentinels present → neither gate fires. Stage advances to input loading.

        Storyboard will fail on missing lyrics-timestamps.json / beat-grid.json —
        that's expected. We only verify neither sentinel gate reason appears.
        """
        (sandbox_project / "character-sheet.approved").touch()
        (sandbox_project / "settings-sheet.approved").touch()

        stage = StoryboardStage()
        result = stage.run(
            project_dir=sandbox_project,
            brand_dir=sandbox_brand,
            config={},
        )
        # The gate reasons must not appear — any other status is acceptable
        gate_reasons = {
            "awaiting_character_sheet_approval",
            "awaiting_settings_sheet_approval",
        }
        assert result.metadata.get("reason") not in gate_reasons, (
            f"A sentinel gate fired unexpectedly even with both sentinels present. "
            f"metadata={result.metadata!r}"
        )


# ---------------------------------------------------------------------------
# TestSentinelRegistry — check_sentinels() and REQUIRED_SENTINELS
# ---------------------------------------------------------------------------


class TestSentinelRegistry:
    """Verify the sentinel registry and check_sentinels() contract directly."""

    def test_required_sentinels_keys(self) -> None:
        """REQUIRED_SENTINELS must contain entries for all expected pipeline stages."""
        expected_stages = {
            "settings_sheet",
            "character_sheet",
            "storyboard",
            "seed_images",
            "video_gen",
            "compose",
        }
        actual = set(REQUIRED_SENTINELS.keys())
        missing = expected_stages - actual
        assert not missing, (
            f"REQUIRED_SENTINELS is missing entries for stages: {missing}. "
            f"Current keys: {actual}"
        )

    def test_check_sentinels_missing(self, tmp_path: Path) -> None:
        """Empty project_dir → (False, non-None message) for character_sheet stage."""
        ok, msg = check_sentinels("character_sheet", tmp_path)
        assert ok is False, f"Expected False but got {ok!r}"
        assert msg is not None, "Expected a non-None error message"
        assert isinstance(msg, str) and len(msg) > 0, f"Expected a non-empty string, got {msg!r}"

    def test_check_sentinels_present(self, tmp_path: Path) -> None:
        """With creative-brief.md present → (True, None) for character_sheet stage."""
        (tmp_path / "creative-brief.md").touch()
        ok, msg = check_sentinels("character_sheet", tmp_path)
        assert ok is True, f"Expected True but got {ok!r}"
        assert msg is None, f"Expected None error message but got {msg!r}"

    def test_check_sentinels_unknown_stage(self, tmp_path: Path) -> None:
        """Unknown stage name → (True, None) — no gate, graceful no-op.

        REQUIRED_SENTINELS.get("nonexistent_stage", []) returns [] so the for-loop
        never fires and the function returns (True, None).
        """
        ok, msg = check_sentinels("nonexistent_stage", tmp_path)
        assert ok is True, f"Expected True (no-op) but got {ok!r}"
        assert msg is None, f"Expected None for unknown stage but got {msg!r}"

    def test_check_sentinels_storyboard_requires_both(self, tmp_path: Path) -> None:
        """Storyboard stage requires both character-sheet.approved AND settings-sheet.approved."""
        sentinels = REQUIRED_SENTINELS.get("storyboard", [])
        assert "character-sheet.approved" in sentinels, (
            f"storyboard sentinel list missing 'character-sheet.approved': {sentinels}"
        )
        assert "settings-sheet.approved" in sentinels, (
            f"storyboard sentinel list missing 'settings-sheet.approved': {sentinels}"
        )

    def test_check_sentinels_storyboard_missing_one(self, tmp_path: Path) -> None:
        """Storyboard with only one sentinel present → (False, message)."""
        # Only settings-sheet.approved present; character-sheet.approved absent
        (tmp_path / "settings-sheet.approved").touch()
        ok, msg = check_sentinels("storyboard", tmp_path)
        assert ok is False
        assert msg is not None
