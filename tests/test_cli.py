"""tests/test_cli.py — Tests for cli/run.py, cli/bootstrap.py, cli/sheet.py.

Run with:
    python -m unittest discover tests
    python -m unittest tests.test_cli

All tests are pure-stdlib, no API calls, no file I/O outside tmp_path.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

# Ensure repo root is importable
_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT))


# ---------------------------------------------------------------------------
# run.py tests
# ---------------------------------------------------------------------------

class TestRunArgparse(unittest.TestCase):
    """Smoke-test run.py arg parsing — never touches the pipeline."""

    def _parse(self, *argv: str):
        from cli.run import _build_parser
        return _build_parser().parse_args(argv)

    def test_positional_project_dir(self) -> None:
        args = self._parse("projects/testartist-testtrack/")
        self.assertEqual(args.project_dir, "projects/testartist-testtrack/")

    def test_stages_flag(self) -> None:
        args = self._parse("projects/foo/", "--stages", "audio,storyboard")
        self.assertEqual(args.stages, "audio,storyboard")

    def test_smoke_scenes_flag(self) -> None:
        args = self._parse("projects/foo/", "--smoke-scenes", "1,11,19")
        self.assertEqual(args.smoke_scenes, "1,11,19")

    def test_dry_run_flag(self) -> None:
        args = self._parse("projects/foo/", "--dry-run")
        self.assertTrue(args.dry_run)

    def test_brand_flag(self) -> None:
        args = self._parse("projects/foo/", "--brand", "testartist")
        self.assertEqual(args.brand, "testartist")

    def test_defaults(self) -> None:
        args = self._parse("projects/foo/")
        self.assertFalse(args.dry_run)
        self.assertIsNone(args.stages)
        self.assertIsNone(args.smoke_scenes)
        self.assertIsNone(args.brand)


class TestRunStageResolution(unittest.TestCase):
    """Test stage name parsing and alias resolution."""

    def _resolve(self, raw: str) -> list[str]:
        from cli.run import _resolve_stage_names
        return _resolve_stage_names(raw)

    def test_all_canonical(self) -> None:
        result = self._resolve("transcribe,audio_analysis")
        self.assertEqual(result, ["transcribe", "audio_analysis"])

    def test_alias_audio(self) -> None:
        result = self._resolve("audio")
        self.assertIn("audio_analysis", result)

    def test_alias_stems(self) -> None:
        result = self._resolve("stems")
        self.assertIn("vocal_isolate", result)

    def test_alias_images(self) -> None:
        result = self._resolve("images")
        self.assertIn("seed_images", result)

    def test_alias_video(self) -> None:
        result = self._resolve("video")
        self.assertIn("video_gen", result)

    def test_order_preserved(self) -> None:
        # Regardless of input order, output follows pipeline order
        result = self._resolve("storyboard,transcribe")
        self.assertLess(result.index("transcribe"), result.index("storyboard"))

    def test_unknown_stage_raises(self) -> None:
        from cli.run import _resolve_stage_names
        with self.assertRaises(ValueError):
            _resolve_stage_names("nonexistent_stage")


class TestConfigMerge(unittest.TestCase):
    """Test config layering: defaults → brand → project → CLI."""

    def test_merge_order_rightmost_wins(self) -> None:
        from cli.run import _merge_configs
        merged = _merge_configs(
            {"a": 1, "b": 2},
            {"b": 20, "c": 3},
            {"c": 30},
        )
        self.assertEqual(merged["a"], 1)   # from layer 1
        self.assertEqual(merged["b"], 20)  # layer 2 beats layer 1
        self.assertEqual(merged["c"], 30)  # layer 3 beats layer 2

    def test_merge_empty_layers(self) -> None:
        from cli.run import _merge_configs
        merged = _merge_configs({}, {"x": 1}, {})
        self.assertEqual(merged["x"], 1)

    def test_yaml_coerce_bool(self) -> None:
        from cli.run import _coerce
        self.assertIs(_coerce("true"), True)
        self.assertIs(_coerce("false"), False)
        self.assertIs(_coerce("yes"), True)
        self.assertIs(_coerce("no"), False)

    def test_yaml_coerce_int(self) -> None:
        from cli.run import _coerce
        self.assertEqual(_coerce("42"), 42)

    def test_yaml_coerce_empty_list(self) -> None:
        from cli.run import _coerce
        self.assertEqual(_coerce("[]"), [])

    def test_load_yaml_reads_defaults(self) -> None:
        from cli.run import _load_yaml
        defaults_path = _REPO_ROOT / "config" / "defaults.yaml"
        if defaults_path.exists():
            data = _load_yaml(defaults_path)
            # Should have at least one key from each section
            self.assertIn("transcribe.model", data)
        else:
            self.skipTest("config/defaults.yaml not found — skipping")

    def test_load_yaml_missing_file_returns_empty(self) -> None:
        from cli.run import _load_yaml
        data = _load_yaml(Path("/nonexistent/path/config.yaml"))
        self.assertEqual(data, {})


# ---------------------------------------------------------------------------
# bootstrap.py tests
# ---------------------------------------------------------------------------

class TestBootstrapArgparse(unittest.TestCase):
    """Smoke-test bootstrap.py arg parsing."""

    def _parse(self, *argv: str):
        from cli.bootstrap import _build_parser
        return _build_parser().parse_args(argv)

    def test_required_artist(self) -> None:
        with self.assertRaises(SystemExit):
            self._parse("--track", "hollowproof", "--audio", "/tmp/x.wav")

    def test_required_track(self) -> None:
        with self.assertRaises(SystemExit):
            self._parse("--artist", "testartist", "--audio", "/tmp/x.wav")

    def test_required_audio(self) -> None:
        with self.assertRaises(SystemExit):
            self._parse("--artist", "testartist", "--track", "hollowproof")

    def test_all_args_parsed(self) -> None:
        args = self._parse(
            "--artist", "testartist",
            "--track", "hollowproof",
            "--audio", "/tmp/song.wav",
            "--lyrics", "/tmp/lyrics.txt",
            "--project-slug", "testartist-test",
        )
        self.assertEqual(args.artist, "testartist")
        self.assertEqual(args.track, "hollowproof")
        self.assertEqual(args.project_slug, "testartist-test")


class TestBootstrapScaffold(unittest.TestCase):
    """Test directory structure created by bootstrap."""

    def _setup_brand(self, brands_root: Path, artist: str) -> Path:
        """Create a minimal valid brand directory for testing."""
        brand_dir = brands_root / artist
        (brand_dir / "source-refs").mkdir(parents=True)
        (brand_dir / "character-sheet").mkdir(parents=True)
        (brand_dir / "brand.json").write_text(json.dumps({"name": artist}))
        (brand_dir / "voice.json").write_text(json.dumps({}))
        return brand_dir

    def test_creates_expected_structure(self) -> None:
        from cli.bootstrap import main as bootstrap_main

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            brands_root = tmp_path / "brands"
            projects_root = tmp_path / "projects"
            projects_root.mkdir()

            self._setup_brand(brands_root, "testartist")

            # Create a fake WAV file
            wav_file = tmp_path / "song.wav"
            wav_file.write_bytes(b"RIFF" + b"\x00" * 40)

            with patch("cli.bootstrap._REPO_ROOT", tmp_path):
                code = bootstrap_main.__wrapped__ if hasattr(bootstrap_main, "__wrapped__") else None
                # Patch sys.argv directly and call main
                with patch("sys.argv", [
                    "bootstrap.py",
                    "--artist", "testartist",
                    "--track", "mysong",
                    "--audio", str(wav_file),
                ]):
                    exit_code = bootstrap_main()

            self.assertEqual(exit_code, 0)

            project_dir = projects_root / "testartist-mysong"
            self.assertTrue(project_dir.is_dir(), "project dir missing")
            self.assertTrue((project_dir / "audio").is_dir(), "audio/ missing")
            self.assertTrue((project_dir / "refs").is_dir(), "refs/ missing")
            self.assertTrue((project_dir / "output").is_dir(), "output/ missing")
            self.assertTrue((project_dir / "lyrics.txt").exists(), "lyrics.txt missing")
            self.assertTrue((project_dir / "config.yaml").exists(), "config.yaml missing")
            self.assertTrue(
                (project_dir / "refs" / "manifest.json").exists(), "manifest.json missing"
            )

    def test_manifest_points_to_brand(self) -> None:
        from cli.bootstrap import main as bootstrap_main

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            brands_root = tmp_path / "brands"
            projects_root = tmp_path / "projects"
            projects_root.mkdir()

            self._setup_brand(brands_root, "bandx")
            wav_file = tmp_path / "song.wav"
            wav_file.write_bytes(b"RIFF" + b"\x00" * 40)

            with patch("cli.bootstrap._REPO_ROOT", tmp_path):
                with patch("sys.argv", [
                    "bootstrap.py",
                    "--artist", "bandx",
                    "--track", "tracky",
                    "--audio", str(wav_file),
                ]):
                    bootstrap_main()

            manifest = json.loads(
                (projects_root / "bandx-tracky" / "refs" / "manifest.json").read_text()
            )
            self.assertIn("character_sheet_source", manifest)
            self.assertIn("bandx", manifest["character_sheet_source"])

    def test_fails_cleanly_if_brand_missing(self) -> None:
        from cli.bootstrap import main as bootstrap_main

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "brands").mkdir()
            (tmp_path / "projects").mkdir()
            wav_file = tmp_path / "song.wav"
            wav_file.write_bytes(b"RIFF" + b"\x00" * 40)

            with patch("cli.bootstrap._REPO_ROOT", tmp_path):
                with patch("sys.argv", [
                    "bootstrap.py",
                    "--artist", "nobrand",
                    "--track", "track1",
                    "--audio", str(wav_file),
                ]):
                    exit_code = bootstrap_main()

            self.assertEqual(exit_code, 1)

    def test_fails_if_audio_missing(self) -> None:
        from cli.bootstrap import main as bootstrap_main

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            brands_root = tmp_path / "brands"
            (tmp_path / "projects").mkdir()
            self._setup_brand(brands_root, "myartist")

            with patch("cli.bootstrap._REPO_ROOT", tmp_path):
                with patch("sys.argv", [
                    "bootstrap.py",
                    "--artist", "myartist",
                    "--track", "mytrack",
                    "--audio", str(tmp_path / "nonexistent.wav"),
                ]):
                    exit_code = bootstrap_main()

            self.assertEqual(exit_code, 1)


# ---------------------------------------------------------------------------
# sheet.py tests
# ---------------------------------------------------------------------------

class TestSheetArgparse(unittest.TestCase):
    """Smoke-test sheet.py arg parsing."""

    def _parse(self, *argv: str):
        from cli.sheet import _build_parser
        return _build_parser().parse_args(argv)

    def test_required_artist(self) -> None:
        with self.assertRaises(SystemExit):
            self._parse()

    def test_artist_only(self) -> None:
        args = self._parse("--artist", "testartist")
        self.assertEqual(args.artist, "testartist")
        self.assertIsNone(args.seeds)
        self.assertIsNone(args.mode)
        self.assertFalse(args.yes)

    def test_seeds_flag(self) -> None:
        args = self._parse("--artist", "testartist", "--seeds", "testartist-01,testartist-02")
        self.assertEqual(args.seeds, "testartist-01,testartist-02")

    def test_mode_turnaround(self) -> None:
        args = self._parse("--artist", "testartist", "--mode", "turnaround")
        self.assertEqual(args.mode, "turnaround")

    def test_mode_multi_angle(self) -> None:
        args = self._parse("--artist", "testartist", "--mode", "multi_angle")
        self.assertEqual(args.mode, "multi_angle")

    def test_yes_flag(self) -> None:
        args = self._parse("--artist", "testartist", "--yes")
        self.assertTrue(args.yes)


class TestSheetHelpers(unittest.TestCase):
    """Test sheet.py internal helpers."""

    def test_detect_mode_turnaround(self) -> None:
        from cli.sheet import _detect_mode
        brand = {"character_sheet": {"format": "turnaround_9x16"}}
        self.assertEqual(_detect_mode(brand), "turnaround")

    def test_detect_mode_fallback(self) -> None:
        from cli.sheet import _detect_mode
        brand = {}
        self.assertEqual(_detect_mode(brand), "multi_angle")

    def test_cost_turnaround(self) -> None:
        from cli.sheet import _cost_estimate
        cost, n = _cost_estimate("turnaround")
        self.assertEqual(n, 1)
        self.assertAlmostEqual(cost, 0.35, places=2)

    def test_cost_multi_angle(self) -> None:
        from cli.sheet import _cost_estimate
        cost, n = _cost_estimate("multi_angle")
        self.assertEqual(n, 6)
        self.assertAlmostEqual(cost, 2.10, places=2)

    def test_discover_seeds(self) -> None:
        from cli.sheet import _discover_seeds
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "testartist-01.png").touch()
            (tmp_path / "testartist-02.png").touch()
            seeds = _discover_seeds(tmp_path)
            self.assertEqual(seeds, ["testartist-01", "testartist-02"])


if __name__ == "__main__":
    unittest.main()
