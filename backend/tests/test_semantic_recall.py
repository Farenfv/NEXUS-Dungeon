"""Synthetic-only CPU model and disposable SQLite semantic recall contracts."""
import asyncio
import importlib
import importlib.util
import time
import pytest

from tests.test_recall_hardening import NO_MODEL_STATUS, add_messages, database_case, needs_semantic_model


def semantic_api():
    assert importlib.util.find_spec("app.semantic_recall") is not None, "real CPU semantic recall is missing"
    return importlib.import_module("app.semantic_recall")


@needs_semantic_model
def test_real_cpu_nonoverlap_paraphrase_retrieval(tmp_path):
    async def case(session):
        api = semantic_api()
        engine = api.SemanticEngine(cache_dir=tmp_path)
        passage = "The prisoner slipped through a concealed tunnel beneath her cell."
        query = "How did she escape captivity?"
        assert set(query.lower().strip("?").split()).isdisjoint(passage.lower().strip(".").split())
        await add_messages(session,
            ("escape", "adventure", passage),
            ("bread", "adventure", "A baker prepared cinnamon pastries beside an oven."),
            ("rain", "adventure", "Thunder rolled across dark clouds above distant mountains."))
        from app.recall import recall_with_evidence as lexical
        eligible = {"escape": 0, "bread": 1, "rain": 2}
        assert await lexical(session, "adventure", [query], eligible, 3) == []
        started = time.monotonic()
        diagnostics = {}
        hits = await api.recall_with_evidence(session, "adventure", [query], eligible, 1,
                                               engine=engine, diagnostics=diagnostics)
        assert time.monotonic() - started < 60
        assert [h.source_message_id for h in hits] == ["escape"]
        evidence = hits[0].as_dict()
        assert evidence["retrieval_mode"] == "semantic_cpu_onnx"
        assert evidence["authority"] == "historical_evidence"
        assert "current canon" in evidence["caveat"]
        assert evidence["score_method"] == "cosine_l2_normalized_mean_pooling"
        assert 0.25 < evidence["semantic_score"] <= 1.0
        assert evidence["model_revision"] == api.MODEL_REVISION
        assert diagnostics["providers"] == ["CPUExecutionProvider"]
    asyncio.run(database_case(case))


@needs_semantic_model
def test_memory_facade_adds_real_semantics_retains_aliases_and_never_rewrites_canon(tmp_path, monkeypatch):
    from copy import deepcopy
    from app import memory
    from app.models import Character
    async def case(session):
        api = semantic_api()
        engine = api.SemanticEngine(cache_dir=tmp_path)
        monkeypatch.setattr(api, "get_engine", lambda: engine, raising=False)
        rows = await add_messages(session,
            ("alias", "adventure", "Ash waited at the lighthouse."),
            ("escape", "adventure", "The prisoner slipped through a concealed tunnel beneath her cell."))
        character = Character(adventure_id="adventure", name="Aster Vale",
                              card_extra={"extensions": {"nexus": {"aliases": ["Ash"]}}})
        state = {"location": "New City", "facts": ["The lighthouse is now demolished."]}
        before = deepcopy(state)
        eligible = {"alias": 0, "escape": 1}
        hits = await memory.recall(session, "adventure", ["How did she escape captivity?"], eligible, 2)
        assert [m.id for m in hits] == ["escape"], "memory facade still only calls lexical recall"
        evidence = await api.hybrid_recall_with_evidence(session, "adventure",
            ["Find Aster Vale", "How did she escape captivity?"], eligible, 2,
            characters=[character], state=state)
        assert evidence[0].source_message_id == "alias"
        assert "Ash" in evidence[0].as_dict()["aliases"]
        assert evidence[0].as_dict()["ranking_method"] == "lexical_guarded_rrf_k60"
        assert state == before
        assert rows[0].content == "Ash waited at the lighthouse."
        assert all(e.as_dict()["authority"] == "historical_evidence" for e in evidence)
    asyncio.run(database_case(case))


def test_missing_model_is_honest_offline_lexical_fallback(tmp_path, monkeypatch):
    async def case(session):
        api = semantic_api()
        engine = api.SemanticEngine(model_dir=tmp_path / "missing", cache_dir=tmp_path / "vectors")
        await add_messages(session, ("source", "adventure", "Vaelrith held the obsidian key."))
        import socket
        def forbidden(*args, **kwargs):
            raise AssertionError("request-time network is forbidden")
        monkeypatch.setattr(socket.socket, "connect", forbidden)
        monkeypatch.setattr(socket, "getaddrinfo", forbidden)
        diagnostics = {}
        hits = await api.hybrid_recall_with_evidence(session, "adventure", ["Vaelrith key"],
            {"source": 0}, 2, engine=engine, diagnostics=diagnostics)
        assert [h.source_message_id for h in hits] == ["source"]
        assert diagnostics["status"] == NO_MODEL_STATUS
        assert diagnostics["recall_mode"] == "lexical_alias_concept"
        assert hits[0].as_dict()["retrieval_mode"] == "lexical_alias_concept"
        assert not (tmp_path / "vectors").exists()
    asyncio.run(database_case(case))


@pytest.mark.parametrize("missing", [pytest.param(False, marks=needs_semantic_model), True])
def test_context_report_uses_real_recall_and_discloses_model_state(tmp_path, monkeypatch, missing):
    from app import memory, settings
    from app.models import Adventure
    async def no_setting(*args, **kwargs):
        return False
    monkeypatch.setattr(settings, "get_setting", no_setting)
    async def case(session):
        api = semantic_api()
        engine = api.SemanticEngine(model_dir=tmp_path / "missing" if missing else None, cache_dir=tmp_path)
        monkeypatch.setattr(api, "get_engine", lambda: engine)
        rows = await add_messages(session,
            ("escape", "adventure", "The prisoner slipped through a concealed tunnel beneath her cell."),
            *((f"noise-{n}", "adventure", "A baker prepared cinnamon pastries beside an oven. " * 45) for n in range(8)),
            ("query", "adventure", "How did she escape captivity?"))
        rows[-1].role = "user"
        adv = await session.get(Adventure, "adventure")
        adv.context_tokens, adv.max_tokens = 4096, 160
        ctx = await memory.build_context(session, adv, rows, [], [])
        report = ctx.report
        assert any("Semantic recall diagnostic:" in warning for warning in report.warnings)
        if missing:
            assert report.recall_mode == "lexical_alias_concept"
            assert any(NO_MODEL_STATUS in warning for warning in report.warnings)
        else:
            assert report.recall_mode == "lexical_alias_concept+semantic_cpu_onnx"
            assert any(e["source_message_id"] == "escape" and e.get("semantic_score", 0) > 0.25
                       for e in report.recall_evidence)
            assert any("Historical" in m["content"] or "historical" in m["content"] for m in ctx.messages)
        assert report.used <= report.budget
    asyncio.run(database_case(case))


@pytest.mark.parametrize("passage,query", [
    ("La médica vendó cuidadosamente la herida del soldado.", "Who treated the injured warrior?"),
    ("پزشک زخم سرباز را با پارچه بست.", "Who bandaged the wounded soldier?"),
])
@needs_semantic_model
def test_real_multilingual_unicode_semantics(tmp_path, passage, query):
    async def case(session):
        api = semantic_api()
        await add_messages(session, ("care", "adventure", passage),
                           ("noise", "adventure", "A merchant counted coins in a market."))
        hits = await api.recall_with_evidence(session, "adventure", [query], {"care": 0, "noise": 1}, 1,
                                               engine=api.SemanticEngine(cache_dir=tmp_path))
        assert [h.source_message_id for h in hits] == ["care"]
    asyncio.run(database_case(case))


@needs_semantic_model
def test_model_revision_change_and_corrupt_vector_rebuild(tmp_path, monkeypatch):
    api = semantic_api()
    import sqlite3
    engine = api.SemanticEngine(cache_dir=tmp_path)
    engine.vectors(["A synthetic escape tunnel."], {})
    with sqlite3.connect(tmp_path / "vectors.sqlite3") as db:
        db.execute("UPDATE vectors SET vector=?", (b"broken",))
    diagnostics = {}
    engine.vectors(["A synthetic escape tunnel."], diagnostics)
    assert diagnostics["cache_hits"] == 0 and diagnostics["embedded_passages"] == 1
    monkeypatch.setattr(api, "MODEL_REVISION", "test-only-different-revision")
    changed = api.SemanticEngine(model_dir=engine.model_dir, cache_dir=tmp_path)
    diagnostics = {}
    changed.vectors(["A synthetic escape tunnel."], diagnostics)
    assert diagnostics["cache_hits"] == 0 and diagnostics["embedded_passages"] == 1
    assert changed.model_key != engine.model_key


def _story_filler(n, seed=7):
    import random
    rng = random.Random(seed)
    who = ["The innkeeper", "Old Bren", "A hooded stranger", "The captain", "Lysa", "The blacksmith"]
    did = ["argued about the price of", "sang a long ballad about", "complained loudly about",
           "wrote a letter describing", "traded spices for", "poured ale and gossiped about"]
    what = ["the harvest festival", "the northern war", "a stolen horse", "the rising grain tax",
            "a wedding in the valley", "wolves in the forest", "a broken bridge", "the autumn storms"]
    where = ["at the market", "in the tavern", "by the mill", "near the temple steps", "at the docks"]
    return [f"{rng.choice(who)} {rng.choice(did)} {rng.choice(what)} {rng.choice(where)}." for _ in range(n)]


@needs_semantic_model
def test_recall_scopes_full_long_history_not_a_recent_window(tmp_path, monkeypatch):
    """Long-term memory must search old history: all eligible rows (bounded) are candidates."""
    async def case(session):
        api = semantic_api()
        from app.recall import recall_with_evidence as lexical
        n = 400
        texts = _story_filler(n)
        texts[3] = "Mara hid the brass compass beneath the loose floorboard in the lighthouse kitchen."
        await add_messages(session, *((f"m-{i:04d}", "adventure", t) for i, t in enumerate(texts)))
        engine = api.SemanticEngine(cache_dir=tmp_path)
        eligible = {f"m-{i:04d}": i for i in range(n)}
        paraphrase = "Where did she stash the navigation instrument?"
        assert await lexical(session, "adventure", [paraphrase], eligible, 12) == []
        diagnostics = {}
        await api.recall_with_evidence(session, "adventure", [paraphrase], eligible, 12,
                                       engine=engine, diagnostics=diagnostics)
        assert diagnostics["candidates"] == n, "candidates must cover the whole eligible history"
        assert diagnostics["eligible_passages"] == n
        assert "candidate_window_capped" not in diagnostics.get("warnings", [])
        assert diagnostics["ranked_passages"] + diagnostics["unembedded_passages"] == n
        if diagnostics["unembedded_passages"]:
            assert "cold_cache_partial" in diagnostics["warnings"]
            assert 0 <= diagnostics["coverage"] < 1
        for _ in range(30):  # request-time budget grows coverage every turn
            if not diagnostics.get("unembedded_passages"):
                break
            diagnostics = {}
            await api.recall_with_evidence(session, "adventure", [paraphrase], eligible, 12,
                                           engine=engine, diagnostics=diagnostics)
        assert diagnostics["unembedded_passages"] == 0 and diagnostics["coverage"] == 1.0
        hits = await api.recall_with_evidence(session, "adventure", [paraphrase], eligible, 12, engine=engine)
        ids = [h.source_message_id for h in hits]
        # Zero-overlap paraphrase: lexical finds nothing; semantic surfaces the oldest fact
        # (measured rank, not necessarily first: this small model is weak on abstractions).
        assert "m-0003" in ids[:8], ids
        hits = await api.recall_with_evidence(session, "adventure", ["What did Mara conceal under the kitchen floor?"],
                                              eligible, 12, engine=engine)
        assert hits[0].source_message_id == "m-0003"
    asyncio.run(database_case(case))


def test_scope_bound_is_explicit_and_disclosed(tmp_path, monkeypatch):
    async def case(session):
        api = semantic_api()
        monkeypatch.setattr(api, "MAX_SCOPE_PASSAGES", 50)
        await add_messages(session, *((f"m-{n:04d}", "adventure", f"Synthetic memory {n}.") for n in range(80)))
        diagnostics = {}
        await api.recall_with_evidence(session, "adventure", ["memory"], {f"m-{n:04d}": n for n in range(80)}, 5,
                                       engine=api.SemanticEngine(cache_dir=tmp_path), diagnostics=diagnostics)
        assert diagnostics["candidates"] == 50 and diagnostics["eligible_passages"] == 80
        assert "candidate_window_capped" in diagnostics["warnings"]
    asyncio.run(database_case(case))


@needs_semantic_model
def test_warm_adventure_backfills_on_cpu_without_blocking_and_is_scoped(tmp_path):
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from app.models import Adventure, Base, Message
    api = semantic_api()
    async def run():
        db = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "warm.db").replace("\\", "/"))
        try:
            async with db.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(db, expire_on_commit=False, class_=AsyncSession)
            async with factory() as session:
                session.add_all([Adventure(id="adventure"), Adventure(id="other")])
                await session.flush()
                session.add_all([Message(id=f"w-{n}", adventure_id="adventure", role="ai", seq=n,
                                         content=f"Warm synthetic passage {n} about a river crossing.") for n in range(60)])
                session.add(Message(id="foreign", adventure_id="other", role="ai", content="Foreign text."))
                await session.commit()
            engine = api.SemanticEngine(cache_dir=tmp_path / "vectors")
            result = await api.warm_adventure("adventure", session_factory=factory, engine=engine, budget_s=120)
            assert result["status"] == "complete", result
            assert result["passages"] == 60 and result["unembedded_passages"] == 0
            assert result["providers"] == ["CPUExecutionProvider"]
            again = await api.warm_adventure("adventure", session_factory=factory, engine=engine, budget_s=120)
            assert again["embedded_passages"] == 0 and again["cache_hits"] == 60
            async with factory() as session:
                diagnostics = {}
                await api.recall_with_evidence(session, "adventure", ["river crossing"],
                    {f"w-{n}": n for n in range(60)}, 3, engine=engine, diagnostics=diagnostics)
                assert diagnostics["embedded_passages"] == 0 and diagnostics["coverage"] == 1.0
        finally:
            await db.dispose()
    asyncio.run(run())


def test_warm_is_skipped_honestly_without_model(tmp_path):
    api = semantic_api()
    engine = api.SemanticEngine(model_dir=tmp_path / "missing", cache_dir=tmp_path / "vectors")
    result = asyncio.run(api.warm_adventure("adventure", session_factory=None, engine=engine))
    assert result["status"] == "model_missing"
    assert not (tmp_path / "vectors").exists()


def test_setup_is_explicit_pinned_and_runtime_status_is_standalone(tmp_path):
    api = semantic_api()
    called = []
    def no_network(*args, **kwargs):
        called.append(args)
        raise OSError("synthetic offline setup failure")
    status = api.inspect_model(tmp_path)
    assert status["status"] == "model_missing" and status["model_revision"] == api.MODEL_REVISION
    with pytest.raises(OSError, match="synthetic offline"):
        api.setup_model(tmp_path, opener=no_network)
    assert called and api.MODEL_REVISION in called[0][0]
    assert not list(tmp_path.glob("*.onnx"))


def test_inspect_cli_is_offline_and_cannot_import_story_storage(tmp_path):
    import json
    import os
    import subprocess
    import sys
    script = '''
import importlib.abc, runpy, socket, sys
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname in {"app.db", "app.models", "app.main", "torch", "onnxruntime"}:
            raise AssertionError("forbidden import: " + fullname)
sys.meta_path.insert(0, Block())
def forbidden(*args, **kwargs):
    raise AssertionError("network forbidden")
socket.socket.connect = forbidden
socket.getaddrinfo = forbidden
sys.argv = ["semantic_recall", "--inspect"]
runpy.run_module("app.semantic_recall", run_name="__main__")
'''
    env = dict(os.environ, NEXUS_SEMANTIC_MODEL_DIR=str(tmp_path / "missing"),
               NEXUS_DB_PATH=str(tmp_path / "must-not-exist.db"))
    result = subprocess.run([sys.executable, "-E", "-c", script], env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip(), "standalone inspector CLI produced no diagnostic"
    assert json.loads(result.stdout)["status"] == "model_missing"
    assert not (tmp_path / "must-not-exist.db").exists()


@needs_semantic_model
def test_rebuildable_vectors_reused_unicode_normalized_and_edit_invalidated(tmp_path):
    api = semantic_api()
    engine = api.SemanticEngine(cache_dir=tmp_path)
    first = engine.vectors(["Cafe\u0301 beside a river.", "A hidden tunnel."], {})
    diagnostics = {}
    again = engine.vectors(["Café beside a river.", "A hidden tunnel."], diagnostics)
    import numpy as np
    assert np.allclose(first, again)
    assert diagnostics["cache_hits"] == 2 and diagnostics["embedded_passages"] == 0
    edited = {}
    engine.vectors(["Café above a mountain.", "A hidden tunnel."], edited)
    assert edited["cache_hits"] == 1 and edited["embedded_passages"] == 1
    # A fresh engine proves disk reuse, not a process-only memo.
    fresh = api.SemanticEngine(cache_dir=tmp_path)
    persisted = {}
    assert np.allclose(fresh.vectors(["Café beside a river."], persisted)[0], first[0])
    assert persisted["cache_hits"] == 1
    # Only hashes, model identity and float vectors persist; no private text/IDs.
    assert b"river" not in (tmp_path / "vectors.sqlite3").read_bytes()
    assert b"hidden tunnel" not in (tmp_path / "vectors.sqlite3").read_bytes()


@needs_semantic_model
def test_cold_cache_embedding_is_wall_time_bounded_and_storage_is_pruned(tmp_path, monkeypatch):
    api = semantic_api()
    engine = api.SemanticEngine(cache_dir=tmp_path)
    texts = [f"A unique synthetic memory number {n}." for n in range(200)]
    diagnostics = {}
    # A zero budget still makes progress (one batch) so coverage always grows.
    vectors = engine.vectors(texts, diagnostics, budget_s=0)
    assert len(vectors) == 200, "vectors() must not silently truncate the candidate list"
    assert diagnostics["embedded_passages"] == api.BATCH_SIZE
    assert sum(v is not None for v in vectors) == api.BATCH_SIZE
    assert diagnostics["unembedded_passages"] == 200 - api.BATCH_SIZE
    assert "cold_cache_partial" in diagnostics["warnings"]
    # Interleaved order: the oldest and newest passages are embedded first.
    assert vectors[0] is not None and vectors[-1] is not None
    # A generous budget embeds everything, still bounded by MAX_NEW_PASSAGES per call.
    monkeypatch.setattr(api, "MAX_NEW_PASSAGES", 64)
    more = {}
    engine.vectors(texts, more, budget_s=600)
    assert more["embedded_passages"] == 64
    # Enforce a tiny disk cap to exercise actual pruning without a large fixture.
    monkeypatch.setattr(api, "MAX_CACHE_ENTRIES", 8)
    engine.vectors([f"Another synthetic memory {n}" for n in range(16)], {})
    import sqlite3
    with sqlite3.connect(tmp_path / "vectors.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM vectors").fetchone()[0] <= 8


@needs_semantic_model
def test_scope_branch_deleted_and_foreign_before_ranking(tmp_path):
    async def case(session):
        api = semantic_api()
        engine = api.SemanticEngine(cache_dir=tmp_path)
        rows = await add_messages(session,
            ("keep", "adventure", "The prisoner slipped through a concealed tunnel beneath her cell."),
            ("deleted", "adventure", "She escaped captivity."),
            ("foreign", "other", "She escaped captivity."),
            *((f"sibling-{n}", "adventure", "She escaped captivity.") for n in range(110)))
        eligible = {"keep": 0, "deleted": 200, "foreign": 201, "ghost": 202}
        # Populate vectors while the row exists, then delete authoritative data.
        await api.recall_with_evidence(session, "adventure", ["How did she escape captivity?"],
                                      eligible, 10, engine=engine)
        await session.delete(rows[1])
        await session.flush()
        diagnostics = {}
        hits = await api.recall_with_evidence(session, "adventure", ["How did she escape captivity?"],
                                              eligible, 10, engine=engine, diagnostics=diagnostics)
        assert [h.source_message_id for h in hits] == ["keep"]
        assert diagnostics["candidates"] == 1
        # After editing, a matching old cached vector must never become evidence.
        rows[0].content = "A baker prepared cinnamon pastries beside an oven."
        await session.flush()
        assert await api.recall_with_evidence(session, "adventure", ["How did she escape captivity?"],
                                             eligible, 10, engine=engine) == []
    asyncio.run(database_case(case))


def test_post_turn_hook_schedules_cpu_warm_without_blocking_or_gpu(monkeypatch):
    from app import memory
    monkeypatch.setenv("NEXUS_SEMANTIC_WARM", "1")
    api = semantic_api()
    calls = []
    async def fake_warm(adventure_id, **kwargs):
        calls.append(adventure_id)
        if len(calls) == 1:  # a turn saved WHILE warming requests exactly one rerun
            assert memory.schedule_semantic_warm(adventure_id) is True
            assert memory.schedule_semantic_warm(adventure_id) is True
        await asyncio.sleep(0.05)
        return {"status": "complete"}
    async def fake_update(adventure_id):
        memory._pending[adventure_id] = max(0, memory._pending.get(adventure_id, 1) - 1)
    monkeypatch.setattr(api, "warm_adventure", fake_warm)
    monkeypatch.setattr(api, "model_files_present", lambda *a, **k: True)
    monkeypatch.setattr(memory, "_run_update", fake_update)
    monkeypatch.setattr(memory, "SEMANTIC_WARM_DELAY_S", 0)
    async def run():
        memory.schedule_update("adventure")
        memory.schedule_update("adventure")  # before warming starts: coalesced into the same run
        await memory.wait_idle()  # generation-side idle does not wait for warming
        await memory.wait_semantic_idle()
    asyncio.run(run())
    assert calls == ["adventure", "adventure"]
    monkeypatch.setenv("NEXUS_SEMANTIC_WARM", "0")
    async def disabled():
        return memory.schedule_semantic_warm("adventure")
    assert asyncio.run(disabled()) is False
    monkeypatch.delenv("NEXUS_SEMANTIC_WARM")
    monkeypatch.setattr(api, "model_files_present", lambda *a, **k: False)
    assert asyncio.run(disabled()) is False
