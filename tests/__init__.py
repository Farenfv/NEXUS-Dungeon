"""Root CLI compatibility for backend tests; no application initialization.

Allows python -m tests.narration_benchmark from the repository root without
PYTHONPATH edits. Test implementation remains owned by backend/tests.
"""
from pathlib import Path

__path__ = [str(Path(__file__).resolve().parents[1] / "backend" / "tests")]
