"""Compatibility CLI. Legacy matrix is intentionally separate from 160 defaults.

From backend or repository root: python -E -m tests.narration_benchmark --dry-run --compare-baseline
From any cwd: python -E <absolute-path>/backend/tests/narration_benchmark.py --dry-run
"""
from pathlib import Path
import sys

# Resolve relative to this source, never the caller's working directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.evaluate_narration import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(legacy=True))
