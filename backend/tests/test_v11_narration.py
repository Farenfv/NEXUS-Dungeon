"""v1.1 narration: Say delivery, refusal detection, repetition and adaptive pacing."""
from app.continuity import decision_section, overused_phrases, repetition_reference, variety_note
from app.models import Message
from app.prompting import _scope, format_user_turn, parse_say, pacing_note, PACING_BY_PHASE


def test_say_delivery_is_direction_not_speech():
    cases = {
        "I say laughingly, hi there": ("laughingly", "hi there"),
        "I say laughingly hi there": ("laughingly", "hi there"),
        "(laughing) You're impossible.": ("laughing", "You're impossible."),
        "*grins* Fine, you win.": ("grins", "Fine, you win."),
        "Hello there (softly)": ("softly", "Hello there"),
        "I say with a smirk, nice try": ("with a smirk", "nice try"),
        'I lean in and whisper "come here"': ("lean in and whisper", "come here"),
        "laughing: okay okay": ("laughing", "okay okay"),
    }
    for text, expected in cases.items():
        assert parse_say(text) == expected, text
    assert format_user_turn("say", "I say laughingly, hi", for_narrator=True) == '> You say (laughingly): "hi"'


def test_plain_say_is_spoken_verbatim():
    for text in ("Do you want me to go lock the door?", "Really? You think so?", "Honestly, I don't know.",
                 "darling, come here", "Sorry, I didn't mean it", "Only you."):
        assert parse_say(text) == ("", text)
        assert format_user_turn("say", text) == f'> You say: "{text}"'


def _ai(text):
    return Message(role="ai", action_type="continue", content=text)


def test_encouragement_is_not_a_refusal_but_boundaries_are():
    assert decision_section([_ai('“Don’t stop,” she breathes. “No, keep going.” “Don’t you dare stop now.”')]) == ""
    section = decision_section([_ai('“No more tongue,” she says. “Stop. I mean it.”')])
    assert "No more tongue" in section and "Stop. I mean it." in section
    assert "change their mind for a reason shown in the story" in section


def test_variety_note_names_repeated_stock_gestures_not_dialogue_or_names():
    turns = ["Anna's fingers tighten in your hair. Her breath hitches against your lips. “Two,” she says.",
             "You kiss her again. Her fingers tighten in your hair, and her breath hitches. “Two,” she says.",
             "The lamp flickers. Anna turns toward the window."]
    phrases = overused_phrases(turns, names=["Anna"])
    assert "fingers tighten in your hair" in phrases and any("breath hitches" in p for p in phrases)
    assert not any("two" in p for p in phrases) and not any("anna" in p for p in phrases)
    assert variety_note(turns[2:]) == ""


def test_repeated_action_only_compares_with_the_latest_passage():
    path = [Message(role="user", action_type="do", content="kiss her"), _ai("first reply text"),
            Message(role="user", action_type="do", content="kiss her"), _ai("second reply text"),
            Message(role="user", action_type="do", content="kiss her")]
    assert repetition_reference(path) == ("second reply text",)
    assert repetition_reference(path, retry_text="old reply") == ("old reply",)


def test_pacing_adapts_instead_of_delaying_outcomes():
    assert "do not resolve it yet" not in PACING_BY_PHASE["rising tension"]
    assert "resolve" in pacing_note([], {"pacing": "rising tension"})
    assert _scope(160).startswith("Short turn") and _scope(350).startswith("Medium") and _scope(800).startswith("Long")
