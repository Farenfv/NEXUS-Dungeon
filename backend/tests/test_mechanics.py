"""Real isolated QuickJS mechanics; disposable API fixtures, fake narrator only."""
import asyncio
import importlib
import importlib.util
import pytest
import time


@pytest.mark.parametrize("source, error", [
    ("while(true) {}", "interrupted|timeout"),
    ("const modifier = ( =>", "SyntaxError"),
    ("state.bytes = new ArrayBuffer(64 * 1024 * 1024)", "memory|allocation|out of"),
    ("text = 'x'.repeat(140000)", "oversized"),
    ("state.big = 'x'.repeat(70000)", "oversized"),
    ("for(let i=0;i<70;i++) notify('x')", "Notification limit"),
])
def test_runtime_failures_are_bounded_and_clear(source, error):
    mechanics = runtime()
    start = time.monotonic()
    with pytest.raises(mechanics.MechanicsError, match=error):
        asyncio.run(mechanics.execute(source, phase="input", text="keep", state={}, seed="safe"))
    assert time.monotonic() - start < 3


def test_guest_has_no_host_escape_primitives():
    mechanics = runtime()
    source = '''const modifier = () => ({text: JSON.stringify([
      typeof process, typeof require, typeof fetch, typeof XMLHttpRequest,
      typeof WebSocket, typeof std, typeof os, typeof console,
      typeof setTimeout, typeof Date,
      (function(){}).constructor('return typeof process')(),
      typeof globalThis.constructor.constructor('return this')().process
    ])});'''
    result = asyncio.run(mechanics.execute(source, phase="context", text="", state={}, seed="safe"))
    import json
    assert json.loads(result["text"]) == ["undefined"] * 12


def test_async_modifier_is_rejected():
    mechanics = runtime()
    with pytest.raises(mechanics.MechanicsError, match="Async modifiers"):
        asyncio.run(mechanics.execute("const modifier = async text => ({text})", phase="input", text="", state={}, seed="x"))


def test_cancelling_runtime_reaps_actual_child(monkeypatch):
    mechanics = runtime()
    original = asyncio.create_subprocess_exec
    children = []
    async def tracked(*args, **kwargs):
        process = await original(*args, **kwargs)
        children.append(process)
        return process
    monkeypatch.setattr(asyncio, "create_subprocess_exec", tracked)
    async def run():
        task = asyncio.create_task(mechanics.execute("while(true){}", phase="input", text="", state={}, seed="x"))
        while not children:
            await asyncio.sleep(.001)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert children[0].returncode is not None
    asyncio.run(run())


@pytest.fixture()
def mechanics_client(client):
    assert importlib.util.find_spec("app.routers.mechanics") is not None, "Missing opt-in mechanics API"
    from app.routers.mechanics import router
    if not any(getattr(route, "path", "") == "/api/adventures/{adventure_id}/mechanics" for route in client.app.routes):
        client.app.include_router(router, prefix="/api")
    return client


def test_scripts_are_opt_in_edit_disables_and_test_never_commits(mechanics_client):
    client = mechanics_client
    from tests.test_turn_durability import adventure
    aid = adventure(client)
    url = f"/api/adventures/{aid}/mechanics"
    created = client.post(url, json={"name": "Counter", "phase": "output", "source": "state.n=(state.n||0)+1; text += ' changed';"})
    assert created.status_code == 200, created.text
    script = created.json()
    assert script["enabled"] is False
    tested = client.post(url + f"/{script['id']}/test", json={"text": "Original"})
    assert tested.status_code == 200, tested.text
    assert tested.json()["state"] == {"n": 1}
    assert tested.json()["text"] == "Original changed"
    assert client.get(url).json()["state"] == {}
    assert client.patch(url + f"/{script['id']}", json={"enabled": True}).status_code == 422
    assert client.patch(url + f"/{script['id']}", json={"enabled": True, "consent": True}).json()["enabled"] is True
    changed = client.patch(url + f"/{script['id']}", json={"source": "text += ' edited'"}).json()
    assert changed["enabled"] is False
    assert client.delete(url + f"/{script['id']}").status_code == 200
    assert client.get(url).json()["scripts"] == []


def add_script(client, aid, phase, source, *, enabled=True):
    url = f"/api/adventures/{aid}/mechanics"
    response = client.post(url, json={"name": phase + " hook", "phase": phase, "source": source})
    assert response.status_code == 200, response.text
    script = response.json()
    if enabled:
        response = client.patch(url + '/' + script["id"], json={"enabled": True, "consent": True})
        assert response.status_code == 200, response.text
    return script


def test_output_hook_commits_with_turn_keeps_raw_and_replay_never_runs(mechanics_client, fake):
    client = mechanics_client
    from tests.test_turn_durability import adventure
    from tests.test_story import contents, sse
    aid = adventure(client, opening="Start.")
    script = add_script(client, aid, "output", "state.n=(state.n||0)+1; dice('1d6'); notify('done'); text += ' #'+state.n;")
    fake.reply_text = "  Exact raw provider.\\n"
    payload = {"action_type": "do", "content": "look", "request_id": "mechanics-1"}
    first = sse(client.post(f"/api/adventures/{aid}/actions", json=payload))
    assert contents(client, aid)[-1] == fake.reply_text + " #1", "Enabled output modifiers must actually transform canon"
    assert ''.join(e['text'] for e in first if e['type'] == 'token') == contents(client, aid)[-1]
    saved = client.get(f"/api/adventures/{aid}/turns/mechanics-1").json()
    assert saved["result"]["raw_provider_text"] == fake.reply_text
    assert saved["result"]["mechanics"]["state"][script["key"]] == {"n": 1}
    view = client.get(f"/api/adventures/{aid}/mechanics").json()
    assert view["state"][script["key"]] == {"n": 1}
    assert len(view["rolls"]) == 1 and view["notifications"][0]["text"] == "done"
    replay = sse(client.post(f"/api/adventures/{aid}/actions", json=payload))[-1]
    assert replay["replayed"] and len(fake.calls) == 1
    sse(client.post(f"/api/adventures/{aid}/actions", json={"request_id": "mechanics-2"}))
    assert contents(client, aid)[-1].endswith(" #2")
    assert client.get(f"/api/adventures/{aid}/mechanics").json()["state"][script["key"]] == {"n": 2}


def test_input_and_context_hooks_change_dispatch_not_stored_action(mechanics_client, fake):
    client = mechanics_client
    from tests.test_turn_durability import adventure
    from tests.test_story import contents, sse
    aid = adventure(client, opening="Start.")
    input_script = add_script(client, aid, "input", "state.n=(state.n||0)+1; text = 'transformed '+text;")
    context_script = add_script(client, aid, "context", "state.n=(state.n||0)+1; text += '\\nCONTEXT-HOOK';")
    done = sse(client.post(f"/api/adventures/{aid}/actions", json={"action_type": "do", "content": "original action", "request_id": "all-phases"}))[-1]
    prompt = fake.calls[-1]
    assert "transformed original action" in prompt[-1]["content"], "Input hook must change dispatched action"
    assert "CONTEXT-HOOK" in prompt[-1]["content"], "Context hook must change dispatched prompt"
    assert contents(client, aid)[1] == "original action", "Input modifiers must not rewrite stored player prose"
    assert done["mechanics"]["state"][input_script["key"]] == {"n": 1}
    assert done["mechanics"]["state"][context_script["key"]] == {"n": 1}
    assert done["raw_input_text"] == "original action"


@pytest.mark.parametrize("phase", ["input", "context"])
def test_transformed_prompt_still_passes_actual_dispatch_budget_guard(mechanics_client, fake, phase):
    client = mechanics_client
    from tests.test_turn_durability import adventure
    from tests.test_story import contents, sse
    aid = adventure(client, opening="Start.")
    assert client.patch(f"/api/adventures/{aid}", json={"context_tokens": 2048}).json()["context_tokens"] == 2048
    add_script(client, aid, phase, "text += 'required '.repeat(10000)" if phase == "context" else "text = 'required '.repeat(10000)")
    done = sse(client.post(f"/api/adventures/{aid}/actions", json={"action_type": "do", "content": "keep draft"}))[-1]
    assert not fake.calls, "Modifiers must never bypass the final prompt budget guard"
    assert done["status"] == "error"
    assert done["message_id"] is None
    assert contents(client, aid) == ["Start.", "keep draft"]
    assert client.get(f"/api/adventures/{aid}/mechanics").json()["state"] == {}


def test_state_is_branch_aware_across_undo_retry_selection_and_restart(mechanics_client, fake):
    client = mechanics_client
    from tests.test_turn_durability import adventure
    from tests.test_story import sse
    aid = adventure(client, opening="Start.")
    script = add_script(client, aid, "output", "state.n=(state.n||0)+1; state.label=text; text += ' #'+state.n;")
    url = f"/api/adventures/{aid}"
    def state(c=client):
        return c.get(url + '/mechanics').json()['state'].get(script['key'], {})
    fake.reply_text = "First."
    first = sse(client.post(url + '/actions', json={'action_type':'do','content':'left'}))[-1]
    fake.reply_text = "Second."
    sse(client.post(url + '/actions', json={}))
    assert state() == {'n':2,'label':'Second.'}
    client.post(url + '/undo')
    assert state() == {'n':1,'label':'First.'}
    fake.reply_text = "Sibling."
    sibling = sse(client.post(url + '/retry'))[-1]
    assert sibling['message_id'] != first['message_id']
    assert state() == {'n':1,'label':'Sibling.'}, 'Retry must start from its parent, never its rejected sibling'
    client.post(url + '/select', json={'message_id':first['message_id']})
    assert state() == {'n':2,'label':'Second.'}
    with type(client)(client.app) as restarted:
        assert state(restarted) == {'n':2,'label':'Second.'}
    client.post(url + '/undo')
    fake.reply_text = "Other branch."
    sse(client.post(url + '/actions', json={'action_type':'do','content':'right'}))
    assert state() == {'n':2,'label':'Other branch.'}
    client.post(url + '/select', json={'message_id':sibling['message_id']})
    assert state() == {'n':1,'label':'Sibling.'}


@pytest.mark.parametrize('phase', ['input','context','output'])
def test_hook_failure_preserves_action_and_raw_output_without_state(mechanics_client, fake, phase):
    client = mechanics_client
    from tests.test_turn_durability import adventure
    from tests.test_story import contents, sse
    aid = adventure(client, opening="Start.")
    add_script(client, aid, phase, "state.tainted=true; throw new Error('Synthetic modifier failure');")
    fake.reply_text = "Exact preserved output."
    events = sse(client.post(f"/api/adventures/{aid}/actions", json={"action_type":"story","content":"Preserved draft", "request_id":"failed-hook"}))
    done = events[-1]
    assert done['status'] == 'error'
    assert 'Synthetic modifier failure' in done['mechanics_error']
    assert any(e['type']=='error' for e in events)
    expected = ['Start.','Preserved draft'] + ([fake.reply_text] if phase=='output' else [])
    assert contents(client, aid) == expected
    assert done['raw_provider_text'] == (fake.reply_text if phase=='output' else '')
    assert 'mechanics' not in done
    assert client.get(f"/api/adventures/{aid}/mechanics").json()['state'] == {}
    assert len(fake.calls) == (1 if phase=='output' else 0)


def test_cancelled_generation_keeps_raw_partial_but_discards_staged_state(mechanics_client, fake, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from app.adapters.base import ChatEvent
    from tests.test_turn_durability import adventure
    from tests.test_story import contents, sse
    client = mechanics_client
    aid = adventure(client)
    add_script(client, aid, 'input', "state.n=1;")
    add_script(client, aid, 'output', "state.n=1; text='not raw';")
    entered = asyncio.Event()
    async def stalled(*args, **kwargs):
        yield ChatEvent(text=' exact partial ')
        entered.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(fake, 'chat_events', stalled)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(client.post, f'/api/adventures/{aid}/actions', json={'request_id':'cancel-script'})
        client.portal.call(entered.wait)
        assert client.post(f'/api/adventures/{aid}/stop').json()['stopped']
        done = sse(pending.result(timeout=2))[-1]
    assert done['stopped'] and done['status']=='stopped'
    assert done['raw_provider_text']==' exact partial '
    assert contents(client,aid)==[' exact partial ']
    assert client.get(f'/api/adventures/{aid}/mechanics').json()['state']=={}
    assert 'mechanics' not in done


def test_copy_adventure_contract_clones_each_snapshot_without_global_state(mechanics_client, fake):
    mechanics = runtime()
    assert hasattr(mechanics, 'copy_adventure'), 'Fork needs an atomic script/state clone integration helper'
    from app.db import SessionLocal
    from app.models import Adventure, Message
    from app.story import load_tree
    from tests.test_turn_durability import adventure
    from tests.test_story import sse
    client = mechanics_client
    aid = adventure(client, opening='Start.')
    script = add_script(client, aid, 'output', 'state.n=(state.n||0)+1;')
    sse(client.post(f'/api/adventures/{aid}/actions', json={}))
    sse(client.post(f'/api/adventures/{aid}/actions', json={}))
    async def fork_using_contract():
        async with SessionLocal() as session:
            src=await session.get(Adventure,aid)
            path=(await load_tree(session,aid)).path_to(src.head_id)
            dst=Adventure(title='Mechanics fork', track_state=False, auto_summarize=False)
            session.add(dst)
            await session.flush()
            prev=None
            mapping={}
            for msg in path:
                copied=Message(adventure_id=dst.id,parent_id=prev,role=msg.role,action_type=msg.action_type,content=msg.content,seq=msg.seq)
                session.add(copied)
                await session.flush()
                mapping[msg.id]=copied.id
                prev=copied.id
            dst.head_id=prev
            await mechanics.copy_adventure(session,aid,dst.id,mapping)
            await session.commit()
            return dst.id
    fork=client.portal.call(fork_using_contract)
    assert client.get(f'/api/adventures/{fork}/mechanics').json()['state'][script['key']]=={'n':2}
    client.post(f'/api/adventures/{fork}/undo')
    assert client.get(f'/api/adventures/{fork}/mechanics').json()['state'][script['key']]=={'n':1}
    sse(client.post(f'/api/adventures/{fork}/actions',json={}))
    sse(client.post(f'/api/adventures/{fork}/actions',json={}))
    assert client.get(f'/api/adventures/{fork}/mechanics').json()['state'][script['key']]=={'n':3}
    assert client.get(f'/api/adventures/{aid}/mechanics').json()['state'][script['key']]=={'n':2}


def test_imported_modifier_explicit_invocation_runs_exactly_once():
    mechanics = runtime()
    source = "const modifier = text => {state.n=(state.n||0)+1; return {text:text+'!'};}; modifier(text);"
    result = asyncio.run(mechanics.execute(source,phase='input',text='Exact',state={},seed='x'))
    assert result['state']=={'n':1}, 'AI Dungeon-style explicit modifier(text) must not run twice'
    assert result['text']=='Exact!'


def runtime():
    assert importlib.util.find_spec("app.mechanics") is not None, "Missing bounded mechanics runtime"
    return importlib.import_module("app.mechanics")


def test_real_javascript_dice_state_and_modifier_are_deterministic():
    mechanics = runtime()
    source = '''const modifier = (text) => {
      state.visits = (state.visits || 0) + 1;
      const roll = dice("2d6+3");
      changeStat("health", -2, 10);
      notify("Rolled " + roll);
      return {text: text + " [" + roll + "]"};
    };'''
    async def run():
        return await mechanics.execute(source, phase="output", text="Raw.\n", state={}, seed="fixed")
    first, second = asyncio.run(run()), asyncio.run(run())
    assert first == second
    assert first["state"] == {"visits": 1, "stats": {"health": 8}}
    assert first["text"].startswith("Raw.\n [")
    assert 5 <= first["rolls"][0]["total"] <= 15
    assert first["notifications"] == ["Rolled " + str(first["rolls"][0]["total"])]
