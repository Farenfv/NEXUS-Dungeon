"""Adaptive display choices over the four existing narrator modes; no inference."""
import re
from typing import Literal

Mode = Literal['adventure', 'story', 'roleplay', 'world']
Experience = Literal['rpg_adventure', 'standard_adventure', 'character_roleplay', 'story_cowriting', 'world_simulation']
EXPERIENCE_MODES: dict[Experience, Mode] = {
    'rpg_adventure': 'adventure', 'standard_adventure': 'adventure',
    'character_roleplay': 'roleplay', 'story_cowriting': 'story', 'world_simulation': 'world',
}
LEGACY_EXPERIENCES: dict[str, Experience] = {
    'adventure': 'standard_adventure', 'roleplay': 'character_roleplay',
    'story': 'story_cowriting', 'world': 'world_simulation',
}


def effective(mode: str, choice: Experience | None, suggestion: Experience | None) -> Experience:
    if choice is not None:
        return choice
    if suggestion is not None and EXPERIENCE_MODES[suggestion] == mode:
        return suggestion
    return LEGACY_EXPERIENCES.get(mode, 'standard_adventure')


def initial_mode(mode: Mode, choice: Experience | None, suggestion: Experience | None) -> Mode:
    if choice is not None:
        return EXPERIENCE_MODES[choice]
    if mode == 'adventure' and suggestion is not None:
        return EXPERIENCE_MODES[suggestion]
    return mode


def update_choice(row, *, choice_supplied: bool, choice: Experience | None,
                  legacy_mode: Mode | None) -> None:
    if choice_supplied:
        base = row.experience_base_mode or row.mode
        if choice is None:
            mode = legacy_mode or initial_mode(base, None, row.recommended_experience)
            row.mode, row.experience, row.experience_base_mode = mode, None, None
        else:
            row.mode, row.experience, row.experience_base_mode = EXPERIENCE_MODES[choice], choice, base
    elif legacy_mode is not None and legacy_mode != row.mode:
        row.mode, row.experience, row.experience_base_mode = legacy_mode, None, None


_RPG = tuple(re.compile(pattern, re.I) for pattern in (
    r'\b(?:character levels?|level(?:s|ling|ing)? up|class system|classes and levels|cultivation realms?)\b',
    r'\b(?:experience points?|skill points?|exp\s*/\s*xp|xp thresholds?)\b',
    r'\b(?:inventory|equipment slots?|equipped items?)\b',
    r'\b(?:hit points?|health points?|mana points?|spiritual energy)\b',
    r'\b(?:character classes|rpg mechanics|stat(?:s|istics) (?:screen|block|sheet))\b',
))
_DIRECTIVE = re.compile(r'\b(?:track|maintain|update|display|show|use|record|roll)\b', re.I)
_NEGATED_RPG = re.compile(r"\b(?:no|without|never (?:track|use)|do not (?:track|use)|don.t (?:track|use))\s+"
                          r"(?:explicit |formal |rpg |game )?(?:mechanics|stats|character levels|inventory)")
_WRITING = re.compile(r'\b(?:co[- ]?writ(?:e|ing)|manuscript|author.s studio)\b')
_WRITING_DETAIL = re.compile(r'\b(?:manuscript|chapters?|outlin(?:e|es|ing)|draft(?:s|ing)?|co[- ]?writ(?:e|ing))\b')
_WORLD_ACTION = re.compile(r'\b(?:manage|govern|simulate|track|rule|administer)\b')
_WORLD_DETAIL = tuple(re.compile(pattern) for pattern in (
    r'\b(?:kingdom|realm|settlement|empire|region|city) management\b|\b(?:manage|rule|govern) (?:the |a |your )?(?:kingdom|realm|settlement|empire|region|city)\b',
    r'\b(?:faction diplomacy|diplomacy|political developments?)\b',
    r'\b(?:economy|economics|regional trade|tax revenue|supply chains?)\b',
    r'\b(?:world simulation|world events?|faction objectives?)\b',
))
_ROLEPLAY = re.compile(r'\b(?:character[- ]driven dialogue|relationship development|in[- ]character conversation|character roleplay|roleplay as)\b')


def _sample(value, size):
    return value[:size] if isinstance(value, str) else ''


def recommend(*, opening='', system_prompt='', description='', plot_essentials='', authors_note='', tags='',
              characters=(), world_entries=()) -> Experience | None:
    """Abstain on weak/conflicting cues. Tags alone are not a classifier.

    Only inspect bounded text and recognized structured content, never execute a
    card/extension. Ordinary prose is not scanned for bare RPG keywords.
    """
    from .narrative_status import status_blocks

    intro = _sample(opening, 24_000)
    editorial = [_sample(text, 12_000) for text in (system_prompt, plot_essentials, authors_note, description)]
    card_text = []
    card_openings = []
    developed_npc = False
    for card in (characters or ())[:16]:
        if not isinstance(card, dict):
            continue
        card_text.extend(_sample(card.get(key), 2000) for key in ('scenario', 'creator_notes', 'description'))
        card_openings.append(_sample(card.get('first_message'), 5000))
        extra = card.get('card_extra')
        if isinstance(extra, dict):
            card_text.append(_sample(extra.get('system_prompt'), 2000))
        developed_npc |= bool(not card.get('is_player') and card.get('name') and
                              (card.get('personality') or card.get('example_dialogue')) and card.get('first_message'))
    found: set[Experience] = set()
    if any(rows for text in (intro, *editorial, *card_openings)
           for _, _, _, rows in status_blocks(text)):
        found.add('rpg_adventure')
    signals = '\n'.join((*editorial, *card_text)).lower()
    if (not _NEGATED_RPG.search(signals) and _DIRECTIVE.search(signals) and
            sum(bool(pattern.search(signals)) for pattern in _RPG) >= 2):
        found.add('rpg_adventure')
    if _WRITING.search(signals) and len(set(_WRITING_DETAIL.findall(signals))) >= 2:
        found.add('story_cowriting')
    factions = sum(1 for item in (world_entries or ())[:24] if isinstance(item, dict) and item.get('kind') == 'faction')
    if _WORLD_ACTION.search(signals) and sum(bool(p.search(signals)) for p in _WORLD_DETAIL) + (factions >= 2) >= 2:
        found.add('world_simulation')
    if _ROLEPLAY.search(signals) and (developed_npc or len(set(_ROLEPLAY.findall(signals))) >= 2):
        found.add('character_roleplay')
    elif developed_npc and len((characters or ())) == 1 and re.search(r'\b(?:romance|character roleplay)\b', _sample(tags, 512), re.I):
        found.add('character_roleplay')
    return next(iter(found)) if len(found) == 1 else None


def recommend_setup(setup) -> Experience | None:
    return recommend(opening=setup.opening, system_prompt=setup.system_prompt, description=setup.description,
                     plot_essentials=setup.plot_essentials, authors_note=setup.authors_note,
                     tags=getattr(setup, 'tags', ''), characters=getattr(setup, 'characters', ()),
                     world_entries=getattr(setup, 'world_entries', ()))
