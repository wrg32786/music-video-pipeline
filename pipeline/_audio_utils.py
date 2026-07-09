"""pipeline/_audio_utils.py — private shared helpers for audio pipeline stages.

Underscore prefix: not part of the public pipeline API. Import only from
other pipeline modules, not from CLI or external code.
"""
from __future__ import annotations

from pathlib import Path


def find_audio_file(project_dir: Path) -> Path:
    """Find the audio source file for a project.

    Returns the first .wav found in project_dir/audio/ (sorted alphabetically).
    Raises FileNotFoundError with a clear message if the directory or file is missing.

    Args:
        project_dir: Absolute path to the project root
                     (e.g., projects/your-project/).

    Returns:
        Absolute Path to the .wav file.

    Raises:
        FileNotFoundError: if audio/ does not exist or contains no .wav files.
    """
    audio_dir = project_dir / "audio"
    if not audio_dir.exists():
        raise FileNotFoundError(f"No audio/ directory at {audio_dir}")
    wavs = sorted(audio_dir.glob("*.wav"))
    if not wavs:
        raise FileNotFoundError(f"No .wav files in {audio_dir}")
    return wavs[0]
