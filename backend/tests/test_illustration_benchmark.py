import json
import os
from pathlib import Path
import subprocess
import sys


def test_offline_benchmark_is_reproducible_and_needs_no_models():
    script = Path(__file__).resolve().parents[1] / "scripts" / "benchmark_illustration_context.py"
    assert script.exists(), "missing runnable offline context benchmark"
    outputs = []
    for _ in range(2):
        result = subprocess.run([sys.executable, str(script), "--runs", "3"], cwd=script.parent.parent,
            capture_output=True, text=True, timeout=30, env={**os.environ, "NEXUS_NO_AUTO_BACKUP": "1"})
        assert result.returncode == 0, result.stderr
        outputs.append(json.loads(result.stdout))
    first, second = outputs
    assert first["fixture_sha256"] == second["fixture_sha256"]
    assert first["old"]["input_chars"] == second["old"]["input_chars"]
    assert first["new"]["input_chars"] == second["new"]["input_chars"]
    assert first["new"]["input_chars"] <= 3072 * 4
    assert first["old"]["input_tokens_approx"] > first["new"]["input_tokens_approx"] * 10
    assert first["old"]["build_ms_median"] >= 0 and first["new"]["build_ms_median"] >= 0
    assert first["inference"] == "not_requested"
