"""Value-based leak guard.

The verifier and the turn context carry internal values: finding ids, source
ids, bracketed tags and internal labels. An outbound message must not
contain any of them verbatim. This is a comparison against the values the
turn actually placed in context, not a phrase list and not a pattern over
model prose.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

_BRACKET_TAG = re.compile(r"\[[^\]\n]{1,80}\]")

_INTERNAL_LABELS = (
    "[internal verification findings]",
    "finding_id",
    "source_ids",
    "internal_notes",
    "verification feedback",
    "resolutions",
)


@dataclass(frozen=True)
class LeakHit:
    value: str
    kind: str = "internal"


class LeakGuard:
    """Checks one message against the internal values collected this turn."""

    def __init__(self, values: Iterable[str]) -> None:
        self.values = tuple(sorted({value for value in values if value}))
        self._ordered = sorted(self.values, key=len, reverse=True)

    def scan(self, text: str) -> list[LeakHit]:
        if not text:
            return []
        return [LeakHit(value) for value in self._ordered if value in text]


def _tags_in(text: str) -> set[str]:
    return set(_BRACKET_TAG.findall(text or ""))


def collect_internal_values(
    *,
    findings: Iterable[Any],
    event_ids: Iterable[int],
    extra_texts: Iterable[str] = (),
) -> set[str]:
    """Every internal value placed in this turn's context.

    `findings` are the verifier's structured records; `event_ids` are the
    packed source ids the model saw; `extra_texts` are the internal prompt
    and instruction blocks (their bracketed tags are collected too).
    """
    values: set[str] = set(_INTERNAL_LABELS)
    for finding in findings:
        finding_id = str(getattr(finding, "finding_id", "") or "")
        if finding_id:
            values.add(finding_id)
            values.add(finding_id.replace("-", " "))
        for source_id in getattr(finding, "source_ids", ()) or ():
            try:
                number = int(source_id)
            except (TypeError, ValueError):
                continue
            values.add(f"[E{number}]")
            values.add(f"E{number}")
    for event_id in event_ids:
        try:
            number = int(event_id)
        except (TypeError, ValueError):
            continue
        values.add(f"[E{number}]")
        values.add(f"E{number}")
    for text in extra_texts:
        values.update(_tags_in(str(text)))
    return values


# Treat grouped references as a unit before removing individual values.
# Otherwise [E1, E2] becomes [,] and a sentence can lose its subject.
_SOURCE_TAG = re.compile(r"\[[ \t]*[EP]\d+(?:[ \t]*[,;][ \t]*[EP]\d+)*[ \t]*(?:\|[^\]\n]*)?\]")
_REFERENCE_INTRO = re.compile(r"\b(?:see|from|in|according to|based on|per|check|using)\s+$", re.I)


def _source_words(match: re.Match[str]) -> str:
    before = match.string[: match.start()]
    after = match.string[match.end() :].lstrip(" \t")
    plural = re.search(r"[,;]", match[0].partition("|")[0])
    noun = "sources" if plural else "source"
    if _REFERENCE_INTRO.search(before):
        return "the " + noun
    if after and after[0].isalpha() and (not before.strip() or before.rstrip()[-1] in ".!?"):
        return "The " + noun
    return match[0]


def strip_values(text: str, values: Iterable[str]) -> str:
    """Remove exact internal values from a fallback reply, longest first."""
    if not text:
        return ""
    cleaned = _SOURCE_TAG.sub(_source_words, text)
    internal = {v for v in values if v}
    internal.update(_SOURCE_TAG.findall(cleaned))
    ordered = sorted(internal, key=len, reverse=True)
    # Only discard a parenthetical when its entire content was citations.
    # Don't erase ordinary empty parentheses or alter surrounding prose.
    tags = {v for v in ordered if v.startswith("[") and v.endswith("]")}
    if tags and "(" in cleaned:
        parts = cleaned.split("(")
        for i in range(1, len(parts)):
            body, closing, tail = parts[i].partition(")")
            refs = _tags_in(body) & tags
            if not closing or not refs:
                parts[i] = "(" + parts[i]
                continue
            for ref in refs:
                body = body.replace(ref, "")
            parts[i] = (f"({body.strip()})" if body.strip(" ,;\t") else "") + tail
        cleaned = "".join(parts)
    for value in ordered:
        if value not in cleaned:
            continue
        if re.fullmatch(r"[EP]\d+", value):
            cleaned = re.sub(rf"\b{value}\b", "the source", cleaned)
        elif re.fullmatch(r"finding[-_ ]?\d+", value):
            cleaned = re.sub(rf"\[{value}\]|\b{value}\b", "the finding", cleaned)
        else:
            cleaned = cleaned.replace(f"[{value}]", "").replace(value, "")
    if cleaned != text:
        cleaned = "\n".join(line.rstrip() for line in cleaned.split("\n"))
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\s+([.,;:!?])", r"\1", cleaned)
    return cleaned.strip()


def strip_source_tags(text: str) -> str:
    # Empty citation slots left in prose, not list literals or checkboxes.
    text = re.sub(r"(?<=\w)[ \t]+\[[ \t,;]*\](?=[.,;!?]|$)", "", text, flags=re.M)
    if not _SOURCE_TAG.search(text):
        return text
    cleaned = strip_values(text, ())
    return cleaned if any(c.isalnum() for c in cleaned) else ""
