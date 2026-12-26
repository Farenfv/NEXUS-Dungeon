"""Keep estimated context accounting identical while avoiding Python per-character work."""
import math

import pytest

from app.context_budget import estimate_text


@pytest.mark.parametrize("value", ["", "ASCII only", "鍵🚪 العربية é\x00", "a語bé\nç🚪", "abcdefgh"])
def test_estimate_preserves_ascii_rounding_and_non_ascii_byte_cost(value):
    assert estimate_text(value) == math.ceil(sum(c.isascii() for c in value) / 3.5) + sum(
        len(c.encode("utf-8")) for c in value if not c.isascii())


@pytest.mark.parametrize("value", ["The lantern swings. " * 100, "The lantern swings. 鍵🌊" * 100],
                         ids=["ascii", "mixed-unicode"])
def test_estimator_never_loops_over_prompt_characters_in_python(value):
    class BulkOnly(str):
        def __iter__(self):
            raise AssertionError("prompt counting must use bulk string operations")

    assert estimate_text(BulkOnly(value)) == estimate_text(value)
