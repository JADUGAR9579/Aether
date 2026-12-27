"""Conversational search hints and bounded links between visible app records.

A hint is never the owner's instruction. Keep it out of routing, permissions,
focus changes and the rewrite cache. Rebuild links from the current records so
revoked or deleted material cannot leave a permanent edge behind.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..scope import owner_source, visible_event
from .lexical import tokenize
from .query import classify, refers_back

# These words can describe the request without identifying its subject.
_GENERIC = set(
    tokenize(
        "please can could tell show give check find anything something missing else more still need ready update status now about today tomorrow yesterday later there am should know happen mean explain thanks"
    )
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

    def supports(self, body):
        return not self.anchor or bool(self.anchor.intersection(tokenize(body)))

    def matches(self, body):
        # A sender's name and the date in a chunk header are not the topic.
        if body.startswith("[Mail"):
            header, end, text = body.partition("]")
            if end:
                body = header.partition(" | ")[0].removeprefix("[Mail") + " " + text
        if self.references and self.references.intersection(_references(body)):
            return 3
        return len(self.terms.intersection(tokenize(body)))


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


def related_activity(topic, events, *, anchors=(), limit=4):
    """One hop from a direct text, semantic or reference match, never a chain.

    Entity IDs can corroborate a topic word, but are not an independent link.
    Keep the strongest, most recent candidate for repeated copies of the same
    content. Return original records, never a generated or inferred assertion.
    """
    if not topic.terms and not topic.references:
        return []
    seeds = set(anchors)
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
        score = topic.matches(body) if topic.supports(body) else 0
        keys = _links(event, body)
        identities = set(getattr(event, "entity_ids", ()))
        if score >= 2 or event.id in seeds:
            links.update(keys)
            people.update(identities)
        candidates.append((event, body, score, keys, identities))
    ranked = []
    for event, body, score, keys, identities in candidates:
        if score >= 2 or keys & links or (score and identities & people):
            ranked.append((score, event, body))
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
