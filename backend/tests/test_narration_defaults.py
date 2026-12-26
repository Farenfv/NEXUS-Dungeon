"""Default budgets through real creation/import paths; isolated test DB only."""
import json

import pytest
from sqlalchemy import create_engine, text

from app.models import Adventure
from app.prompting import instructions
from app.schemas import AdventureCreate
from tests.test_story import new_adv, sse


def test_narrator_fallback_parity_preserves_120k_memory_and_explicit_models(client, fake, monkeypatch):
    from app import generation
    from unittest.mock import AsyncMock

    # Independent exact identifiers: an accidental ID change must fail this test.
    source = 'hf.co/bartowski/TheDrummer_Orion-26B-A4B-v1.1-GGUF:IQ4_XS'
    alias = 'nexus-orion-story:latest'
    mero = 'hf.co/llmfan46/G4-MeroMero-26B-A4B-it-uncensored-heretic-GGUF:Q4_K_M'
    fake.list_models = AsyncMock(return_value=[source, alias, mero])
    fake.reply_text = 'Nia pauses by the desk.'
    recorded = []
    orig = fake.chat_stream
    async def capture(messages, model, temperature, top_p, max_tokens, num_ctx):
        recorded.append((messages, model, temperature, top_p, max_tokens, num_ctx))
        async for text in orig(messages, model, temperature, top_p, max_tokens, num_ctx):
            yield text
    fake.chat_stream = capture

    assert client.put('/api/settings', json={'default_model': ''}).status_code == 200
    comparison = []
    for installed in (False, True):
        if installed:
            monkeypatch.setenv('NEXUS_INSTALLED_CONTEXT', '122880')
        else:
            monkeypatch.delenv('NEXUS_INSTALLED_CONTEXT', raising=False)
        story = client.post('/api/adventures', json={'title': 'Parity fixture', 'opening': 'Nia sets a cobalt key on the desk.'}).json()
        assert story['context_tokens'] == 122880
        path = '/api/adventures/' + story['id']
        assert client.patch(path, json={'temperature': 0.65, 'max_tokens': 140, 'track_state': False,
                                      'auto_summarize': False, 'system_prompt': 'Describe the room plainly.'}).status_code == 200
        sent = sse(client.post(path + '/actions', json={'action_type': 'do', 'content': 'Inspect the key.'}))[-1]
        assert sent['type'] == 'done'
        messages, model, temperature, _, budget, context = recorded[-1]
        assert (model, temperature, budget, context) == (alias, 0.65, 140, 122880)
        assert any('Describe the room plainly.' in msg['content'] for msg in messages if msg['role'] == 'system')
        assert any('Nia sets a cobalt key on the desk.' in msg['content'] for msg in messages[:-1])
        assert 'Attempt: You inspect the key.' in messages[-1]['content']
        assert client.get(path).json()['context_tokens'] == 122880
        first_turn = recorded[-1]
        head = sent['message_id']
        saved = client.post(path + '/canon', json={'head_id': head, 'passage_id': head, 'text': 'The cobalt key stays on the desk.'})
        assert saved.status_code == 201
        assert sse(client.post(path + '/actions', json={'action_type': 'do', 'content': 'Look around.'}))[-1]['type'] == 'done'
        assert any('The cobalt key stays on the desk.' in msg['content'] for msg in recorded[-1][0])
        comparison.append((first_turn, recorded[-1]))

    assert comparison[0] == comparison[1]

    assert client.put('/api/settings', json={'default_model': mero}).status_code == 200
    try:
        assert client.portal.call(generation.resolve_model, None, Adventure(model_name='')) == mero
        assert client.portal.call(generation.resolve_model, None, Adventure(model_name=source)) == source
        assert client.portal.call(generation.resolve_model, alias, Adventure(model_name=source)) == alias
    finally:
        client.put('/api/settings', json={'default_model': ''})


@pytest.mark.parametrize("path", ["create", "schema", "model", "database", "legacy_database", "scenario", "import", "prompt"])
def test_new_story_budget_defaults_to_160(client, path):
    if path == "create":
        result = client.post("/api/adventures", json={"title": "Default"}).json()["max_tokens"]
    elif path == "schema":
        result = AdventureCreate().model_dump().get("max_tokens")
    elif path == "model":
        result = Adventure.__table__.c.max_tokens.default.arg
    elif path == "database":
        from app.db import SessionLocal

        async def check():
            async with SessionLocal() as session:
                rows = (await session.execute(text("PRAGMA table_info(adventures)"))).all()
                return next(row[4] for row in rows if row[1] == "max_tokens")
        result = client.portal.call(check)
    elif path == "legacy_database":
        from app.db import _add_columns
        # Exercise the same additive migration helper, without a user database.
        from app import db
        captured = {}
        original = db._add_columns
        def capture(conn, table, cols):
            if table == "adventures":
                captured.update(cols)
        # Extract migration DDL by executing it against an inert capture seam.
        from unittest.mock import patch
        with patch.object(db, "_add_columns", capture), patch.object(db, "_setup_fts"):
            engine = create_engine("sqlite://")
            with engine.begin() as conn:
                conn.execute(text("CREATE TABLE adventures (id TEXT, head_id TEXT)"))
                db._m1_phases_1_to_4(conn)
                _add_columns(conn, "adventures", {"max_tokens": captured["max_tokens"]})
                conn.execute(text("INSERT INTO adventures (id) VALUES ('new')"))
                result = conn.execute(text("SELECT max_tokens FROM adventures")).scalar()
            engine.dispose()
    elif path == "scenario":
        result = client.post("/api/scenarios/builtin-tea-house/start", json={}).json()["max_tokens"]
    elif path == "import":
        bundle = {"format": "nexus-adventure", "adventure": {"title": "Old archive without a budget"}}
        response = client.post("/api/adventures/import", files={"file": ("story.json", json.dumps(bundle), "application/json")})
        assert response.status_code == 200, response.text
        result = response.json()["max_tokens"]
    else:
        adv = Adventure(mode="adventure", system_prompt="", max_tokens=None)
        assert "160 tokens" in instructions(adv)
        return
    assert str(result).strip("'\"") == "160"


def test_explicit_create_budget_is_not_ignored(client):
    response = client.post("/api/adventures", json={"title": "Explicit", "max_tokens": 250})
    assert response.status_code == 200
    assert response.json()["max_tokens"] == 250


def test_existing_and_imported_explicit_budget_survives(client, fake):
    aid = new_adv(client)
    client.patch(f"/api/adventures/{aid}", json={"max_tokens": 350, "track_state": False, "auto_summarize": False})
    result = sse(client.post(f"/api/adventures/{aid}/actions", json={"action_type": "continue"}))[-1]
    assert result["max_tokens"] == 350
    exported = client.get(f"/api/adventures/{aid}/export?format=json")
    imported = client.post("/api/adventures/import", files={"file": ("story.json", exported.content, "application/json")}).json()
    assert imported["max_tokens"] == 350
    assert client.post(f"/api/adventures/{aid}/fork").json()["max_tokens"] == 350
    assert client.get(f"/api/adventures/{aid}").json()["max_tokens"] == 350


def test_default_migration_preserves_every_explicit_budget_including_the_old_default():
    from app import db
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE adventures (id TEXT, max_tokens INTEGER)"))
        conn.execute(text("INSERT INTO adventures VALUES ('old', 350), ('none', NULL), ('short', 90), ('long', 700), ('new', 160)"))
        db._m4_reading_length_default(conn)
        rows = dict(conn.execute(text("SELECT id, max_tokens FROM adventures")).all())
    engine.dispose()
    assert rows == {"old": 350, "none": 160, "short": 90, "long": 700, "new": 160}
    # Migrations are append-only: v4 stays at index 3 even after later versions
    # (v5 co-op/mechanics) are added.
    assert db.MIGRATIONS[3] is db._m4_reading_length_default
    assert db.SCHEMA_VERSION == len(db.MIGRATIONS) >= 4
