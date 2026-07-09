"""pipeline/stage.py — Base interface for all music-video pipeline stages.

Contract:
- Every stage reads its inputs from project_dir/ and writes its outputs to project_dir/.
- No in-memory state is passed between stages. File-based handoff only.
- Outputs are JSON or named media files. Never pickled Python objects.
- Every stage implements is_complete(project_dir) so the orchestrator can skip
  already-finished stages and resume mid-pipeline without re-running work.
- Stages are idempotent: run() when is_complete() is True must return status='skipped'.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(slots=True)
class StageResult:
    """Return value from PipelineStage.run()."""

    stage: str                        # stage name, e.g. "compose"
    status: str                       # "completed" | "skipped" | "failed"
    outputs: list[str]                # relative paths under project_dir that were written
    duration_seconds: float
    cost_usd: float = 0.0
    metadata: dict = field(default_factory=dict)
    error: str | None = None


class PipelineStage(ABC):
    """Abstract base class for a single pipeline stage.

    Subclasses declare their expected inputs and outputs as class-level tuples of
    relative paths (relative to project_dir).  The orchestrator uses these to:
      - validate that required inputs exist before calling run()
      - skip stages whose outputs already exist (via is_complete())

    Stages run sequentially.  Each stage is responsible for writing its own outputs
    before returning StageResult(status='completed').

    Usage::

        class MyStage(PipelineStage):
            name = "my-stage"
            inputs = ("audio.wav",)
            outputs = ("my-output.json",)

            def run(self, project_dir, brand_dir, config):
                ...
    """

    name: str = ""                    # subclass MUST set, e.g. "transcribe"
    inputs: tuple[str, ...] = ()      # relative paths under project_dir required before run
    outputs: tuple[str, ...] = ()     # relative paths under project_dir written by run

    @abstractmethod
    def run(self, project_dir: Path, brand_dir: Path, config: dict) -> StageResult:
        """Execute the stage.

        Must be idempotent — calling run() when is_complete() returns True should
        return StageResult(status='skipped') immediately without re-doing work.

        Args:
            project_dir: Absolute path to the project directory
                         (e.g., projects/your-project/).
            brand_dir:   Absolute path to the brand profile directory
                         (e.g., brands/your-artist/).
            config:      Merged config dict — project config.yaml values merged on
                         top of brand.json defaults.  Stages read from this dict;
                         they do not write back to it.

        Returns:
            StageResult with status, list of relative output paths, timing, and
            optional cost / metadata.
        """
        ...

    def is_complete(self, project_dir: Path) -> bool:
        """Return True if all declared outputs exist and are non-empty.

        The orchestrator calls this before run() to decide whether to skip the stage.
        Stages with no declared outputs always return False (always re-run).
        """
        if not self.outputs:
            return False
        for rel in self.outputs:
            p = project_dir / rel
            if not p.exists():
                return False
            if p.is_file() and p.stat().st_size == 0:
                return False
        return True

    def validate_inputs(self, project_dir: Path) -> list[str]:
        """Return list of missing required input paths.

        An empty list means all declared inputs are present and the stage is ready
        to run.  Directories are checked for existence only (not emptiness).
        """
        missing: list[str] = []
        for rel in self.inputs:
            if not (project_dir / rel).exists():
                missing.append(rel)
        return missing
