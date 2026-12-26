"""Bounded lexical recall restricted to a caller-supplied active branch.

Character aliases are explicit strings at card_extra.extensions.nexus.aliases.
WorldEntry.keywords supplies explicit alternate search phrases. Neither source
is mutated; names/descriptions, pronouns and model output never invent aliases.
Historical passages are not assertions of current canon. The caller must keep
current authoritative snapshots and explicit user facts above this evidence.
"""
from dataclasses import dataclass
import json
import logging
import re
import unicodedata

from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Message

RECALL_MODE = "lexical_alias_concept"
HISTORICAL_CAVEAT = (
    "Historical evidence, not current canon. Explicit player canon and the latest passage take precedence; "
    "do not infer that an old state still holds."
)
MAX_CANDIDATES = 160
MAX_RESULTS = 12
MAX_QUERY_TEXTS = 3
MAX_QUERY_CHARS = 4000
MAX_QUERY_TERMS = 24
MAX_ENTITIES = 64
MAX_ALIASES = 16
MAX_ALIAS_CHARS = 160

# Small, inspectable English lexical cue map, not an embedding model or a
# claim that any retrieved event actually happened. New languages still retain
# exact Unicode/alias search without speculative machine translation.
CONCEPTS = {
    "first_meeting": {
        "triggers": ("first met", "first meet", "first meeting", "first encounter",
                     "where we met", "where they met", "met for the first time"),
        "phrases": ("introduced", "introductions", "strangers", "crossed paths",
                    "first encounter", "first meeting", "first met"),
    },
    "promise": {
        "triggers": ("promise", "promised", "oath", "vow", "swore"),
        "phrases": ("promise", "promised", "oath", "vow", "vowed", "swore", "pledged"),
    },
}

STOPWORDS = frozenset(("a an and are as ask at be for from i in is it of on or our that the their them they this to "
                       "was we were what where who with you your about return search find did do does had has have "
                       "he her him his how me my she us when which whose why would could can tell remember recall "
                       "back then ago earlier again just ever exact exactly verbatim").split())
_QUOTED = re.compile(r'"([^"\n]{2,320})"|“([^”\n]{2,320})”|(?<!\w)‘([^’\n]{2,320})’|(?<!\w)\'([^\'\n]{2,320})\'(?!\w)')
_DIALOGUE_SOURCE = re.compile(r'"[^"\n]{2,500}"|“[^”]{2,500}”|(?<!\w)‘[^’]{2,500}’')
_DIALOGUE_REQUEST = re.compile(r"\b(?:word for word|verbatim|exact words|what did\b[^?\n]{0,75}\b(?:say|tell|ask))\b", re.I)


def dialogue_spans(value: str):
    return _DIALOGUE_SOURCE.finditer(value)


@dataclass(frozen=True)
class RecallEvidence:
    message: Message
    source_message_id: str
    reason: str
    terms: tuple[str, ...]
    aliases: tuple[str, ...]
    path_position: int
    retrieval_mode: str = RECALL_MODE
    authority: str = "historical_evidence"
    caveat: str = HISTORICAL_CAVEAT
    quote_matches: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        """JSON-friendly provenance, without serializing the ORM message."""
        return {"source_message_id": self.source_message_id, "reason": self.reason,
                "terms": list(self.terms), "aliases": list(self.aliases),
                "path_position": self.path_position, "retrieval_mode": self.retrieval_mode,
                "authority": self.authority, "caveat": self.caveat}


def _tokens(value: str) -> tuple[str, ...]:
    # NFC preserves spelling while accepting canonically equivalent Unicode.
    # Marks stay attached to letters; punctuation/ZWNJ separates FTS tokens.
    out, token = [], []
    for char in unicodedata.normalize("NFC", value).casefold():
        if unicodedata.category(char)[0] in "LN" or (token and unicodedata.category(char)[0] == "M"):
            token.append(char)
        elif token:
            out.append("".join(token))
            token = []
    if token:
        out.append("".join(token))
    return tuple(out)


def _terms(value: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(t for t in _tokens(value)
                 if t not in STOPWORDS and len(t) <= 64 and (len(t) > 1 or not t.isascii())))[:MAX_QUERY_TERMS]


def _phrase(value: str) -> str:
    return " ".join(_tokens(value))


def quoted_phrases(value: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(next(g for g in match.groups() if g is not None).strip()
                               for match in _QUOTED.finditer(value)))[:3]


def quote_pattern(quote: str):
    # Ignore whitespace/case for matching only; render the original source.
    return re.compile(r"(?<!\w)" + r"\s+".join(re.escape(w) for w in quote.split()) + r"(?!\w)", re.I)


def _contains(haystack, needle):
    return bool(needle) and f" {needle} " in f" {haystack} "


def _field(obj, key, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def _entities(characters, world, adventure_id):
    groups = []
    for obj in list(characters)[:MAX_ENTITIES] + list(world)[:MAX_ENTITIES]:
        if _field(obj, "adventure_id", adventure_id) != adventure_id:
            continue
        name = _field(obj, "name", "")
        if not isinstance(name, str) or not name.strip() or len(name) > MAX_ALIAS_CHARS:
            continue
        aliases = []
        extra = _field(obj, "card_extra")
        if isinstance(extra, dict):
            extensions = extra.get("extensions")
            nexus = extensions.get("nexus") if isinstance(extensions, dict) else None
            raw = nexus.get("aliases") if isinstance(nexus, dict) else None
            if isinstance(raw, list):
                aliases.extend(raw[:MAX_ALIASES])
        keywords = _field(obj, "keywords")
        if isinstance(keywords, str):
            aliases.extend(keywords.split(",", MAX_ALIASES)[:MAX_ALIASES])
        aliases = tuple(dict.fromkeys(a.strip() for a in aliases
                        if isinstance(a, str) and a.strip() and len(a) <= MAX_ALIAS_CHARS))
        groups.append((name, aliases))
        if len(groups) >= MAX_ENTITIES:
            break
    return groups


def _fts_query(phrases):
    # Every phrase was tokenized first: quotes, operators, column filters and
    # wildcard syntax are never passed through from user/card text.
    return " OR ".join('"' + p + '"' for p in dict.fromkeys(phrases) if p)


async def recall(session: AsyncSession, adventure_id: str, query_texts, eligible: dict[str, int], limit: int,
                 *, characters=(), world=(), state=None) -> list[Message]:
    return [record.message for record in await recall_with_evidence(
        session, adventure_id, query_texts, eligible, limit,
        characters=characters, world=world, state=state)]


async def recall_with_evidence(session: AsyncSession, adventure_id: str, query_texts,
                               eligible: dict[str, int], limit: int,
                               *, characters=(), world=(), state=None) -> list[RecallEvidence]:
    """Read-only historical evidence. `state` is never rewritten or extracted
    into knowledge; it remains the caller's higher-authority current layer."""
    if not eligible or limit <= 0:
        return []
    texts = [q[:MAX_QUERY_CHARS] for q in query_texts[:MAX_QUERY_TEXTS] if isinstance(q, str)]
    plans = []
    entities = _entities(characters, world, adventure_id)
    for value in texts:
        terms = _terms(value)
        quotes = tuple(q for q in quoted_phrases(value) if _phrase(q))
        if not (terms or quotes):
            continue
        phrase = _phrase(value)
        # Capitalization is only a lexical relevance hint, never inferred aliases.
        proper = tuple(dict.fromkeys(t for word in re.findall(r"[^\W_]+", value)
                       if word[0].isupper() for t in _terms(word) if t in terms))
        groups = [(name, aliases) for name, aliases in entities
                  if any(_contains(phrase, _phrase(p)) for p in (name, *aliases))]
        concepts = {name: data["phrases"] for name, data in CONCEPTS.items()
                    if any(_contains(phrase, trigger) for trigger in data["triggers"])}
        phrases = ([_phrase(q) for q in quotes] + list(terms) + [_phrase(name) for name, _ in groups]
                   + [p for expanded in concepts.values() for p in expanded]
                   + [_phrase(a) for _, aliases in groups for a in aliases])
        plans.append((terms, proper, groups, concepts, phrase, quotes, bool(_DIALOGUE_REQUEST.search(value)),
                      _fts_query(phrases[:96])))
    if not plans:
        return []

    # Scope BOTH authoritative rows and the FTS table before applying LIMIT.
    # Per-query quotas protect the player's query from a long secondary query;
    # Materialize JSON membership once per FTS query. An inline json_each
    # would rescan the branch for every hit on common names or items.
    first_query, fts_order = {}, {}
    branch_json = json.dumps(eligible)
    for priority, plan in enumerate(plans):
        try:
            result = await session.execute(text(
                "WITH eligible AS MATERIALIZED (SELECT key, value FROM json_each(:eligible)) "
                "SELECT messages_fts.message_id FROM messages_fts "
                "JOIN messages AS m ON m.id = messages_fts.message_id "
                "JOIN eligible AS e ON e.key = m.id "
                "WHERE messages_fts MATCH :q AND m.adventure_id = :a "
                "AND messages_fts.adventure_id = :a "
                "ORDER BY bm25(messages_fts), CAST(e.value AS INTEGER) DESC, m.id LIMIT :cap"
            ), {"q": plan[-1], "a": adventure_id, "eligible": branch_json,
                "cap": max(1, MAX_CANDIDATES // len(plans))})
        except OperationalError:
            # Optional recall must not break generation if an old/missing FTS
            # index is unavailable. Do not log private text/bound parameters.
            logging.getLogger("nexus.recall").warning("recall unavailable: FTS query failed")
            return []
        for rank, row in enumerate(result):
            mid = row[0]
            if mid not in first_query:
                first_query[mid] = priority
                fts_order[mid] = rank
    if not first_query:
        return []
    messages = (await session.execute(select(Message).where(
        Message.id.in_(first_query), Message.adventure_id == adventure_id))).scalars().all()
    ranked = []
    for message in messages:
        priority = first_query[message.id]
        terms, proper_terms, groups, concepts, query_phrase, quotes, dialogue, _ = plans[priority]
        content = _phrase(message.content)
        matched = tuple(t for t in terms if _contains(content, t))
        aliases_used = tuple(dict.fromkeys(a for name, aliases in groups
            if any(_contains(content, _phrase(p)) for p in (name, *aliases))
            for a in aliases if _contains(content, _phrase(a)) or _contains(query_phrase, _phrase(a))))
        entity_hits = sum(any(_contains(content, _phrase(p)) for p in (name, *aliases))
                          for name, aliases in groups)
        relation_hits = {name: tuple(p for p in expanded if _contains(content, p))
                         for name, expanded in concepts.items()}
        relation_hits = {name: hits for name, hits in relation_hits.items() if hits}
        concept_words = {t for name in concepts
                         for p in (*CONCEPTS[name]["triggers"], *CONCEPTS[name]["phrases"])
                         for t in _tokens(p)}
        anchor_hits = sum(t not in concept_words for t in matched)
        reason = "lexical: " + ", ".join(matched) if matched else "FTS lexical match"
        if aliases_used:
            reason += "; explicit_alias: " + ", ".join(aliases_used)
        for name, hits in relation_hits.items():
            reason += f"; concept:{name}: " + ", ".join(hits)
        if entity_hits > 1:
            reason += f"; co_occurrence:{entity_hits} named entities in this passage"
        proper_hits = tuple(t for t in proper_terms if t in matched)
        if proper_hits:
            reason += "; exact_name_hint: " + ", ".join(proper_hits)
        quote_matches = tuple(q for q in quotes if quote_pattern(q).search(message.content))
        if quote_matches:
            reason += "; quoted phrase present in source"
        dialogue_source = dialogue and (message.action_type == "say" or bool(_DIALOGUE_SOURCE.search(message.content)))
        if dialogue_source:
            reason += "; source contains dialogue (speaker and addressee not inferred)"
        evidence = RecallEvidence(message, message.id, reason, matched, aliases_used, eligible[message.id],
                                  quote_matches=quote_matches)
        ranked.append(((priority, -len(quote_matches), -entity_hits, -len(proper_hits), -anchor_hits, -len(relation_hits),
                        -len(matched), -dialogue_source, fts_order[message.id], -eligible[message.id], message.id), evidence))
    return [e for _, e in sorted(ranked, key=lambda pair: pair[0])[:min(limit, MAX_RESULTS)]]
