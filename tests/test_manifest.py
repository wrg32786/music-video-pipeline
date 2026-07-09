"""tests/test_manifest.py — Unit tests for pipeline/manifest.py.

Covers:
  - load_manifest: missing file → empty dict
  - load_manifest: well-formed file → correct keyed dict
  - load_manifest: duplicate scene_ids → last entry wins
  - save_manifest: round-trips correctly, sorted by id
  - upsert_scene: write same scene_id twice → exactly one entry, second prompt wins
  - upsert_scene: preserves existing summary on disk
"""
from __future__ import annotations

import json
import warnings
from pathlib import Path

import pytest

from pipeline.manifest import load_manifest, save_manifest, upsert_scene


# ---------------------------------------------------------------------------
# load_manifest
# ---------------------------------------------------------------------------

def test_load_manifest_missing_file(tmp_path: Path) -> None:
    result = load_manifest(tmp_path / "nonexistent.json")
    assert result == {}


def test_load_manifest_empty_scenes(tmp_path: Path) -> None:
    p = tmp_path / "manifest.json"
    p.write_text(json.dumps({"scenes": []}), encoding="utf-8")
    assert load_manifest(p) == {}


def test_load_manifest_basic(tmp_path: Path) -> None:
    p = tmp_path / "manifest.json"
    p.write_text(json.dumps({
        "scenes": [
            {"id": 1, "status": "ok", "prompt": "a"},
            {"id": 3, "status": "error", "prompt": "b"},
        ]
    }), encoding="utf-8")
    result = load_manifest(p)
    assert set(result.keys()) == {1, 3}
    assert result[1]["prompt"] == "a"
    assert result[3]["status"] == "error"


def test_load_manifest_dedup_last_wins(tmp_path: Path) -> None:
    """Writing same scene_id twice (legacy append bug): last entry must win."""
    p = tmp_path / "manifest.json"
    p.write_text(json.dumps({
        "scenes": [
            {"id": 5, "prompt": "first_prompt", "status": "ok"},
            {"id": 5, "prompt": "second_prompt", "status": "ok"},
        ]
    }), encoding="utf-8")
    # Expect a UserWarning about the duplicate
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always")
        result = load_manifest(p)
        assert any("duplicate" in str(warning.message).lower() for warning in w)

    assert len(result) == 1
    assert result[5]["prompt"] == "second_prompt"


def test_load_manifest_legacy_scene_id_key(tmp_path: Path) -> None:
    """Manifests written before this module used 'scene_id' not 'id'."""
    p = tmp_path / "manifest.json"
    p.write_text(json.dumps({
        "scenes": [
            {"scene_id": 7, "prompt": "legacy", "status": "ok"},
        ]
    }), encoding="utf-8")
    result = load_manifest(p)
    assert 7 in result
    assert result[7]["prompt"] == "legacy"


# ---------------------------------------------------------------------------
# save_manifest
# ---------------------------------------------------------------------------

def test_save_manifest_roundtrip(tmp_path: Path) -> None:
    p = tmp_path / "manifest.json"
    scenes = {
        3: {"id": 3, "prompt": "three"},
        1: {"id": 1, "prompt": "one"},
    }
    save_manifest(p, scenes)
    raw = json.loads(p.read_text(encoding="utf-8"))
    assert [s["id"] for s in raw["scenes"]] == [1, 3]  # sorted


def test_save_manifest_with_summary(tmp_path: Path) -> None:
    p = tmp_path / "manifest.json"
    scenes = {2: {"id": 2, "status": "ok"}}
    summary = {"generated": 1, "total_cost_usd": 0.05}
    save_manifest(p, scenes, summary=summary)
    raw = json.loads(p.read_text(encoding="utf-8"))
    assert raw["summary"] == summary


def test_save_manifest_atomic(tmp_path: Path) -> None:
    """save_manifest must not leave a partial file if interrupted after the tmpfile write.
    At minimum, the final file must be valid JSON after a normal write."""
    p = tmp_path / "manifest.json"
    save_manifest(p, {1: {"id": 1}})
    assert p.exists()
    json.loads(p.read_text(encoding="utf-8"))  # must not raise


# ---------------------------------------------------------------------------
# upsert_scene — THE CORE DEDUP INVARIANT
# ---------------------------------------------------------------------------

def test_upsert_scene_dedup_last_wins(tmp_path: Path) -> None:
    """Write scene id=5 twice with different prompts.
    The manifest MUST have exactly one entry for id=5 with the SECOND prompt.
    """
    p = tmp_path / "manifest.json"

    first = {"id": 5, "prompt": "first_prompt", "status": "ok"}
    upsert_scene(p, first)

    second = {"id": 5, "prompt": "second_prompt", "status": "ok"}
    upsert_scene(p, second)

    result = load_manifest(p)
    assert len(result) == 1, f"Expected 1 scene, got {len(result)}: {result}"
    assert result[5]["prompt"] == "second_prompt", (
        f"Expected 'second_prompt', got {result[5]['prompt']!r}"
    )


def test_upsert_scene_adds_new_scene(tmp_path: Path) -> None:
    p = tmp_path / "manifest.json"
    upsert_scene(p, {"id": 1, "status": "ok"})
    upsert_scene(p, {"id": 2, "status": "error"})
    result = load_manifest(p)
    assert set(result.keys()) == {1, 2}


def test_upsert_scene_preserves_other_scenes(tmp_path: Path) -> None:
    p = tmp_path / "manifest.json"
    # Pre-populate with 3 scenes
    save_manifest(p, {
        1: {"id": 1, "prompt": "alpha"},
        2: {"id": 2, "prompt": "beta"},
        3: {"id": 3, "prompt": "gamma"},
    })
    # Upsert only scene 2
    upsert_scene(p, {"id": 2, "prompt": "UPDATED"})
    result = load_manifest(p)
    assert len(result) == 3
    assert result[1]["prompt"] == "alpha"
    assert result[2]["prompt"] == "UPDATED"
    assert result[3]["prompt"] == "gamma"


def test_upsert_scene_preserves_summary(tmp_path: Path) -> None:
    p = tmp_path / "manifest.json"
    summary = {"generated": 5, "total_cost_usd": 0.50}
    save_manifest(p, {1: {"id": 1}}, summary=summary)

    upsert_scene(p, {"id": 2, "status": "ok"})

    raw = json.loads(p.read_text(encoding="utf-8"))
    assert raw.get("summary") == summary


def test_upsert_scene_creates_file_if_missing(tmp_path: Path) -> None:
    p = tmp_path / "subdir" / "manifest.json"
    # subdir does not exist — upsert_scene must create it
    upsert_scene(p, {"id": 99, "status": "ok"})
    assert p.exists()
    result = load_manifest(p)
    assert 99 in result
