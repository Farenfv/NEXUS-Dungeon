"""Bounded, branch-local evidence and conservative repeated-beat detection."""
import json
import re

_WORD = re.compile(r"\b[^\W_]+(?:['’][^\W_]+)?\b", re.UNICODE)
_QUOTES = re.compile(r'“([^”\n]{4,250})”|"([^"\n]{4,250})"')
_DECISION = re.compile(
    r"\b(?:no|don['’]t|do not|stop|refuse|agree|deal|promise|owe|allowed|forbid|left|remaining|until|"
    r"(?:one|two|three|four|five|six|seven|eight|nine|ten|\d+)\s+(?:more|of|per|left))\b", re.I)
# Encouragement and exclamations that contain "no"/"stop"/"don't" but refuse nothing.
_NOT_A_DECISION = re.compile(
    r"\b(?:don['’]t|do not|never)\s+(?:you\s+(?:dare\s+)?)?(?:ever\s+)?stop(?:ping)?\b|"
    r"\bdon['’]t\s+(?:be\s+(?:shy|afraid|scared|sorry)|worry|hold\s+back|hesitate|tease\s+me|make\s+me\s+wait)\b|"
    r"\b(?:no|oh\s+no|no\s+no)\s*[,—–-]+\s*(?:keep\s+going|more|harder|faster|deeper|yes|please\s+(?:don['’]t\s+stop|keep))\b|"
    r"\bnever\s+stop\b|\bcan['’]t\s+stop\b|\bwon['’]t\s+stop\b|\bno\s+(?:one|way|idea|matter|doubt|wonder|time|longer)\b|"
    r"\buntil\s+(?:you|i|we)\s+(?:come|cum|finish)\b", re.I)
_NUMBER = re.compile(r"\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\d+)\b", re.I)
_EVENT = re.compile(r"\b(?:no longer|release[ds]?|cancel(?:s|led|ed)?|withdraw[sn]?|returned?|fulfilled?|"
                    r"paid|delivered?|redeemed?|completed?|forgave|forgiven|settled?|expired?)\b", re.I)
_NOISE = {'i', 'you', 'my', 'your', 'the', 'a', 'an', 'again', 'please', 'do', 'really'}


def _words(text):
    return tuple(w.casefold() for w in _WORD.findall(text))


_DETAIL = re.compile(
    r"\b(?:wears?|wore|wearing|dressed|coat|boots?|shirt|cloak|uniform|armor|armour|"
    r"kneels?|kneeling|kne[l]?t|sits?|sat|sitting|standing|lying|wound\w*|injur\w*|bleed\w*|bandag\w*|"
    r"carr(?:y|ies|ied)|holds?|held|gave|gives?|hands?|handed|takes?|took|loses?|lost|drops?|dropped|"
    r"locked?|locks?|hid|hidden|destroy\w*|left|leaves?|depart\w*|arriv\w*|returns?|returned|"
    r"north|south|east|west|miles?|hours?|days?|dawn|dusk|tomorrow|"
    r"promis\w*|swore|agreed|refus\w*|decid\w*|trust\w*|forgav\w*|betray\w*|confid\w*|"
    r"owes?|owed|paid|told|learned|witnessed|knows?|knew)\b", re.I)
_GENERIC = set("then from with that this there their them they when where what back still into your "
               "before after around only again about first have does here last just says over through "
               "while would could which should like turns looks without down some next never other more".split())


def scene_evidence(path, request, *, skip=()):
    """Refresh at most two earlier passages tied to the live subject.

    Quote whole short passages with their speakers intact. These are past
    events, not a second state tracker. No cached prose survives a branch edit.
    """
    if not path or path[-1].role != "ai":
        return []
    def topics(text):
        return {w for w in _words(text) if len(w) >= 3 and w not in _GENERIC and w not in _NOISE
                and w not in {"and", "was", "his", "her", "she", "for", "had", "but", "has", "out", "now"}
                and not _DETAIL.fullmatch(w)}
    target = topics(request[-500:])
    current = path[-1].content[-720:]
    focus = topics(current)
    seen = set(skip)
    candidates = []
    for i, row in enumerate(reversed(path[-25:-1])):
        if row.id in seen or (row.role != "ai" and not (row.role == "user" and row.action_type == "story")):
            continue
        for text in reversed(row.content[-1800:].splitlines()):
            text = text.strip()
            if not (10 <= len(text) <= 320) or text in current or not _DETAIL.search(text):
                continue
            words = topics(text)
            match = words & (target | focus)
            if not match:
                continue
            # Recency breaks ties. A direct question about an object or person
            # takes precedence over a less specific scene overlap.
            score = 4 * bool(words & target) + min(3, len(match)) - i / 8
            candidates.append((score, i, row.id, text, match))
    selected, covered, used = [], set(), set()
    for _, i, source, text, match in sorted(candidates, key=lambda item: -item[0]):
        if source in seen or text in used or match <= covered:
            continue
        seen.add(source)
        used.add(text)
        covered.update(match)
        selected.append((i, source, text))
        if len(selected) == 2:
            break
    return [(source, text) for _, source, text in sorted(selected, reverse=True)]


def decision_section(path):
    evidence = []
    seen = set()
    # Never look at a sibling, a Say/Do attempt, an automatic summary, or an
    # unbounded amount of imported text. Recompute after an edit or a fork.
    for row in reversed(path[-16:]):
        if row.role != 'ai' and not (row.role == 'user' and row.action_type == 'story'):
            continue
        for match in reversed(list(_QUOTES.finditer(row.content[-4000:]))):
            quote = (match[1] or match[2]).strip()
            key = _words(quote)
            if key in seen or not _DECISION.search(_NOT_A_DECISION.sub(' ', quote)):
                continue
            seen.add(key)
            evidence.append(quote)
            if len(evidence) == 4:
                break
        if len(evidence) == 4:
            break
    if not evidence:
        return ''
    return ('## Recent decisions (quoted evidence)\n'
            'Oldest to newest. These are things said, not automatic permission or proof of a claim. '
            'A request, silence, or a repeated attempt alone does not change a refusal or reset an agreement; a character '
            'can still change their mind for a reason shown in the story. '
            'Change a count only when an eligible event actually happens; do not renegotiate by repetition. '
            'Player-confirmed canon overrides these excerpts.\n' + json.dumps(evidence[::-1], ensure_ascii=False))


def repetition_reference(path, retry_text=''):
    """Only risk-screen repeated Do/Say attempts, deliberate Retry, or an existing loop."""
    recent = path[-12:]
    prior = tuple(m.content[-5000:] for m in recent if m.role == 'ai')[-4:]
    if retry_text:
        return (retry_text[-5000:],)
    if recent and recent[-1].role == 'user' and recent[-1].action_type in {'do', 'say'}:
        action = recent[-1]
        def intent(text):
            return set(_words(text[:800])) - _NOISE
        current = intent(action.content)
        if current and any(m.role == 'user' and m.action_type == action.action_type
                           and current == intent(m.content) for m in recent[:-1]):
            # An ongoing scene legitimately repeats an action ("kiss her again");
            # only a restatement of the latest passage is a stall.
            return prior[-1:]
    if len(prior) >= 2 and repetition_score(prior[-1], prior[:-1]) >= 0.58:
        return prior
    return ()


def repetition_score(text, references):
    words = _words(text[:18000])
    if len(words) < 10:
        return 0.0
    grams = set(zip(words, words[1:], words[2:]))
    score = 0.0
    for ref in references:
        other = _words(ref)
        overlap = len(grams & set(zip(other, other[1:], other[2:]))) / len(grams)
        # Sentence-level matching recognizes changed dialogue tags, altered
        # word order and minor paraphrases without punishing a single callback.
        old_beats = [set(_words(line)) - _NOISE for line in re.split(r'[.!?\n]+', ref)]
        beats = [set(_words(line)) - _NOISE for line in re.split(r'[.!?\n]+', text[:18000])]
        beats = [beat for beat in beats if len(beat) >= 4]
        repeated = sum(any(len(beat & old) / len(beat | old) >= .66 for old in old_beats) for beat in beats)
        score = max(score, overlap, repeated / len(beats) if repeated >= 2 else 0.0)
    return score


def evidence_in_source(quote, source):
    if not isinstance(quote, str) or not 12 <= len(quote.strip()) <= 300:
        return False
    normalized = ' '.join(quote.casefold().split())
    return any(normalized in ' '.join(m.content.casefold().split()) for m in source
               if m.role == 'ai' or (m.role == 'user' and m.action_type == 'story'))


def numeric_terms(text):
    names = 'zero one two three four five six seven eight nine ten eleven twelve'.split()
    return {names.index(n) if n in names else int(n) for n in _NUMBER.findall(text.casefold()) if len(n) <= 12}


_QUANTITY = r"zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|[0-9]{1,6}"
_REMAINING = re.compile(
    rf"\b(?P<count>{_QUANTITY}|no)(?:\s+more)?\s+"
    r"(?P<item>[a-z]+(?:[ -][a-z]+){0,2}?)\s+(?:remain(?:s)?|(?:are\s+)?left)\b", re.I,
)
_NONE_LEFT = re.compile(r"\bno more (?P<item>[a-z]+(?:[ -][a-z]+){0,2}?)(?=\s+until\b|[.,!?;”\"]|$)", re.I)
_COUNT_CLAUSE_END = re.compile(r'(?:[!?;\n]|\.(?!\d))+')
_UNCERTAIN_COUNT = re.compile(
    r'\b(?:if|unless|whether|assuming|probably|perhaps|might|maybe|guess(?:es|ed|ing)?|'
    r'speculate[sd]?|wonder(?:s|ed)?|suspect(?:s|ed)?)\b', re.I,
)
_COUNT_QUOTE = re.compile(r'“([^”]*)(?:”|$)|"([^"]*)(?:"|$)')


def _assertions(text):
    start = 0
    # Do not split a decimal into what looks like a standalone integer.
    for end in _COUNT_CLAUSE_END.finditer(text):
        clause, ending = text[start:end.start()], end.group()
        start = end.end()
        if '?' not in ending and not _UNCERTAIN_COUNT.search(clause):
            yield clause.strip()
    if not _UNCERTAIN_COUNT.search(text, start):
        yield text[start:].strip()


def _resource(label):
    head, sep, noun = label.casefold().rpartition(' ')
    if noun.endswith('ies'):
        noun = noun[:-3] + 'y'
    elif len(noun) > 3 and noun.endswith('s') and not noun.endswith(('ss', 'us')):
        noun = noun[:-1]
    return head + sep + noun


def story_counts(message):
    """Recognize explicit remaining totals in player-authored narration, not dialogue."""
    if not message or message.role != 'user' or message.action_type != 'story':
        return ()
    text = _QUOTES.sub('', message.content[-6000:])
    claims = {}
    for clause in _assertions(text):
        # Only standalone declarative totals. Conditional, attributed and
        # speculative statements are not hard facts, even inside a STORY entry.
        row = _REMAINING.fullmatch(clause)
        if row is None:
            continue
        count = 0 if row['count'].casefold() == 'no' else next(iter(numeric_terms(row['count'])))
        key = _resource(row['item'])
        # Multiple different totals are ambiguous, e.g. compact time jumps.
        claims.setdefault(key, set()).add(count)
    return tuple((item, next(iter(values))) for item, values in claims.items() if len(values) == 1)[:4]


def conflicting_counts(text, expected):
    conflicts = set()
    for clause in _assertions(text):
        # Check direct statements (including a quoted statement), not mentions
        # or qualified subtotals such as "no tokens remain in the bowl".
        quoted = _COUNT_QUOTE.search(clause)
        assertion = ((quoted[1] or quoted[2] or '').strip().removesuffix(',').strip()
                     if quoted else clause.rstrip('”').strip())
        row = _REMAINING.fullmatch(assertion)
        if row:
            count = 0 if row['count'].casefold() == 'no' else next(iter(numeric_terms(row['count'])))
        else:
            row = _NONE_LEFT.match(assertion)
            if not row:
                continue
            count = 0
        item = _resource(row['item'])
        matches = [(known, total) for known, total in expected if known == item or known.endswith(' ' + item)]
        if len(matches) == 1 and count != matches[0][1]:
            conflicts.add(matches[0])
    return sorted(conflicts)


def resolution_evidence(quote):
    return isinstance(quote, str) and bool(_EVENT.search(quote))


_STOP = {'the', 'a', 'an', 'and', 'or', 'but', 'of', 'to', 'in', 'on', 'at', 'for', 'with', 'is', 'was', 'it', 'as', 'by',
         'you', 'your', 'her', 'his', 'she', 'he', 'they', 'them', 'their', 'i', 'me', 'my', 'that', 'this', 'then',
         'from', 'into', 'up', 'out', 'over', 'just', 'not', 'no', 'be', 'are', 'were', 'had', 'has', 'have', 'so'}


def overused_phrases(texts, *, limit=6, names=()):
    """Stock gestures/phrases the narrator repeated across recent turns.

    Phrases of 3-5 words that occur in at least two of the given passages and
    contain two or more content words (not just names or function words).
    Two content words alone qualify after three separate uses, catching short
    backdrop repetitions without suppressing each twice-mentioned object.
    Dialogue is skipped: characters may repeat themselves on purpose.
    """
    banned = {w.casefold() for n in names for w in _words(n)}
    seen = {}
    for index, text in enumerate(texts):
        prose = re.sub(r'“[^”]*”|"[^"]*"', ' | ', text)
        grams = set()
        for clause in re.split(r'[.!?;:,—–\n|()]+', prose):
            words = _words(clause)
            for n in (5, 4, 3, 2):
                for i in range(len(words) - n + 1):
                    gram = words[i:i + n]
                    content = [w for w in gram if w not in _STOP and w not in banned]
                    if len(content) >= 2 and gram[0] not in {'and', 'or', 'but'}:
                        grams.add(gram)
        for gram in grams:
            seen.setdefault(gram, set()).add(index)
    repeated = sorted((g for g, where in seen.items() if len(where) >= (3 if len(g) == 2 else 2)),
                      key=lambda g: (-len(seen[g]), -len(g), g))
    picked = []
    for gram in repeated:
        text = ' '.join(gram)
        if any(text in p or p in text or len(set(gram) & set(p.split())) >= 3 for p in picked):
            continue
        picked.append(text)
        if len(picked) == limit:
            break
    return picked


def variety_note(texts, names=()):
    phrases = overused_phrases(texts, names=names)
    if not phrases:
        return ''
    return '(Variety: recent turns already used ' + '; '.join(f'"{p}"' for p in phrases) + \
        ' — Leave unchanged details implicit. Show the new beat; repeat only if it matters.)'
