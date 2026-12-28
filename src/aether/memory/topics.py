"""Conversational search hints and bounded links between visible app records.

A hint is never the owner's instruction. Keep it out of routing, permissions,
focus changes and the rewrite cache. Rebuild links from the current records so
revoked or deleted material cannot leave a permanent edge behind.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cached_property

from rapidfuzz.distance import Levenshtein

from ..scope import owner_source, visible_event
from .lexical import tokenize
from .query import RouteFilters, classify, refers_back

# These words can describe the request without identifying its subject.
_GENERIC = set(
    tokenize(
        "what's where's who's how's when's "
        "please can could tell show give check find anything something missing else more still need ready update status now about today tomorrow yesterday later there am should know happen mean explain thanks"
    )
)
# Keep conversation resolution's vocabulary separate: e.g. "last" can
# identify a follow-up, but is not evidence for a search about a statement.
_REQUEST = set(
    tokenize(
        "any everything something what's whats how's also again earlier previous last latest recent first "
        "give get got send sent say said tell mention ask discuss discussion happen happened happening "
        "mail email inbox gmail message talk talked update news new search look up right currently "
        "urgent serious important asap attention pending overdue due commitment promise promised agree remind reminder "
        "current back actually save deadline follow waiting reply action required recent needs "
        "open owes owe hasn't haven't hasn haven responded responding unanswered response outstanding "
        "task tasks todo kuch koi hai week day morning night tonight past recap summary summarize summarise brief overnight"
    )
)
MEDIA_KINDS = {
    "video": "video",
    "clip": "video",
    "image": "image",
    "photo": "image",
    "picture": "image",
    "document": "document",
    "audio": "audio",
}
_SPEECH = re.compile(
    r"\b(?:his|her|their|speaker['’]s) (?:last |final |exact )?(?:statement|words?|line)\b", re.I
)
_LINK = re.compile(r'https?://[^/\s<>"?#]+/[^\s<>"]+|\b[A-Z]{2,12}-\d+\b')
_FIELDS = (
    "subject",
    "title",
    "summary",
    "filename",
    "text",
    "body",
    "snippet",
    "description",
    "project",
    "repository",
    "url",
    "link",
)


def _terms(text):
    return set(tokenize(text)) - _GENERIC


def _references(text):
    return {ref.rstrip(".,;:!/)") for ref in _LINK.findall(text)}


def _body(text):
    # A date or sender in a mail header does not identify its subject.
    if text.startswith("[Mail"):
        header, end, body = text.partition("]")
        if end:
            return header.partition(" | ")[0].removeprefix("[Mail") + " " + body
    return text


def _covered(wanted, have):
    # Absolute coverage, independent of how poorly the other records match.
    # A single distinctive noun works alone, not one of several unrelated terms.
    overlap = len(wanted & have)
    if overlap and overlap + 1 == len(wanted):
        # Retain the lexical index's typo tolerance, never for numbers or IDs.
        missing = next(iter(wanted - have))
        if (
            len(missing) >= 5
            and missing.isalpha()
            and any(
                other.isalpha() and Levenshtein.distance(missing, other, score_cutoff=1) <= 1
                for other in have - wanted
            )
        ):
            return 0.9
    return overlap / len(wanted) if wanted and overlap * 5 >= len(wanted) * 3 else 0.0


@dataclass(frozen=True, repr=False)
class Topic:
    query: str
    terms: frozenset[str]
    references: frozenset[str]
    anchor: frozenset[str] = frozenset()

    @classmethod
    def for_turn(cls, text, *, quote="", previous=()):
        """Use only owner-authored prior questions or the selected quotation.

        A new subject wins. For a weak follow-up choose the latest substantive
        topic; for a named return prefer the matching earlier question.
        """
        words = _terms(text)
        hint = ""
        if "chat" not in classify(text).routes:
            if quote:
                hint = quote[:500]
            elif len(words) < 2 or refers_back(text):
                best = 0
                for old in reversed(previous):
                    prior = _terms(old[:500])
                    if not prior:
                        continue
                    score = len(words & prior)
                    if not words or score > best:
                        hint, best = old[:500], score
                    if not words:
                        break
        query = f"{hint}\n{text}" if hint else text
        return cls(query, frozenset(_terms(query)), frozenset(_references(query)))

    @classmethod
    def anchored(cls, text, questions):
        if not questions or "chat" in classify(text).routes:
            return cls.for_turn(text)
        query = "\n".join((*questions, text))
        return cls(
            query,
            frozenset(_terms(query)),
            frozenset(_references(query)),
            frozenset(_terms(questions[0])),
        )

    @cached_property
    def media(self):
        # A request for a recording needs a recording, not prose about one.
        # An explicit request for mail *about* video remains a mail search.
        if self.terms & {"email", "mail", "gmail", "inbox"}:
            return frozenset()
        if _SPEECH.search(self.query):
            return frozenset({"shared_video", "shared_audio"})
        return frozenset(
            "shared_doc" if kind == "document" else f"shared_{kind}"
            for term, kind in MEDIA_KINDS.items()
            if term in self.terms
        )

    @cached_property
    def subject(self):
        words = self.terms - _REQUEST - self.negated
        # In a mail search, "video" describes what the email is about.
        if not self.media:
            return words
        if _SPEECH.search(self.query):
            words = words - set(tokenize("statement words line exact final speaker's"))
        return words - MEDIA_KINDS.keys()

    @cached_property
    def negated(self):
        # A correction such as "Pune, not Mumbai" supplies one positive clue.
        return set(tokenize(" ".join(re.findall(r",\s*not\s+(\w+)", self.query, re.I))))

    @cached_property
    def names(self):
        # Title case inside a question, and capitals in prior subject lines,
        # distinguish e.g. two teams doing the same project in different cities.
        result = set()
        for line in self.query.splitlines():
            # Match the leading name of a multi-word label, so a calendar
            # entry saying "Jordan" can corroborate "Jordan Smith". The
            # rest still counts towards coverage; this never resolves a person.
            for match in re.finditer(r"\b[A-Z]\w*(?:[ \t]+[A-Z]\w*)*", line):
                parts = match[0].split()
                if not match.start() and not self.anchor and not parts[0].isupper():
                    parts = parts[1:]
                for word in parts:
                    if terms := self.subject.intersection(tokenize(word)):
                        result.update(terms)
                        break
        return frozenset(result)

    @cached_property
    def identifiers(self):
        return {term for term in self.subject if any(ch.isdigit() for ch in term)}

    @property
    def constrained(self):
        return bool(self.media or self.references or self.identifiers)

    def matches(self, body):
        if self.references and self.references.intersection(_references(body)):
            return 3
        return len(self.terms.intersection(tokenize(_body(body))))

    def relevance(self, body, *, kind="", filename="", semantic=0.0, filters=None, entity=False):
        """Return zero for unsuitable evidence, before any importance boosts.

        Only pass a semantic score after checking the configured cosine floor.
        It can bridge paraphrases but cannot override explicit identity or type.
        """
        filters = filters or RouteFilters()
        if self.media and kind not in self.media:
            return 0.0
        if (
            self.media
            and not self.subject
            and (
                _SPEECH.search(self.query) or re.search(r"\b(it|its|this|that)\b", self.query, re.I)
            )
        ):
            # An unresolved "is it a video?" is not an inventory request.
            return 0.0
        if self.references and not self.references.intersection(_references(body)):
            return 0.0
        have = set(tokenize(_body(body))) | set(tokenize(filename))
        wanted = self.subject
        if body.startswith("[Mail") and (
            wanted & have or filters.entity_names or re.search(r"\bfrom\b", self.query, re.I)
        ):
            sender = body.partition("]")[0].partition(" | from ")[2].partition(" | ")[0]
            have.update(tokenize(sender))
        if filters.entity_names:
            names = [set(tokenize(name)) for name in filters.entity_names]
            if not entity and not any(name and name <= have for name in names):
                return 0.0
            wanted = wanted.difference(*names)
        if filters.doc_ref or filters.location:
            # Already checked against metadata; these are not question words.
            wanted = wanted.difference(tokenize(filters.doc_ref), tokenize(filters.location))
        if not (self.identifiers & wanted) <= have:
            return 0.0
        names = self.names & wanted
        if not names <= have:
            return 0.0
        anchor = self.anchor & wanted
        if anchor and not (anchor & names & have or _covered(anchor, have)):
            return 0.0
        if (
            self.references
            or not wanted
            and (
                self.media
                or entity
                or filters.entity_names
                or filters.doc_ref
                or filters.location
                or filters.source
            )
        ):
            return 1.0
        if not wanted:
            return 0.0
        lexical = _covered(wanted, have)
        # A partial match cannot be laundered into a different subject by
        # vector similarity. Pure paraphrases remain possible.
        if wanted & have:
            return lexical
        return semantic if not self.constrained else 0.0


def relevant_vectors(hits, query, *, topic=None, floor=0.7, now=None):
    """Apply hard constraints even with the routed pipeline switched off."""
    filters = classify(query, now=now).filters
    topic = topic or Topic.for_turn(query)
    return [
        hit
        for hit in hits
        if filters.accepts(hit)
        and topic.relevance(
            hit.text,
            kind=hit.kind,
            filename=hit.filename,
            filters=filters,
            semantic=hit.score if floor <= hit.score <= 1.00001 else 0.0,
        )
    ]


def app_text(event):
    data = event.payload
    if not isinstance(data, dict):
        return ""
    values = [getattr(event, "summary", "")]
    values.extend(value[:1000] for name in _FIELDS if isinstance(value := data.get(name), str))
    return " ".join(dict.fromkeys(v for v in values if v))[:3000]


def _links(event, body):
    keys = _references(body)
    for name in ("project", "repository"):
        value = event.payload.get(name)
        if isinstance(value, str) and 3 <= len(value.strip()) <= 150:
            keys.add(f"{name}:{value.strip().casefold()}")
    return keys


def related_activity(topic, events, *, anchors=None, limit=4):
    """One hop from verified seeds. Never seed a second hop from a related row.

    Standalone callers have no ranked list: require a direct multi-term match.
    A supplied (even empty) seed set is authoritative after reranking.
    """
    if not topic.subject and not topic.references:
        return []
    links, people = set(), set()
    candidates = []
    for event in events:
        if (
            not owner_source(event.source, event.kind)
            or not visible_event(event)
            or getattr(event, "noise", False)
        ):
            continue
        body = app_text(event)
        if not body:
            continue
        words = topic.subject.intersection(tokenize(body))
        seed = (
            event.id in anchors
            if anchors is not None
            else (len(words) >= 2 or topic.references) and topic.relevance(body, kind=event.kind)
        )
        keys = _links(event, body)
        identities = set(getattr(event, "entity_ids", ()))
        if seed:
            links.update(keys)
            people.update(identities)
        candidates.append((event, body, words, keys, identities, seed))
    ranked = []
    for event, body, words, keys, identities, seed in candidates:
        if (
            seed
            or not topic.constrained
            and (keys & links or words and identities & people and not topic.anchor)
        ):
            ranked.append((len(words), event, body))
    ranked.sort(key=lambda item: (item[0], item[1].occurred_at), reverse=True)
    seen = set()
    result = []
    for _, event, body in ranked:
        if body not in seen:
            seen.add(body)
            result.append(event)
            if len(result) == limit:
                break
    return result
