"""v1.1 memory and thinking: belief/fact separation, corrections, world relevance, title matching."""
import asyncio
import json

from app.adapters.ollama_adapter import THINK_BUDGET, OllamaAdapter
from app.generation import think_kwargs, wants_thinking
from app.memory import _character_key, _match_character, apply_state_update, relevant_state
from app.models import Character
from app.prompting import state_section


def test_facts_change_and_beliefs_stay_separate():
    state = apply_state_update({}, {"facts_add": ["The cobalt key is in the desk drawer"],
                                     "beliefs_add": ["Mara believes the ferryman is a smuggler (unconfirmed)"],
                                     "conditions_add": ["Your left hand is burned"]})
    assert state["facts"] == ["The cobalt key is in the desk drawer"]
    state = apply_state_update(state, {"facts_remove": [1], "facts_add": ["Oswin took the cobalt key to the harbour"],
                                       "beliefs_remove": ["Mara believes the ferryman is a smuggler (unconfirmed)"],
                                       "conditions_remove": ["Your left hand is burned"]})
    assert state["facts"] == ["Oswin took the cobalt key to the harbour"]
    assert state["beliefs"] == [] and state["conditions"] == []
    # An outdated fact is not restored by a later unrelated update.
    state = apply_state_update(state, {"scene": "Dawn breaks."})
    assert state["facts"] == ["Oswin took the cobalt key to the harbour"]


def test_unconfirmed_material_is_labelled_in_the_prompt():
    text = state_section({"facts": ["The bridge is out"], "beliefs": ["Ilse thinks the duke lied"],
                          "places": {"Saltmere": "fishing town, harbour flooded"}})
    assert "Established facts:\n- The bridge is out" in text
    assert "Unconfirmed (rumours, guesses, beliefs — not facts):\n- Ilse thinks the duke lied" in text
    assert "Saltmere — fishing town, harbour flooded" in text


def test_world_detail_is_selected_by_relevance():
    state = {"location": "Saltmere harbour", "present": ["Tobin"],
             "places": {"Saltmere": "flooded town", "Duskhollow": "ruined keep far north"},
             "factions": {"Harbour Guild": "controls the docks", "Iron Choir": "northern cult"},
             "goals": {"Tobin": "wants to reach the reef", "Ilse": "hunts the duke"},
             "whereabouts": {"Ilse": "sailed to Duskhollow", "Oswin": "in prison"}}
    picked = relevant_state(state, "Tobin points at the Guild warehouse. You remember Ilse's warning.")
    assert set(picked["places"]) == {"Saltmere"}
    assert set(picked["factions"]) == {"Harbour Guild"}
    assert set(picked["goals"]) == {"Tobin", "Ilse"}
    assert set(picked["whereabouts"]) == {"Ilse"}
    assert set(state["places"]) == {"Saltmere", "Duskhollow"}  # stored state is untouched


def test_titles_do_not_create_duplicate_characters():
    kara = Character(name="Kara Voss", card_extra=None)
    assert _character_key("Captain Kara Voss") == _character_key("Kara Voss")
    assert _match_character("Captain Kara Voss", [kara]) is kara
    assert _match_character("Lady Mira", [kara]) is None


def test_thinking_policy():
    assert not wants_thinking("auto", "narration")
    assert not wants_thinking("auto", "ask", "What colour is her shirt?")
    assert wants_thinking("auto", "ask", "Why is Ilse avoiding me? Compare what she promised earlier.")
    assert wants_thinking("auto", "memory_merge")
    assert wants_thinking("on", "narration") and not wants_thinking("off", "ask", "why?")

    class Plain:
        pass
    assert think_kwargs(Plain(), True) == {} and think_kwargs(OllamaAdapter(), True) == {"think": True}


def test_reasoning_has_its_own_budget():
    adapter = OllamaAdapter()
    fast = adapter._payload([], "m", 0.9, 0.95, 160, 8192, stream=True)
    deep = adapter._payload([], "m", 0.9, 0.95, 160, 8192, stream=True, think=True)
    assert fast["think"] is False and fast["options"]["num_predict"] == 160
    assert deep["think"] is True and deep["options"]["num_predict"] == 160 + THINK_BUDGET


def test_visible_budget_enforced_while_thinking(monkeypatch):
    adapter = OllamaAdapter()

    class Resp:
        async def aiter_lines(self):
            yield json.dumps({"message": {"thinking": "plan plan plan", "content": ""}})
            for i in range(10):
                yield json.dumps({"message": {"content": f"w{i} "}})
            yield json.dumps({"done": True, "done_reason": "stop", "eval_count": 400})

        async def aclose(self):
            pass

    async def post(client, payload):
        return Resp()

    monkeypatch.setattr(adapter, "_post", post)

    async def run():
        return [e async for e in adapter.chat_events([{"role": "user", "content": "x"}], "m", max_tokens=4, think=True)]

    events = asyncio.run(run())
    text = "".join(e.text for e in events)
    assert text == "w0 w1 w2 w3 " and "plan" not in text
    assert events[-1].done and events[-1].finish_reason == "length" and events[-1].output_tokens == 4
