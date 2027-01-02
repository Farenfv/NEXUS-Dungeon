"""Local-only CPU semantic evidence. No story text is sent to a service.

The ONNX export is pinned and verified before loading. Runtime never downloads.
Semantic similarity is historical evidence, not a source of current story state.
"""
import asyncio
from contextlib import closing
from functools import lru_cache
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
import unicodedata

MODEL_REPOSITORY = "Xenova/paraphrase-multilingual-MiniLM-L12-v2"
MODEL_REVISION = "2c4055b12046f11709e9df2c122e59ffbdc2f900"
MODEL_FILES = {
    "model_quantized.onnx": ("onnx/model_quantized.onnx", 118308126,
        "66fc00f5f29afcaff34092e1bdd20008ca3918265a82fb9695a551e510cc4ebc"),
    "tokenizer.json": ("tokenizer.json", 17082913,
        "b60b6b43406a48bf3638526314f3d232d97058bc93472ff2de930d43686fa441"),
}
SEMANTIC_MODE = "semantic_cpu_onnx"
SCORE_METHOD = "cosine_l2_normalized_mean_pooling"
# Long-term memory searches the whole eligible (branch-scoped) history, newest
# first, up to this explicit bound; exceeding it is disclosed as a warning.
MAX_SCOPE_PASSAGES = 4000
MAX_CANDIDATES = MAX_SCOPE_PASSAGES  # backwards-compatible name
# Request-time embedding stops after this wall time (always >= one batch so
# coverage grows every turn); the remainder is backfilled by warm_adventure().
EMBED_BUDGET_S = 1.5
MAX_NEW_PASSAGES = 512           # hard per-call ceiling regardless of time budget
WARM_BUDGET_S = 90.0             # one background warm invocation
WARM_CHUNK_S = 1.0               # lock hold per warm chunk (keeps recall responsive)
MAX_CACHE_ENTRIES = 60000        # ~96 MB of float32 vectors, disposable
MAX_RESULTS = 12
MAX_TEXT_CHARS = 4000
MAX_TOKENS = 128
BATCH_SIZE = 4
MIN_SCORE = 0.25
# A bare lexical mention is weak evidence about an event. Require a clear
# semantic lead before letting a different passage displace that mention.
PARAPHRASE_MIN_SCORE = 0.36
PARAPHRASE_MARGIN = 0.08


def model_directory():
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".cache"))) / "NEXUSDungeon"
    return Path(os.environ.get("NEXUS_SEMANTIC_MODEL_DIR", str(base / "models" / "semantic" / MODEL_REVISION)))


def inspect_model(model_dir=None):
    """Dependency-free local integrity inspection; no imports of application DB."""
    directory = Path(model_dir) if model_dir is not None else model_directory()
    files = []
    for name, (_, size, digest) in MODEL_FILES.items():
        path = directory / name
        exists = path.is_file()
        actual_size = path.stat().st_size if exists else None
        actual_hash = None
        if actual_size == size:
            with path.open("rb") as source:
                actual_hash = hashlib.file_digest(source, "sha256").hexdigest()
        files.append({"file": name, "size": actual_size, "sha256": actual_hash,
                      "verified": actual_size == size and actual_hash == digest})
    status = "available" if all(f["verified"] for f in files) else (
        "model_missing" if any(f["size"] is None for f in files) else "model_invalid")
    return {"status": status, "model_repository": MODEL_REPOSITORY, "model_revision": MODEL_REVISION,
            "model_dir": str(directory), "files": files}


def setup_model(model_dir=None, *, opener=None):
    """Explicit administrator/user setup only; pinned hashes, atomic bounded files.

    Runtime recall never calls this function. Copying the verified two files from
    another machine is also supported; inspect/recall require no hub client.
    """
    import time
    import urllib.request
    import uuid
    directory = Path(model_dir) if model_dir is not None else model_directory()
    directory.mkdir(parents=True, exist_ok=True)
    opener = opener or urllib.request.urlopen
    deadline = time.monotonic() + float(os.environ.get("NEXUS_SEMANTIC_SETUP_DEADLINE_S", "1200"))
    existing = {f["file"]: f["verified"] for f in inspect_model(directory)["files"]}
    for name, (remote_name, size, digest) in MODEL_FILES.items():
        if existing[name]:
            continue
        url = f"https://huggingface.co/{MODEL_REPOSITORY}/resolve/{MODEL_REVISION}/{remote_name}"
        temporary = directory / (name + "." + uuid.uuid4().hex + ".part")
        try:
            count, checksum = 0, hashlib.sha256()
            with opener(url, timeout=30) as response, temporary.open("xb") as target:
                while chunk := response.read(1024 * 1024):
                    count += len(chunk)
                    if count > size or time.monotonic() > deadline:
                        raise ValueError("semantic setup exceeded pinned size or deadline")
                    checksum.update(chunk)
                    target.write(chunk)
            if count != size or checksum.hexdigest() != digest:
                raise ValueError("semantic setup integrity mismatch")
            temporary.replace(directory / name)
        finally:
            temporary.unlink(missing_ok=True)
    return inspect_model(directory)


@dataclass(frozen=True)
class SemanticEvidence:
    message: object
    source_message_id: str
    path_position: int
    semantic_score: float
    retrieval_mode: str = SEMANTIC_MODE
    authority: str = "historical_evidence"
    terms: tuple = ()
    aliases: tuple = ()

    @property
    def reason(self):
        return f"CPU semantic cosine similarity {self.semantic_score:.6f}; not a factual-confidence score"

    def as_dict(self):
        from .recall import HISTORICAL_CAVEAT
        return {"source_message_id": self.source_message_id, "path_position": self.path_position,
                "reason": self.reason, "terms": [], "aliases": [], "retrieval_mode": self.retrieval_mode,
                "authority": self.authority, "caveat": HISTORICAL_CAVEAT,
                "semantic_score": self.semantic_score, "score_method": SCORE_METHOD,
                "model_repository": MODEL_REPOSITORY, "model_revision": MODEL_REVISION}


class SemanticEngine:
    def __init__(self, model_dir=None, cache_dir=None):
        self.model_dir = Path(model_dir) if model_dir is not None else model_directory()
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".cache"))) / "NEXUSDungeon"
        self.cache_dir = Path(cache_dir) if cache_dir is not None else Path(os.environ.get(
            "NEXUS_SEMANTIC_CACHE_DIR", str(base / "cache" / "semantic-vectors")))
        self.model_key = MODEL_REPOSITORY + "@" + MODEL_REVISION + ":mean-l2-nfc-128-4000-v1"
        self._lock = threading.RLock()
        self._session = None

    @staticmethod
    def _normalize(texts):
        return [unicodedata.normalize("NFC", t[:MAX_TEXT_CHARS])[:MAX_TEXT_CHARS] for t in texts]

    def _connect(self):
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.cache_dir / "vectors.sqlite3", timeout=5)
        db.execute("CREATE TABLE IF NOT EXISTS vectors (model TEXT, hash TEXT, vector BLOB, "
                   "PRIMARY KEY (model, hash))")
        return db

    def _cached(self, db, keys):
        """Batch lookup; corrupt/foreign-length/non-unit vectors are treated as missing."""
        import numpy as np
        cached = {}
        unique = list(dict.fromkeys(keys))
        for start in range(0, len(unique), 900):
            chunk = unique[start:start + 900]
            # SQLite can otherwise walk the entire model cache and parse
            # the JSON array again for every saved vector. Drive lookups
            # from the requested keys into the (model, hash) primary key.
            for key, blob in db.execute(
                    "SELECT v.hash, v.vector FROM json_each(?) AS j CROSS JOIN vectors AS v "
                    "WHERE v.model = ? AND v.hash = j.value", (json.dumps(chunk), self.model_key)):
                if blob is not None and len(blob) == 384 * 4:
                    vector = np.frombuffer(blob, dtype="<f4").copy()
                    if np.isfinite(vector).all() and 0.99 < np.linalg.norm(vector) < 1.01:
                        cached[key] = vector
        return cached

    def vectors(self, texts, diagnostics, *, budget_s=None, max_new=None):
        """Disposable content-addressed float32 vectors, never source rows or text.

        Returns one entry per input (None = not yet embedded). Missing passages are
        embedded in interleaved oldest/newest order until the wall-time budget is
        spent (at least one batch, at most MAX_NEW_PASSAGES), so coverage of the
        whole history grows on every call instead of only the latest window.
        """
        import time
        self._load()
        budget_s = EMBED_BUDGET_S if budget_s is None else budget_s
        max_new = MAX_NEW_PASSAGES if max_new is None else max_new
        texts = self._normalize(texts)
        keys = [hashlib.sha256(t.encode("utf-8")).hexdigest() for t in texts]
        with self._lock, closing(self._connect()) as db, db:
            cached = self._cached(db, keys)
            diagnostics["cache_hits"] = sum(k in cached for k in keys)
            pending = list(dict.fromkeys(k for k in keys if k not in cached))
            # Interleave oldest and newest (caller passes newest-first or oldest-first).
            order, lo, hi = [], 0, len(pending) - 1
            while lo <= hi:
                order.append(pending[lo])
                if hi != lo:
                    order.append(pending[hi])
                lo, hi = lo + 1, hi - 1
            by_key = dict(zip(keys, texts))
            started, embedded = time.monotonic(), 0
            while order and embedded < max_new:
                batch = order[:min(BATCH_SIZE, max_new - embedded)]
                del order[:len(batch)]
                for key, vector in zip(batch, self.encode([by_key[k] for k in batch])):
                    cached[key] = vector
                    db.execute("INSERT OR REPLACE INTO vectors VALUES (?,?,?)",
                               (self.model_key, key, vector.astype("<f4").tobytes()))
                embedded += len(batch)
                if time.monotonic() - started >= budget_s:
                    break
            if embedded:
                db.execute("DELETE FROM vectors WHERE rowid NOT IN "
                           "(SELECT rowid FROM vectors ORDER BY rowid DESC LIMIT ?)", (MAX_CACHE_ENTRIES,))
            diagnostics["embedded_passages"] = embedded
            diagnostics["embed_seconds"] = round(time.monotonic() - started, 3)
            diagnostics["unembedded_passages"] = sum(k not in cached for k in keys)
            if diagnostics["unembedded_passages"]:
                warnings = diagnostics.setdefault("warnings", [])
                if "cold_cache_partial" not in warnings:
                    warnings.append("cold_cache_partial")
            return [cached.get(k) for k in keys]

    def _load(self):
        if self._session is not None:
            return
        for name, (_, size, digest) in MODEL_FILES.items():
            path = self.model_dir / name
            if not path.is_file():
                raise FileNotFoundError("semantic model missing; run explicit offline setup")
            if path.stat().st_size != size:
                raise ValueError("semantic model integrity mismatch; rerun explicit setup")
            with path.open("rb") as source:
                if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                    raise ValueError("semantic model integrity mismatch; rerun explicit setup")
        import onnxruntime as ort
        from tokenizers import Tokenizer
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self._tokenizer = Tokenizer.from_file(str(self.model_dir / "tokenizer.json"))
        self._tokenizer.enable_truncation(max_length=MAX_TOKENS)
        self._tokenizer.enable_padding(pad_id=0, pad_token="<pad>")
        self._session = ort.InferenceSession(str(self.model_dir / "model_quantized.onnx"),
                                             sess_options=options, providers=["CPUExecutionProvider"])
        self._session.disable_fallback()

    def encode(self, texts):
        import numpy as np
        self._load()
        result = []
        for start in range(0, len(texts), BATCH_SIZE):
            batch = self._tokenizer.encode_batch([unicodedata.normalize("NFC", t[:MAX_TEXT_CHARS])
                                                 for t in texts[start:start + BATCH_SIZE]])
            fields = {"input_ids": [b.ids for b in batch], "attention_mask": [b.attention_mask for b in batch],
                      "token_type_ids": [b.type_ids for b in batch]}
            inputs = {i.name: np.asarray(fields[i.name], dtype=np.int64) for i in self._session.get_inputs()}
            tokens = self._session.run(None, inputs)[0]
            mask = inputs["attention_mask"][..., None].astype(np.float32)
            vectors = (tokens * mask).sum(axis=1) / np.maximum(mask.sum(axis=1), 1e-9)
            vectors /= np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-9)
            result.extend(vectors)
        return np.asarray(result, dtype=np.float32)


@lru_cache(maxsize=1)
def get_engine():
    return SemanticEngine()


def _score_candidates(engine, query, contents, diagnostics):
    import numpy as np
    with engine._lock:
        query_vector = engine.encode([query])[0]
        vectors = engine.vectors(contents, diagnostics)
        diagnostics["providers"] = engine._session.get_providers()
        present = [i for i, v in enumerate(vectors) if v is not None]
        if not present:
            return []
        scores = np.clip(np.stack([vectors[i] for i in present]) @ query_vector, -1, 1)
        return list(zip(present, scores.astype(float).tolist()))


async def _scoped_rows(session, adventure_id, eligible):
    """Authoritative, adventure-scoped live rows for the eligible branch, newest first."""
    from sqlalchemy import text
    return list(await session.execute(text(
        "SELECT m.id, substr(m.content,1,:chars) AS content FROM json_each(:eligible) AS e "
        "CROSS JOIN messages AS m WHERE m.id = e.key AND m.adventure_id = :adventure "
        "ORDER BY CAST(e.value AS INTEGER) DESC, m.id LIMIT :cap"
    ), {"eligible": json.dumps(eligible), "adventure": adventure_id,
        "chars": MAX_TEXT_CHARS, "cap": MAX_SCOPE_PASSAGES}))


async def recall_with_evidence(session, adventure_id, query_texts, eligible, limit, *, engine=None, diagnostics=None):
    """Scope authoritative rows BEFORE ranking; cached vectors never supply rows."""
    from sqlalchemy import select
    from .models import Message
    diagnostics = diagnostics if diagnostics is not None else {}
    diagnostics.update(status="not_requested", model_repository=MODEL_REPOSITORY, model_revision=MODEL_REVISION)
    queries = [q[:MAX_TEXT_CHARS] for q in query_texts[:3] if isinstance(q, str) and q.strip()]
    if not eligible or limit <= 0 or not queries:
        return []
    if os.environ.get("NEXUS_SEMANTIC_ENABLED", "1").lower() in {"0", "false", "off"}:
        diagnostics.update(status="disabled")
        return []
    engine = engine or get_engine()
    # substr bounds text transferred/hashed/encoded, even for oversized passages.
    rows = await _scoped_rows(session, adventure_id, eligible)
    diagnostics["eligible_passages"] = len(eligible)
    diagnostics["candidates"] = len(rows)
    if not rows:
        diagnostics["status"] = "no_candidates"
        return []
    if len(rows) == MAX_SCOPE_PASSAGES and len(eligible) > MAX_SCOPE_PASSAGES:
        diagnostics.setdefault("warnings", []).append("candidate_window_capped")
    try:
        scores = await asyncio.to_thread(_score_candidates, engine, queries[0], [r.content for r in rows], diagnostics)
    except FileNotFoundError:
        diagnostics["status"] = "model_missing"
        return []
    except ImportError:
        diagnostics["status"] = "dependency_missing"
        return []
    except ValueError:
        diagnostics["status"] = "model_invalid"
        return []
    except (OSError, sqlite3.Error):
        diagnostics["status"] = "cache_or_model_unavailable"
        return []
    except Exception as exc:  # Optional recall cannot interrupt generation; never expose private exception text.
        diagnostics.update(status="runtime_unavailable", error_type=type(exc).__name__)
        return []
    diagnostics.update(status="ready", ranked_passages=len(scores),
                       coverage=round(len(scores) / len(rows), 4))
    ranked = sorted(scores, key=lambda pair: (-pair[1], -eligible[rows[pair[0]].id], rows[pair[0]].id))
    ranked = [(rows[i].id, score) for i, score in ranked if score >= MIN_SCORE][:min(limit, MAX_RESULTS)]
    if not ranked:
        return []
    # Read live ORM sources again; neither deleted rows nor cached text can be resurrected.
    live = {m.id: m for m in (await session.execute(select(Message).where(
        Message.adventure_id == adventure_id, Message.id.in_([mid for mid, _ in ranked])
    ).execution_options(populate_existing=True))).scalars()}
    return [SemanticEvidence(live[mid], mid, eligible[mid], score) for mid, score in ranked if mid in live]


def model_files_present(model_dir=None):
    """Cheap (no hashing) readiness check used to decide whether to schedule warming."""
    directory = Path(model_dir) if model_dir is not None else model_directory()
    try:
        return all((directory / name).stat().st_size == size for name, (_, size, _) in MODEL_FILES.items())
    except OSError:
        return False


async def warm_adventure(adventure_id, *, session_factory=None, engine=None, budget_s=None):
    """Backfill vectors for one story's history on CPU, never blocking generation.

    Reads only (id, content) of the adventure's rows; vectors are content-addressed
    and disposable, so warming can never make a deleted/edited row eligible —
    recall re-scopes authoritative rows on every request. Work is done in short
    lock-holding chunks off the event loop and stops at the wall-time budget.
    """
    import time
    from sqlalchemy import text
    engine = engine or get_engine()
    budget_s = WARM_BUDGET_S if budget_s is None else budget_s
    result = {"adventure_id": adventure_id, "model_revision": MODEL_REVISION}
    if os.environ.get("NEXUS_SEMANTIC_ENABLED", "1").lower() in {"0", "false", "off"}:
        return dict(result, status="disabled")
    if not model_files_present(engine.model_dir):
        return dict(result, status="model_missing")
    if session_factory is None:
        from .db import SessionLocal as session_factory
    async with session_factory() as session:
        rows = list(await session.execute(text(
            "SELECT substr(content,1,:chars) AS content FROM messages WHERE adventure_id = :adventure "
            "AND length(trim(content)) > 0 ORDER BY seq DESC, created_at DESC, id LIMIT :cap"
        ), {"adventure": adventure_id, "chars": MAX_TEXT_CHARS, "cap": MAX_SCOPE_PASSAGES}))
    contents = [r.content for r in rows]
    result.update(passages=len(contents), embedded_passages=0)
    started = time.monotonic()
    try:
        first = None
        while True:
            chunk = {}
            await asyncio.to_thread(engine.vectors, contents, chunk,
                                    budget_s=min(WARM_CHUNK_S, max(0.0, budget_s - (time.monotonic() - started))))
            if first is None:
                first = chunk.get("cache_hits", 0)
            result["embedded_passages"] += chunk.get("embedded_passages", 0)
            result["unembedded_passages"] = chunk.get("unembedded_passages", 0)
            if not result["unembedded_passages"] or time.monotonic() - started >= budget_s:
                break
            await asyncio.sleep(0.05)  # yield the lock to request-time recall between chunks
    except FileNotFoundError:
        return dict(result, status="model_missing")
    except ValueError:
        return dict(result, status="model_invalid")
    except ImportError:
        return dict(result, status="dependency_missing")
    result.update(cache_hits=first or 0, seconds=round(time.monotonic() - started, 3),
                  providers=engine._session.get_providers() if engine._session else [],
                  status="complete" if not result.get("unembedded_passages") else "partial")
    return result


@dataclass(frozen=True)
class HybridEvidence:
    primary: object
    lexical_rank: int | None
    semantic_rank: int | None
    fusion_score: float
    semantic: object = None

    @property
    def message(self):
        return self.primary.message

    @property
    def source_message_id(self):
        return self.primary.source_message_id

    def as_dict(self):
        evidence = self.primary.as_dict()
        if self.semantic is not None:
            semantic = self.semantic.as_dict()
            for key in ("semantic_score", "score_method", "model_repository", "model_revision"):
                evidence[key] = semantic[key]
            if self.lexical_rank is not None:
                evidence["retrieval_mode"] = "lexical_alias_concept+semantic_cpu_onnx"
        evidence.update(ranking_method="lexical_guarded_rrf_k60", lexical_rank=self.lexical_rank,
                        semantic_rank=self.semantic_rank, fusion_score=self.fusion_score)
        return evidence


async def hybrid_recall_with_evidence(session, adventure_id, query_texts, eligible, limit, *,
                                     characters=(), world=(), state=None, engine=None, diagnostics=None,
                                     semantic_query=None):
    """Protect explicit anchors; allow a clear paraphrase to beat a bare mention.

    RRF is a rank-fusion score, NOT a probability or an embedding cosine score.
    State/cards/lore are read-only inputs to lexical recall, never rewritten.
    """
    from .recall import _terms, recall_with_evidence as lexical_recall
    diagnostics = diagnostics if diagnostics is not None else {}
    diagnostics["recall_mode"] = "lexical_alias_concept"
    depth = MAX_RESULTS if limit > 0 else 0
    lexical = await lexical_recall(session, adventure_id, query_texts, eligible, depth,
                                    characters=characters, world=world, state=state)
    semantic_queries = [semantic_query] if semantic_query else query_texts
    semantic = await recall_with_evidence(session, adventure_id, semantic_queries, eligible, depth,
                                          engine=engine, diagnostics=diagnostics)
    if diagnostics.get("status") != "ready":
        return lexical[:min(limit, MAX_RESULTS)]
    diagnostics["recall_mode"] = "lexical_alias_concept+semantic_cpu_onnx"
    lex = {e.source_message_id: (rank, e) for rank, e in enumerate(lexical, 1)}
    sem = {e.source_message_id: (rank, e) for rank, e in enumerate(semantic, 1)}
    first = lexical[0] if lexical else None
    protected = first.source_message_id if first else None
    if (first and semantic and len(first.terms) < 2 and not first.aliases and not first.quote_matches
            and "; concept:" not in first.reason
            and query_texts and len(_terms(query_texts[0])) >= 2):
        best = semantic[0]
        rival = sem.get(first.source_message_id)
        rival_score = rival[1].semantic_score if rival else MIN_SCORE
        if best.semantic_score >= PARAPHRASE_MIN_SCORE and best.semantic_score - rival_score >= PARAPHRASE_MARGIN:
            protected = best.source_message_id
    combined = []
    for mid in lex.keys() | sem.keys():
        lr, le = lex.get(mid, (None, None))
        sr, se = sem.get(mid, (None, None))
        score = (1 / (60 + lr) if lr is not None else 0) + (1 / (60 + sr) if sr is not None else 0)
        combined.append(HybridEvidence(le or se, lr, sr, score, se))
    combined.sort(key=lambda e: (e.source_message_id != protected, -e.fusion_score,
                                 e.lexical_rank or MAX_RESULTS + 1, e.semantic_rank or MAX_RESULTS + 1,
                                 e.source_message_id))
    return combined[:min(limit, MAX_RESULTS)]


def main(argv=None):
    """`python -E -m app.semantic_recall --inspect|--setup|--warm ADVENTURE_ID`.

    --inspect is offline and imports neither story storage nor onnxruntime.
    --setup is the only command that touches the network (pinned huggingface files).
    --warm explicitly backfills the disposable vector cache for one story on CPU.
    """
    import argparse
    import sys
    parser = argparse.ArgumentParser(prog="python -E -m app.semantic_recall")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--inspect", action="store_true", help="offline integrity status (JSON)")
    group.add_argument("--setup", action="store_true", help="download the pinned model (JSON)")
    group.add_argument("--warm", metavar="ADVENTURE_ID", help="embed one story's history on CPU (JSON)")
    parser.add_argument("--budget", type=float, default=None, help="--warm wall-clock seconds")
    args = parser.parse_args(argv)
    if args.inspect:
        result = inspect_model()
    elif args.setup:
        try:
            result = setup_model()
        except Exception as exc:  # report, never a traceback containing paths/URLs only
            result = dict(inspect_model(), status="setup_failed", error_type=type(exc).__name__,
                          error=str(exc)[:300])
    else:
        result = asyncio.run(warm_adventure(args.warm, budget_s=args.budget))
    json.dump(result, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0 if result.get("status") in {"available", "ready", "complete", "partial"} or args.inspect else 1


if __name__ == "__main__":
    raise SystemExit(main())
