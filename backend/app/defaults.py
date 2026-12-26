"""Shared defaults for newly created/imported adventures, not stored overrides."""

import os

DEFAULT_NARRATION_TOKENS = 160
ORION_SOURCE = 'hf.co/bartowski/TheDrummer_Orion-26B-A4B-v1.1-GGUF:IQ4_XS'
ORION_ALIAS = 'nexus-orion-story:latest'


def preferred_narrator(models: list[str]) -> str | None:
    """First available narrator, preferring the configured form of Orion."""
    if not models:
        return None
    if models[0].casefold() == ORION_SOURCE.casefold():
        return next((name for name in models if name.casefold() == ORION_ALIAS), models[0])
    return models[0]


def context_window() -> int:
    """Only new stories in the installed app receive the hardware-based default."""
    try:
        value = int(os.environ.get("NEXUS_INSTALLED_CONTEXT", "122880"))
    except ValueError:
        return 122880
    return value if 2048 <= value <= 262144 else 122880
